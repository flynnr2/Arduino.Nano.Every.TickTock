"""Exercise the hardware reader and bounded trial without Pi libraries."""

from contextlib import contextmanager
from dataclasses import replace
import csv
import gzip
import json
import struct
from threading import Event
from types import SimpleNamespace

import pytest

from pendulum_pi.config import Settings
from pendulum_pi import motion_logger as motion
from pendulum_pi import motion_recording as recording


def test_motion_trial_reads_fifo_under_lock_and_reopens_after_recovery(tmp_path, monkeypatch):
    class Coordinator:
        number = 1
        locked = False
        generation = 'first'

        def refresh(self):
            return {}

        @contextmanager
        def transaction(self):
            self.locked = True
            try:
                yield self.generation
            finally:
                self.locked = False

    coordinator = Coordinator()
    buses = []

    class Bus:
        def __init__(self):
            self.registers = {motion.WHO_AM_I: motion.LIS2DW12_ID}
            self.writes = []
            self.frames = []
            self.polls = 0
            self.closed = False
            buses.append(self)

        def writeto(self, address, packet):
            assert coordinator.locked and address == 0x19
            register, value = packet
            self.writes.append((register, value))
            self.registers[register] = value

        def writeto_then_readfrom(self, address, command, target):
            assert coordinator.locked and address == 0x19
            register = command[0]
            if register == motion.FIFO_SAMPLES:
                self.polls += 1
                target[0] = 6 | (motion.FIFO_OVERRUN if self.polls == 2 else 0)
            elif register == motion.OUT_X_L:
                self.frames.append(len(target) // 6)
                target[:] = struct.pack('<hhh', -16, 32, 16_000) * (len(target) // 6)
            else:
                target[0] = self.registers[register]

        def deinit(self):
            assert not coordinator.locked
            self.closed = True

    def decode(format, data):
        assert not coordinator.locked
        return struct.iter_unpack(format, data)

    seconds = 0.0
    epoch_ns = 1_798_000_000_000_000_000

    class Stop:
        def is_set(self):
            return False

        def wait(self, wait_seconds):
            nonlocal seconds
            seconds += wait_seconds
            if seconds >= 0.1:
                coordinator.generation = 'recovered'
            return seconds >= 0.15

    monkeypatch.setattr(motion, 'time', SimpleNamespace(
        monotonic_ns=lambda: round(seconds * 1_000_000_000),
        time_ns=lambda: epoch_ns, time=lambda: epoch_ns / 1_000_000_000,
    ))
    monkeypatch.setattr(motion, 'BusCoordinator', lambda number, *, owner: coordinator)
    monkeypatch.setattr(motion, '_sensor_opener', lambda _, address: lambda: motion.LIS2DW12(Bus(), address))
    monkeypatch.setattr(motion, 'struct', SimpleNamespace(iter_unpack=decode))
    runtime = tmp_path / 'run'
    runtime.mkdir()
    settings = replace(Settings(), runtime_dir=runtime, data_dir=tmp_path / 'data',
                       archive_dir=tmp_path / 'archive')
    output = tmp_path / 'trial'

    result = motion.record_motion(settings, output, 0x19, 1, 150, Stop())

    assert result == {'output': str(output), 'samples': 16, 'sequence_gaps': 1,
                      'read_errors': 0, 'fifo_overruns': 1}
    assert [bus.frames for bus in buses] == [[5, 1, 5, 1], [5, 1], []]
    assert all(bus.closed for bus in buses)
    assert buses[0].writes == [(0x20, 0), (0x2E, 0), (0x21, 0x0C), (0x25, 4),
                               (0x2E, 0xC0), (0x20, 0x54)]
    assert buses[-1].writes == [(0x20, 0), (0x2E, 0)]
    with gzip.open(next(output.glob('raw-*.csv.gz')), 'rt', newline='') as raw:
        rows = list(csv.DictReader(raw))
    assert set(tuple(row[key] for key in ('x_counts', 'y_counts', 'z_counts'))
               for row in rows) == {('-4', '8', '4000')}
    assert [(row['generation'], row['sequence']) for row in rows if row['sequence'] == '2'] == [
        ('1', '2'), ('2', '2'),
    ]
    assert all(int(row['host_epoch_ms']) - int(row['elapsed_ms']) == epoch_ns // 1_000_000
               for row in rows)


def test_wrong_i2c_identity_fails_before_configuration():
    class Device:
        def writeto_then_readfrom(self, address, command, target):
            assert address == 0x19 and command == bytes([motion.WHO_AM_I])
            target[0] = 0x33

    with pytest.raises(motion.UnexpectedDevice, match='got 0x33'):
        motion.LIS2DW12(Device(), 0x19).identify()


@pytest.mark.parametrize('clock_steps', [False, True])
def test_continuous_logger_retries_and_preserves_chunks_on_exit(tmp_path, monkeypatch, clock_steps):
    elapsed_ms = wall_step = opens = reads = 0
    epoch_ms = 1_798_000_000_000
    watchdog = []
    recovery_requests = []

    def epoch():
        return epoch_ms + elapsed_ms + wall_step

    class Coordinator:
        number = 1

        @contextmanager
        def transaction(self):
            yield 'stable'

        def request_recovery(self):
            recovery_requests.append(elapsed_ms)

    class Stop:
        def is_set(self):
            return not clock_steps and reads == 3

        def wait(self, seconds):
            nonlocal elapsed_ms, wall_step
            elapsed_ms += round(seconds * 1000)
            if reads == 3 and clock_steps:
                wall_step = 2000
                elapsed_ms += 5000
            return self.is_set()

    def read_fifo():
        nonlocal reads
        reads += 1
        return elapsed_ms, False, struct.pack('<hhh', 4, 8, 12) * 2

    sensor = SimpleNamespace(bus=SimpleNamespace(deinit=lambda: None), identify=lambda: None,
                             start=lambda: None, idle=lambda: None, read_fifo=read_fifo)

    def open_sensor():
        nonlocal opens
        opens += 1
        if opens == 1:
            raise OSError('sensor unavailable during startup')
        return sensor

    monkeypatch.setattr(motion, 'BusCoordinator', lambda number, *, owner: Coordinator())
    monkeypatch.setattr(motion, '_sensor_opener', lambda *_: open_sensor)
    monkeypatch.setattr(motion, 'notify_watchdog', lambda: watchdog.append(elapsed_ms))
    monkeypatch.setattr(motion, 'time', SimpleNamespace(
        monotonic_ns=lambda: elapsed_ms * 1_000_000, time_ns=lambda: epoch() * 1_000_000,
        time=lambda: epoch() / 1000,
    ))
    monkeypatch.setattr(recording, 'time', SimpleNamespace(time=lambda: epoch() / 1000))
    runtime = tmp_path / 'run'
    runtime.mkdir()
    output = tmp_path / 'continuous'
    settings = replace(Settings(), runtime_dir=runtime, data_dir=tmp_path / 'data',
                       min_free_mb=0, motion_address=0x18)

    if clock_steps:
        with pytest.raises(OSError, match='Host UTC jumped by 2000 ms'):
            motion.run_motion(settings, Stop(), output)
    else:
        result = motion.run_motion(settings, Stop(), output)
        assert result['samples'] == 5 and result['read_errors'] == 1

    assert recovery_requests == [0] and watchdog[:2] == [0, 5000]
    raw, = output.rglob('raw-*.csv.gz')
    with gzip.open(raw, 'rt', newline='') as stream:
        samples = list(csv.DictReader(stream))
    assert len(samples) == (7 if clock_steps else 5)
    assert [int(sample['sequence']) for sample in samples] == list(range(2, len(samples) + 2))
    events = [json.loads(line) for line in raw.with_name('events.jsonl').read_text().splitlines()]
    assert events[0]['address'] == 0x18 and events[0]['sample_rate_hz'] == 100
    assert events[0]['duration_seconds'] is None
    assert sum(event['kind'] == 'host_clock_step' for event in events) == int(clock_steps)


def test_fifo_overrun_records_poll_delay_contention_and_read_timing(monkeypatch):
    clock_ms = 0
    attempts = 0
    reads = 0
    batches = []

    class Coordinator:
        number = 1

        def refresh(self):
            nonlocal clock_ms
            clock_ms += 2
            return {}

        @contextmanager
        def transaction(self):
            nonlocal attempts, clock_ms
            attempts += 1
            clock_ms += 3
            if attempts in (2, 3, 4):
                raise motion.BusBusy()
            yield 'stable'

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            nonlocal clock_ms
            clock_ms += round(seconds * 1000)
            if attempts == 1:
                clock_ms += 250
            return reads == 3

    def read_fifo():
        nonlocal clock_ms, reads
        reads += 1
        status_ms = clock_ms + 1
        clock_ms += (4, 18, 2)[reads - 1]
        # Use consecutive overrun flags to verify the diagnostics reset after a drain.
        return status_ms, reads > 1, struct.pack('<hhh', 4, 8, 12) * (32 if reads > 1 else 2)

    sensor = SimpleNamespace(bus=SimpleNamespace(deinit=lambda: None), identify=lambda: None,
                             start=lambda: None, read_fifo=read_fifo)
    monkeypatch.setattr(motion, '_sensor_opener', lambda *_: lambda: sensor)
    monkeypatch.setattr(motion, '_idle_sensor', lambda *_: None)
    monkeypatch.setattr(motion, 'time', SimpleNamespace(
        monotonic_ns=lambda: clock_ms * 1_000_000, time_ns=lambda: 1_798_000_000_000_000_000,
    ))

    motion._record(Coordinator(), 0x19, 2, lambda rows=(), event=None: batches.append((rows, event)), Stop())

    snapshot, recovered, next_read = [(rows, event) for rows, event in batches
                                      if event and event[0] != 'fifo_high_water']
    assert snapshot == ((), ('i2c_lock_owner', 1_798_000_000.420, {
        'busy_polls': 3, 'poll_monotonic_ms': 420,
    }))
    rows, (kind, when, fields) = recovered
    assert kind == 'fifo_overrun'
    assert when == 1_798_000_000.476
    assert rows[0][2] == 4
    assert fields == {
        'generation': 1, 'lost_samples_at_least': 1, 'fifo_level': 32,
        'timing': {
            'previous_drain_monotonic_ms': 7, 'drain_monotonic_ms': 493,
            'since_previous_drain_ms': 486, 'bus_busy_polls': 3, 'max_poll_lateness_ms': 250,
            'max_bus_prepare_ms': 3, 'previous_fifo_read_ms': 4, 'fifo_read_ms': 18,
        },
    }
    assert next_read[1][2]['timing'] == {
        'previous_drain_monotonic_ms': 493, 'drain_monotonic_ms': 548,
        'since_previous_drain_ms': 55, 'bus_busy_polls': 0, 'max_poll_lateness_ms': 0,
        'max_bus_prepare_ms': 3, 'previous_fifo_read_ms': 18, 'fifo_read_ms': 2,
    }


def test_fifo_high_water_and_near_misses_preserve_samples(monkeypatch):
    clock_ms = 0
    reads = 0
    batches = []
    levels = (6, 24, 31, 32, 25, 6)
    poll_times = (0, 50, 100, 150, 60_000, 60_050, 60_100)
    frame = struct.pack('<hhh', 4, 8, 12)

    class Coordinator:
        number = 0

        @contextmanager
        def transaction(self):
            yield 'stable'

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            nonlocal clock_ms
            clock_ms = poll_times[reads]
            return reads == len(levels)

    def read_fifo():
        nonlocal reads, clock_ms
        status_ms = clock_ms
        level = levels[reads]
        reads += 1
        clock_ms += 4
        return status_ms, level == 32, frame * level

    sensor = SimpleNamespace(bus=SimpleNamespace(deinit=lambda: None), identify=lambda: None,
                             start=lambda: None, read_fifo=read_fifo)
    monkeypatch.setattr(motion, '_sensor_opener', lambda *_: lambda: sensor)
    monkeypatch.setattr(motion, '_idle_sensor', lambda *_: None)
    monkeypatch.setattr(motion, 'time', SimpleNamespace(
        monotonic_ns=lambda: clock_ms * 1_000_000, time_ns=lambda: 1_798_000_000_000_000_000,
    ))

    motion._record(Coordinator(), 0x19, 61, lambda rows=(), event=None: batches.append((rows, event)), Stop())

    events = [event for _, event in batches if event]
    assert [event[0] for event in events] == [
        'fifo_near_miss', 'fifo_overrun', 'fifo_high_water', 'fifo_near_miss', 'fifo_high_water',
    ]
    assert [events[i][2]['fifo_level'] for i in (0, 3)] == [24, 25]
    assert events[0][2]['timing']['previous_fifo_read_ms'] == 4
    first, second = events[2][2], events[4][2]
    assert (first['polls'], first['near_miss_polls'], first['overrun_polls']) == (4, 2, 1)
    assert (second['polls'], second['near_miss_polls'], second['overrun_polls']) == (2, 1, 0)
    assert (first['window_start_monotonic_ms'], first['window_end_monotonic_ms']) == (0, 60_000)
    assert (second['window_start_monotonic_ms'], second['window_end_monotonic_ms']) == (60_000, 60_100)
    assert first['high_water']['fifo_level'] == 32 and first['high_water']['overrun']
    assert second['high_water']['fifo_level'] == 25 and not second['high_water']['overrun']
    sequences = [row[2] for rows, _ in batches for row in rows]
    assert len(sequences) == sum(levels) - 1
    assert set(range(2, sequences[-1] + 1)) - set(sequences) == {62}


def test_ordered_writer_records_live_lock_owner_as_a_sample(monkeypatch):
    records = []
    recorder = SimpleNamespace(event=lambda *args, **fields: records.append((args, fields)))
    observation = {'pid': 123, 'unit': 'pendulum-oled.service', 'observed_monotonic_ns': 422_000_000}
    monkeypatch.setattr(motion, 'observe_lock_owner', lambda path: observation)
    monkeypatch.setattr(motion, 'boot_id', lambda: 'test-boot')
    monkeypatch.setattr(motion, 'time', SimpleNamespace(time=lambda: 1_798_000_000.422))

    with motion._ordered_writer(recorder) as enqueue:
        enqueue(event=('i2c_lock_owner', 1_798_000_000.420, {'busy_polls': 3, 'poll_monotonic_ms': 420}))

    assert records == [(('i2c_lock_owner', 1_798_000_000.422), {
        **observation, 'boot_id': 'test-boot', 'busy_polls': 3, 'poll_monotonic_ms': 420,
    })]


def test_motion_trial_polls_during_minute_compression(tmp_path, monkeypatch):
    class Coordinator:
        number = 1

        def refresh(self):
            return {}

        @contextmanager
        def transaction(self):
            yield 'stable'

    clock_ms = 0
    polls = 0
    compression_started = Event()
    next_poll = Event()

    def read_fifo():
        nonlocal polls
        polls += 1
        if polls == 3:
            # The second poll crossed a UTC minute. The third poll must run
            # while the previous minute's file is still waiting to be written.
            assert compression_started.wait(2), 'minute write never started'
            next_poll.set()
        return clock_ms, False, struct.pack('<hhhhhh', 4, 8, 12, 16, 20, 24)

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            nonlocal clock_ms
            clock_ms += round(seconds * 1000)
            return polls == 3

    write_chunk = recording._write_chunk

    def slow_first_write(path, rows, max_bytes=None):
        if path.name.endswith('-60.csv.gz'):
            compression_started.set()
            assert next_poll.wait(2), 'sensor polling stalled during minute write'
        return write_chunk(path, rows, max_bytes)

    sensor = SimpleNamespace(bus=SimpleNamespace(deinit=lambda: None), identify=lambda: None,
                             start=lambda: None, idle=lambda: None, read_fifo=read_fifo)
    monkeypatch.setattr(motion, 'time', SimpleNamespace(
        monotonic_ns=lambda: clock_ms * 1_000_000,
        time_ns=lambda: 119_950_000_000,
        time=lambda: 119.95,
    ))
    monkeypatch.setattr(motion, 'BusCoordinator', lambda number, *, owner: Coordinator())
    monkeypatch.setattr(motion, '_sensor_opener', lambda *_: lambda: sensor)
    monkeypatch.setattr(recording, '_write_chunk', slow_first_write)
    runtime = tmp_path / 'run'
    runtime.mkdir()
    settings = replace(Settings(), runtime_dir=runtime, data_dir=tmp_path / 'data',
                       archive_dir=tmp_path / 'archive')
    output = tmp_path / 'trial'

    result = motion.record_motion(settings, output, 0x19, 1, 150, Stop())

    assert result == {'output': str(output), 'samples': 5, 'sequence_gaps': 0,
                      'read_errors': 0, 'fifo_overruns': 0}
    files = sorted(output.glob('raw-*.csv.gz'), key=lambda path: int(path.stem.split('-')[-1].split('.')[0]))
    actual = []
    for path in files:
        with gzip.open(path, 'rt', newline='') as raw:
            actual.append([(int(row['host_epoch_ms']), int(row['sequence']))
                           for row in csv.DictReader(raw)])
    assert actual == [[(119950, 2), (119990, 3)], [(120000, 4), (120040, 5), (120050, 6)]]


def test_motion_writer_surfaces_a_disk_error_and_stops_writing_pending_batches():
    first = (119950, 1, 2, 0, 1, 2, 3)
    second = (120000, 1, 3, 50, 4, 5, 6)
    failing_write = Event()
    queued_second = Event()
    written = []

    def sample(row):
        written.append(row)
        if row == first:
            failing_write.set()
            assert queued_second.wait(2), 'second batch never queued'
            raise OSError('test disk write failed')

    with pytest.raises(OSError, match='test disk write failed'):
        with motion._ordered_writer(SimpleNamespace(sample=sample)) as enqueue:
            enqueue([first])
            assert failing_write.wait(2), 'first write never started'
            enqueue([second])
            queued_second.set()

    assert written == [first]


@pytest.mark.parametrize(('failures', 'expected'), [(1, []), (2, []), (3, [3]), (6, [3, 6])])
def test_dedicated_motion_retries_then_requests_after_closing(monkeypatch, failures, expected):
    attempts, requests, closed = [], [], []
    class Coordinator:
        number = 0

        @contextmanager
        def transaction(self):
            yield 'stable'

        def request_recovery(self):
            assert closed == attempts
            requests.append(len(attempts))

    class Stop:
        def is_set(self):
            return len(attempts) == failures

        def wait(self, delay):
            assert delay == motion.DEVICE_RETRY_SECONDS
            return self.is_set()

    def open_sensor():
        attempts.append(len(attempts) + 1)
        def identify():
            raise OSError('I/O failure')
        return SimpleNamespace(identify=identify, bus=SimpleNamespace(deinit=lambda: closed.append(len(attempts))))

    monkeypatch.setattr(motion, '_sensor_opener', lambda *_: open_sensor)
    motion._record(Coordinator(), 0x19, None, lambda *a, **kw: None, Stop())
    assert requests == expected


@pytest.mark.parametrize('reserve', [True, False])
def test_automatic_coordination_only_with_dedicated_reservation(tmp_path, monkeypatch, reserve):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    settings = replace(Settings(), motion_bus=0, runtime_dir=runtime, data_dir=tmp_path / 'data',
                       min_free_mb=0)
    selected = []
    monkeypatch.setattr(motion.i2c_motion, 'dedicated', lambda: reserve)
    monkeypatch.setattr(motion, '_record', lambda coordinator, *args: selected.append(coordinator))
    motion.run_motion(settings, Event(), tmp_path / 'motion')
    assert isinstance(selected[0], motion.i2c_motion.MotionCoordinator if reserve else motion.BusCoordinator)
