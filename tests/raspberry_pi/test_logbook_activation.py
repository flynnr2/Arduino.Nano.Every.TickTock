"""Targeted logbook activation preserves acquisition and the shared installation."""
import copy
from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import shutil
from types import SimpleNamespace

import pytest

from activation_fixtures import create_installation, record_systemctl


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
REAL_SUBPROCESS_RUN = subprocess.run


@pytest.fixture
def module():
    sys.path.insert(0, str(DEPLOY))
    try:
        spec = importlib.util.spec_from_file_location('activate_logbook_test', DEPLOY / 'activate-logbook.py')
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        return loaded
    finally:
        sys.path.remove(str(DEPLOY))


def entry(character='a'):
    return {'sha256': character * 64, 'size': 10}


def manifest():
    return {'python': 'synthetic-python', 'platform': 'synthetic-pi', 'source_revision': 'a' * 40,
            'dependencies': [{'name': 'synthetic-runtime', 'version': '1', 'requires': []}],
            'deployment': {'pendulum.conf': entry(), 'baseline-constraints.txt': entry()},
            'source': {'pi/pendulum_pi/web.py': entry(), 'pi/pendulum_pi/analysis.py': entry(),
                       'pi/pendulum_pi/acquire.py': entry(), 'deployment/baseline-constraints.txt': entry()},
            'environment': {'lib/python3.11/site-packages/pendulum_pi/web.py': entry(),
                            'lib/python3.11/site-packages/pendulum_pi/analysis.py': entry(),
                            'lib/python3.11/site-packages/pendulum_pi/acquire.py': entry(),
                            'lib/python3.11/site-packages/flask/__init__.py': entry(),
                            'bin/python': {'symlink': '/usr/bin/python3'}}}


def test_logbook_source_and_analysis_hook_can_change_without_other_runtime_changes(module):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    for filename in ('web.py', 'analysis.py', 'logbook.py', 'static/logbook.js'):
        candidate['source']['pi/pendulum_pi/' + filename] = entry('b')
        candidate['environment']['lib/python3.11/site-packages/pendulum_pi/' + filename] = entry('b')
    module.compatible(baseline, candidate)


@pytest.mark.parametrize('filename', ['analysis.py', 'logbook.py'])
def test_generated_logbook_build_copies_must_match_canonical_source(module, filename):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    canonical = 'pi/pendulum_pi/' + filename
    generated = 'pi/build/lib/pendulum_pi/' + filename
    for release, character in ((baseline, 'a'), (candidate, 'b')):
        release['source'][canonical] = entry(character)
        release['source'][generated] = entry(character)
    module.compatible(baseline, candidate)
    candidate['source'][generated] = entry('c')
    with pytest.raises(ValueError, match='canonical'):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('section,key', [
    ('source', 'pi/pendulum_pi/acquire.py'), ('source', 'pi/pendulum_pi/config.py'),
    ('source', 'pi/pendulum_pi/__main__.py'), ('source', 'pi/pendulum_pi/recording.py'),
    ('source', 'pi/pendulum_pi/analysis_helpers.py'), ('source', 'pi/pyproject.toml'),
    ('source', 'runtime/pendulum_analysis/air_density.py'),
    ('source', 'deployment/pendulum.conf'), ('deployment', 'pendulum-analyze.service'),
    ('environment', 'lib/python3.11/site-packages/pendulum_pi/acquire.py'),
    ('environment', 'lib/python3.11/site-packages/pendulum_analysis/air_density.py'),
    ('environment', 'lib/python3.11/site-packages/flask/__init__.py'),
    ('environment', 'bin/python')])
def test_non_allowlisted_source_runtime_configuration_and_interpreter_are_rejected(module, section, key):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    candidate[section][key] = entry('b')
    with pytest.raises(ValueError):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('key,value', [('python', 'other'), ('platform', 'other'), ('dependencies', [])])
def test_dependency_and_platform_changes_reject_targeted_activation(module, key, value):
    baseline = manifest(); candidate = copy.deepcopy(baseline); candidate[key] = value
    with pytest.raises(ValueError):
        module.compatible(baseline, candidate)


@pytest.fixture
def installation(tmp_path, monkeypatch, module):
    monkeypatch.setattr(module.bus_guard, "check", lambda: None)
    data = tmp_path / 'data'
    data.mkdir()
    baseline_manifest = manifest()
    candidate_manifest = copy.deepcopy(baseline_manifest)
    candidate_manifest['source_revision'] = 'b' * 40
    root, baseline, candidate, units, config = create_installation(
        tmp_path, {'data_dir': str(data), 'web_port': 8080},
        (*module.web.PRODUCERS, module.web.WEB), baseline_manifest, candidate_manifest,
    )
    (root / 'requirements-installed.txt').write_text('synthetic-runtime==1\n')
    original_lstat = Path.lstat
    def root_owned(path, *args, **kwargs):
        result = original_lstat(path, *args, **kwargs)
        if str(path).startswith(str(root) + os.sep):
            values = list(result); values[4] = 0
            return os.stat_result(values)
        return result
    monkeypatch.setattr(Path, 'lstat', root_owned)
    monkeypatch.setattr(module.os, 'geteuid', lambda: 0)
    for owner in (module, module.web):
        monkeypatch.setattr(owner, 'ROOT', root)
        monkeypatch.setattr(owner, 'CONFIG', config)
        monkeypatch.setattr(owner, 'UNITS', units)
    monkeypatch.setattr(module, 'verify', lambda release, revision=None:
                        baseline_manifest if release == baseline else candidate_manifest)
    monkeypatch.setattr(module, 'analysis_contract', lambda *args: None)
    monkeypatch.setattr(module, 'backup_receipt', trusted_backup_status)
    capture = {'boot_id': 'synthetic-boot', 'pps_seq': 100, 'recording_session': 'synthetic-session'}
    monkeypatch.setattr(module, 'capture_snapshot', lambda: capture.copy())
    monkeypatch.setattr(module, 'capture_progress', lambda before: dict(before, pps_seq=101))
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: None)
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    for name in ('web_ready', 'analysis_ready'):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, lambda release: None)
    monkeypatch.setattr(module.web, 'web_ready', lambda release: None)
    commands = record_systemctl(monkeypatch, module, units, {
        module.web.WEB: module.web.DROPIN,
        module.ANALYSIS: module.ANALYSIS_DROPIN,
    })
    return module, root, baseline, candidate, units, config, data, commands


def lifecycle(commands):
    return [command for command in commands if command[0] in {'start', 'stop', 'restart', 'enable', 'disable'}]


def file_snapshot(root):
    return {str(path.relative_to(root)): ('symlink', os.readlink(path)) if path.is_symlink()
            else ('file', path.read_bytes()) for path in root.rglob('*') if path.is_symlink() or path.is_file()}


