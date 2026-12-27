"""Real files exercise compression, interrupted transitions and verified retention."""
from dataclasses import asdict
from datetime import datetime, timezone
import gzip
import hashlib
import fcntl
import json
import os
import selectors
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from pendulum_pi.config import Settings
from pendulum_pi import storage


NOW = datetime(2026, 9, 27, tzinfo=timezone.utc).timestamp()


def settings(tmp_path, **overrides):
    values = dict(asdict(Settings()), data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'runtime')
    values.update(storage_budget_mb=8192, min_free_mb=0, archive_dir=None,
                  measurement_retention_days=90, diagnostic_retention_days=14,
                  summary_retention_days=1825, compression_enabled=True,
                  storage_interval_seconds=60)
    values.update(overrides)
    return SimpleNamespace(**values)


def segment(config, *, number=1, closed=True, age=0, payload=None):
    directory = config.data_dir / 'session-abc' / f'segment-{number:06d}'
    directory.mkdir(parents=True)
    files = {}
    for name in storage.DATA_FILES:
        data = (payload or {}).get(name, b'epoch,value\n123,4\n')
        (directory / name).write_bytes(data)
        files[name] = {'bytes': len(data), 'rows': 1}
    end = datetime.fromtimestamp(NOW - age * 86400, timezone.utc).isoformat()
    start = datetime.fromtimestamp(NOW - (age + 7) * 86400, timezone.utc).isoformat()
    manifest = dict(format_version=2, session='session-abc', segment=number,
                    started_utc=start, first_record_utc=start, last_record_utc=end,
                    files=files)
    if closed:
        manifest.update(closed_utc=end, closed_reason='rotation')
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    return directory, manifest


def state(directory):
    return json.loads((directory / 'lifecycle.json').read_text())


def archive_settings(tmp_path, **overrides):
    archive = tmp_path / 'archive'
    archive.mkdir()
    return settings(tmp_path, archive_dir=archive, **overrides)


def test_closed_set_compression_is_verified_and_idempotent_active_is_untouched(tmp_path):
    config = settings(tmp_path)
    closed, manifest = segment(config)
    active, _ = segment(config, number=2, closed=False)
    status = storage.maintain_storage(config, now=NOW)
    assert not status['errors']
    assert status['pending_segments'] == 0
    for name in storage.DATA_FILES:
        assert not (closed / name).exists()
        assert gzip.decompress((closed / (name + '.gz')).read_bytes()) == b'epoch,value\n123,4\n'
        assert (active / name).exists()
    assert json.loads((closed / 'manifest.json').read_text()) == manifest
    before = {p.name: p.read_bytes() for p in closed.iterdir()}
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert before == {p.name: p.read_bytes() for p in closed.iterdir()}
    entry = json.loads((config.data_dir / 'catalogue.json').read_text())['segments'][0]
    assert entry['id'] == 'session-abc/segment-000001'
    assert entry['files']['PCSW.CSV']['rows'] == 1
    assert entry['files']['PCSW.CSV']['uncompressed_sha256'] == hashlib.sha256(b'epoch,value\n123,4\n').hexdigest()


def test_no_archive_never_expires_sole_copy(tmp_path):
    config = settings(tmp_path)
    directory, _ = segment(config, age=2000)
    status = storage.maintain_storage(config, now=NOW)
    assert status['blocked']
    assert status['cleanup_blocked_segments'] == ['session-abc/segment-000001']
    assert all((directory / (name + '.gz')).exists() for name in storage.DATA_FILES)
    assert all(not record['expired'] for record in state(directory)['files'].values())


def test_verified_archive_and_separate_retention_preserve_identity(tmp_path):
    config = archive_settings(tmp_path)
    directory, manifest = segment(config, age=20)
    status = storage.maintain_storage(config, now=NOW)
    assert not status['errors']
    lifecycle = state(directory)
    assert lifecycle['archive']['verified']
    destination = config.archive_dir / lifecycle['id']
    replay = config.archive_dir / '.replay' / lifecycle['id']
    assert json.loads((destination / 'archive.json').read_text())['kind'] == 'nano'
    assert json.loads((replay / 'archive.json').read_text())['kind'] == 'replay'
    assert not (destination / 'ANALYSIS.jsonl.gz').exists()
    assert not (replay / 'manifest.json').exists()
    for name in storage.DATA_FILES:
        package = replay if name in storage.REPLAY_FILES else destination
        assert (package / (name + '.gz')).exists()
        assert (directory / (name + '.gz')).exists() == (name not in storage.DIAGNOSTICS)
        assert lifecycle['files'][name]['expired'] == (name in storage.DIAGNOSTICS)
    assert json.loads((directory / 'manifest.json').read_text()) == manifest
    assert not storage.maintain_storage(config, now=NOW + 100 * 86400)['errors']
    assert not (directory / 'PCSW.CSV.gz').exists()
    assert (directory / 'SUMMARY.CSV.gz').exists()
    assert (directory / 'manifest.json').exists()
    assert not storage.maintain_storage(config, now=NOW + 2000 * 86400)['errors']
    assert not (directory / 'SUMMARY.CSV.gz').exists()


