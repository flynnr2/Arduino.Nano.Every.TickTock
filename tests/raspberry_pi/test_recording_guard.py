"""Continuity across releases uses each protected recorder's own evidence."""
from contextlib import closing
import csv
import gzip
import importlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from pendulum_pi.motion_recording import SUMMARY_FIELDS


@pytest.fixture
def station(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'))
    guard = importlib.import_module('recording_guard')
    runtime, data = tmp_path / 'runtime', tmp_path / 'data'
    runtime.mkdir()
    data.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(runtime_dir='runtime', data_dir='data', sensor_interval_seconds=1)))
    boot = tmp_path / 'boot'
    boot.write_text('test-boot')
    monkeypatch.setattr(guard, 'BOOT', boot)
    monkeypatch.setattr(guard, 'MOTION', tmp_path / 'continuous')
    clock = SimpleNamespace(mono=100.0, epoch=86399.0, sleeps=[])

    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.mono += seconds
        clock.epoch += seconds

    monkeypatch.setattr(guard, 'time', SimpleNamespace(monotonic=lambda: clock.mono,
                                                       time=lambda: clock.epoch, sleep=sleep))
    units = {name: dict(pid=1000 + i, invocation=f'{i + 1:032x}') for i, name in enumerate(guard.RECORDERS)}

    def systemctl(argv, **kwargs):
        assert argv[:2] == ['systemctl', 'show'] and kwargs['timeout'] > 0
        rows = []
        for term in argv[2:]:
            if term.startswith('--'):
                continue
            name = term.removeprefix('pendulum-').removesuffix('.service')
            entry = units[name]
            rows.append(f'Id={term}\nLoadState=loaded\nActiveState=active\nMainPID={entry["pid"]}\n'
                        f'InvocationID={entry["invocation"]}')
        return SimpleNamespace(stdout='\n\n'.join(rows))

    monkeypatch.setattr(guard.subprocess, 'run', systemctl)
    raw = dict(boot_id='test-boot', identity='journal-1', last_id=10, logging_enabled=True,
               updated_monotonic=100., transport=dict(connected=True, generation=8, received_bytes=1000,
                                                      dropped_events=2, dropped_bytes=20))

    def raw_write():
        (runtime / 'nano-receiver.json').write_text(json.dumps(raw))

    raw_write()
    return SimpleNamespace(guard=guard, root=tmp_path, units=units, clock=clock, data=data,
                           config=config, runtime=runtime, raw=raw, raw_write=raw_write)


def sensor_row(station, stamp, *, boot='test-boot', payload=None):
    if payload is None:
        payload = {key: dict(ok=True, last_good_monotonic=stamp) for key in ('sht4x', 'bmp280')}
    with closing(sqlite3.connect(station.data / 'sensor-history.sqlite3')) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS samples (boot TEXT, mono REAL, epoch REAL, payload TEXT, '
                   'PRIMARY KEY(boot,mono))')
        db.execute('INSERT INTO samples VALUES (?,?,?,?)', (boot, stamp, 100000, json.dumps(payload)))


def minute_file(station, date, suffix, stamp=None, *, errors=4, overruns=2, gaps=0):
    session = f'42-{station.units["motion"]["pid"]}'
    directory = station.guard.MOTION / date / f'session-{session}-{suffix}'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'minute-summary.csv'
    header = not path.exists()
    with path.open('a', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_FIELDS)
        if header:
            writer.writeheader()
        if stamp is not None:
            writer.writerow(dict(minute_epoch=stamp, samples=6000, sequence_gaps=gaps,
                                 device_read_errors=errors, device_fifo_overruns=overruns))
            (directory / f'raw-{session}-{stamp}.csv.gz').write_bytes(gzip.compress(b'synthetic sample\n'))
    return path


def active_motion_file(station, monkeypatch, path):
    # Exercise the same open-fd selection as Linux without requiring /proc on the test host.
    proc = Path('/proc') / str(station.units['motion']['pid']) / 'fd'
    fd = station.root / 'fake-fd'
    fd.symlink_to(path)
    original = Path.iterdir
    monkeypatch.setattr(Path, 'iterdir', lambda directory: iter([fd]) if directory == proc else original(directory))
    return fd


def test_raw_waits_for_both_bytes_and_journal_commit(station):
    before = station.guard.snapshot(['raw'], station.config)
    assert not station.guard.advanced(before, 0)
    station.raw['transport']['received_bytes'] += 70
    station.raw_write()
    assert not station.guard.advanced(before, 0)
    station.raw['last_id'] = None
    station.raw_write()
    (station.runtime / 'nano-consumed.json').write_text(json.dumps(dict(identity='journal-1', id=11)))
    assert station.guard.advanced(before, 0)
    (station.runtime / 'nano-consumed.json').write_text(json.dumps(dict(identity='different', id=12)))
    with pytest.raises(ValueError):
        station.guard.advanced(before, 0)


@pytest.mark.parametrize('field,value', [('dropped_events', 3), ('dropped_bytes', 21), ('generation', 9),
                                          ('received_bytes', 999), ('last_id', 9), ('identity', 'new-journal'),
                                          ('boot_id', 'other-boot'), ('logging_enabled', False),
                                          ('updated_monotonic', 90), ('connected', False)])
def test_raw_loss_or_changed_epoch_is_rejected(station, field, value):
    before = station.guard.snapshot(['raw'], station.config)
    station.raw['last_id'] += 1
    station.raw['transport']['received_bytes'] += 100
    target = station.raw if field in station.raw else station.raw['transport']
    target[field] = value
    station.raw_write()
    with pytest.raises(ValueError):
        station.guard.advanced(before, 0)


