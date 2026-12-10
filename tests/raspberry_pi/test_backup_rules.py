"""Recovery gates reuse synthetic, locally verified archives without backup jobs."""
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tarfile
from types import SimpleNamespace

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
sys.path.insert(0, str(DEPLOY))
try:
    SPEC = importlib.util.spec_from_file_location('backup_rules_tests', DEPLOY / 'backup_rules.py')
    rules = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(rules)
finally:
    sys.path.remove(str(DEPLOY))
engine = rules.component_backup
NOW = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
HOST = 'synthetic-pi'


def requirement(policy='component', scopes=('logbook',)):
    return dict(schema=1, policy=policy, scopes=sorted(scopes),
                max_age_seconds=None if policy == 'none' else 3600, reasons=[])


def forbidden(*args, **kwargs):
    pytest.fail('Recovery check attempted a backup or unrelated file access')


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    # Resolve macOS /var aliases so the engine can enforce its no-symlink rule.
    root = tmp_path.resolve()
    data = root / 'data'
    data.mkdir()
    config = root / 'config.json'
    config.write_text(json.dumps({'data_dir': str(data)}))
    database = data / 'logbook.sqlite3'
    with sqlite3.connect(database) as db:
        for table in ('logbook_events', 'logbook_revisions', 'logbook_runtime'):
            db.execute('CREATE TABLE ' + table + ' (id INTEGER)')
    directory = root / 'component-backup-status'
    directory.mkdir()
    original = Path.lstat

    def root_owned(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path.parent == directory or path == root / 'backup-status.json':
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_size=info.st_size)
        return info

    monkeypatch.setattr(Path, 'lstat', root_owned)

    def create(scopes=('logbook',), *, boundary=NOW):
        archive = io.BytesIO()
        engine.capture(list(scopes), config_path=config, output=archive, hostname=HOST,
                       helper_revision='a' * 40, now=boundary)
        restored = root / ('restore-' + str(len(list(root.glob('restore-*')))))
        restored.mkdir()
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(restored, filter='data')
        value = engine.verify_restored(restored, list(scopes))
        value.update(state='verified', snapshot_id='b' * 64, verified_utc=NOW.isoformat())
        return value

    def write(value, scope=None):
        path = directory / ((scope or value['scopes'][0]) + '.json')
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    return SimpleNamespace(root=root, config=config, database=database, create=create, write=write,
                           directory=directory, original_lstat=original)


def check(evidence, req=None, **kwargs):
    return rules.check_recovery(req or requirement(), evidence.config, evidence.root,
                                now=NOW, hostname=HOST, **kwargs)


def full_receipt():
    return dict(state='verified', hostname=HOST, snapshot_id='b' * 64,
                manifest_sha256='c' * 64, snapshot_boundary_utc=NOW.isoformat(),
                verified_utc=NOW.isoformat(), recovery_check='hashes+sqlite+enriched-records+analysis-offsets')


def test_none_never_reads_receipts_or_configuration(monkeypatch):
    monkeypatch.setattr(Path, 'lstat', forbidden)
    monkeypatch.setattr(Path, 'read_text', forbidden)
    monkeypatch.setattr(rules, 'verify_backup_status', forbidden)
    assert rules.check_recovery(requirement('none', ()), now=NOW)['receipts'] == []


def test_fresh_scoped_receipt_is_reused_without_duplicate_capture(evidence, monkeypatch):
    evidence.write(evidence.create())
    monkeypatch.setattr(engine, 'capture', forbidden)
    monkeypatch.setattr(engine, 'publish_receipt', forbidden)
    for _ in range(2):
        result = check(evidence)
        assert result['state'] == 'satisfied'
        assert result['receipts'][0]['scopes'] == ['logbook']
    assert len(list(evidence.directory.iterdir())) == 1


def test_union_of_independent_scope_receipts(evidence):
    evidence.write(evidence.create(['configuration']))
    evidence.write(evidence.create(['logbook']))
    result = check(evidence, requirement(scopes=('configuration', 'logbook')))
    assert len(result['receipts']) == 2
    assert {scope for receipt in result['receipts'] for scope in receipt['scopes']} == {'configuration', 'logbook'}


def test_one_multi_scope_receipt_covers_union_once(evidence):
    evidence.write(evidence.create(['configuration', 'logbook']), 'configuration')
    assert len(check(evidence, requirement(scopes=('configuration', 'logbook')))['receipts']) == 1


def test_full_receipt_needs_explicit_verified_component_coverage(evidence):
    path = evidence.root / 'backup-status.json'
    status = full_receipt()
    path.write_text(json.dumps(status))
    path.chmod(0o600)
    with pytest.raises(ValueError, match='component recovery required'):
        check(evidence)
    status['component_coverage'] = evidence.create()
    path.write_text(json.dumps(status))
    result = check(evidence)
    assert result['receipts'][0]['type'] == 'full'


def test_scoped_receipt_cannot_satisfy_full_even_with_forged_check(evidence):
    value = evidence.create()
    value['recovery_check'] = full_receipt()['recovery_check']
    (evidence.root / 'backup-status.json').write_text(json.dumps(value))
    with pytest.raises(ValueError, match='component backup'):
        check(evidence, requirement('full', ()))