def test_success_restarts_only_web_and_analysis_and_retains_shared_baseline(installation):
    module, root, baseline, candidate, units, config, _, commands = installation
    before_config = config.read_bytes()
    before_units = {unit: (units / unit).read_bytes() for unit in module.web.PRODUCERS}
    module.activate(candidate, 'b' * 40)
    assert (root / 'venv').resolve() == baseline / 'venv'
    assert (root / 'installed-manifest.json').resolve() == baseline / 'manifest.json'
    assert (root / 'source-revision.txt').read_text() == 'a' * 40
    assert config.read_bytes() == before_config
    assert {unit: (units / unit).read_bytes() for unit in module.web.PRODUCERS} == before_units
    assert sorted(lifecycle(commands)) == sorted([('restart', module.web.WEB), ('restart', module.ANALYSIS)])
    for name, service, dropin in (('web', module.web.WEB, module.web.DROPIN),
                                  ('analysis', module.ANALYSIS, module.ANALYSIS_DROPIN)):
        assert (root / (name + '-installed-manifest.json')).resolve() == candidate / 'manifest.json'
        receipt = json.loads((root / (name + '-activation.json')).read_text())
        assert receipt['producer_revision'] == 'a' * 40
        assert (units / (service + '.d') / dropin).read_text() == module.dropin_text(candidate, service)


def test_preflight_has_no_file_or_service_mutations_including_database_creation(installation):
    module, root, _, candidate, units, config, data, commands = installation
    before = file_snapshot(root), file_snapshot(units), config.read_bytes(), file_snapshot(data)
    module.activate(candidate, 'b' * 40, check_only=True)
    assert (file_snapshot(root), file_snapshot(units), config.read_bytes(), file_snapshot(data)) == before
    assert lifecycle(commands) == []
    assert not any(command[0] == 'daemon-reload' for command in commands)


def test_second_restart_failure_restores_both_commands_and_provenance(installation, monkeypatch):
    module, root, baseline, candidate, units, config, _, commands = installation
    before = file_snapshot(root), config.read_bytes()
    original = module.systemctl
    restarted = []
    def fail_second(*args):
        result = original(*args)
        if args[:1] == ('restart',):
            restarted.append(args[1])
            if len(restarted) == 2:
                raise subprocess.CalledProcessError(1, ['systemctl', *args])
        return result
    monkeypatch.setattr(module, 'systemctl', fail_second)
    with pytest.raises(subprocess.CalledProcessError):
        module.activate(candidate, 'b' * 40)
    assert config.read_bytes() == before[1]
    assert (root / 'venv').resolve() == baseline / 'venv'
    for name, service, dropin in (('web', module.web.WEB, module.web.DROPIN),
                                  ('analysis', module.ANALYSIS, module.ANALYSIS_DROPIN)):
        assert not (units / (service + '.d') / dropin).exists()
        assert not (root / (name + '-activation.json')).exists()
        assert not (root / (name + '-installed-manifest.json')).exists()
    assert len(lifecycle(commands)) == 4
    assert set(restarted) == {module.web.WEB, module.ANALYSIS}
    assert all(command[1] in {module.web.WEB, module.ANALYSIS} for command in lifecycle(commands))


def test_configuration_changed_after_preparation_is_rejected_before_lifecycle(installation):
    module, _, _, candidate, _, config, _, commands = installation
    config.write_text('{"different": true}')
    with pytest.raises(ValueError, match='Configuration differs'):
        module.activate(candidate, 'b' * 40)
    assert lifecycle(commands) == []


def test_supported_previous_web_only_release_can_be_followed_by_targeted_activation(installation):
    module, root, baseline, candidate, units, config, _, commands = installation
    directory = units / (module.web.WEB + '.d'); directory.mkdir()
    (directory / module.web.DROPIN).write_text(module.web.dropin_text(candidate))
    prior = {'schema': 1, 'release_id': candidate.name, 'web_revision': 'b' * 40,
             'producer_revision': 'a' * 40, 'config_sha256': module.digest(config),
             'manifest_sha256': module.digest(candidate / 'manifest.json'),
             'activated_utc': '2026-11-01T12:00:00+00:00'}
    (root / 'web-activation.json').write_text(json.dumps(prior))
    (root / 'web-installed-manifest.json').symlink_to(candidate / 'manifest.json')
    module.activate(candidate, 'b' * 40)
    assert len(lifecycle(commands)) == 2
    assert (root / 'venv').resolve() == baseline / 'venv'


@pytest.mark.parametrize('name', ['web', 'analysis'])
@pytest.mark.parametrize('fault', ['producer_revision', 'manifest_sha256', 'missing_pointer', 'extra_override'])
def test_previous_targeted_provenance_is_checked_before_mutation(installation, name, fault):
    module, root, _, candidate, units, _, _, commands = installation
    module.activate(candidate, 'b' * 40)
    commands.clear()
    receipt = root / (name + '-activation.json')
    if fault in {'producer_revision', 'manifest_sha256'}:
        value = json.loads(receipt.read_text()); value[fault] = 'f' * 40
        receipt.write_text(json.dumps(value))
    elif fault == 'missing_pointer':
        (root / (name + '-installed-manifest.json')).unlink()
    else:
        service = module.web.WEB if name == 'web' else module.ANALYSIS
        (units / (service + '.d') / 'unmanaged.conf').write_text('[Service]\nEnvironment=BAD=1\n')
    with pytest.raises(ValueError):
        module.activate(candidate, 'b' * 40)
    assert lifecycle(commands) == []
    assert not any(command[0] == 'daemon-reload' for command in commands)


def test_failure_restores_existing_web_and_analysis_receipts_and_overrides(installation, monkeypatch):
    module, root, _, candidate, units, _, _, commands = installation
    module.activate(candidate, 'b' * 40)
    before = file_snapshot(root), file_snapshot(units)
    original = module.systemctl
    failed = False
    def fail_once(*args):
        nonlocal failed
        result = original(*args)
        if args == ('restart', module.web.WEB) and not failed:
            failed = True
            raise subprocess.CalledProcessError(1, ['systemctl', *args])
        return result
    monkeypatch.setattr(module, 'systemctl', fail_once)
    with pytest.raises(subprocess.CalledProcessError):
        module.activate(candidate, 'b' * 40)
    # Activation checkpoints may accumulate, but installation provenance is exact.
    for name in ('web-activation.json', 'analysis-activation.json',
                 'web-installed-manifest.json', 'analysis-installed-manifest.json'):
        assert file_snapshot(root)[name] == before[0][name]
    assert file_snapshot(units) == before[1]


def trusted_backup_status():
    return {'state': 'verified', 'hostname': socket.gethostname(),
            'recovery_check': 'hashes+sqlite+enriched-records+analysis-offsets',
            'snapshot_id': 'a' * 16, 'manifest_sha256': 'b' * 64,
            'snapshot_boundary_utc': '2000-01-01T00:00:00+00:00',
            'verified_utc': '2000-01-02T00:00:00+00:00'}


@pytest.fixture
def backup_file(tmp_path, monkeypatch, module):
    config = tmp_path / 'config.json'; config.write_text('{}')
    receipt = tmp_path / 'backup-status.json'; receipt.write_text(json.dumps(trusted_backup_status()))
    monkeypatch.setattr(module, 'CONFIG', config)
    original_lstat = Path.lstat
    def root_owned(path, *args, **kwargs):
        result = original_lstat(path, *args, **kwargs)
        if path == receipt:
            values = list(result); values[4] = 0
            return os.stat_result(values)
        return result
    monkeypatch.setattr(Path, 'lstat', root_owned)
    return module, receipt


