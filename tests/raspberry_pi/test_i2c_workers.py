from contextlib import nullcontext

from pendulum_pi.i2c_monitor import Monitor
from pendulum_pi.i2c_recovery import BusWorker


class Backend:
    clock_hz = 400000
    high = False
    reads = 0
    def levels(self):
        self.reads += 1
        return self.high, True

    def handles_open(self):
        return True


def test_driver_retries_before_inspection_and_requests_do_not_starve_it(tmp_path):
    clock = [0.]
    backend = Backend()
    monitor = Monitor(tmp_path, tmp_path / 'events')
    worker = BusWorker('1', lambda: backend, monitor, nullcontext, tmp_path, clock=lambda: clock[0])
    worker.request()
    for clock[0] in (0., 1., 1.99):
        worker.request()
        worker.tick()
        assert backend.reads == 0
        assert not worker.recovery.state['blocked']
    backend.high = True
    clock[0] = 2
    worker.tick()
    assert backend.reads == 1
    assert worker.recovery.state['attempts'] == 0
    assert worker.recovery.state['state'] == 'idle'
    assert monitor.buses['1']['persistent'] == 1
    assert not monitor.buses['1']['releases']


def test_stuck_bus_waits_for_open_handles_after_grace(tmp_path):
    clock = [0.]
    backend = Backend()
    monitor = Monitor(tmp_path, tmp_path / 'events')
    worker = BusWorker('1', lambda: backend, monitor, nullcontext, tmp_path, clock=lambda: clock[0])
    worker.tick()
    worker.request()
    clock[0] = 2
    worker.tick()
    assert backend.reads == 2
    assert worker.recovery.state['state'] == 'quiescing'
    assert worker.recovery.state['blocked']
    assert not monitor.buses['1']['attempts']