@pytest.mark.parametrize('age,accepted', [(3600, True), (3601, False)])
def test_age_uses_capture_boundary_not_recent_verification(evidence, age, accepted):
    evidence.write(evidence.create(boundary=NOW - timedelta(seconds=age)))
    if accepted:
        assert check(evidence)['state'] == 'satisfied'
    else:
        with pytest.raises(ValueError, match='stale'):
            check(evidence)


@pytest.mark.parametrize('change', ['config', 'source', 'host', 'registry', 'unverified'])
def test_receipts_remain_bound_to_current_sources_and_verified_contract(evidence, change):
    value = evidence.create()
    if change == 'config':
        evidence.config.write_text(evidence.config.read_text() + '\n')
    elif change == 'source':
        value['scope_inventory'][0]['source'] = str(evidence.root / 'other.sqlite3')
    elif change == 'host':
        value['hostname'] = 'other-pi'
    elif change == 'registry':
        value['registry_sha256'] = '0' * 64
    else:
        value['state'] = 'captured'
    evidence.write(value)
    with pytest.raises(ValueError, match='component recovery required'):
        check(evidence)


@pytest.mark.parametrize('change', ['nonroot', 'writable', 'symlink', 'oversized'])
def test_untrusted_receipt_files_are_rejected(evidence, monkeypatch, change):
    path = evidence.write(evidence.create())
    if change == 'nonroot':
        def unprivileged(path, *args, **kwargs):
            info = evidence.original_lstat(path, *args, **kwargs)
            if path.parent == evidence.directory:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=1234, st_size=info.st_size)
            return info
        monkeypatch.setattr(Path, 'lstat', unprivileged)
    elif change == 'writable':
        path.chmod(0o666)
    elif change == 'oversized':
        path.write_text(' ' * 65537)
    else:
        target = evidence.root / 'target.json'
        path.rename(target)
        path.symlink_to(target)
    with pytest.raises(ValueError, match='root-owned'):
        check(evidence)


def test_absent_logbook_proof_is_valid_only_while_source_stays_absent(evidence):
    evidence.database.unlink()
    value = evidence.create()
    assert value['scope_inventory'][0]['state'] == 'absent'
    evidence.write(value)
    assert check(evidence)['state'] == 'satisfied'
    evidence.database.write_bytes(b'new database')
    with pytest.raises(ValueError, match='now exists'):
        check(evidence)


def test_present_logbook_receipt_rejects_removed_or_symlink_source(evidence):
    evidence.write(evidence.create())
    target = evidence.root / 'moved.sqlite3'
    evidence.database.rename(target)
    with pytest.raises(ValueError, match='absent'):
        check(evidence)
    evidence.database.symlink_to(target)
    with pytest.raises(ValueError, match='symbolic links'):
        check(evidence)


def test_configuration_is_required_even_for_logbook_identity(evidence):
    evidence.write(evidence.create())
    evidence.config.unlink()
    with pytest.raises(ValueError, match='component recovery required'):
        check(evidence)


@pytest.mark.parametrize('req', [
    requirement('component', ()), requirement('full', ('logbook',)),
    requirement(scopes=('arbitrary',)), dict(requirement(), max_age_seconds=7200),
    dict(requirement(), scopes=['logbook', 'logbook']),
])
def test_malformed_requirements_fail_closed(req):
    with pytest.raises(ValueError):
        rules.check_recovery(req, now=NOW)


def test_full_and_component_proofs_can_jointly_cover_required_scopes(evidence):
    status = full_receipt()
    status['component_coverage'] = evidence.create(['configuration'])
    (evidence.root / 'backup-status.json').write_text(json.dumps(status))
    evidence.write(evidence.create(['logbook']))
    result = check(evidence, requirement(scopes=('configuration', 'logbook')))
    assert [(receipt['type'], receipt['scopes']) for receipt in result['receipts']] == [
        ('full', ['configuration']), ('component', ['logbook'])]


@pytest.mark.parametrize('change', ['host', 'boundary', 'config', 'source'])
def test_full_component_coverage_is_bound_to_snapshot_and_current_sources(evidence, change):
    status = full_receipt()
    coverage = evidence.create()
    if change == 'host':
        coverage['hostname'] = 'other-pi'
    elif change == 'boundary':
        coverage['snapshot_boundary_utc'] = (NOW - timedelta(seconds=1)).isoformat()
    elif change == 'config':
        coverage['source_config_sha256'] = '0' * 64
    else:
        coverage['scope_inventory'][0]['source'] = str(evidence.root / 'other.sqlite3')
    status['component_coverage'] = coverage
    (evidence.root / 'backup-status.json').write_text(json.dumps(status))
    with pytest.raises(ValueError, match='component recovery required'):
        check(evidence)


def test_full_policy_reuses_only_full_system_evidence(evidence):
    status = full_receipt()
    (evidence.root / 'backup-status.json').write_text(json.dumps(status))
    assert check(evidence, requirement('full', ()))['receipts'][0]['type'] == 'full'


def test_recovery_status_reports_missing_evidence_without_starting_work(evidence, monkeypatch):
    monkeypatch.setattr(engine, 'capture', forbidden)
    status = rules.recovery_status(requirement(), evidence.config, evidence.root, now=NOW, hostname=HOST)
    assert status['status'] == 'required'
    assert status['requirements'] == requirement()