def test_verified_backup_receipt_has_no_one_hour_freshness_gate(backup_file):
    module, receipt = backup_file
    assert module.backup_receipt()['snapshot_id'] == trusted_backup_status()['snapshot_id']
    assert receipt.read_text() == json.dumps(trusted_backup_status())


@pytest.mark.parametrize('fault', ['writable', 'wrong_host', 'bad_hash', 'wrong_state', 'future', 'boundary_order', 'symlink'])
def test_untrusted_or_invalid_backup_receipt_is_rejected(backup_file, fault):
    module, receipt = backup_file
    value = trusted_backup_status()
    if fault == 'writable':
        receipt.chmod(0o666)
    elif fault == 'wrong_host':
        value['hostname'] = 'other-host'
    elif fault == 'bad_hash':
        value['manifest_sha256'] = 'bad'
    elif fault == 'wrong_state':
        value['state'] = 'not-verified'
    elif fault == 'future':
        value['verified_utc'] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    elif fault == 'boundary_order':
        value['snapshot_boundary_utc'] = '2000-01-03T00:00:00+00:00'
    elif fault == 'symlink':
        target = receipt.with_suffix('.target'); receipt.rename(target); receipt.symlink_to(target)
    if fault != 'symlink':
        receipt.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        module.backup_receipt()


def test_missing_logbook_is_recorded_without_creating_or_migrating_any_database(installation):
    module, root, _, candidate, _, _, data, _ = installation
    recording = data / 'capture.sqlite3'
    with sqlite3.connect(recording) as db:
        db.execute('CREATE TABLE preserved_capture (value TEXT)')
        db.execute("INSERT INTO preserved_capture VALUES ('synthetic evidence')")
        db.execute('PRAGMA user_version=23')
    original = recording.read_bytes()
    result = module.checkpoint_logbook()
    assert result['state'] == 'absent'
    assert not (data / 'logbook.sqlite3').exists()
    assert not (root / 'logbook-checkpoints').exists()
    module.activate(candidate, 'b' * 40)
    assert recording.read_bytes() == original
    assert not (data / 'logbook.sqlite3').exists()
    receipt = json.loads((root / 'analysis-activation.json').read_text())
    assert receipt['logbook_checkpoint']['state'] == 'absent'


@pytest.fixture
def checkpoint_process(installation, monkeypatch, tmp_path):
    """Execute the real worker as the test user while checking its Pi credential command."""
    module, _, _, _, _, _, data, _ = installation
    owner = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    monkeypatch.setattr(module.pwd, 'getpwnam', lambda name: owner if name == 'pendulum' else None)
    calls, parent_sqlite = [], []
    temporary_directory = module.tempfile.TemporaryDirectory
    def stage_directory(*args, dir=None, **kwargs):
        return temporary_directory(*args, dir=tmp_path if dir == '/var/tmp' else dir, **kwargs)
    monkeypatch.setattr(module.tempfile, 'TemporaryDirectory', stage_directory)
    original_connect, original_checkpoint = sqlite3.connect, module.checkpoint_logbook
    active = False
    def connect(database, *args, **kwargs):
        if active:
            parent_sqlite.append(str(database))
            assert str(data / 'logbook.sqlite3') not in str(database), 'Root must never open the live SQLite source'
        return original_connect(database, *args, **kwargs)
    def checkpoint():
        nonlocal active
        active = True
        try:
            return original_checkpoint()
        finally:
            active = False
    def run(command, **kwargs):
        assert command[:4] == ['runuser', '-u', 'pendulum', '--']
        assert command[5:7] == ['-I', '-c']
        assert command[7] == module.CHECKPOINT_SCRIPT
        assert int(command[-1]) == owner.pw_uid
        stage = Path(command[-2]).parent
        assert stage.stat().st_uid == owner.pw_uid
        assert stage.stat().st_mode & 0o077 == 0
        assert kwargs['check'] is True and kwargs['timeout'] == 35
        calls.append(command)
        # Tests do not require a local pendulum OS account. Everything after
        # runuser is the exact isolated stdlib worker used on the Pi.
        return REAL_SUBPROCESS_RUN([sys.executable, *command[5:]], **kwargs)
    monkeypatch.setattr(module.subprocess, 'run', run)
    monkeypatch.setattr(module.sqlite3, 'connect', connect)
    monkeypatch.setattr(module, 'checkpoint_logbook', checkpoint)
    return calls, parent_sqlite, owner


def test_online_logbook_checkpoint_includes_committed_wal_and_preserves_source(installation, checkpoint_process):
    module, root, _, _, _, _, data, _ = installation
    source = data / 'logbook.sqlite3'
    with closing(sqlite3.connect(source)) as writer:
        assert writer.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE observations (value TEXT)')
        writer.commit()
        writer.execute("INSERT INTO observations VALUES ('committed in the WAL')")
        writer.commit()
        assert Path(str(source) + '-wal').stat().st_size > 0
        original_main = source.read_bytes()
        result = module.checkpoint_logbook()
        target = Path(result['path'])
        assert target.parent == root / 'logbook-checkpoints'
        assert result['state'] == 'verified'
        assert result['sha256'] == module.digest(target)
        assert result['quick_check'] == 'ok'
        assert target.stat().st_mode & 0o077 == 0
        # The returned main file must stand alone; neither WAL bytes nor a
        # live SQLite connection may be needed to recover this checkpoint.
        standalone = data / 'restored-checkpoint.sqlite3'
        standalone.write_bytes(target.read_bytes())
        with closing(sqlite3.connect(standalone.as_uri() + '?immutable=1', uri=True)) as restored:
            assert restored.execute('PRAGMA quick_check').fetchone() == ('ok',)
            assert restored.execute('SELECT value FROM observations').fetchall() == [('committed in the WAL',)]
        assert source.read_bytes() == original_main
        assert writer.execute('SELECT value FROM observations').fetchall() == [('committed in the WAL',)]
    assert not Path(str(target) + '-wal').exists()
    calls, parent_sqlite, _ = checkpoint_process
    assert len(calls) == 1
    assert calls[0][-3] == str(source)
    assert parent_sqlite == [target.as_uri() + '?mode=ro&immutable=1']


