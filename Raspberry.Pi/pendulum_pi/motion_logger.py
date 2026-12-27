"""SEN0405 accelerometer recording on a shared or dedicated Pi I²C bus."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import shutil
import struct
from threading import Event
import time

from . import i2c_bus, i2c_motion
from .common import boot_id, notify_watchdog
from .i2c_bus import BusBusy, BusCoordinator, BusSuspended
from .i2c_diagnostics import observe_lock_owner

ADDRESSES = (0x18, 0x19)
DEFAULT_ADDRESS = 0x19
MAX_DURATION_SECONDS = 24 * 60 * 60
DEFAULT_THRESHOLD_MG = 150.0
POLL_SECONDS = 0.05
SAMPLE_MS = 10
MAX_READ_ERRORS = 8
MAX_PENDING_BATCHES = 256
CONTINUOUS_OUTPUT = Path('/var/lib/pendulum-motion/continuous')
DEVICE_RETRY_SECONDS = 5
WATCHDOG_INTERVAL_MS = 5000
NO_SAMPLE_LIMIT_MS = 15_000
CLOCK_STEP_LIMIT_MS = 1000
FIRST_OWNER_PROBE_POLL = 3
OWNER_PROBE_POLL_INTERVAL = 20

WHO_AM_I = 0x0F
LIS2DW12_ID = 0x44
CTRL1 = 0x20
CTRL2 = 0x21
CTRL6 = 0x25
OUT_X_L = 0x28
FIFO_CTRL = 0x2E
FIFO_SAMPLES = 0x2F
FIFO_OVERRUN = 0x40
FIFO_LEVEL_MASK = 0x3F
FIFO_CAPACITY = 32
FIFO_FRAMES_PER_READ = 5
FIFO_NEAR_MISS_LEVEL = 24
FIFO_HEALTH_WINDOW_MS = 60_000


class UnexpectedDevice(ValueError):
    """The address responded with a different device identity."""


class FifoHealth:
    """Summarize sampled FIFO occupancy and bound near-miss logging."""

    def __init__(self, started_ms):
        self.started_ms = started_ms
        self.polls = self.near_miss_polls = self.overrun_polls = 0
        self.high_water_level = -1
        self.high_water = None

    def report(self, end_ms, host_epoch):
        return ('fifo_high_water', host_epoch, {
            'window_start_monotonic_ms': self.started_ms,
            'window_end_monotonic_ms': end_ms,
            'fifo_capacity': FIFO_CAPACITY,
            'near_miss_level': FIFO_NEAR_MISS_LEVEL,
            'polls': self.polls,
            'near_miss_polls': self.near_miss_polls,
            'overrun_polls': self.overrun_polls,
            'high_water': self.high_water,
        })


class LIS2DW12:
    def __init__(self, bus, address):
        self.bus = bus
        self.address = address

    def _read(self, register, size=1):
        data = bytearray(size)
        self.bus.writeto_then_readfrom(self.address, bytes([register]), data)
        return data

    def _set(self, register, value):
        self.bus.writeto(self.address, bytes([register, value]))
        if self._read(register)[0] != value:
            raise OSError(f'LIS2DW12 register 0x{register:02x} did not retain its setting')

    def identify(self):
        identity = self._read(WHO_AM_I)[0]
        if identity != LIS2DW12_ID:
            raise UnexpectedDevice(f'Expected LIS2DW12 at 0x{self.address:02x}, got 0x{identity:02x}')

    def start(self):
        # Match the Uno trial: ±2 g, low noise, 14-bit high performance,
        # block data update, address increment and 100 Hz continuous FIFO.
        self.idle()
        self._set(CTRL2, 0x0C)
        self._set(CTRL6, 0x04)
        self._set(FIFO_CTRL, 0xC0)
        self._set(CTRL1, 0x54)

    def idle(self):
        self._set(CTRL1, 0)
        self._set(FIFO_CTRL, 0)

    def read_fifo(self):
        status = self._read(FIFO_SAMPLES)[0]
        poll_ms = time.monotonic_ns() // 1_000_000
        count = status & FIFO_LEVEL_MASK
        if count > FIFO_CAPACITY:
            raise OSError(f'LIS2DW12 reported an invalid FIFO level ({count})')
        data = bytearray()
        for offset in range(0, count, FIFO_FRAMES_PER_READ):
            frames = min(count - offset, FIFO_FRAMES_PER_READ)
            data.extend(self._read(OUT_X_L, 6 * frames))
        return poll_ms, bool(status & FIFO_OVERRUN), data


def _sensor_opener(bus_number, address):
    try:
        from adafruit_extended_bus import ExtendedI2C
    except ImportError as error:
        raise OSError('The Pi hardware dependencies are required for a motion trial') from error

    return lambda: LIS2DW12(ExtendedI2C(bus_number), address)


@contextmanager
def _sensor_owner(lock_path):
    # Per-sensor ownership prevents a second trial from resetting this FIFO
    # between polls. BusCoordinator separately arbitrates bus transactions.
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('A motion trial already owns this I²C device') from error
        yield
    finally:
        os.close(descriptor)


def _idle_sensor(coordinator, open_sensor):
    last_error = 'bus stayed busy'
    for _ in range(10):
        sensor = None
        try:
            with coordinator.transaction():
                sensor = open_sensor()
                sensor.identify()
                sensor.idle()
                return
        except (BusBusy, OSError) as error:
            last_error = str(error) or 'bus stayed busy'
        finally:
            if sensor is not None:
                sensor.bus.deinit()
        time.sleep(POLL_SECONDS)
    raise OSError(f'Could not confirm that the accelerometer idled: {last_error}')


@contextmanager
def _ordered_writer(recorder):
    """Keep compression, clipping and durable writes off the FIFO poller."""
    pending = deque()
    failed = Event()

    def write(rows, event):
        if failed.is_set():
            return
        try:
            if event is not None:
                kind, stamp, fields = event
                if kind == 'i2c_lock_owner':
                    owner = observe_lock_owner(i2c_bus.RECOVERY_DIR / 'bus-1.lock')
                    if owner is not None:
                        recorder.event(kind, time.time(), **fields, **owner, boot_id=boot_id())
                else:
                    if kind == 'i2c_error':
                        recorder.read_errors += 1
                    elif kind in ('fifo_overrun', 'fifo_near_miss', 'fifo_high_water'):
                        if kind == 'fifo_overrun':
                            recorder.fifo_overruns += 1
                        fields = dict(fields, boot_id=boot_id())
                    recorder.event(kind, stamp, **fields)
            for row in rows:
                recorder.sample(row)
        except Exception:
            failed.set()
            raise

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='motion-writer') as executor:
        def enqueue(rows=(), event=None):
            while pending and pending[0].done():
                pending.popleft().result()
            if rows or event is not None:
                if len(pending) >= MAX_PENDING_BATCHES:
                    raise OSError('Motion write backlog exceeded; stopped recording')
                pending.append(executor.submit(write, rows, event))

        yield enqueue
        # The sensor has stopped, so it is safe to wait for queued writes.
        for future in pending:
            future.result()


def _record(coordinator, address, duration, enqueue, stop):
    open_sensor = _sensor_opener(coordinator.number, address)
    started_ms = time.monotonic_ns() // 1_000_000
    epoch_start_ms = time.time_ns() // 1_000_000
    continuous = duration is None
    deadline_ms = None if continuous else started_ms + duration * 1000
    health_check_ms = last_data_ms = started_ms
    bus_generation = None
    sensor = None
    needs_idle = False
    generation = 0
    sequence = 0
    last_elapsed = -1
    consecutive_errors = 0
    next_poll_ms = started_ms
    last_fifo_finished_ms = None
    last_fifo_read_ms = None
    bus_busy_polls = max_poll_lateness_ms = max_bus_prepare_ms = 0
    health = FifoHealth(started_ms)
    try:
        while not stop.is_set():
            poll_started_ms = time.monotonic_ns() // 1_000_000
            max_poll_lateness_ms = max(max_poll_lateness_ms, poll_started_ms - next_poll_ms)
            fifo_finished_ms = None
            bus_acquired_ms = None
            stale_sensor = None
            restarted = False
            try:
                with coordinator.transaction() as current_generation:
                    bus_acquired_ms = time.monotonic_ns() // 1_000_000
                    if sensor is not None and current_generation != bus_generation:
                        stale_sensor, sensor = sensor, None
                    if sensor is None:
                        sensor = open_sensor()
                        sensor.identify()
                        needs_idle = True
                        sensor.start()
                        bus_generation = current_generation
                        restarted = True
                    fifo_started_ms = time.monotonic_ns() // 1_000_000
                    poll_ms, overrun, data = sensor.read_fifo()
                    fifo_finished_ms = time.monotonic_ns() // 1_000_000
                consecutive_errors = 0
            except BusBusy:
                bus_busy_polls += 1
                bus_acquired_ms = time.monotonic_ns() // 1_000_000
                if coordinator.number == 1 and bus_busy_polls % OWNER_PROBE_POLL_INTERVAL == FIRST_OWNER_PROBE_POLL:
                    enqueue(event=('i2c_lock_owner', (epoch_start_ms + bus_acquired_ms - started_ms) / 1000, {
                        'busy_polls': bus_busy_polls, 'poll_monotonic_ms': bus_acquired_ms,
                    }))
                # Recovery needs our cached FD closed before it can unbind.
                if sensor is not None and coordinator.refresh().get('blocked'):
                    sensor.bus.deinit()
                    sensor = None
            except (OSError, UnexpectedDevice) as error:
                if sensor is not None:
                    sensor.bus.deinit()
                    sensor = None
                if not isinstance(error, BusSuspended):
                    if isinstance(error, UnexpectedDevice) and not continuous:
                        raise
                    consecutive_errors += 1
                    enqueue(event=('i2c_error', time.time(), {'error': str(error)}))
                    if continuous and consecutive_errors == 1:
                        print(f'Motion sensor read or setup failed ({error})')
                    if continuous and isinstance(error, OSError):
                        # On dedicated BSC0 let two full five-second driver
                        # retries finish before requesting a line inspection.
                        if (coordinator.number == 1 and consecutive_errors == 1
                                or coordinator.number == 0 and consecutive_errors % 3 == 0):
                            coordinator.request_recovery()
                    if not continuous and consecutive_errors >= MAX_READ_ERRORS:
                        raise OSError('Repeated LIS2DW12 read or configuration failures') from error
            finally:
                if stale_sensor is not None:
                    stale_sensor.bus.deinit()

            if bus_acquired_ms is not None:
                max_bus_prepare_ms = max(max_bus_prepare_ms, bus_acquired_ms - poll_started_ms)
            if restarted:
                generation += 1
                sequence = 0
                last_fifo_finished_ms = last_fifo_read_ms = None
                last_data_ms = poll_started_ms
            event = None
            points = []
            if fifo_finished_ms is not None:
                # Each signed 14-bit value is left-justified in its register pair.
                points = [(x >> 2, y >> 2, z >> 2) for x, y, z in struct.iter_unpack('<hhh', data)]
                fifo_read_ms = fifo_finished_ms - fifo_started_ms
                host_epoch = (epoch_start_ms + poll_ms - started_ms) / 1000
                if poll_ms - health.started_ms >= FIFO_HEALTH_WINDOW_MS:
                    if health.polls:
                        enqueue(event=health.report(poll_ms, host_epoch))
                    health = FifoHealth(poll_ms)
                level = len(points)
                near_miss = not overrun and level >= FIFO_NEAR_MISS_LEVEL
                first_near_miss = near_miss and not health.near_miss_polls
                health.polls += 1
                health.near_miss_polls += near_miss
                health.overrun_polls += overrun
                if level > health.high_water_level or overrun or first_near_miss:
                    # Keep building and writing diagnostic records off the bus lock.
                    snapshot = {
                        'generation': generation, 'fifo_level': level,
                        'timing': {
                            'previous_drain_monotonic_ms': last_fifo_finished_ms,
                            'drain_monotonic_ms': fifo_finished_ms,
                            'since_previous_drain_ms': (fifo_finished_ms - last_fifo_finished_ms
                                                        if last_fifo_finished_ms is not None else None),
                            'bus_busy_polls': bus_busy_polls,
                            'max_poll_lateness_ms': max_poll_lateness_ms,
                            'max_bus_prepare_ms': max_bus_prepare_ms,
                            'previous_fifo_read_ms': last_fifo_read_ms,
                            'fifo_read_ms': fifo_read_ms,
                        },
                    }
                    if level > health.high_water_level:
                        health.high_water_level = level
                        health.high_water = dict(snapshot, host_epoch=host_epoch, overrun=overrun)
                    if overrun:
                        if sequence:
                            sequence += 1  # At least one sample was lost, exact count unknown.
                        event = ('fifo_overrun', host_epoch, dict(snapshot, lost_samples_at_least=1))
                    elif first_near_miss:
                        event = ('fifo_near_miss', host_epoch, dict(snapshot, fifo_capacity=FIFO_CAPACITY,
                                                                  near_miss_level=FIFO_NEAR_MISS_LEVEL))
                last_fifo_finished_ms, last_fifo_read_ms = fifo_finished_ms, fifo_read_ms
                bus_busy_polls = max_poll_lateness_ms = max_bus_prepare_ms = 0
            rows = []
            for index, axes in enumerate(points):
                age_ms = (len(points) - index - 1) * SAMPLE_MS
                elapsed = max(last_elapsed + 1, poll_ms - started_ms - age_ms)
                if sequence:  # Discard the first FIFO sample after every start.
                    rows.append((epoch_start_ms + elapsed, generation, sequence + 1, elapsed, *axes))
                    last_elapsed = elapsed
                sequence += 1
            enqueue(rows, event)

            wait_started_ms = time.monotonic_ns() // 1_000_000
            if continuous:
                if rows:
                    last_data_ms = wait_started_ms
                if wait_started_ms >= health_check_ms:
                    utc_ms = time.time_ns() // 1_000_000
                    checked_ms = time.monotonic_ns() // 1_000_000
                    # Bound the clock offset in case the scheduler paused us
                    # between reading the monotonic and realtime clocks.
                    offset = utc_ms - epoch_start_ms + started_ms
                    change_min, change_max = offset - checked_ms, offset - wait_started_ms
                    if change_min >= CLOCK_STEP_LIMIT_MS or change_max <= -CLOCK_STEP_LIMIT_MS:
                        clock_change_ms = (change_min + change_max) // 2
                        enqueue(event=('host_clock_step', utc_ms / 1000, {'change_ms': clock_change_ms}))
                        raise OSError(f'Host UTC jumped by {clock_change_ms} ms during motion capture')
                    if sensor is not None and wait_started_ms - last_data_ms >= NO_SAMPLE_LIMIT_MS:
                        sensor.bus.deinit()
                        sensor = None
                        enqueue(event=('fifo_stalled', time.time(), {'without_samples_ms': wait_started_ms - last_data_ms}))
                        print('No motion FIFO samples for 15 seconds. Reopening the accelerometer.')
                    notify_watchdog()
                    health_check_ms = wait_started_ms + WATCHDOG_INTERVAL_MS
                wait_seconds = DEVICE_RETRY_SECONDS if consecutive_errors else POLL_SECONDS
            else:
                remaining = (deadline_ms - wait_started_ms) / 1000
                if remaining <= 0:
                    break
                wait_seconds = min(POLL_SECONDS, remaining)
            next_poll_ms = wait_started_ms + round(wait_seconds * 1000)
            if stop.wait(wait_seconds):
                break
        if health.polls:
            end_ms = time.monotonic_ns() // 1_000_000
            enqueue(event=health.report(end_ms, (epoch_start_ms + end_ms - started_ms) / 1000))
    finally:
        if sensor is not None:
            sensor.bus.deinit()
        if needs_idle:
            _idle_sensor(coordinator, open_sensor)


def record_motion(settings, output, address, duration, threshold, stop):
    return _capture_motion(settings, output, address, duration, threshold, stop)


def run_motion(settings, stop, output=CONTINUOUS_OUTPUT):
    if not settings.motion_enabled:
        print('Motion logging is disabled in station settings.')
        return None
    return _capture_motion(settings, output, settings.motion_address, None, None, stop)


def _capture_motion(settings, output, address, duration, threshold, stop):
    from .motion_recording import MotionRecording

    continuous = duration is None
    bus = settings.motion_bus
    shares_sensors = settings.sensors_enabled and bus == settings.sensor_bus
    shares_oled = settings.oled_enabled and bus == settings.oled_bus
    if bus != 1 and (shares_sensors or shares_oled):
        raise ValueError('An I²C motion bus other than bus 1 must be dedicated to the accelerometer')
    if address not in ADDRESSES:
        raise ValueError('Choose an SEN0405 address of 0x18 or 0x19')
    if shares_sensors and address in {settings.sht4x_address, settings.bmp280_address}:
        raise ValueError('The SEN0405 address conflicts with an environmental sensor on its bus')
    if shares_oled and address == settings.oled_address:
        raise ValueError('The SEN0405 address conflicts with the OLED on its bus')
    output = output.resolve()
    for managed in (settings.data_dir, settings.archive_dir, settings.runtime_dir):
        if managed is not None and (output.is_relative_to(managed.resolve())
                                    or (continuous and managed.resolve().is_relative_to(output))):
            raise ValueError('Choose a motion output directory outside the managed station directories')

    lock = settings.runtime_dir / f'motion-i2c-{bus}-{address:02x}.lock'
    with _sensor_owner(lock):
        if continuous:
            output.mkdir(mode=0o700, parents=True, exist_ok=True)
            reserve_bytes = settings.min_free_mb * 1024**2
            if shutil.disk_usage(output).free <= reserve_bytes:
                raise OSError('Motion recording reached the station free-space reserve')
            print(f'Recording 100 Hz motion to {output}')
        else:
            output.mkdir(mode=0o700)
            reserve_bytes = None
        with MotionRecording(output, threshold, daily=continuous, min_free_bytes=reserve_bytes) as recorder:
            recorder.event('start', time.time(), bus=bus, address=address,
                           model='LIS2DW12', sample_rate_hz=100, full_scale_g=2,
                           threshold_mg=threshold, duration_seconds=duration)
            with _ordered_writer(recorder) as enqueue:
                coordinator = (i2c_motion.MotionCoordinator() if bus == 0 and i2c_motion.dedicated()
                               else BusCoordinator(bus, owner='motion'))
                _record(coordinator, address, duration, enqueue, stop)
            if not recorder.samples and not continuous:
                raise OSError('The accelerometer produced no usable samples')
            recorder.event('stop', time.time(), samples=recorder.samples,
                           sequence_gaps=recorder.sequence_gaps, read_errors=recorder.read_errors,
                           fifo_overruns=recorder.fifo_overruns)
            return {'output': str(output), 'samples': recorder.samples,
                    'sequence_gaps': recorder.sequence_gaps, 'read_errors': recorder.read_errors,
                    'fifo_overruns': recorder.fifo_overruns}
