"""Independent, bounded I²C recovery on the Zero 2 W.

Run only through pendulum-i2c-recovery.service. The helper accepts no paths,
commands, bus numbers or pins from clients. Workers keep their ordinary user.
"""
from contextlib import contextmanager
import json
import mmap
import os
import stat
from pathlib import Path
import signal
from queue import SimpleQueue
import socket
import struct
import threading
import time
import uuid

from .common import atomic_json, notify_watchdog, read_json
from .i2c_monitor import Monitor
from . import i2c_motion
from .i2c_bus import RECOVERY_DIR, BusBusy, bus_lock


# Linux is not real-time: these are bounded polling counts/minimum delays,
# not a promise of microsecond wall-clock deadlines.
def clear_bus(io, sleep=time.sleep):
    """Open-drain SCL pulses, at most nine; STOP only after SDA releases."""
    result = {'pulses': 0, 'stop': False, 'clock_blocked': False, 'released': False}

    def clock_high():
        for _ in range(20):
            if io.scl():
                return True
            sleep(.000005)
        return io.scl()

    try:
        io.release_sda()
        io.release_scl()
        if not clock_high():
            result['clock_blocked'] = True
        else:
            while not io.sda() and result['pulses'] < 9:
                io.low_scl()
                sleep(.000005)
                io.release_scl()
                if not clock_high():
                    result['clock_blocked'] = True
                    break
                result['pulses'] += 1
                sleep(.000005)
            if not result['clock_blocked'] and io.sda():
                io.low_scl()
                io.low_sda()
                sleep(.000005)
                io.release_scl()
                if clock_high():
                    sleep(.000005)
                    io.release_sda()
                    sleep(.000005)
                    result['stop'] = io.sda() and io.scl()
                else:
                    result['clock_blocked'] = True
    finally:
        try:
            io.release_sda()
        finally:
            io.release_scl()
    result['released'] = io.sda() and io.scl()
    return result


def find_bcm2835_gpiochip(gpiod, directory=Path('/dev')):
    """Count distinct controllers, not compatibility symlinks to them."""
    matches = []
    observed = []
    paths = sorted({path.resolve(strict=True) for path in directory.glob('gpiochip*')})
    for path in paths:
        with gpiod.Chip(str(path)) as chip:
            label = chip.get_info().label
        observed.append(f'{path.name}={label}')
        if label == 'pinctrl-bcm2835':
            matches.append(path)
    if len(matches) != 1:
        details = ', '.join(observed) or 'no gpiochip devices'
        raise RuntimeError('Cannot identify the BCM2835 GPIO controller uniquely: '
                           f'{len(matches)} distinct matches; found {details}')
    return matches[0]


@contextmanager
def open_drain_lines(gpiod, chip, sda, scl):
    # Both controllers use the same exclusive open-drain electrical sequence.
    from gpiod.line import Direction, Drive, Value
    settings = gpiod.LineSettings(direction=Direction.OUTPUT,
                                  drive=Drive.OPEN_DRAIN,
                                  output_value=Value.ACTIVE)
    with gpiod.request_lines(str(chip), consumer='pendulum-i2c-recovery',
                             config={(sda, scl): settings}) as request:
        class Lines:
            def sda(self): return request.get_value(sda) == Value.ACTIVE
            def scl(self): return request.get_value(scl) == Value.ACTIVE
            def low_sda(self): request.set_value(sda, Value.INACTIVE)
            def low_scl(self): request.set_value(scl, Value.INACTIVE)
            def release_sda(self): request.set_value(sda, Value.ACTIVE)
            def release_scl(self): request.set_value(scl, Value.ACTIVE)
        yield Lines()