def test_corrupted_archive_blocks_deletion(tmp_path):
    config = archive_settings(tmp_path)
    directory, _ = segment(config)
    storage.maintain_storage(config, now=NOW)
    destination = Path(state(directory)['archive']['path'])
    (destination / 'RAW.jsonl.gz').write_bytes(b'corrupted')
    status = storage.maintain_storage(config, now=NOW + 100 * 86400)
    assert status['blocked']
    assert any('checksum mismatch' in error for error in status['errors'])
    assert not state(directory)['archive']['verified']
    assert state(directory)['archive']['error']
    assert all((directory / (name + '.gz')).exists() for name in storage.DATA_FILES)


def test_missing_archive_root_is_not_created_and_prevents_deletion(tmp_path):
    config = settings(tmp_path, archive_dir=tmp_path / 'unmounted')
    directory, _ = segment(config, age=100)
    status = storage.maintain_storage(config, now=NOW)
    assert not config.archive_dir.exists()
    assert not status['archive_available']
    assert status['errors']
    assert (directory / 'PCSW.CSV.gz').exists()


def test_archive_cannot_overlap_data(tmp_path):
    config = settings(tmp_path, archive_dir=tmp_path)
    directory, _ = segment(config, age=100)
    status = storage.maintain_storage(config, now=NOW)
    assert any('separate' in error for error in status['errors'])
    assert (directory / 'RAW.jsonl.gz').exists()


def test_compression_publication_crash_is_recovered_without_losing_original(tmp_path, monkeypatch):
    config = settings(tmp_path)
    directory, _ = segment(config)
    save = storage._save
    failures = []

    def fail_once(path, value):
        if path.name == 'lifecycle.json' and not failures:
            failures.append(True)
            raise OSError('simulated power failure after compression publication')
        save(path, value)

    monkeypatch.setattr(storage, '_save', fail_once)
    status = storage.maintain_storage(config, now=NOW)
    assert status['errors']
    assert (directory / 'PCPS.CSV').exists()
    first = sorted(storage.DATA_FILES)[0]
    assert (directory / (first + '.gz')).exists()
    assert (directory / first).exists()
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert not (directory / 'PCPS.CSV').exists()


def test_existing_bad_compressed_copy_never_replaces_original(tmp_path):
    config = settings(tmp_path)
    directory, _ = segment(config)
    (directory / 'PCPS.CSV.gz').write_bytes(gzip.compress(b'wrong content'))
    status = storage.maintain_storage(config, now=NOW)
    assert status['errors']
    assert (directory / 'PCPS.CSV').read_bytes() == b'epoch,value\n123,4\n'


def test_closed_missing_or_truncated_member_is_never_archived(tmp_path):
    config = archive_settings(tmp_path)
    directory, _ = segment(config)
    (directory / 'RAW.jsonl').unlink()
    status = storage.maintain_storage(config, now=NOW)
    assert any('incomplete' in error for error in status['errors'])
    assert not (config.archive_dir / 'session-abc').exists()
    (directory / 'RAW.jsonl').write_bytes(b'short')
    status = storage.maintain_storage(config, now=NOW)
    assert any('byte count mismatch' in error for error in status['errors'])
    assert not (config.archive_dir / 'session-abc').exists()


def test_high_water_cleanup_removes_diagnostics_before_measurements(tmp_path):
    config = archive_settings(tmp_path, compression_enabled=False, storage_budget_mb=.20)
    directory, _ = segment(config, payload={'RAW.jsonl': b'x' * 180000, 'PCPS.CSV': b'm' * 12000})
    status = storage.maintain_storage(config, now=NOW)
    assert not status['errors']
    assert not (directory / 'RAW.jsonl').exists()
    assert (directory / 'PCPS.CSV').exists()
    assert (directory / 'SUMMARY.CSV').exists()
    assert status['usage_bytes'] < status['budget_bytes'] * .8


def test_expiry_commit_before_unlink_recovers_after_interruption(tmp_path, monkeypatch):
    config = archive_settings(tmp_path)
    directory, _ = segment(config)
    storage.maintain_storage(config, now=NOW)
    unlink = Path.unlink
    failed = []

    def fail_once(path, *args, **kwargs):
        if path == directory / 'PI.CSV.gz' and not failed:
            failed.append(True)
            raise OSError('interrupted unlink')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_once)
    assert storage.maintain_storage(config, now=NOW + 20 * 86400)['errors']
    assert state(directory)['files']['PI.CSV']['expired']
    assert (directory / 'PI.CSV.gz').exists()
    assert not storage.maintain_storage(config, now=NOW + 20 * 86400)['errors']
    assert not (directory / 'PI.CSV.gz').exists()


