"""Synthetic stalls and loss accounting for independent diagnostic writers."""
import importlib.util
import json
from pathlib import Path
import threading
import time

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/reboot_health.py'
SPEC = importlib.util.spec_from_file_location('reboot_persistence_test', SCRIPT)
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)


def eventually(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('condition did not become true')


def test_disk_stall_preserves_live_incident_and_reports_overflow(tmp_path, monkeypatch):
    disk, live = tmp_path / 'disk', tmp_path / 'live'
    disk.mkdir()
    entered, release = threading.Event(), threading.Event()
    real_append = health.append
    def stalled(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return real_append(*args, **kwargs)
    monkeypatch.setattr(health, 'append', stalled)
    writer = health.DiagnosticWriter(disk, live, capacity=1)
    try:
        writer.emit({'event': 'health', 'record_id': 'a'})
        assert entered.wait(2)
        eventually(lambda: writer.status()['live']['completed'] == 1)
        incidents = health.Incidents(disk, writer)
        incidents.observe('acquisition_health', True, {'reason': 'synthetic'}, 1)
        eventually(lambda: (live / 'health.jsonl').exists() and
                   'incident_started' in (live / 'health.jsonl').read_text())
        writer.emit({'event': 'health', 'record_id': 'overflow'})
        status = writer.status()['disk']
        assert status['dropped'] >= 1 and status['inflight_seconds'] is not None
        assert not (disk / 'incidents').exists()
        release.set()
        eventually(lambda: writer.status()['disk']['completed'] >= 2)
        incident_files = list((disk / 'incidents').glob('*/events.jsonl'))
        assert len(incident_files) == 1
        assert json.loads(incident_files[0].read_text())['event'] == 'incident_started'
    finally:
        release.set()
        writer.close()


def test_error_then_recovery_visible_and_both_sinks_keep_identity(tmp_path, monkeypatch):
    disk, live = tmp_path / 'disk', tmp_path / 'live'
    disk.mkdir()
    original = health.append
    def fail_once(*args, **kwargs):
        monkeypatch.setattr(health, 'append', original)
        raise OSError('synthetic failure')
    monkeypatch.setattr(health, 'append', fail_once)
    writer = health.DiagnosticWriter(disk, live)
    try:
        writer.emit({'event': 'health', 'record_id': 'one'})
        eventually(lambda: writer.status()['disk']['failing'])
        writer.emit({'event': 'health', 'record_id': 'two'})
        eventually(lambda: writer.status()['disk']['recoveries'] == 1)
        eventually(lambda: writer.status()['live']['completed'] == 2)
        assert writer.status()['disk']['errors'] == 1
        assert [json.loads(line)['record_id'] for line in (live / 'health.jsonl').read_text().splitlines()] == ['one', 'two']
        assert json.loads((disk / 'health.jsonl').read_text())['record_id'] == 'two'
    finally:
        writer.close()


def test_kernel_batch_uses_one_disk_sync_and_retains_each_identity(tmp_path, monkeypatch):
    disk, live = tmp_path / 'disk', tmp_path / 'live'
    disk.mkdir()
    actual_fsync = health.os.fsync
    calls = []
    def count_fsync(fd):
        calls.append(fd)
        return actual_fsync(fd)
    monkeypatch.setattr(health.os, 'fsync', count_fsync)
    writer = health.DiagnosticWriter(disk, live)
    records = [{'event': 'kernel', 'record_id': str(i)} for i in range(100)]
    try:
        writer.emit_kernel_batch(records)
        eventually(lambda: writer.status()['disk']['completed'] == 100 and
                   writer.status()['live']['completed'] == 100)
        assert len(calls) == 1
        for path in (disk / 'kernel.jsonl', live / 'kernel.jsonl'):
            assert [json.loads(line)['record_id'] for line in path.read_text().splitlines()] == [str(i) for i in range(100)]
    finally:
        writer.close()


def test_incident_lookup_bounded_and_expired_late_record_does_not_recreate(tmp_path):
    disk, live = tmp_path / 'disk', tmp_path / 'live'
    disk.mkdir()
    writer = health.DiagnosticWriter(disk, live)
    try:
        for i in range(10):
            ident = f'{i:032x}'
            writer.emit({'event': 'incident_started', 'incident_id': ident}, incident=ident)
        eventually(lambda: writer.status()['disk']['completed'] == 10)
        assert len(writer.bundles) <= health.BUNDLE_COUNT
        original = writer.bundles[f'{9:032x}']
        writer.bundles.pop(f'{9:032x}')
        writer.emit({'event': 'incident_snapshot', 'incident_id': f'{9:032x}'}, incident=f'{9:032x}')
        writer.emit({'event': 'incident_snapshot', 'incident_id': f'{0:032x}'}, incident=f'{0:032x}')
        eventually(lambda: writer.status()['disk']['completed'] == 12)
        assert writer.bundles[f'{9:032x}'] == original
        assert len((original / 'events.jsonl').read_text().splitlines()) == 2
        assert writer.status()['disk']['incident_omitted'] == 1
        assert len(list((disk / 'incidents').iterdir())) == health.BUNDLE_COUNT
    finally:
        writer.close()


def test_kernel_batch_overflow_counts_records(tmp_path):
    disk = tmp_path / 'disk'
    disk.mkdir()
    writer = health.DiagnosticWriter(disk, tmp_path / 'live', max_bytes=1)
    try:
        writer.emit_kernel_batch([{'event': 'kernel', 'record_id': str(i)} for i in range(100)])
        assert writer.status()['disk']['dropped'] == 100
        assert writer.status()['live']['dropped'] == 100
    finally:
        writer.close()