class PiBus1:
    """Strictly the Zero 2 W BSC1 on GPIO2/3, with Linux ownership released."""
    driver = Path('/sys/bus/platform/drivers/i2c-bcm2835')
    controller = Path('/sys/bus/platform/devices/3f804000.i2c')
    i2c_devices = Path('/sys/bus/i2c/devices')

    def __init__(self):
        model = Path('/proc/device-tree/model').read_bytes().rstrip(b'\0')
        if not model.startswith(b'Raspberry Pi Zero 2 W'):
            raise RuntimeError('Recovery is supported only on Raspberry Pi Zero 2 W')
        if not self.controller.is_dir():
            raise RuntimeError('Expected BSC1 platform device is unavailable')
        import gpiod
        self.gpiod = gpiod
        self.chip = find_bcm2835_gpiochip(gpiod)
        self.clock_hz = struct.unpack('>I', (self.controller / 'of_node/clock-frequency').read_bytes())[0]
        if self.clock_hz not in (100000, 400000):
            raise RuntimeError('Use a fixed 100 kHz or 400 kHz I2C bus clock')

    def validate_adapter(self):
        # The I2C bus exposes adapters here; the legacy i2c-adapter class
        # directory is not present on all kernels.
        adapter = (self.i2c_devices / 'i2c-1').resolve(strict=True)
        if adapter.parent != self.controller.resolve(strict=True):
            raise RuntimeError('Bus 1 is not the expected BSC1 controller')
        if (self.controller / 'driver').resolve(strict=True) != self.driver.resolve(strict=True):
            raise RuntimeError('Unexpected bus-1 kernel driver')
        # A kernel client could issue transactions without our userspace lock.
        if any(self.i2c_devices.glob('1-*')):
            raise RuntimeError('Bus 1 has kernel clients; automatic recovery refused')

    def levels(self):
        self.validate_adapter()
        # Read-only GPFSEL0/GPLEV0 observation leaves Linux's pin mux intact.
        # Register layout: BCM2835 ARM Peripherals, GPIO section. Never write
        # /dev/gpiomem; all pin changes use exclusive kernel GPIO line requests.
        with open('/dev/gpiomem', 'rb', buffering=0) as stream:
            with mmap.mmap(stream.fileno(), 4096, access=mmap.ACCESS_READ) as registers:
                function = struct.unpack_from('<I', registers, 0)[0]
                if any((function >> (pin * 3)) & 7 != 4 for pin in (2, 3)):
                    raise RuntimeError('GPIO2/3 are not both assigned to I2C ALT0')
                value = struct.unpack_from('<I', registers, 0x34)[0]
        return bool(value & 4), bool(value & 8)

    def handles_open(self):
        # i2c_del_adapter waits for EVERY i2c-dev fd to close. Waiting inside
        # unbind while holding our lock would deadlock other workers' cleanup.
        # Inspect before unbinding; non-cooperating applications defer recovery.
        for fd in Path('/proc').glob('[0-9]*/fd/*'):
            try:
                info = fd.stat()
            except FileNotFoundError:
                continue  # Process/fd exited while inspecting.
            if stat.S_ISCHR(info.st_mode) and os.major(info.st_rdev) == 89 and os.minor(info.st_rdev) == 1:
                return True
        return False

    def restore(self):
        if not (self.controller / 'driver').exists():
            (self.driver / 'bind').write_text(self.controller.name)
        self.validate_adapter()

    @contextmanager
    def gpio(self):
        self.validate_adapter()
        # The daemon writes a blocked/pending status before reaching here.
        # Restore even if GPIO acquisition or a later pin operation fails.
        try:
            (self.driver / 'unbind').write_text(self.controller.name)
            with open_drain_lines(self.gpiod, self.chip, 2, 3) as lines:
                yield lines
        finally:
            self.restore()


