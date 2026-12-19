"""Synthetic scoped backups preserve WAL data and cannot become full receipts."""
from contextlib import nullcontext
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tarfile
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/component_backup.py'
spec = importlib.util.spec_from_file_location('component_backup_engine_test', SCRIPT)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


@pytest.fixture
def context(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'data_dir': str(data)}))
    return tmp_path, data, config


def database(data, *, version=1, extra=None):
    db = sqlite3.connect(data / 'logbook.sqlite3')
    db.execute('PRAGMA journal_mode=WAL')
    for table in ('logbook_events', 'logbook_revisions', 'logbook_runtime', 'logbook_service_state'):
        db.execute(f'CREATE TABLE {table} (id TEXT)')
    if extra:
        db.execute(f'CREATE TABLE {extra} (id TEXT)')
    db.execute(f'PRAGMA user_version={version}')
    db.execute("INSERT INTO logbook_events VALUES ('synthetic-event')")
    db.commit()
    return db


def capture(context, scopes=('configuration', 'logbook')):
    root, data, config = context
    output = io.BytesIO()
    engine.capture(list(scopes), config_path=config, output=output, helper_revision='a' * 40)
    restored = root / 'restored'
    restored.mkdir()
    output.seek(0)
    with tarfile.open(fileobj=output) as archive:
        archive.extractall(restored, filter='data')
    return restored


def receipt(restored):
    result = engine.verify_restored(restored)
    result.update(state='verified', snapshot_id='a' * 64, verified_utc=engine._timestamp())
    return result


def test_online_snapshot_preserves_wal_and_source_ownership(context):
    root, data, config = context
    with database(data) as writer:
        sidecars = [data / ('logbook.sqlite3' + suffix) for suffix in ('-wal', '-shm')]
        before = [(p.stat().st_uid, p.stat().st_gid) for p in sidecars]
        restored = capture(context)
        assert before == [(p.stat().st_uid, p.stat().st_gid) for p in sidecars]
        with sqlite3.connect((restored / 'artifacts/logbook.sqlite3').as_uri() + '?mode=ro&immutable=1', uri=True) as saved:
            assert saved.execute('SELECT id FROM logbook_events').fetchall() == [('synthetic-event',)]
    result = receipt(restored)
    assert engine.validate_receipt(result, config_path=config) == result
    assert result['recovery_check'] == 'hashes+sqlite+component-scopes'


@pytest.mark.parametrize('extra,version', [('analysis_offsets', 1), (None, 99), ('unregistered_table', 1)])
def test_rejects_uncovered_dependencies_and_unknown_schemas(context, extra, version):
    db = database(context[1], version=version, extra=extra)
    try:
        with pytest.raises(ValueError, match='dependencies|schema'):
            capture(context)
    finally:
        db.close()


@pytest.mark.parametrize('change', ['tamper', 'extra', 'symlink', 'unknown-version'])
def test_restored_artifacts_fail_closed(context, change):
    db = database(context[1])
    try:
        restored = capture(context)
    finally:
        db.close()
    path = restored / 'artifacts/logbook.sqlite3'
    if change == 'tamper':
        path.write_bytes(b'corrupted')
    elif change == 'extra':
        (restored / 'extra.txt').write_text('not inventoried')
    elif change == 'symlink':
        path.unlink()
        path.symlink_to(context[2])
    else:
        metadata = json.loads((restored / engine.MANIFEST).read_text())
        next(row for row in metadata['scope_inventory'] if row['scope'] == 'logbook')['sqlite_user_version'] = 99
        (restored / engine.MANIFEST).write_text(json.dumps(metadata))
    with pytest.raises(ValueError):
        engine.verify_restored(restored)


def test_absence_recorded_and_first_appearance_invalidates_receipt(context):
    restored = capture(context)
    result = receipt(restored)
    row = next(row for row in result['scope_inventory'] if row['scope'] == 'logbook')
    assert row['state'] == 'absent'
    assert 'path' not in row
    engine.validate_receipt(result, config_path=context[2])
    db = database(context[1])
    try:
        with pytest.raises(ValueError, match='now exists'):
            engine.validate_receipt(result, config_path=context[2])
    finally:
        db.close()


def test_present_source_disappearance_invalidates_receipt(context):
    db = database(context[1])
    restored = capture(context)
    db.close()
    result = receipt(restored)
    (context[1] / 'logbook.sqlite3').unlink()
    with pytest.raises(ValueError, match='is absent'):
        engine.validate_receipt(result, config_path=context[2])


def test_missing_required_configuration_fails(context):
    context[2].unlink()
    with pytest.raises(FileNotFoundError):
        capture(context)


def test_configuration_artifact_is_bound_to_the_captured_identity(context, monkeypatch):
    original = engine._read_regular
    reads = 0
    def changing_config(path):
        nonlocal reads
        raw = original(path)
        if path == context[2]:
            reads += 1
            if reads == 2:
                return json.dumps({'data_dir': str(context[1]), 'changed': True}).encode()
        return raw
    monkeypatch.setattr(engine, '_read_regular', changing_config)
    with pytest.raises(ValueError, match='artifact differs'):
        capture(context, scopes=('configuration',))


def test_restored_configuration_cannot_claim_a_different_source_identity(context):
    restored = capture(context, scopes=('configuration',))
    metadata_path = restored / engine.MANIFEST
    metadata = json.loads(metadata_path.read_text())
    metadata['source_config_sha256'] = 'f' * 64
    metadata_path.write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match='artifact differs'):
        engine.verify_restored(restored)