def test_cold_wal_source_remains_writable_after_application_account_checkpoint(installation, checkpoint_process):
    module, _, _, _, _, config, data, _ = installation
    source = data / 'logbook.sqlite3'
    with closing(sqlite3.connect(source)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE observations (value TEXT)')
        db.execute("INSERT INTO observations VALUES ('before checkpoint')")
        db.commit()
    assert not Path(str(source) + '-wal').exists()
    assert not Path(str(source) + '-shm').exists()
    unrelated = data / 'preserved-capture.sqlite3'
    with closing(sqlite3.connect(unrelated)) as db:
        db.execute('CREATE TABLE evidence (value TEXT)')
        db.execute("INSERT INTO evidence VALUES ('preserved synthetic capture')")
        db.commit()
    original_capture, original_config = unrelated.read_bytes(), config.read_bytes()
    result = module.checkpoint_logbook()
    _, parent_sqlite, owner = checkpoint_process
    for suffix in ('-wal', '-shm'):
        sidecar = Path(str(source) + suffix)
        if sidecar.exists():
            assert sidecar.stat().st_uid == owner.pw_uid
    # Opening and writing as the application account must still work after the
    # cold WAL reader has finished; source sidecars may never become root-owned.
    with closing(sqlite3.connect(source)) as db:
        db.execute("INSERT INTO observations VALUES ('after checkpoint')")
        db.commit()
        assert db.execute('SELECT COUNT(*) FROM observations').fetchone() == (2,)
    checkpoint = Path(result['path'])
    assert checkpoint.lstat().st_uid == 0  # installation fixture models root ownership
    assert checkpoint.stat().st_mode & 0o077 == 0
    assert checkpoint.parent.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(checkpoint.as_uri() + '?immutable=1', uri=True)) as db:
        assert db.execute('SELECT value FROM observations').fetchall() == [('before checkpoint',)]
    assert parent_sqlite == [checkpoint.as_uri() + '?mode=ro&immutable=1']
    assert unrelated.read_bytes() == original_capture
    assert config.read_bytes() == original_config


def test_absent_logbook_skips_application_worker_and_sqlite_connections(installation, checkpoint_process):
    module, root, _, _, _, _, data, _ = installation
    calls, parent_sqlite, _ = checkpoint_process
    assert module.checkpoint_logbook()['state'] == 'absent'
    assert calls == parent_sqlite == []
    assert not (data / 'logbook.sqlite3').exists()
    assert not (root / 'logbook-checkpoints').exists()


def test_checkpoint_failure_aborts_before_any_service_change(installation, monkeypatch):
    module, _, _, candidate, _, _, _, commands = installation
    def unavailable():
        raise ValueError('Synthetic checkpoint failure')
    monkeypatch.setattr(module, 'checkpoint_logbook', unavailable)
    with pytest.raises(ValueError, match='checkpoint failure'):
        module.activate(candidate, 'b' * 40)
    assert lifecycle(commands) == []
    assert not any(command[0] == 'daemon-reload' for command in commands)


@pytest.mark.parametrize('fault', ['corrupt', 'symlink'])
def test_corrupt_or_symlink_logbook_is_not_checkpointed(installation, checkpoint_process, fault):
    module, root, _, _, _, _, data, _ = installation
    source = data / 'logbook.sqlite3'
    if fault == 'symlink':
        destination = data / 'unrelated.sqlite3'; destination.write_bytes(b'preserve')
        source.symlink_to(destination)
    else:
        source.write_bytes(b'not a SQLite database')
    with pytest.raises((ValueError, sqlite3.DatabaseError, subprocess.CalledProcessError)):
        module.checkpoint_logbook()
    assert not list((root / 'logbook-checkpoints').glob('*.sqlite3'))


def test_protected_service_identity_change_after_reload_rejects_and_rolls_back(installation, monkeypatch):
    module, root, baseline, candidate, units, _, _, commands = installation
    original = module.systemctl
    reloaded = False
    def changed(*args):
        nonlocal reloaded
        result = original(*args)
        if args == ('daemon-reload',):
            reloaded = True
        if reloaded and args[:2] == ('show', 'pendulum-acquire.service') and any('MainPID,' in arg for arg in args):
            return result.replace('MainPID=123', 'MainPID=999')
        return result
    monkeypatch.setattr(module, 'systemctl', changed)
    with pytest.raises(ValueError, match='Protected producer'):
        module.activate(candidate, 'b' * 40)
    assert (root / 'venv').resolve() == baseline / 'venv'
    assert all(command[1] in module.TARGETS for command in lifecycle(commands))
    assert not (units / (module.ANALYSIS + '.d') / module.ANALYSIS_DROPIN).exists()


@pytest.fixture
def capture_file(tmp_path, monkeypatch, module):
    runtime = tmp_path / 'runtime'; runtime.mkdir()
    config = tmp_path / 'config.json'; config.write_text(json.dumps({'runtime_dir': str(runtime)}))
    monkeypatch.setattr(module, 'CONFIG', config)
    path = runtime / 'status.json'
    status = {'updated_monotonic': module.time.monotonic(), 'boot_id': 'synthetic-boot',
              'source': 'serial', 'connected': True, 'ready': True, 'capture_stale': False,
              'latest': {'CPS': {'seq': 123}}, 'counters': {'accepted_CPS': 100},
              'logging': {'enabled': True, 'active': True, 'session': 'synthetic-session'}}
    path.write_text(json.dumps(status))
    return module, path, status


def test_capture_preflight_reads_health_without_mutating_runtime(capture_file):
    module, path, _ = capture_file
    before = path.read_bytes()
    observed = module.capture_snapshot()
    assert observed['pps_seq'] == 123
    assert observed['boot_id'] == 'synthetic-boot'
    assert observed['recording_session'] == 'synthetic-session'
    assert path.read_bytes() == before


@pytest.mark.parametrize('fault', ['stale', 'disconnected', 'not_ready', 'capture_stale',
                                   'source', 'recording_error', 'inactive', 'symlink', 'oversized'])
def test_capture_preflight_rejects_unhealthy_or_untrusted_status(capture_file, fault):
    module, path, status = capture_file
    if fault == 'stale':
        status['updated_monotonic'] -= 100
    elif fault == 'disconnected':
        status['connected'] = False
    elif fault == 'not_ready':
        status['ready'] = False
    elif fault == 'capture_stale':
        status['capture_stale'] = True
    elif fault == 'source':
        status['source'] = 'synthetic-other-source'
    elif fault == 'recording_error':
        status['logging']['error'] = 'Synthetic recording error'
    elif fault == 'inactive':
        status['logging']['active'] = False
    elif fault == 'symlink':
        other = path.with_suffix('.original'); path.rename(other); path.symlink_to(other)
    elif fault == 'oversized':
        path.write_bytes(b' ' * (1024 * 1024 + 1))
    if fault not in {'symlink', 'oversized'}:
        path.write_text(json.dumps(status))
    with pytest.raises(ValueError):
        module.capture_snapshot()


@pytest.mark.parametrize('before_seq,after_seq', [(123, 124), (0xffffffff, 0)])
def test_capture_progress_accepts_advancing_sequence_including_wrap(module, monkeypatch, before_seq, after_seq):
    monkeypatch.setattr(module, 'capture_snapshot', lambda: {'boot_id': 'same-boot', 'pps_seq': after_seq})
    assert module.capture_progress({'boot_id': 'same-boot', 'pps_seq': before_seq})['pps_seq'] == after_seq


@pytest.mark.parametrize('after,message', [
    ({'boot_id': 'other-boot', 'pps_seq': 124}, 'boot identity'),
    ({'boot_id': 'same-boot', 'pps_seq': 123}, 'did not advance'),
    ({'boot_id': 'same-boot', 'pps_seq': 100}, 'did not advance')])
def test_capture_progress_rejects_reboot_stationary_and_regressing_sequence(module, monkeypatch, after, message):
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(module, 'capture_snapshot', lambda: after)
    with pytest.raises(ValueError, match=message):
        module.capture_progress({'boot_id': 'same-boot', 'pps_seq': 123})