def test_symlink_member_is_rejected_without_following(tmp_path):
    config = settings(tmp_path)
    directory, _ = segment(config)
    unrelated = tmp_path / 'precious'
    unrelated.write_text('keep me')
    (directory / 'RAW.jsonl').unlink()
    (directory / 'RAW.jsonl').symlink_to(unrelated)
    with pytest.raises(ValueError, match='symlink'):
        storage.maintain_storage(config, now=NOW)
    assert unrelated.read_text() == 'keep me'


def test_only_one_backlogged_segment_processed_per_pass(tmp_path):
    config = settings(tmp_path)
    first, _ = segment(config)
    second, _ = segment(config, number=2)
    assert storage.maintain_storage(config, now=NOW)['pending_segments'] == 1
    assert (first / 'RAW.jsonl.gz').exists()
    assert (second / 'RAW.jsonl').exists()
    assert storage.maintain_storage(config, now=NOW)['pending_segments'] == 0
    assert (second / 'RAW.jsonl.gz').exists()


def test_corrupt_manifest_does_not_block_other_completed_sets(tmp_path):
    config = settings(tmp_path)
    broken, _ = segment(config)
    healthy, _ = segment(config, number=2)
    (broken / 'manifest.json').write_text('{broken')
    status = storage.maintain_storage(config, now=NOW)
    assert status['errors']
    assert (broken / 'PCSW.CSV').exists()
    assert (healthy / 'PCSW.CSV.gz').exists()


def test_bad_compression_does_not_starve_later_segment(tmp_path):
    config = settings(tmp_path)
    broken, _ = segment(config)
    healthy, _ = segment(config, number=2)
    (broken / 'PCPS.CSV.gz').write_bytes(gzip.compress(b'wrong'))
    assert storage.maintain_storage(config, now=NOW)['errors']
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert (healthy / 'PCSW.CSV.gz').exists()
    assert (broken / 'PCSW.CSV').exists()


def test_full_data_budget_offloads_originals_to_recover_without_scratch(tmp_path):
    config = archive_settings(tmp_path, storage_budget_mb=.20)
    directory, _ = segment(config, payload={'RAW.jsonl': b'x' * 200000})
    status = storage.maintain_storage(config, now=NOW)
    assert not status['errors']
    lifecycle = state(directory)
    assert lifecycle['archive']['verified']
    assert not lifecycle['files']['RAW.jsonl']['compressed']
    assert lifecycle['files']['RAW.jsonl']['compression_deferred']
    assert (config.archive_dir / lifecycle['id'] / 'RAW.jsonl').read_bytes() == b'x' * 200000
    assert not (directory / 'RAW.jsonl').exists()
    assert status['usage_bytes'] < status['budget_bytes'] * .8
    assert not storage.maintain_storage(config, now=NOW)['errors']


def test_compression_setting_change_does_not_change_archived_representation(tmp_path):
    config = archive_settings(tmp_path, compression_enabled=False)
    directory, _ = segment(config)
    assert not storage.maintain_storage(config, now=NOW)['errors']
    config.compression_enabled = True
    assert not storage.maintain_storage(config, now=NOW + 20 * 86400)['errors']
    assert (directory / 'PCSW.CSV').exists()
    assert not (directory / 'PCSW.CSV.gz').exists()
    assert (config.archive_dir / 'session-abc/segment-000001/PCSW.CSV').exists()


def test_archive_session_directory_is_durable_before_acknowledgement(tmp_path, monkeypatch):
    config = archive_settings(tmp_path)
    directory, _ = segment(config)
    sync, save = storage._sync_dir, storage._save
    events = []

    def note_sync(path):
        events.append(('sync', path))
        sync(path)

    def note_save(path, value):
        if path.name == 'lifecycle.json' and value.get('archive', {}).get('verified'):
            events.append(('ack', path))
        save(path, value)

    monkeypatch.setattr(storage, '_sync_dir', note_sync)
    monkeypatch.setattr(storage, '_save', note_save)
    storage.maintain_storage(config, now=NOW)
    assert events.index(('sync', config.archive_dir)) < events.index(('ack', directory / 'lifecycle.json'))
    assert events.index(('sync', config.archive_dir / 'session-abc')) < events.index(('ack', directory / 'lifecycle.json'))


def test_shared_export_lock_can_fail_fast_during_mutation(tmp_path):
    config = settings(tmp_path)
    with storage.storage_lock(config.data_dir):
        with pytest.raises(BlockingIOError):
            with storage.storage_lock(config.data_dir, exclusive=False, blocking=False):
                pytest.fail('overlapping mutation and export')
    with storage.storage_lock(config.data_dir, exclusive=False):
        with storage.storage_lock(config.data_dir, exclusive=False, blocking=False):
            pass