class Recovery:
    """One persistent two-attempt budget per fault, shared by all workers."""
    def __init__(self, backend, directory=RECOVERY_DIR, clock=time.monotonic, sleep=time.sleep):
        self.backend, self.directory, self.clock, self.sleep = backend, directory, clock, sleep
        self.path = directory / 'status.json'
        self.state = read_json(self.path, {}) or {}
        if not self.state:
            self.state = {'state': 'idle', 'attempts': 0, 'blocked': False,
                          'generation': uuid.uuid4().hex, 'next_check': 0,
                          'high_since': None, 'high_samples': 0}

    def publish(self):
        self.state['updated_monotonic'] = self.clock()
        atomic_json(self.path, self.state)
        # Root creates status; workers can read but cannot replace or change it.
        self.path.chmod(0o640)

    def startup(self):
        if self.state.get('pending_restore'):
            self.backend.restore()
            self.state.update(pending_restore=False, state='waiting', blocked=True)
        self.state['clock_hz'] = getattr(self.backend, 'clock_hz', None)
        self.publish()

    def due(self, requested, now):
        return now >= self.state.get('next_check', 0) and (requested or self.state['state'] != 'idle')

    def step(self, requested=False):
        now = self.clock()
        if not self.due(requested, now):
            return
        sda, scl = self.backend.levels()
        if sda and scl:
            if not self.state['attempts'] and not self.state['blocked']:
                self.state.update(state='idle', error=None)
            else:
                since = self.state.get('high_since')
                if since is None:
                    since = now
                    self.state.update(high_since=since, high_samples=0)
                count = self.state.get('high_samples', 0) + 1
                self.state.update(high_samples=count, next_check=now + 1)
                if count >= 3 and now - since >= 2:
                    self.state.update(state='idle', attempts=0, blocked=False,
                                      high_since=None, high_samples=0, error=None)
            self.publish()
            return
        self.state.update(blocked=True, high_since=None, high_samples=0)
        self.publish()
        # Both observations are made with ALL application transfers locked out.
        self.sleep(.001)
        if all(self.backend.levels()):
            self.state.update(state='verifying', next_check=now + 1)
            self.publish()
            return
        if self.state['attempts'] >= 2:
            self.state.update(state='exhausted', next_check=now + 30)
            self.publish()
            return
        if self.backend.handles_open():
            # Return and release the lock so workers can see the blocked state
            # and close their descriptors, even during a 60-second retry delay.
            self.state.update(state='quiescing', next_check=now + .5)
            self.publish()
            return
        self.state.update(attempts=self.state['attempts'] + 1, state='recovering',
                          pending_restore=True, generation=uuid.uuid4().hex)
        self.publish()  # Survives helper termination during unbind/GPIO/rebind.
        with self.backend.gpio() as io:
            result = clear_bus(io, self.sleep)
        self.state.update(result=result, pending_restore=False, next_check=self.clock() + 1,
                          blocked=not result['released'],
                          state='verifying' if result['released'] else 'waiting')
        if not result['released'] and self.state['attempts'] >= 2:
            self.state.update(state='exhausted', next_check=self.clock() + 30)
        self.publish()
        return True


class BusWorker:
    """Retry the client first. Requests coalesce without extending the deadline."""
    def __init__(self, key, backend, monitor, lock, directory, *, grace=2., clock=time.monotonic):
        self.key, self.factory, self.monitor, self.lock = key, backend, monitor, lock
        self.grace, self.clock = grace, clock
        self.recovery = Recovery(None, directory, clock)
        self.deadline = None
        self.next_init = 0
        self.ready = False
        self.restore_only = False

    def request(self):
        self.monitor.fault(self.key)
        if self.deadline is None:
            self.deadline = self.clock() + self.grace

    def tick(self):
        recovery = self.recovery
        now = self.clock()
        requested = self.deadline is not None and now >= self.deadline
        if now < self.next_init or (self.ready and not recovery.due(requested, now)):
            return
        attempts = recovery.state['attempts']
        try:
            if recovery.backend is None:
                recovery.backend = self.factory()
            with self.lock():
                if not self.ready:
                    recovery.startup()
                    if self.restore_only:
                        recovery.state.update(state='idle', blocked=False, attempts=0, error=None)
                        recovery.publish()
                    self.ready = True
                completed = recovery.step(requested) if not self.restore_only else False
                if requested:
                    self.deadline = None
            if completed:
                self.monitor.event(self.key, 'attempt')
                result = recovery.state['result']
                self.monitor.event(self.key, 'released' if result['released'] else 'failed', result)
                print(json.dumps({'bus': int(self.key), 'i2c_recovery': recovery.state}), flush=True)
        except BusBusy:
            return
        except Exception as exc:
            if recovery.state['attempts'] > attempts:
                self.monitor.event(self.key, 'attempt')
                self.monitor.event(self.key, 'failed')
            recovery.state.update(error=f'{type(exc).__name__}: {exc}'[:300])
            if recovery.state.get('pending_restore'):
                recovery.state.update(state='restore_failed', blocked=True)
            else:
                recovery.state['state'] = 'unavailable'
            recovery.publish()
            print(json.dumps({'bus': int(self.key), 'i2c_recovery_error': recovery.state['error']}), flush=True)
            recovery.backend = None
            self.ready = False
            self.next_init = self.clock() + 30