@pytest.fixture
def analysis_sources(tmp_path, module):
    old_root, new_root = tmp_path / 'old', tmp_path / 'new'
    analysis_name = 'lib/python3.11/site-packages/pendulum_pi/analysis.py'
    context_name = 'lib/python3.11/site-packages/pendulum_analysis/operator_context.py'
    source = 'import time\nimport sqlite3\ndef run_analysis():\n    app = Analysis(settings)\n    while not stop.is_set():\n        app.publish()\n'
    addition = '\n'.join('        ' + line if line else '' for line in module.OBSERVER.splitlines()) + '\n'
    candidate = ('from .logbook import observe_runtime\nfrom .results import saved_status\n' + source)
    candidate = candidate.replace('    while not stop.is_set():', '    next_logbook_observation = 0.0\n    while not stop.is_set():')
    candidate = candidate.replace('        app.publish()', addition + '        app.publish()')
    context = ('def load_operator_context(path):\n    return []\n'
               'def context_html(value):\n    return "old"\n'
               'def context_markdown(value):\n    return "old"\n'
               'def apply_operator_context(value):\n    return "old"\n')
    for root, text in ((old_root, source), (new_root, candidate)):
        path = root / 'venv' / analysis_name; path.parent.mkdir(parents=True); path.write_text(text)
        path = root / 'venv' / context_name; path.parent.mkdir(parents=True); path.write_text(context)
    inventory = {'environment': {analysis_name: entry(), context_name: entry()}}
    return module, old_root, new_root, inventory, new_root / 'venv' / analysis_name, new_root / 'venv' / context_name


def test_analysis_ast_allows_only_the_reviewed_observer_and_offline_context_formatting(analysis_sources):
    module, old, new, inventory, _, context = analysis_sources
    context.write_text(context.read_text().replace('return "old"', 'return "new"'))
    module.analysis_contract(old, new, inventory, inventory)



@pytest.mark.parametrize('observer_present', [False, True])
def test_analysis_ast_accepts_identical_analysis_and_offline_context_formatting(analysis_sources, observer_present):
    module, old, new, inventory, source, context = analysis_sources
    old_source = old / 'venv' / source.relative_to(new / 'venv')
    if observer_present:
        old_source.write_text(source.read_text())
    else:
        source.write_text(old_source.read_text())
    # Whitespace/comments are irrelevant to the permitted runtime AST equality.
    source.write_text('# unchanged analysis semantics\n' + source.read_text())
    context.write_text(context.read_text().replace('return "old"', 'return "new"'))
    module.analysis_contract(old, new, inventory, inventory)


@pytest.mark.parametrize('fault', ['live_loader', 'report_decorator', 'report_default'])
def test_identical_analysis_still_checks_live_context_and_import_time_hooks(analysis_sources, fault):
    module, old, new, inventory, source, context = analysis_sources
    old_source = old / 'venv' / source.relative_to(new / 'venv')
    old_source.write_text(source.read_text())
    if fault == 'live_loader':
        context.write_text(context.read_text().replace('return []', 'return ["changed"]'))
    elif fault == 'report_decorator':
        context.write_text(context.read_text().replace('def context_html(value):', '@dangerous()\ndef context_html(value):'))
    else:
        context.write_text(context.read_text().replace('def context_html(value):', 'def context_html(value=dangerous()):'))
    with pytest.raises(ValueError):
        module.analysis_contract(old, new, inventory, inventory)

@pytest.mark.parametrize('fault', ['producer_change', 'observer_interval', 'observer_call', 'live_context_loader',
                                  'initializer_placement', 'observer_placement', 'report_decorator', 'report_default'])
def test_analysis_ast_rejects_other_producer_or_live_context_changes(analysis_sources, fault):
    module, old, new, inventory, source, context = analysis_sources
    if fault == 'producer_change':
        source.write_text(source.read_text().replace('app.publish()', 'app.publish_changed()'))
    elif fault == 'observer_interval':
        source.write_text(source.read_text().replace('time.monotonic() + 5', 'time.monotonic() + 1'))
    elif fault == 'observer_call':
        source.write_text(source.read_text().replace('observe_runtime(app.settings.data_dir, saved_status(app.settings))',
                                                    'observe_runtime(app.settings.data_dir, saved_status(app.settings), extra=True)'))
    elif fault == 'live_context_loader':
        context.write_text(context.read_text().replace('return []', 'return ["changed runtime context"]'))
    elif fault == 'initializer_placement':
        source.write_text(source.read_text().replace('    app = Analysis(settings)\n    next_logbook_observation = 0.0',
                                                    '    next_logbook_observation = 0.0\n    app = Analysis(settings)'))
    elif fault == 'observer_placement':
        text = source.read_text()
        source.write_text(text.replace('        app.publish()\n', '').replace('    while not stop.is_set():\n',
                           '    while not stop.is_set():\n        app.publish()\n'))
    elif fault == 'report_decorator':
        context.write_text(context.read_text().replace('def context_html(value):', '@dangerous()\ndef context_html(value):'))
    else:
        context.write_text(context.read_text().replace('def context_html(value):', 'def context_html(value=dangerous()):'))
    with pytest.raises(ValueError):
        module.analysis_contract(old, new, inventory, inventory)


def test_rollback_continues_restoring_other_target_after_one_metadata_io_failure(installation, monkeypatch):
    module, root, baseline, first, units, _, _, commands = installation
    module.activate(first, 'b' * 40)
    previous_analysis_override = (units / (module.ANALYSIS + '.d') / module.ANALYSIS_DROPIN).read_bytes()
    second = first.parent / ('c' * 12 + '-20261110T140000Z-3')
    shutil.copytree(first, second)
    next_manifest = manifest(); next_manifest['source_revision'] = 'c' * 40
    (second / 'manifest.json').write_text(json.dumps(next_manifest))
    previous_verify = module.verify
    monkeypatch.setattr(module, 'verify', lambda path, revision=None:
                        next_manifest if path == second else previous_verify(path, revision))
    original_systemctl, original_atomic = module.systemctl, module.atomic_bytes
    recovering = False
    failed_io = False
    restored = []
    def fail_restart(*args):
        nonlocal recovering
        result = original_systemctl(*args)
        if args == ('restart', module.web.WEB) and not recovering:
            recovering = True
            raise subprocess.CalledProcessError(1, ['systemctl', *args])
        return result
    web_override = units / (module.web.WEB + '.d') / module.web.DROPIN
    def failed_restore(path, content, mode=0o644):
        nonlocal failed_io
        if recovering:
            restored.append(path)
            if path == web_override and not failed_io:
                failed_io = True
                raise OSError('Synthetic web override restore I/O failure')
        return original_atomic(path, content, mode)
    monkeypatch.setattr(module, 'systemctl', fail_restart)
    monkeypatch.setattr(module, 'atomic_bytes', failed_restore)
    commands.clear()
    with pytest.raises(RuntimeError, match='rollback|Rollback'):
        module.activate(second, 'c' * 40)
    assert failed_io
    assert root / 'analysis-activation.json' in restored
    assert (units / (module.ANALYSIS + '.d') / module.ANALYSIS_DROPIN).read_bytes() == previous_analysis_override
    assert set(command[1] for command in lifecycle(commands)) == set(module.TARGETS)
    assert len(lifecycle(commands)) == 4
    artifacts = list((root / 'logbook-rollbacks').glob('*/rollback.json'))
    assert artifacts
    assert (root / 'venv').resolve() == baseline / 'venv'