def test_worker_singleton_and_reload_stop(tmp_path, monkeypatch):
    config = settings(tmp_path)
    config.runtime_dir.mkdir()
    with (config.runtime_dir / 'storage-worker.lock').open('w') as locked:
        fcntl.flock(locked.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match='already running'):
            storage.run_storage(config, tmp_path / 'settings.json')

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            assert seconds == 60
            self.stopped = True

    calls = []
    monkeypatch.setattr(storage, 'load_settings', lambda path: config)
    def maintain(current, *, backup_status_path, stop):
        calls.append((current, backup_status_path, stop))

    monkeypatch.setattr(storage, 'maintain_storage', maintain)
    stop = Stop()
    storage.run_storage(config, tmp_path / 'settings.json', stop)
    assert calls == [(config, tmp_path / 'backup-status.json', stop)]


def test_sigterm_exits_while_export_holds_shared_lock(tmp_path):
    config = settings(tmp_path)
    config_path = tmp_path / 'settings.json'
    config_path.write_text(json.dumps({
        'data_dir': str(config.data_dir), 'runtime_dir': str(config.runtime_dir),
    }))
    # Announce the actual lock attempt so the signal cannot race CLI startup.
    script = '''
import fcntl
import os
import sys
from pendulum_pi.__main__ import main

flock = fcntl.flock
lock = os.stat(sys.argv[1])
identity = (lock.st_dev, lock.st_ino)

def announce(fd, mode):
    info = os.fstat(fd)
    if (info.st_dev, info.st_ino) == identity:
        print('waiting for storage lock', flush=True)
    return flock(fd, mode)

fcntl.flock = announce
main(['storage', '--config', sys.argv[2]])
'''
    env = dict(os.environ, PYTHONPATH=str(Path(storage.__file__).resolve().parents[1]))
    with storage.storage_lock(config.data_dir, exclusive=False):
        process = subprocess.Popen(
            [sys.executable, '-c', script, str(config.data_dir / '.storage.lock'), str(config_path)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=5), 'worker did not attempt the storage lock'
                assert process.stdout.readline().strip() == b'waiting for storage lock'
            process.send_signal(signal.SIGTERM)
            _, stderr = process.communicate(timeout=3)
            assert process.returncode == 0, stderr.decode()
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()
    assert not (config.runtime_dir / 'storage.json').exists()
    assert not (config.data_dir / 'catalogue.json').exists()


@pytest.mark.parametrize('compression', [True, False], ids=['compression', 'archive-copy'])
def test_stop_during_copy_preserves_original_and_retries(tmp_path, monkeypatch, compression):
    config = archive_settings(tmp_path, compression_enabled=compression)
    storage.maintain_storage(config, now=NOW)
    catalogue = config.data_dir / 'catalogue.json'
    status = config.runtime_dir / 'storage.json'
    before = (catalogue.read_bytes(), status.read_bytes())
    payload = b'first record\n' * storage.CHUNK
    directory, _ = segment(config, payload={'ANALYSIS.jsonl': payload})
    stop = threading.Event()
    chunks = storage._chunks

    def interrupt_copy(reader, current_stop):
        for data in chunks(reader, current_stop):
            if Path(reader.name) == directory / 'ANALYSIS.jsonl' and (
                    any(directory.glob('.compress-*')) or
                    any(config.archive_dir.rglob('.segment-*.incoming-*'))):
                stop.set()
            yield data

    with monkeypatch.context() as patch:
        patch.setattr(storage, '_chunks', interrupt_copy)
        patch.setattr(storage, 'load_settings', lambda path: config)
        storage.run_storage(config, tmp_path / 'settings.json', stop)

    assert stop.is_set()
    assert (catalogue.read_bytes(), status.read_bytes()) == before
    assert (directory / 'ANALYSIS.jsonl').read_bytes() == payload
    assert not list(directory.glob('.compress-*'))
    assert not list(config.archive_dir.rglob('.segment-*.incoming-*'))
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert state(directory)['archive']['verified']
    replay = config.archive_dir / '.replay' / directory.relative_to(config.data_dir) / 'ANALYSIS.jsonl'
    archived = gzip.decompress(replay.with_suffix('.jsonl.gz').read_bytes()) if compression else replay.read_bytes()
    assert archived == payload


def test_growth_estimates_wait_for_meaningful_history(tmp_path):
    config = settings(tmp_path)
    directory, manifest = segment(config)
    manifest.update(first_record_ts_ms=0, last_record_ts_ms=1)
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    status = storage.maintain_storage(config, now=NOW)
    assert status['bytes_per_day_estimate'] is None
    assert status['seconds_until_full_estimate'] is None
    assert status['unarchived_segments'] == 1
    second, manifest = segment(config, number=2)
    manifest.update(first_record_ts_ms=0, last_record_ts_ms=3600000)
    manifest['files']['PCPS.CSV']['rows'] = 3600
    (second / 'manifest.json').write_text(json.dumps(manifest))
    status = storage.maintain_storage(config, now=NOW)
    assert status['bytes_per_day_estimate'] > 0


def test_fully_expired_tombstones_leave_catalogue_but_identity_remains_archived(tmp_path):
    config = archive_settings(tmp_path)
    directory, _ = segment(config, age=2000)
    status = storage.maintain_storage(config, now=NOW)
    assert not status['errors']
    assert not directory.exists()
    assert not directory.parent.exists()
    assert json.loads((config.data_dir / 'catalogue.json').read_text())['segments'] == []
    assert (config.archive_dir / 'session-abc/segment-000001/manifest.json').exists()
    assert all((config.archive_dir / 'session-abc/segment-000001' / (name + '.gz')).exists()
               for name in storage.DATA_FILES - storage.REPLAY_FILES)
    assert (config.archive_dir / '.replay/session-abc/segment-000001/ANALYSIS.jsonl.gz').exists()


def test_corrupt_archive_preserves_tombstones_and_remaining_local_copies(tmp_path):
    config = archive_settings(tmp_path)
    directory, _ = segment(config)
    storage.maintain_storage(config, now=NOW)
    (config.archive_dir / 'session-abc/segment-000001/PCPS.CSV.gz').write_bytes(b'corrupt')
    status = storage.maintain_storage(config, now=NOW + 2000 * 86400)
    assert status['errors']
    assert (directory / 'manifest.json').exists()
    assert (directory / 'lifecycle.json').exists()
    assert (directory / 'SUMMARY.CSV.gz').exists()


def test_retirement_rename_crash_is_recovered(tmp_path, monkeypatch):
    config = archive_settings(tmp_path)
    directory, _ = segment(config, age=2000)
    finish = storage._finish_retired
    failed = []

    def fail_once(path, archive, **kwargs):
        if not failed:
            failed.append(True)
            raise OSError('power lost after retirement rename')
        finish(path, archive, **kwargs)

    monkeypatch.setattr(storage, '_finish_retired', fail_once)
    assert storage.maintain_storage(config, now=NOW)['errors']
    staged = directory.with_name('.expired-' + directory.name)
    assert (staged / '.retirement.json').exists()
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert not staged.exists()
    assert not directory.parent.exists()


def test_unknown_members_prevent_tombstone_deletion(tmp_path):
    config = archive_settings(tmp_path)
    directory, _ = segment(config, age=2000)
    (directory / 'notes.txt').write_text('retain unknown user files')
    status = storage.maintain_storage(config, now=NOW)
    assert any('unexpected local members' in error for error in status['errors'])
    assert (directory / 'notes.txt').read_text() == 'retain unknown user files'
    assert (directory / 'manifest.json').exists()


def test_repaired_uncompressed_archive_recovers_without_representation_change(tmp_path):
    config = archive_settings(tmp_path, compression_enabled=False)
    directory, _ = segment(config)
    storage.maintain_storage(config, now=NOW)
    archived = config.archive_dir / 'session-abc/segment-000001/RAW.jsonl'
    original = archived.read_bytes()
    archived.write_bytes(b'corrupt')
    config.compression_enabled = True
    assert storage.maintain_storage(config, now=NOW + 20 * 86400)['errors']
    assert not state(directory)['archive']['verified']
    assert state(directory)['archive']['immutable']
    archived.write_bytes(original)
    assert not storage.maintain_storage(config, now=NOW + 20 * 86400)['errors']
    assert state(directory)['archive']['verified']
    assert (directory / 'PCSW.CSV').exists()
    assert not (directory / 'PCSW.CSV.gz').exists()


def test_malformed_lifecycle_is_isolated_from_healthy_backlog(tmp_path):
    config = settings(tmp_path)
    broken, _ = segment(config)
    healthy, _ = segment(config, number=2)
    (broken / 'lifecycle.json').write_text(json.dumps({'id': 'session-abc/segment-000001', 'files': []}))
    status = storage.maintain_storage(config, now=NOW)
    assert any('lifecycle structure' in error for error in status['errors'])
    assert (broken / 'PCSW.CSV').exists()
    assert (healthy / 'PCSW.CSV.gz').exists()


def approve_analysis_input(config, directory, manifest):
    limit = manifest['files']['ANALYSIS.jsonl']['bytes']
    manifest.update(analysis_input_version=1, committed_bytes={'ANALYSIS.jsonl': limit})
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    identity = directory.relative_to(config.data_dir).as_posix()
    with sqlite3.connect(config.data_dir / 'observatory-history.sqlite3') as db:
        db.execute('CREATE TABLE analysis_offsets (path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        db.execute('INSERT INTO analysis_offsets VALUES (?,?)', (identity, limit))
        db.execute('CREATE TABLE analysis_state (id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO analysis_state VALUES (1)')
    return identity


def test_replay_expiry_requires_verified_batch_and_resumes_after_unlink_failure(tmp_path, monkeypatch):
    from pendulum_pi import replay_retention

    config = archive_settings(tmp_path, replay_expiry_enabled=True)
    directory, manifest = segment(config, age=8)
    identity = approve_analysis_input(config, directory, manifest)
    receipt_path = tmp_path / 'backup-status.json'
    replay = config.archive_dir / '.replay' / identity
    nano = config.archive_dir / identity
    replay_file = replay / 'ANALYSIS.jsonl.gz'
    local_file = directory / replay_file.name

    status = storage.maintain_storage(config, now=NOW, backup_status_path=receipt_path)
    assert not status['errors']
    assert status['replay_expiry_pending_segments'] == 1
    assert local_file.exists() and replay_file.exists()
    with sqlite3.connect(config.data_dir / 'observatory-history.sqlite3') as db:
        token = db.execute('SELECT token FROM analysis_retirement_batch').fetchone()[0]
    monkeypatch.setattr(replay_retention, '_backup_token', lambda path: token)
    unlink = Path.unlink

    def fail_archived_journal(path, *args, **kwargs):
        if path == replay_file:
            raise OSError('simulated archive unlink interruption')
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', fail_archived_journal)
        status = storage.maintain_storage(config, now=NOW, backup_status_path=receipt_path)
        assert status['errors']
        assert not local_file.exists() and replay_file.exists()
    monkeypatch.setattr(replay_retention, '_backup_token', lambda path: None)
    status = storage.maintain_storage(config, now=NOW, backup_status_path=receipt_path)
    assert not status['errors']
    assert status['replay_expired_segments'] == 1
    assert not replay_file.exists()
    assert (replay / 'archive.json').exists()
    assert json.loads((nano / 'manifest.json').read_text()) == manifest
    assert (nano / 'PCSW.CSV.gz').exists()
    assert not storage.maintain_storage(config, now=NOW + 2000 * 86400,
                                        backup_status_path=receipt_path)['errors']
    assert not directory.exists()


@pytest.mark.parametrize('trigger', ['matching_receipt', 'audit_due', 'clock_backwards'])
def test_frozen_batch_waits_cheaply_then_rechecks_before_deleting(tmp_path, monkeypatch, trigger):
    from pendulum_pi import replay_retention

    config = archive_settings(tmp_path, replay_expiry_enabled=True)
    directory, manifest = segment(config, age=8)
    identity = approve_analysis_input(config, directory, manifest)
    receipt = tmp_path / 'backup-status.json'
    replay = config.archive_dir / '.replay' / identity / 'ANALYSIS.jsonl.gz'

    def run(now):
        return storage.maintain_storage(config, now=now, backup_status_path=receipt)

    assert run(NOW)['replay_expiry_pending_segments'] == 1
    with sqlite3.connect(config.data_dir / 'observatory-history.sqlite3') as db:
        token = db.execute('SELECT token FROM analysis_retirement_batch').fetchone()[0]
    monkeypatch.setattr(replay_retention, '_backup_token', lambda path: 'unrelated')
    calls = []
    digest = storage._digest

    def counted(path, **kwargs):
        calls.append(path)
        return digest(path, **kwargs)

    monkeypatch.setattr(storage, '_digest', counted)
    for now in (NOW + 60, NOW + storage.REPLAY_AUDIT_SECONDS - 1):
        result = run(now)
        assert result['replay_expiry_pending_segments'] == 1
        assert result['replay_audit_epoch'] == NOW
        assert not result['errors']
    assert replay not in calls
    replay.write_bytes(b'damaged after staging')
    if trigger == 'matching_receipt':
        monkeypatch.setattr(replay_retention, '_backup_token', lambda path: token)
        now = NOW + storage.REPLAY_AUDIT_SECONDS - 1
    elif trigger == 'audit_due':
        now = NOW + storage.REPLAY_AUDIT_SECONDS
    else:
        now = NOW - 1
    status = run(now)
    assert replay in calls
    assert status['blocked'] and status['replay_audit_epoch'] is None
    assert any('checksum mismatch' in error for error in status['errors'])
    assert replay.exists() and (directory / replay.name).exists()
    assert replay_retention.retired_replay_offset(config.data_dir, identity) is None


def test_combined_archive_is_rejected_without_mutation(tmp_path):
    config = archive_settings(tmp_path, replay_expiry_enabled=True)
    directory, manifest = segment(config, age=8)
    identity = approve_analysis_input(config, directory, manifest)
    storage._compress(config.data_dir, directory, storage._new_state(config.data_dir, directory, manifest), config)
    destination = config.archive_dir / identity
    destination.mkdir(parents=True)
    expected = storage._archive_expected(directory, state(directory))
    for name in expected:
        (destination / name).write_bytes((directory / name).read_bytes())
    (destination / 'archive.json').write_text(json.dumps({
        'format_version': 1, 'id': identity, 'files': expected}))
    before = {path.name: path.read_bytes() for path in destination.iterdir()}
    status = storage.maintain_storage(config, now=NOW + 2000 * 86400,
                                      backup_status_path=tmp_path / 'backup-status.json')
    assert any('expected a version 2 nano archive' in error for error in status['errors'])
    assert status['blocked']
    assert not state(directory)['archive']['verified']
    assert all((directory / (name + '.gz')).exists() for name in storage.DATA_FILES)
    assert not (config.archive_dir / '.replay').exists()
    assert before == {path.name: path.read_bytes() for path in destination.iterdir()}


def test_second_archive_publication_retries_without_changing_nano_package(tmp_path, monkeypatch):
    config = archive_settings(tmp_path, compression_enabled=False)
    directory, _ = segment(config)
    identity = directory.relative_to(config.data_dir)
    nano = config.archive_dir / identity
    replay = config.archive_dir / '.replay' / identity
    publish = storage._publish_archive

    def fail_replay(destination, *args, **kwargs):
        if destination == replay:
            raise OSError('simulated replay publication interruption')
        publish(destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(storage, '_publish_archive', fail_replay)
        assert storage.maintain_storage(config, now=NOW)['errors']
        assert not state(directory)['archive']['verified']
        assert not replay.exists()
    before = {path.name: path.read_bytes() for path in nano.iterdir()}
    config.compression_enabled = True
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert state(directory)['archive']['verified']
    assert (replay / 'ANALYSIS.jsonl').exists()
    assert before == {path.name: path.read_bytes() for path in nano.iterdir()}


def test_archive_only_replay_can_expire_after_local_segment_retired(tmp_path, monkeypatch):
    from pendulum_pi import replay_retention

    config = archive_settings(tmp_path)
    directory, manifest = segment(config, age=2000)
    identity = approve_analysis_input(config, directory, manifest)
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert not directory.exists()
    replay = config.archive_dir / '.replay' / identity
    nano = config.archive_dir / identity
    original_archive = {path.name: path.read_bytes() for path in nano.iterdir()}
    config.replay_expiry_enabled = True
    receipt_path = tmp_path / 'backup-status.json'
    status = storage.maintain_storage(config, now=NOW, backup_status_path=receipt_path)
    assert not status['errors']
    assert status['replay_expiry_pending_segments'] == 1
    with sqlite3.connect(config.data_dir / 'observatory-history.sqlite3') as db:
        token = db.execute('SELECT token FROM analysis_retirement_batch').fetchone()[0]
    monkeypatch.setattr(replay_retention, '_backup_token', lambda path: token)
    status = storage.maintain_storage(config, now=NOW, backup_status_path=receipt_path)
    assert not status['errors']
    assert status['replay_expired_segments'] == 1
    assert {path.name for path in replay.iterdir()} == {'archive.json'}
    assert {path.name: path.read_bytes() for path in nano.iterdir()} == original_archive


def test_retirement_keeps_latest_nano_checkpoint_until_replaced(tmp_path):
    config = archive_settings(tmp_path)
    first, _ = segment(config, age=2000)
    pointer = config.data_dir / 'nano-session.json'
    pointer.write_text(json.dumps(dict(session=first.parent.name, segment=1)))
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert (first / 'manifest.json').exists()
    second, _ = segment(config, number=2, age=2000)
    pointer.write_text(json.dumps(dict(session=second.parent.name, segment=2)))
    assert not storage.maintain_storage(config, now=NOW)['errors']
    assert not first.exists()
    assert (second / 'manifest.json').exists()


def publish_active(config, directory, **updates):
    log = dict(active=True, session=directory.parent.name, segment=int(directory.name[8:]),
               path=str(directory), data_bytes=1024, space_check_age_seconds=2, space_check_error=None)
    log.update(updates)
    storage.atomic_json(config.runtime_dir / 'status.json',
                        dict(updated_monotonic=storage.time.monotonic(), logging=log))


@pytest.mark.parametrize('count', [0, 128])
def test_live_poll_cost_independent_of_closed_archive(tmp_path, monkeypatch, count):
    monkeypatch.setattr(storage.time, 'time', lambda: NOW)
    config = settings(tmp_path, compression_enabled=False)
    for number in range(1, count + 1):
        directory, manifest = segment(config, number=number)
        storage._compress(config.data_dir, directory, storage._new_state(config.data_dir, directory, manifest), config)
    active, _ = segment(config, number=count + 1, closed=False)
    publish_active(config, active)
    worker = storage._Maintenance()
    receipt = tmp_path / 'backup-status.json'
    full = worker.step(config, receipt, None)
    assert not full['blocked'] and full['unarchived_segments'] == count
    original_catalogue = storage._fingerprint(config.data_dir / 'catalogue.json')
    publish_active(config, active, data_bytes=8750)
    reads = []
    read = storage._read

    def track(path, *args):
        reads.append(path)
        return read(path, *args)

    def unexpected(*args, **kwargs):
        pytest.fail('an idle poll must not enumerate, lock or read the closed archive')

    monkeypatch.setattr(storage, '_read', track)
    for name in ('_usage', '_segments', '_prune', '_expire_replay', 'catalogue', 'storage_lock'):
        monkeypatch.setattr(storage, name, unexpected)
    status = worker.step(config, receipt, None)
    assert status['usage_bytes'] == 8750
    assert status['reconciled_utc'] == full['reconciled_utc']
    assert reads == [config.runtime_dir / 'status.json', active / 'manifest.json']
    assert storage._fingerprint(config.data_dir / 'catalogue.json') == original_catalogue


def test_catalogue_only_republished_on_content_changes(tmp_path, monkeypatch):
    config = settings(tmp_path, compression_enabled=False)
    segment(config)
    segment(config, number=2)
    storage.maintain_storage(config, now=NOW)
    storage.maintain_storage(config, now=NOW)
    path = config.data_dir / 'catalogue.json'
    before = storage._fingerprint(path)
    calls = []
    usage = storage._usage

    def track(root, **kwargs):
        calls.append(root)
        return usage(root, **kwargs)

    monkeypatch.setattr(storage, '_usage', track)
    storage.maintain_storage(config, now=NOW)
    assert calls == [config.data_dir]  # no second tree walk without cleanup
    assert storage._fingerprint(path) == before
    path.write_text('corrupt')
    storage.maintain_storage(config, now=NOW)
    assert len(json.loads(path.read_text())['segments']) == 2


def test_live_rotation_waits_for_analysis_then_updates_only_new_segment(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.time, 'time', lambda: NOW)
    config = archive_settings(tmp_path, compression_enabled=False)
    first, _ = segment(config)
    current, manifest = segment(config, number=2, closed=False)
    publish_active(config, current)
    worker = storage._Maintenance()
    receipt = tmp_path / 'backup-status.json'
    worker.step(config, receipt, None)
    first_state = state(first)
    manifest.update(closed_utc=datetime.fromtimestamp(NOW, timezone.utc).isoformat(), closed_reason='rotation',
                    analysis_input_version=1, committed_bytes={'ANALYSIS.jsonl': manifest['files']['ANALYSIS.jsonl']['bytes']})
    storage.atomic_json(current / 'manifest.json', manifest)
    following, _ = segment(config, number=3, closed=False)
    publish_active(config, following)
    monkeypatch.setattr(storage, '_segments', lambda *a, **kw: pytest.fail('historical rescan on a single rotation'))
    assert worker.step(config, receipt, None)['analysis_pending_segments'] == 1
    assert not (current / 'lifecycle.json').exists()
    identity = approve_analysis_input(config, current, manifest)
    result = worker.step(config, receipt, None)
    assert not result['analysis_pending_segments'] and not result['errors']
    assert state(current)['archive']['verified'] and state(first) == first_state
    assert not (following / 'lifecycle.json').exists()
    assert [entry['id'] for entry in storage.catalogue(config.data_dir)['segments']] == [first_state['id'], identity]
    assert worker.step(config, receipt, None)['last_attempted_segment'] == identity


@pytest.mark.parametrize('trigger', ['periodic', 'receipt', 'audit', 'policy', 'pressure', 'reserve', 'uncertain',
                                     'archive', 'missed', 'catalogue'])
def test_live_worker_reconciles_on_uncertainty_or_due_work(tmp_path, monkeypatch, trigger):
    monkeypatch.setattr(storage.time, 'time', lambda: NOW)
    config = archive_settings(tmp_path, replay_expiry_enabled=True, min_free_mb=1)
    active, _ = segment(config, closed=False)
    publish_active(config, active)
    worker = storage._Maintenance()
    receipt = tmp_path / 'backup-status.json'
    assert not worker.step(config, receipt, None)['blocked']
    if trigger == 'periodic':
        worker.deadline = 0
    elif trigger == 'receipt':
        receipt.write_text('{}')
    elif trigger == 'audit':
        monkeypatch.setattr(storage.time, 'time', lambda: NOW + storage.REPLAY_AUDIT_SECONDS)
    elif trigger == 'policy':
        config = SimpleNamespace(**{**vars(config), 'compression_enabled': False})
    elif trigger == 'pressure':
        publish_active(config, active, data_bytes=config.storage_budget_mb * 1024**2)
    elif trigger == 'reserve':
        monkeypatch.setattr(storage.shutil, 'disk_usage', lambda path: SimpleNamespace(free=1))
    elif trigger == 'uncertain':
        publish_active(config, active, space_check_age_seconds=60)
    elif trigger == 'archive':
        config.archive_dir.rename(tmp_path / 'disconnected')
    elif trigger == 'missed':
        later, _ = segment(config, number=3, closed=False)
        publish_active(config, later)
    elif trigger == 'catalogue':
        (config.data_dir / 'catalogue.json').write_text('broken')
    calls = []
    full = storage.maintain_storage

    def track(*args, **kwargs):
        calls.append(True)
        return full(*args, **kwargs)

    monkeypatch.setattr(storage, 'maintain_storage', track)
    result = worker.step(config, receipt, None)
    assert calls == [True]
    assert result['blocked'] == (trigger in {'archive', 'reserve'})