class MotionRecovery:
    """At most one outstanding BSC0 operation. A blocked mux cannot stall BSC1."""
    def __init__(self, monitor, *, directory=i2c_motion.DIRECTORY, factory=None, enabled=None):
        from .i2c_zero import PiBus0
        self.enabled = i2c_motion.dedicated() if enabled is None else enabled
        self.monitor = monitor
        self.thread = None
        self.events = SimpleQueue()
        self.worker = None
        self.requested = False
        self.previous = None
        # Complete interrupted driver restoration even after opt-out. Never
        # initiate a new operation based on a telemetry file or a legacy fault.
        prior = read_json(directory / 'status.json', {}) or {}
        if self.enabled or prior.get('pending_restore'):
            self.worker = BusWorker('0', factory or PiBus0, self, lambda: i2c_motion.motion_lock(directory),
                                    directory, grace=0)
            self.worker.restore_only = not self.enabled
            monitor.buses['0']['mode'] = 'automatic' if self.enabled else 'unavailable'

    def event(self, *args):
        self.events.put(args)

    def request(self):
        if self.enabled:
            self.requested = True

    def tick(self):
        worker = self.worker
        if worker is None or self.thread is not None and self.thread.is_alive():
            return
        while not self.events.empty():
            self.monitor.event(*self.events.get_nowait())
        state = worker.recovery.state
        if state['state'] != 'idle':
            self.monitor.state('0', state['state'])
        elif self.previous and self.previous != 'idle':
            self.monitor.state('0', 'retrying')
        self.previous = state['state']
        if not self.enabled and not state.get('pending_restore'):
            return
        if self.requested:
            self.requested = False
            worker.deadline = worker.clock()  # Already retried by the client.
        now = worker.clock()
        if now < worker.next_init or (worker.ready and not worker.recovery.due(
                worker.deadline is not None, now)):
            return
        self.thread = threading.Thread(target=worker.tick, name='i2c0-incident', daemon=True)
        self.thread.start()

    def close(self):
        if self.thread is not None:
            self.thread.join(timeout=5)


def run():
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    monitor = Monitor()
    shared = BusWorker('1', PiBus1, monitor, lambda: bus_lock(RECOVERY_DIR, owner='recovery'), RECOVERY_DIR)
    motion = MotionRecovery(monitor)
    socket_path = RECOVERY_DIR / 'request.sock'
    socket_path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.bind(str(socket_path))
        socket_path.chmod(0o660)
        server.settimeout(.5)
        while not stop.is_set():
            try:
                request = server.recv(16)
                if request == b'fault':
                    shared.request()
                elif request == i2c_motion.REQUEST:
                    motion.request()
            except socket.timeout:
                pass
            if stop.is_set():
                break
            shared.tick()
            motion.tick()
            monitor.tick(shared.recovery.state)
            notify_watchdog()
    motion.close()
    socket_path.unlink(missing_ok=True)


if __name__ == '__main__':
    run()