def component_recovery(policy='component', scopes=('logbook',)):
    return {'policy':policy, 'state':'satisfied', 'required_scopes':list(scopes),
            'receipts':[{'schema':'pendulum-component-backup.v1', 'scopes':list(scopes),
                         'snapshot_id':'d'*64}] if scopes else [],
            'checked_utc':'2026-11-10T15:00:00+00:00'}


@pytest.fixture
def worker_installation(installation, monkeypatch):
    module, root, baseline, candidate, units, *_ = installation
    for unit in (module.web.MOTION, module.web.RAW):
        for directory in (baseline / 'deployment', candidate / 'deployment', units):
            (directory / unit).write_text('synthetic unit\n')
    (root / 'raw-venv').symlink_to(baseline / 'venv')
    monkeypatch.setattr(module, 'worker_ready', lambda *args: None)
    original = module.systemctl
    def systemctl(*args):
        result = original(*args)
        if args[0] == 'show' and args[1] in module.WORKER_IMPORTS:
            override = module.paths_for(args[1])[0]
            if '--property=DropInPaths' in args and override.exists():
                return str(override)
        return result
    monkeypatch.setattr(module, 'systemctl', systemctl)
    return installation


@pytest.mark.parametrize('route,services', [
    ('motion', ('motion',)),
    ('analyze', ('analyze',)),
    ('oled', ('oled',)),
    ('web-motion-oled', ('web', 'motion', 'oled')),
    ('sensors-motion', ('sensors', 'motion')),
    ('web-sensors-motion', ('web', 'sensors', 'motion')),
    ('analysis-web-sensors-motion', ('analyze', 'web', 'sensors', 'motion')),
])
@pytest.mark.parametrize('check_only', [True, False])
def test_worker_activation_keeps_raw_and_unselected_services_running(worker_installation, route, services, check_only):
    module, root, baseline, candidate, units, _, _, commands = worker_installation
    recovery = lambda: component_recovery('none', ())
    module.activate(candidate, 'b' * 40, route=route, check_only=check_only, recovery_check=recovery)
    targets = tuple(f'pendulum-{service}.service' for service in services)
    assert lifecycle(commands) == ([] if check_only else [('restart', unit) for unit in targets])
    assert any(command[:2] == ('show', module.web.RAW) for command in commands)
    assert (root / 'raw-venv').resolve() == (root / 'venv').resolve() == baseline / 'venv'
    for service in targets:
        override, receipt, pointer = module.paths_for(service)
        if check_only:
            assert not any(path.exists() for path in (override, receipt, pointer))
        else:
            assert override.read_text() == module.dropin_text(candidate, service)
            assert pointer.resolve() == candidate / 'manifest.json'
            assert json.loads(receipt.read_text())['capture_progress']['after']['pps_seq'] == 101


def test_capture_proof_failure_restores_worker_release_without_restarting_raw(worker_installation, monkeypatch):
    module, root, baseline, candidate, units, _, _, commands = worker_installation
    deploy = lambda: module.activate(candidate, 'b' * 40, route='sensors-motion',
                                     recovery_check=lambda: component_recovery('none', ()))
    deploy()
    previous = file_snapshot(root), file_snapshot(units)
    commands.clear()
    def stalled(before):
        raise ValueError('Synthetic durable capture stalled')
    monkeypatch.setattr(module, 'capture_progress', stalled)
    with pytest.raises(ValueError, match='durable capture stalled'):
        deploy()
    actual = {key: value for key, value in file_snapshot(root).items()
              if not key.startswith('component-rollbacks/')}
    expected = {key: value for key, value in previous[0].items()
                if not key.startswith('component-rollbacks/')}
    assert (actual, file_snapshot(units)) == (expected, previous[1])
    assert lifecycle(commands) == [('restart', unit) for unit in (module.SENSORS, module.web.MOTION) * 2]
    assert (root / 'raw-venv').resolve() == baseline / 'venv'


@pytest.mark.parametrize('last_frame,ok', [(49, True), (39, False), (None, False)])
def test_oled_readiness_requires_a_frame_since_start(installation, monkeypatch, last_frame, ok):
    monkeypatch.syspath_prepend(str(DEPLOY))
    module, _, _, candidate, _, config, _, _ = installation
    runtime = config.parent / 'runtime'
    runtime.mkdir()
    (runtime / 'oled.json').write_text(json.dumps({
        'updated_monotonic': 50, 'last_good_monotonic': last_frame, 'ok': True, 'error': None,
    }))
    monkeypatch.setattr(module.web, 'loaded_release_command', lambda *args: None)
    monkeypatch.setattr(module, 'systemctl', lambda *args: '40000000')
    monkeypatch.setattr(module.time, 'monotonic', lambda: 51)
    if ok:
        module.worker_ready(module.OLED, candidate)
    else:
        with pytest.raises(ValueError, match='OLED did not publish fresh compatible status'):
            module.worker_ready(module.OLED, candidate)


def test_oled_readiness_failure_restores_only_the_display(worker_installation, monkeypatch):
    module, root, baseline, candidate, _, _, _, commands = worker_installation

    def no_frame(unit, release):
        assert (unit, release) == (module.OLED, candidate)
        raise ValueError('Synthetic OLED missed its first frame')

    monkeypatch.setattr(module, 'worker_ready', no_frame)
    with pytest.raises(ValueError, match='missed its first frame'):
        module.activate(candidate, 'b' * 40, route='oled',
                        recovery_check=lambda: component_recovery('none', ()))
    assert lifecycle(commands) == [('restart', module.OLED)] * 2
    assert (root / 'raw-venv').resolve() == baseline / 'venv'
    assert not any(path.exists() for path in module.paths_for(module.OLED))


@pytest.mark.parametrize('check_only', [False, True])
def test_none_recovery_policy_never_reads_legacy_receipt_or_checkpoints(installation, monkeypatch, check_only):
    module, root, baseline, candidate, units, config, data, commands = installation
    def forbidden():
        raise AssertionError('None policy must not use legacy receipt or local checkpoint')
    monkeypatch.setattr(module, 'backup_receipt', forbidden)
    monkeypatch.setattr(module, 'checkpoint_logbook', forbidden)
    before = file_snapshot(root), file_snapshot(units), file_snapshot(data), config.read_bytes()
    evidence = component_recovery('none', ())
    calls = []
    def check():
        calls.append(list(commands))
        return evidence.copy()
    module.activate(candidate, 'b'*40, check_only=check_only, recovery_check=check)
    assert len(calls) == (1 if check_only else 3)
    assert (root/'venv').resolve() == baseline/'venv'
    assert file_snapshot(data) == before[2] and config.read_bytes() == before[3]
    if check_only:
        assert (file_snapshot(root), file_snapshot(units)) == before[:2]
        assert lifecycle(commands) == []
    else:
        for name in ('analysis','web'):
            receipt = json.loads((root/(name+'-activation.json')).read_text())
            assert receipt['recovery'] == evidence
            assert 'recovery_receipt' not in receipt
        assert json.loads((root/'analysis-activation.json').read_text())['logbook_checkpoint']['state'] == 'not_required'


