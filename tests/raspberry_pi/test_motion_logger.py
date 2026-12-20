"""Exercise the hardware reader and bounded trial without Pi libraries."""

from contextlib import contextmanager
from dataclasses import replace
import csv
import gzip
import struct
from types import SimpleNamespace

import pytest

from pendulum_pi.config import Settings
from pendulum_pi import motion_logger as motion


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
            self.closed = True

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
    monkeypatch.setattr(motion, 'BusCoordinator', lambda number: coordinator)
    monkeypatch.setattr(motion, '_open_sensor', lambda number, address: motion.LIS2DW12(Bus(), address))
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
