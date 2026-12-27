import json
from contextlib import nullcontext, contextmanager
from threading import Event

import pytest

from pendulum_pi import i2c_motion
from pendulum_pi.i2c_bus import BusBusy, bus_lock, BusSuspended
from pendulum_pi.i2c_monitor import Monitor
from pendulum_pi.i2c_recovery import BusWorker, MotionRecovery


@pytest.fixture
def station(tmp_path):
    (tmp_path / 'bus-1.lock').touch()
    directory = tmp_path / 'motion'
    directory.mkdir()
    (directory / 'bus-0.lock').touch()
    return directory, Monitor(tmp_path, tmp_path / 'events')


def test_distinct_locks_and_suspension(station, monkeypatch):
    directory, _ = station
    monkeypatch.setattr(i2c_motion, 'DIRECTORY', directory)
    lock = i2c_motion.motion_lock
    monkeypatch.setattr(i2c_motion, 'motion_lock', lambda: lock(directory))
    motion = i2c_motion.MotionCoordinator()
    with bus_lock(directory.parent):
        with motion.transaction():
            with pytest.raises(BusBusy), lock(directory):
                pass
    (directory / 'status.json').write_text('{"pending_restore":true}')
    with pytest.raises(BusSuspended), motion.transaction():
        pass
    with lock(directory), bus_lock(directory.parent):
        pass


def test_default_never_opens_hardware_even_on_request(station):
    directory, monitor = station
    worker = MotionRecovery(monitor, enabled=False, directory=directory,
                            factory=lambda: pytest.fail('unexpected GPIO access'))
    worker.request()
    worker.tick()
    assert worker.thread is None
    assert not (directory / 'status.json').exists()


def test_marker_must_be_exclusive_and_explicit(tmp_path, monkeypatch):
    from types import SimpleNamespace
    path = tmp_path / 'consent'
    assert not i2c_motion.dedicated(path)
    path.write_text('dedicated-bsc0-v1\n')
    info = SimpleNamespace(st_mode=0o100644, st_uid=0, st_size=18)
    monkeypatch.setattr(type(path), 'lstat', lambda _: info)
    assert i2c_motion.dedicated(path)
    info.st_uid = 501
    assert not i2c_motion.dedicated(path)
    info.st_uid = 0
    info.st_mode = 0o100664
    assert not i2c_motion.dedicated(path)


class Backend:
    clock_hz = 100000

    def levels(self):
        return True, True


def test_slow_zero_cannot_block_shared_bus_or_start_parallel_recoveries(station):
    directory, monitor = station
    release, entered = Event(), Event()
    class Slow(Backend):
        def levels(self):
            entered.set()
            assert release.wait(3)
            return True, True
    zero = MotionRecovery(monitor, enabled=True, directory=directory, factory=Slow)
    one = BusWorker('1', Backend, monitor, lambda: bus_lock(directory.parent), directory.parent, grace=0)
    zero.request()
    zero.tick()
    try:
        assert entered.wait(2)
        old = zero.thread
        for _ in range(20):
            zero.request()
            zero.tick()
        assert old is zero.thread
        one.request()
        one.tick()
        assert one.ready and one.recovery.state['state'] == 'idle'
        assert monitor.buses['1']['faults'] == 1
        assert monitor.buses['0']['attempts'] == 0
    finally:
        release.set()
        zero.close()


def test_failed_zero_rebind_is_isolated_and_restored_after_opt_out(station):
    directory, monitor = station
    actions = []
    class Broken(Backend):
        def levels(self):
            return False, True
        def handles_open(self):
            return False

        @contextmanager
        def gpio(self):
            actions.append('attempt')
            raise OSError('rebind failed')
            yield

        def restore(self):
            actions.append('restored')

    one = BusWorker('1', Backend, monitor, nullcontext, directory.parent)
    one.tick()
    unchanged = (directory.parent / 'status.json').read_bytes()
    zero = MotionRecovery(monitor, enabled=True, directory=directory, factory=Broken)
    zero.request()
    zero.tick()
    zero.close()
    zero.tick()
    state = json.loads((directory / 'status.json').read_text())
    assert state['pending_restore'] and state['blocked'] and state['attempts'] == 1
    assert monitor.buses['0']['failures'] == 1
    assert monitor.buses['1']['attempts'] == 0
    assert unchanged == (directory.parent / 'status.json').read_bytes()
    restart = MotionRecovery(monitor, enabled=False, directory=directory, factory=Broken)
    restart.tick()
    restart.close()
    restart.request()
    restart.tick()
    assert actions == ['attempt', 'restored']
    assert not json.loads((directory / 'status.json').read_text())['pending_restore']