@pytest.mark.parametrize('check_only', [False, True])
@pytest.mark.parametrize('policy', ['component', 'full'])
def test_component_logbook_policy_rechecks_around_checkpoint_and_records_both_receipts(installation, monkeypatch, check_only, policy):
    module, root, baseline, candidate, units, config, data, commands = installation
    def legacy_forbidden():
        raise AssertionError('Component policy must not consult old full receipt')
    monkeypatch.setattr(module, 'backup_receipt', legacy_forbidden)
    evidence = component_recovery(policy, scopes=('logbook',) if policy == 'component' else ())
    events = []
    def check():
        assert lifecycle(commands) == []
        events.append('proof')
        return evidence.copy()
    def checkpoint():
        events.append('checkpoint')
        return {'state':'verified', 'path':'synthetic-checkpoint', 'sha256':'f'*64}
    monkeypatch.setattr(module, 'checkpoint_logbook', checkpoint)
    before = file_snapshot(root), file_snapshot(units), file_snapshot(data), config.read_bytes()
    module.activate(candidate, 'b'*40, check_only=check_only, recovery_check=check)
    assert events == (['proof'] if check_only else ['proof','proof','checkpoint','proof'])
    assert file_snapshot(data) == before[2] and config.read_bytes() == before[3]
    if check_only:
        assert (file_snapshot(root), file_snapshot(units)) == before[:2]
        assert lifecycle(commands) == []
    else:
        for name in ('analysis','web'):
            assert json.loads((root/(name+'-activation.json')).read_text())['recovery'] == evidence
        assert json.loads((root/'analysis-activation.json').read_text())['logbook_checkpoint']['state'] == 'verified'


@pytest.mark.parametrize('failed_call', [1, 2, 3])
def test_component_recovery_failure_before_cutover_preserves_data_and_does_not_restart(installation, monkeypatch, failed_call):
    module, root, baseline, candidate, units, config, data, commands = installation
    protected = data/'protected-synthetic-recording.jsonl'
    protected.write_text('{"synthetic":true}\n')
    before = file_snapshot(data), config.read_bytes(), file_snapshot(units)
    count = 0
    checkpoints = []
    def check():
        nonlocal count
        count += 1
        if count == failed_call:
            raise ValueError('Synthetic component receipt missing or stale')
        return component_recovery()
    def checkpoint():
        path = root/'preserved-synthetic-checkpoint.sqlite3'
        path.write_bytes(b'synthetic checkpoint bytes')
        checkpoints.append(path)
        return {'state':'verified', 'path':str(path), 'sha256':module.digest(path)}
    monkeypatch.setattr(module, 'checkpoint_logbook', checkpoint)
    with pytest.raises(ValueError, match='missing or stale'):
        module.activate(candidate, 'b'*40, recovery_check=check)
    assert count == failed_call
    assert len(checkpoints) == int(failed_call == 3)
    assert lifecycle(commands) == []
    assert not any(command[0] == 'daemon-reload' for command in commands)
    assert (file_snapshot(data), config.read_bytes(), file_snapshot(units)) == before
    assert (root/'venv').resolve() == baseline/'venv'
    for name in ('analysis','web'):
        assert not (root/(name+'-activation.json')).exists()
        assert not (root/(name+'-installed-manifest.json')).exists()
    if checkpoints:
        assert checkpoints[0].read_bytes() == b'synthetic checkpoint bytes'
        assert list((root/'logbook-rollbacks').glob('*/rollback.json'))


