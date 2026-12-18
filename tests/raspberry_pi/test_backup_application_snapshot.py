"""Application reuse preserves late snapshot bytes and the installer lock contract."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import stat
import tarfile

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/backup_snapshot.py'
spec = importlib.util.spec_from_file_location('application_snapshot_helper', SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def hint(path):
    return {path.as_posix().lstrip('/'): dict(bytes=path.stat().st_size,
                                            sha256=hashlib.sha256(path.read_bytes()).hexdigest())}


def capture(tmp_path, monkeypatch, hints=None, output=None, late_metadata=None):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True, exist_ok=True)
    data = tmp_path / 'data'; data.mkdir(exist_ok=True)
    archive = tmp_path / 'archive'; archive.mkdir(exist_ok=True)
    other = tmp_path / 'etc'; other.mkdir(exist_ok=True)
    scratch = tmp_path / 'scratch'; scratch.mkdir()
    monkeypatch.setattr(backup, 'APPLICATION_ROOT', app)
    output = output if output is not None else io.BytesIO()
    baseline = dict(hostname='synthetic-pi', started_utc=backup.utc_now(),
                    data_root=str(data), archive_root=str(archive))
    backup.stream_snapshot(data, archive, [data, archive, app, other], output, scratch, baseline,
                           lambda: (0, set()), lambda _: None, select_live_metadata=late_metadata, reuse=hints)
    with tarfile.open(fileobj=io.BytesIO(output.getvalue()), mode='r:') as tar:
        members = {item.name: tar.extractfile(item).read() for item in tar if item.isfile()}
        links = {item.name: item.linkname for item in tar if item.issym()}
    return baseline, members, links


def test_regular_application_release_environment_and_rollback_files_reuse_only_after_late_boundary(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'
    paths = [app / 'releases' / 'synthetic' / 'main.py', app / 'venvs' / 'synthetic' / 'library.bin',
             app / 'rollback-synthetic' / 'config.json', app / 'logbook-checkpoints' / 'synthetic.sqlite3']
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.sqlite3':
            with sqlite3.connect(path) as db: db.execute('CREATE TABLE synthetic(value TEXT)')
        else:
            path.write_bytes(b'{"synthetic":true}' if path.suffix == '.json' else b'application evidence\n' * 1024)
    hints = {}
    for path in paths: hints.update(hint(path))
    boundary_seen = []
    original_open = Path.open
    def selected():
        boundary_seen.append(backup.utc_now())
        return {}
    def opened(path, *args, **kwargs):
        if path in paths:
            assert boundary_seen, 'Application evidence must stay in the late pass'
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', opened)
    baseline, members, _ = capture(tmp_path, monkeypatch, hints, late_metadata=selected)
    manifest = json.loads(members['BACKUP-MANIFEST.json'])
    entries = {entry['path']: entry for entry in manifest['entries']}
    assert manifest['version'] == 2
    assert baseline['snapshot_boundary_utc'] <= boundary_seen[0]
    assert baseline['managed_application_root'] == str(app)
    assert baseline['reused_closed_files'] == baseline['reused_closed_bytes'] == 0
    assert baseline['reused_application_files'] == baseline['reused_files'] == len(paths)
    assert baseline['reused_application_bytes'] == baseline['reused_bytes'] == sum(p.stat().st_size for p in paths)
    for path in paths:
        name = path.as_posix().lstrip('/')
        assert name not in members
        assert entries[name]['kind'] == 'application-file'
        assert entries[name]['sha256'] == hints[name]['sha256']


def test_symlinks_other_roots_and_live_databases_cannot_use_application_reuse(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    link = app / 'current'; link.symlink_to('/synthetic/release')
    data = tmp_path / 'data'; data.mkdir()
    database = data / 'observatory-history.sqlite3'
    with sqlite3.connect(database) as db: db.execute('CREATE TABLE synthetic(value TEXT)')
    other = tmp_path / 'etc'; other.mkdir()
    config = other / 'synthetic.conf'; config.write_text('source config')
    hints = {**hint(database), **hint(config), link.as_posix().lstrip('/'): {'bytes': 0, 'sha256': 'a' * 64}}
    baseline, members, links = capture(tmp_path, monkeypatch, hints)
    assert baseline['reused_application_files'] == baseline['reused_files'] == 0
    assert links[link.as_posix().lstrip('/')] == '/synthetic/release'
    assert members[config.as_posix().lstrip('/')] == b'source config'
    name = database.as_posix().lstrip('/')
    assert name in members
    entries = {entry['path']: entry for entry in json.loads(members['BACKUP-MANIFEST.json'])['entries']}
    assert entries[name]['kind'] == 'sqlite-online-snapshot'


@pytest.mark.parametrize('wrong', ['sha256', 'bytes'])
def test_changed_application_hints_fall_back_to_actual_payload(tmp_path, monkeypatch, wrong):
    source = tmp_path / 'opt' / 'pendulum' / 'release.py'; source.parent.mkdir(parents=True)
    source.write_bytes(b'actual source\n')
    hints = hint(source); name = source.as_posix().lstrip('/')
    hints[name][wrong] = '0' * 64 if wrong == 'sha256' else len(b'actual source\n') + 1
    baseline, members, _ = capture(tmp_path, monkeypatch, hints)
    assert baseline['reused_application_files'] == 0
    assert members[name] == b'actual source\n'


def test_application_json_reuse_compares_frozen_selected_bytes_when_live_source_advances(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    state = app / 'rollback.json'; state.write_bytes(b'{"state":"selected"}')
    blocker = app / 'aaa.bin'; blocker.write_bytes(b'B' * 65536)
    hints = hint(state)
    class DuringLate(io.BytesIO):
        advanced = False
        def write(self, block):
            result = super().write(block)
            if not self.advanced and b'B' * 100 in block:
                self.advanced = True
                state.write_bytes(b'{"state":"advanced"}')
            return result
    output = DuringLate()
    baseline, members, _ = capture(tmp_path, monkeypatch, hints, output)
    assert output.advanced
    assert baseline['reused_application_files'] == 1
    name = state.as_posix().lstrip('/')
    assert name not in members
    entries = {entry['path']: entry for entry in json.loads(members['BACKUP-MANIFEST.json'])['entries']}
    assert entries[name]['sha256'] == hashlib.sha256(b'{"state":"selected"}').hexdigest()
    assert state.read_bytes() == b'{"state":"advanced"}'


@pytest.mark.parametrize('reuse', [False, True])
def test_application_source_growth_during_hash_or_copy_aborts(tmp_path, monkeypatch, reuse):
    source = tmp_path / 'opt' / 'pendulum' / 'release.bin'; source.parent.mkdir(parents=True)
    source.write_bytes(b'A' * 32); hints = hint(source) if reuse else None
    original_open = Path.open
    class GrowingSource:
        def __init__(self, stream): self.stream = stream; self.changed = False
        def __enter__(self): return self
        def __exit__(self, *_): self.stream.close()
        def fileno(self): return self.stream.fileno()
        def read(self, size):
            result = self.stream.read(size)
            if not self.changed:
                self.changed = True
                with original_open(source, 'ab') as writer: writer.write(b'new bytes')
            return result
    def opened(path, mode='r', *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        return GrowingSource(stream) if path == source and mode == 'rb' else stream
    monkeypatch.setattr(Path, 'open', opened)
    with pytest.raises(RuntimeError, match='Application file changed'):
        capture(tmp_path, monkeypatch, hints)


def test_application_change_after_successful_reuse_aborts(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    source = app / 'aaa.bin'; source.write_bytes(b'original source')
    later = app / 'zzz.bin'; later.write_bytes(b'Z' * 65536)
    hints = hint(source)
    class ChangedAfterReuse(io.BytesIO):
        def write(self, block):
            result = super().write(block)
            if b'Z' * 100 in block: source.write_bytes(b'changed source!')
            return result
    with pytest.raises(RuntimeError, match='Application file changed after copy'):
        capture(tmp_path, monkeypatch, hints, ChangedAfterReuse())


def trusted_lock(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    monkeypatch.setattr(backup, 'APPLICATION_ROOT', app)
    lock = app / 'install.lock'; lock.write_bytes(b'existing lock inode'); lock.chmod(0o600)
    original = backup.os.fstat
    def root_owned(fd):
        info = list(original(fd)); info[4] = 0
        return backup.os.stat_result(info)
    monkeypatch.setattr(backup.os, 'fstat', root_owned)
    return lock


def test_shared_application_lock_uses_existing_inode_and_does_not_mutate_it(tmp_path, monkeypatch):
    lock = trusted_lock(tmp_path, monkeypatch)
    before = lock.stat(); raw = lock.read_bytes()
    with backup.application_snapshot_lock():
        with lock.open('rb') as competing:
            with pytest.raises(BlockingIOError):
                backup.fcntl.flock(competing, backup.fcntl.LOCK_EX | backup.fcntl.LOCK_NB)
    assert lock.read_bytes() == raw and lock.stat().st_ino == before.st_ino


def test_application_lock_refuses_concurrent_installer(tmp_path, monkeypatch):
    lock = trusted_lock(tmp_path, monkeypatch)
    with lock.open('rb') as installer:
        backup.fcntl.flock(installer, backup.fcntl.LOCK_EX | backup.fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match='installation in progress'):
            with backup.application_snapshot_lock(): pytest.fail('Cannot snapshot changing applications')


@pytest.mark.parametrize('unsafe', ['missing', 'symlink', 'writable', 'fifo'])
def test_application_lock_refuses_missing_or_unsafe_inode(tmp_path, monkeypatch, unsafe):
    lock = trusted_lock(tmp_path, monkeypatch)
    if unsafe in {'missing', 'symlink', 'fifo'}:
        lock.unlink()
    if unsafe == 'symlink': lock.symlink_to(tmp_path / 'not-created')
    if unsafe == 'fifo': backup.os.mkfifo(lock)
    if unsafe == 'writable': lock.chmod(0o622)
    with pytest.raises((OSError, RuntimeError)):
        with backup.application_snapshot_lock(): pytest.fail('Unsafe lock accepted')
    if unsafe == 'missing': assert not lock.exists()


def test_application_lock_replacement_is_detected(tmp_path, monkeypatch):
    lock = trusted_lock(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match='lock changed'):
        with backup.application_snapshot_lock():
            lock.unlink(); lock.write_bytes(b'replacement')


def test_data_root_inside_application_tree_still_uses_fresh_sqlite_and_state_payloads(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    data = app / 'private-data'; data.mkdir()
    archive = app / 'private-archive'; archive.mkdir()
    database = data / 'history.sqlite3'
    with sqlite3.connect(database) as db: db.execute('CREATE TABLE synthetic(value TEXT)')
    state = data / 'state.json'; state.write_bytes(b'{"live":true}')
    scratch = tmp_path / 'scratch'; scratch.mkdir()
    monkeypatch.setattr(backup, 'APPLICATION_ROOT', app)
    output = io.BytesIO(); baseline = dict(started_utc=backup.utc_now())
    backup.stream_snapshot(data, archive, [app, data, archive], output, scratch, baseline,
                           lambda: (0, set()), lambda _: None, reuse={**hint(database), **hint(state)})
    with tarfile.open(fileobj=io.BytesIO(output.getvalue()), mode='r:') as tar:
        manifest = json.loads(tar.extractfile('BACKUP-MANIFEST.json').read())
        entries = {entry['path']: entry for entry in manifest['entries']}
        assert entries[database.as_posix().lstrip('/')]['kind'] == 'sqlite-online-snapshot'
        assert entries[state.as_posix().lstrip('/')]['kind'] == 'late-state-file'
        assert database.as_posix().lstrip('/') in tar.getnames()
        assert state.as_posix().lstrip('/') in tar.getnames()
    assert baseline['reused_application_files'] == 0


def test_application_lock_refuses_untrusted_owner(tmp_path, monkeypatch):
    trusted_lock(tmp_path, monkeypatch)
    original = backup.os.fstat
    def other_owner(fd):
        info = list(original(fd)); info[4] = 12345
        return backup.os.stat_result(info)
    monkeypatch.setattr(backup.os, 'fstat', other_owner)
    with pytest.raises(RuntimeError, match='root-owned regular file'):
        with backup.application_snapshot_lock(): pytest.fail('Untrusted owner accepted')


def test_failed_installer_lock_truncation_does_not_invalidate_application_snapshot(tmp_path, monkeypatch):
    app = tmp_path / 'opt' / 'pendulum'; app.mkdir(parents=True)
    lock = app / 'install.lock'; lock.write_bytes(b'transient bookkeeping bytes')
    source = app / 'release.bin'; source.write_bytes(b'R' * 65536)
    hints = hint(lock)  # Even old cache candidates cannot make lock bytes evidence.
    attempted = []
    class FailedInstallerDuringCapture(io.BytesIO):
        def write(self, block):
            result = super().write(block)
            if not attempted and b'R' * 100 in block:
                with lock.open('wb') as installer:
                    with pytest.raises(BlockingIOError):
                        backup.fcntl.flock(installer, backup.fcntl.LOCK_EX | backup.fcntl.LOCK_NB)
                attempted.append(True)
            return result
    with lock.open('rb') as shared:
        backup.fcntl.flock(shared, backup.fcntl.LOCK_SH | backup.fcntl.LOCK_NB)
        baseline, members, _ = capture(tmp_path, monkeypatch, hints, FailedInstallerDuringCapture())
    assert attempted and lock.read_bytes() == b''
    name = lock.as_posix().lstrip('/')
    entries = {entry['path']: entry for entry in json.loads(members['BACKUP-MANIFEST.json'])['entries']}
    assert name not in members and name not in entries
    assert baseline['reused_application_files'] == 0
    assert {'path': str(lock), 'reason': 'Transient application installation lock; shared inode lock protects the snapshot'} in baseline['omitted']
    assert members[source.as_posix().lstrip('/')] == source.read_bytes()