@pytest.mark.parametrize('identity', ['pid', 'invocation', 'boot'])
def test_recorder_restart_or_reboot_is_rejected(station, identity):
    before = station.guard.snapshot(['raw'], station.config)
    if identity == 'boot':
        station.guard.BOOT.write_text('new-boot')
    else:
        station.units['raw'][identity] = 1111 if identity == 'pid' else 'f' * 32
    with pytest.raises(ValueError, match='identity'):
        station.guard.advanced(before, 0)


def test_sensor_progress_requires_new_readings_from_both_devices(station):
    sensor_row(station, 100.)
    before = station.guard.snapshot(['sensors'], station.config)
    station.clock.mono = 102.
    sensor_row(station, 101., boot='previous-boot')
    sensor_row(station, 101., payload=dict(sht4x=dict(ok=True, last_good_monotonic=101.),
                                            bmp280=dict(ok=True, last_good_monotonic=100.)))
    assert not station.guard.advanced(before, 0)
    sensor_row(station, 102.)
    assert station.guard.advanced(before, 0)


@pytest.mark.parametrize('problem', ['missing_db', 'old_sample', 'gap', 'stale_device', 'failed_device',
                                     'baseline_pruned', 'oversize'])
def test_sensors_reject_unproven_progress(station, problem):
    sensor_row(station, 100.)
    before = station.guard.snapshot(['sensors'], station.config)
    station.clock.mono = 105.
    if problem == 'missing_db':
        (station.data / 'sensor-history.sqlite3').unlink()
    elif problem == 'gap':
        sensor_row(station, 105.)
    elif problem == 'baseline_pruned':
        with closing(sqlite3.connect(station.data / 'sensor-history.sqlite3')) as db, db:
            db.execute('DELETE FROM samples')
        sensor_row(station, 105.)
    elif problem in ('stale_device', 'failed_device', 'oversize'):
        record = dict(sht4x=dict(ok=True, last_good_monotonic=101.),
                      bmp280=dict(ok=problem != 'failed_device', last_good_monotonic=90. if problem == 'stale_device' else 101.))
        if problem == 'oversize':
            record['padding'] = 'a' * 32768
        sensor_row(station, 101., payload=record)
        sensor_row(station, 103.)  # A later healthy row cannot hide this bad one.
    with pytest.raises(ValueError):
        station.guard.advanced(before, 0)


def test_motion_progress_survives_midnight_rotation(station, monkeypatch):
    previous = minute_file(station, '1970-01-01', 'old', 86280)
    fd = active_motion_file(station, monkeypatch, previous)
    before = station.guard.snapshot(['motion'], station.config)
    minute_file(station, '1970-01-01', 'old', 86340)
    current = minute_file(station, '1970-01-02', 'new')
    fd.unlink()
    fd.symlink_to(current)
    assert not station.guard.advanced(before, 86400)
    minute_file(station, '1970-01-02', 'new', 86400)
    assert station.guard.advanced(before, 86400)


@pytest.mark.parametrize('problem', ['sequence_gap', 'read_error', 'fifo_overrun', 'missing_minute', 'missing_chunk'])
def test_motion_rejects_new_losses_or_missing_commits(station, monkeypatch, problem):
    path = minute_file(station, '1970-01-01', 'session', 86280)
    active_motion_file(station, monkeypatch, path)
    before = station.guard.snapshot(['motion'], station.config)
    stamp = 86400 if problem == 'missing_minute' else 86340
    minute_file(station, '1970-01-01', 'session', stamp, gaps=int(problem == 'sequence_gap'),
                errors=4 + (problem == 'read_error'), overruns=2 + (problem == 'fifo_overrun'))
    if problem == 'missing_chunk':
        next(path.parent.glob(f'raw-*-{stamp}.csv.gz')).unlink()
    with pytest.raises(ValueError):
        station.guard.advanced(before, stamp)


def test_progress_waits_for_cutover_minute_with_a_deadline(station, monkeypatch):
    before = station.guard.snapshot(['raw'], station.config)
    seen = []

    def ready(state, target):
        seen.append(target)
        return len(seen) == 3

    monkeypatch.setattr(station.guard, 'advanced', ready)
    station.guard.progress(before)
    assert seen == [86340] * 3
    assert len(station.clock.sleeps) == 2 and all(delay > 0 for delay in station.clock.sleeps)
    monkeypatch.setattr(station.guard, 'advanced', lambda *_: False)
    with pytest.raises(ValueError, match='Timed out'):
        station.guard.progress(before)
    assert 175 <= station.clock.mono <= 181


def test_empty_and_excluded_recorders_do_not_require_their_evidence(station):
    assert station.guard.snapshot([], station.config) == {}
    assert station.guard.progress({}) is None
    settings = json.loads(station.config.read_text())
    station.config.write_text(json.dumps(dict(settings, sensors_enabled=False, motion_enabled=False)))
    assert set(station.guard.snapshot(config=station.config)['units']) == {'raw'}
    # An explicitly selected recorder needs no status, database or file for its siblings.
    (station.runtime / 'nano-receiver.json').unlink()
    sensor_row(station, 100.)
    assert set(station.guard.snapshot(['sensors'], station.config)['units']) == {'sensors'}


def test_old_motion_loss_does_not_block_a_new_healthy_window(station, monkeypatch):
    minute_file(station, '1970-01-01', 'old', 86100, gaps=3)
    current = minute_file(station, '1970-01-01', 'old', 86280)
    active_motion_file(station, monkeypatch, current)
    before = station.guard.snapshot(['motion'], station.config)
    minute_file(station, '1970-01-01', 'old', 86340)
    assert station.guard.advanced(before, 86340)