@pytest.mark.parametrize('check_only', [False, True])
def test_legacy_analysis_web_cli_routes_through_shared_component_gate(module, monkeypatch, check_only):
    calls = []
    release_id, revision = 'b'*12+'-20261110T150000Z-3', 'b'*40
    def forbidden(*args, **kwargs):
        raise AssertionError('Legacy CLI must delegate before direct activation, locking or filesystem access')
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    monkeypatch.setattr(module.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(module.sys, 'argv', ['activate-logbook.py','--activate',release_id,
                                           '--revision',revision] + (['--check'] if check_only else []))
    monkeypatch.setattr(module, 'dispatch_legacy', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(module, 'activate', forbidden)
    monkeypatch.setattr(module, 'validate_paths', forbidden)
    monkeypatch.setattr(module.fcntl, 'flock', forbidden)
    monkeypatch.setattr(module, 'Path', forbidden)
    monkeypatch.setattr(module, 'ROOT', object())
    module.main()
    assert calls == [(('analysis-web',release_id,revision), {'check_only':check_only})]


def test_analysis_and_web_receipts_store_latest_cutover_recovery_evidence(installation, monkeypatch):
    module, root, _, candidate, _, _, _, _ = installation
    evidence = []
    def check():
        result = component_recovery()
        count = len(evidence)+1
        result['checked_utc'] = f'2026-11-10T15:00:0{count}+00:00'
        result['receipts'][0]['snapshot_id'] = str(count)*64
        evidence.append(result)
        return result
    monkeypatch.setattr(module, 'checkpoint_logbook', lambda: {'state':'absent'})
    module.activate(candidate, 'b'*40, recovery_check=check)
    assert len(evidence) == 3
    for name in ('analysis','web'):
        receipt = json.loads((root/(name+'-activation.json')).read_text())
        assert receipt['recovery'] == evidence[-1]
        assert receipt['recovery']['receipts'][0]['snapshot_id'] == '3'*64


@pytest.mark.parametrize('fault', [False, True])
def test_publisher_pin_never_starts_or_stops_a_service(worker_installation, monkeypatch, fault):
    module, root, baseline, candidate, units, _, _, commands = worker_installation
    for unit in (module.PUBLISHER, module.publisher.TIMER):
        for directory in (baseline / 'deployment', candidate / 'deployment', units):
            (directory / unit).write_text('synthetic unit')
    events = []
    def verify(*args):
        events.append('verify')
        if fault:
            raise ValueError('timer changed')
    for name in ('preflight', 'wait_idle', 'publisher_contract'):
        monkeypatch.setattr(module.publisher, name, lambda *args, n=name: events.append(n))
    monkeypatch.setattr(module.publisher, 'verify', verify)
    def apply():
        module.activate(candidate, 'b' * 40, route='thingspeak',
                        recovery_check=lambda: component_recovery('none', ()))
    if fault:
        with pytest.raises(ValueError, match='timer changed'):
            apply()
    else:
        apply()
    assert events[:4] == ['publisher_contract', 'preflight', 'wait_idle', 'verify']
    assert not lifecycle(commands)
    assert all(path.exists() != fault for path in module.paths_for(module.PUBLISHER))


@pytest.mark.parametrize('fault', ['none', 'drain', 'precutover', 'status'])
def test_storage_activation_drains_only_storage_and_restores_on_failure(worker_installation, monkeypatch, fault):
    module, root, baseline, candidate, units, config, _, commands = worker_installation
    # Simulate the trusted system directory used by the real storage grant.
    monkeypatch.setattr(module.web, 'trusted_storage_path', lambda *a, **kw: 'trusted')
    def drain(release):
        commands.append(('drain', module.STORAGE))
        if fault == 'drain':
            raise ValueError('busy pass')
        if fault == 'precutover':
            config.write_text(config.read_text() + ' ')
    monkeypatch.setattr(module, 'drain_storage', drain)
    if fault == 'status':
        def blocked(*args):
            raise ValueError('blocked after start')
        monkeypatch.setattr(module, 'worker_ready', blocked)
    def apply():
        module.activate(candidate, 'b' * 40, route='storage',
                        recovery_check=lambda: component_recovery('full', ()))
    if fault == 'none':
        apply()
    else:
        with pytest.raises(ValueError, match='busy pass|metadata changed|blocked after start'):
            apply()
    expected = {'none': 1, 'drain': 0, 'precutover': 1, 'status': 2}[fault]
    assert lifecycle(commands) == [('start', module.STORAGE)] * expected
    assert all(path.exists() == (fault == 'none') for path in module.paths_for(module.STORAGE))
    assert [cmd[0] for cmd in commands if cmd[0] in {'drain', 'start'}] == (
        ['drain'] if fault == 'drain' else ['drain', 'start'] * expected)


@pytest.mark.parametrize('condition', ['ok', 'stale', 'blocked'])
def test_storage_readiness_needs_a_new_healthy_pass(installation, monkeypatch, condition):
    module, _, _, _, _, config, data, _ = installation
    config.write_text(json.dumps({'runtime_dir': data.name}))
    status = data / 'storage.json'
    status.write_text(json.dumps(dict(blocked=condition == 'blocked', errors=[], pending_segments=2)))
    if condition == 'stale':
        os.utime(status, (1, 1))
    monkeypatch.setattr(module, 'systemctl', lambda *args: '1000000')
    if condition == 'ok':
        module.storage_ready()
    else:
        with pytest.raises((ValueError, RuntimeError), match='blocked|fresh'):
            module.storage_ready()


def test_compatible_analysis_scheduling_still_checks_context(analysis_sources):
    from hashlib import sha256
    module, old, new, inventory, source, context = analysis_sources
    name = str(source.relative_to(new / 'venv'))
    def install(root, interval):
        current = copy.deepcopy(inventory)
        payload = f'RECONCILE_SECONDS = {interval}\n'.encode()
        (root / 'venv' / name).write_bytes(payload)
        item = {'size': len(payload), 'sha256': sha256(payload).hexdigest()}
        current['source'] = {'pi/pendulum_pi/analysis.py': item}
        current['environment'][name] = item
        return current
    before, after = install(old, 300), install(new, 240)
    module.analysis_contract(old, new, before, after)
    context.write_text(context.read_text().replace('return []', 'return [1]'))
    with pytest.raises(ValueError, match='Operator context'):
        module.analysis_contract(old, new, before, after)


@pytest.mark.parametrize('caught_up', [True, False])
def test_enrichment_handover_is_conditional_on_durable_receipts(worker_installation, monkeypatch, caught_up):
    module, root, baseline, candidate, units, config, _, commands = worker_installation
    calls = []
    def snapshot(path, *, acquire_restart):
        calls.append(('snapshot', path, acquire_restart))
        return {'cursor': 10}
    def progress(path, before, *, acquire_restart):
        assert before == {'cursor': 10}
        calls.append(('proof', path, acquire_restart))
        if not caught_up:
            raise ValueError('not caught up')
        return {'cursor': 15}
    monkeypatch.setitem(sys.modules, 'capture_continuity', SimpleNamespace(
        capture_snapshot=snapshot, capture_progress=progress))
    def apply():
        module.activate(candidate, 'b' * 40, route='acquire', capture_guard=True,
                        recovery_check=lambda: component_recovery('none', ()))
    if caught_up:
        apply()
    else:
        with pytest.raises(ValueError, match='not caught up'):
            apply()
    assert calls == [('snapshot', config, True), ('proof', config, True)]
    assert lifecycle(commands) == [('restart', module.ACQUIRE)] * (1 if caught_up else 2)
    assert all(path.exists() == caught_up for path in module.paths_for(module.ACQUIRE))


def test_enrichment_rejects_legacy_or_mixed_recording_changes(installation):
    module, _, _, candidate, _, _, _, commands = installation
    for route in ('acquire', 'acquire-sensors', 'acquire-motion'):
        with pytest.raises(ValueError, match='independent raw|Separate enrichment|provisioned'):
            module.activate(candidate, 'b' * 40, route=route, capture_guard=True, check_only=True)
    assert not lifecycle(commands)


@pytest.mark.parametrize('route', ['oled', 'sensors', 'motion', 'web-motion'])
def test_bus_cutover_checks_again_after_preflight(worker_installation, monkeypatch, route):
    module, _, _, candidate, _, _, _, commands = worker_installation
    calls = []
    def busy():
        calls.append(1)
        if len(calls) == 2:
            raise ValueError('recovery in progress')
    monkeypatch.setattr(module.bus_guard, 'check', busy)
    with pytest.raises(ValueError, match='recovery in progress'):
        module.activate(candidate, 'b' * 40, route=route, recovery_check=lambda: component_recovery('full', ()))
    assert len(calls) == 2
    assert not lifecycle(commands)


@pytest.mark.parametrize('receiver_only', [False, True])
def test_non_bus_update_does_not_require_bus_helper(worker_installation, monkeypatch, receiver_only):
    module, _, _, candidate, _, config, _, commands = worker_installation
    if receiver_only:
        settings = dict(json.loads(config.read_text()), sensors_enabled=False, motion_enabled=False, oled_enabled=False)
        config.write_text(json.dumps(settings))
        (candidate / 'config.json').write_bytes(config.read_bytes())
        (candidate / 'config-input.sha256').write_text(module.digest(config))
        systemctl = module.systemctl

        def check_unit(*args):
            if args == ('is-active', '--quiet', module.bus_guard.UNIT):
                pytest.fail('The recovery unit is disabled on this receiver')
            return systemctl(*args)

        monkeypatch.setattr(module, 'systemctl', check_unit)
    monkeypatch.setattr(module.bus_guard, 'check', lambda: pytest.fail('unrelated bus probe'))
    module.activate(candidate, 'b' * 40, route='web', recovery_check=lambda: component_recovery('none', ()))
    assert lifecycle(commands) == [('restart', module.WEB)]


def test_dedicated_motion_update_is_independent_of_bus_one(worker_installation, monkeypatch):
    module, _, _, candidate, _, config, _, commands = worker_installation
    config.write_text(json.dumps(dict(json.loads(config.read_text()), motion_bus=0)))
    (candidate / 'config.json').write_bytes(config.read_bytes())
    (candidate / 'config-input.sha256').write_text(module.digest(config))
    monkeypatch.setattr(module.bus_guard, 'check', lambda: pytest.fail('unrelated bus probe'))
    module.activate(candidate, 'b' * 40, route='motion', recovery_check=lambda: component_recovery('full', ()))
    assert lifecycle(commands) == [('restart', module.web.MOTION)]