@pytest.mark.parametrize('change', ['version', 'tables', 'dependencies'])
def test_receipt_schema_attestation_is_checked_without_artifact(context, change):
    db = database(context[1])
    try:
        result = receipt(capture(context))
    finally:
        db.close()
    row = next(row for row in result['scope_inventory'] if row['scope'] == 'logbook')
    if change == 'version':
        row['sqlite_user_version'] = 99
    elif change == 'tables':
        row['tables'] = []
    else:
        row['tables'].append('analysis_offsets')
    with pytest.raises(ValueError, match='schema'):
        engine.validate_receipt(result, config_path=context[2])


def test_publication_accepts_application_owned_parent_but_keeps_separate_root_receipt(context, monkeypatch):
    root, data, config = context
    result = receipt(capture(context))
    state = root / 'state'
    state.mkdir(mode=0o750)
    full = state / 'backup-status.json'
    full.write_text('preserved full receipt')
    chowns = []
    monkeypatch.setattr(engine.grp, 'getgrnam', lambda name: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(engine.os, 'chown', lambda *args: chowns.append(args))
    monkeypatch.setattr(engine.os, 'fchown', lambda *args: chowns.append(args))
    original_stat = Path.stat
    def simulated_ownership(path, *args, **kwargs):
        value = original_stat(path, *args, **kwargs)
        if path == state or path == state / 'component-backup-status':
            fields = list(value)
            fields[4] = 999 if path == state else 0
            return os.stat_result(fields)
        return value
    monkeypatch.setattr(Path, 'stat', simulated_ownership)
    engine.publish_receipt(result, state_root=state, config_path=config)
    assert full.read_text() == 'preserved full receipt'
    for scope in result['scopes']:
        path = state / 'component-backup-status' / (scope + '.json')
        assert json.loads(path.read_text()) == result
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert chowns and all(call[1:] == (0, 123) for call in chowns)


@pytest.fixture
def fixed_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(engine.sys, 'platform', 'linux')
    monkeypatch.setattr(engine.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(engine.os, 'umask', lambda mode: 0o022)
    monkeypatch.setattr(engine, '_module', lambda *args: SimpleNamespace(snapshot_admission=nullcontext))
    monkeypatch.setattr(engine, 'capture', lambda scopes: calls.append(('capture', scopes)))
    monkeypatch.setattr(engine, 'publish_receipt', lambda value: calls.append(('receipt', value)))
    def stdin(value):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        monkeypatch.setattr(engine.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw)))
    return calls, stdin


def test_fixed_stream_endpoint_accepts_only_scope_request(fixed_endpoint):
    calls, stdin = fixed_endpoint
    stdin({'scopes': ['logbook', 'configuration']})
    engine.main(['stream'])
    assert calls == [('capture', ['logbook', 'configuration'])]


@pytest.mark.parametrize('payload', [
    {'scopes': ['logbook'], 'path': '/arbitrary/source'},
    {'scopes': ['logbook'], 'config_path': '/arbitrary/config'},
    {'scopes': ['logbook'], 'output': '/arbitrary/destination'},
    {'scopes': ['logbook'], 'options': ['--unsafe']},
    ['logbook'],
])
def test_fixed_stream_endpoint_rejects_arbitrary_request_fields(fixed_endpoint, payload):
    calls, stdin = fixed_endpoint
    stdin(payload)
    with pytest.raises(ValueError):
        engine.main(['stream'])
    assert calls == []


def test_fixed_endpoint_rejects_oversized_input_before_capture(fixed_endpoint):
    calls, stdin = fixed_endpoint
    stdin(b' ' * 65537)
    with pytest.raises(ValueError, match='too large'):
        engine.main(['stream'])
    assert calls == []


@pytest.mark.parametrize('arguments', [
    ['stream', '--path', '/arbitrary/source'],
    ['stream', '/arbitrary/source'],
    ['receipt', '--config', '/arbitrary/config'],
])
def test_fixed_endpoint_rejects_extra_command_arguments(fixed_endpoint, arguments):
    calls, stdin = fixed_endpoint
    stdin({'scopes': ['logbook']})
    with pytest.raises(SystemExit):
        engine.main(arguments)
    assert calls == []


@pytest.mark.parametrize('uid,platform', [(501, 'linux'), (0, 'darwin')])
def test_fixed_endpoint_requires_linux_administrator(fixed_endpoint, monkeypatch, uid, platform):
    calls, stdin = fixed_endpoint
    stdin({'scopes': ['logbook']})
    monkeypatch.setattr(engine.os, 'geteuid', lambda: uid)
    monkeypatch.setattr(engine.sys, 'platform', platform)
    with pytest.raises(SystemExit, match='administrator on Linux'):
        engine.main(['stream'])
    assert calls == []


def test_fixed_receipt_endpoint_dispatches_to_validating_publisher(fixed_endpoint):
    calls, stdin = fixed_endpoint
    value = {'schema': engine.SCHEMA, 'state': 'verified', 'scopes': ['logbook']}
    stdin(value)
    engine.main(['receipt'])
    assert calls == [('receipt', value)]


def test_fixed_receipt_endpoint_propagates_publisher_rejection(fixed_endpoint, monkeypatch):
    calls, stdin = fixed_endpoint
    stdin({'state': 'unverified'})
    def reject(value):
        raise ValueError('Receipt validation rejected')
    monkeypatch.setattr(engine, 'publish_receipt', reject)
    with pytest.raises(ValueError, match='validation rejected'):
        engine.main(['receipt'])
    assert calls == []
