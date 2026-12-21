"""A prepared environment is rejected if installed bytes or its receipt change."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/release_manifest.py'
spec = importlib.util.spec_from_file_location('release_manifest', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def release(tmp_path, monkeypatch):
    root = tmp_path / 'release'
    for name in ('venv', 'deployment', 'wheels', 'source'):
        (root / name).mkdir(parents=True)
        (root / name / 'input').write_bytes(name.encode())
    (root / 'venv/python').symlink_to('/usr/bin/python3')
    distribution = SimpleNamespace(metadata={'Name': 'synthetic-runtime'}, version='1.2', requires=['synthetic-dep>=1'])
    monkeypatch.setattr(module.importlib.metadata, 'distributions', lambda: [distribution])
    module.create(root, 'a' * 40, root / 'source')
    return root


def test_manifest_records_source_dependency_and_installed_bytes(release):
    manifest = module.verify(release, 'a' * 40)
    assert manifest['source']['input']['size'] == 6
    assert manifest['dependencies'] == [{'name': 'synthetic-runtime', 'requires': ['synthetic-dep>=1'], 'version': '1.2'}]
    assert manifest['environment']['python'] == {'symlink': '/usr/bin/python3'}
    assert (release / 'requirements-installed.txt').read_text() == 'synthetic-runtime==1.2\n'


@pytest.mark.parametrize('section', ['venv', 'deployment', 'wheels'])
@pytest.mark.parametrize('change', ['edit', 'remove', 'add'])
def test_missing_added_or_changed_release_file_is_rejected(release, section, change):
    target = release / section / 'input'
    if change == 'edit': target.write_bytes(b'changed')
    elif change == 'remove': target.unlink()
    else: (release / section / 'extra').write_bytes(b'extra')
    with pytest.raises(ValueError, match='differs'):
        module.verify(release)


def test_changed_interpreter_symlink_and_revision_are_rejected(release):
    with pytest.raises(ValueError, match='selected source'):
        module.verify(release, 'b' * 40)
    (release / 'venv/python').unlink()
    (release / 'venv/python').symlink_to('/another/python3')
    with pytest.raises(ValueError, match='environment'):
        module.verify(release)


def test_untracked_bytecode_does_not_invalidate_release(release):
    (release / 'venv/__pycache__').mkdir()
    (release / 'venv/__pycache__/compiled.pyc').write_bytes(b'generated')
    module.verify(release)


@pytest.fixture
def receipt(tmp_path, monkeypatch):
    now = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
    status = {'state': 'verified', 'hostname': 'synthetic-pi', 'snapshot_id': 'synthetic',
              'manifest_sha256': 'a' * 64, 'snapshot_boundary_utc': now.isoformat(),
              'verified_utc': now.isoformat(),
              'recovery_check': 'hashes+sqlite+enriched-records+analysis-offsets'}
    path = tmp_path / 'receipt.json'
    path.write_text(json.dumps(status)); path.chmod(0o600)
    original = module.Path.lstat
    def root_owned(p, *args, **kwargs):
        info = original(p, *args, **kwargs)
        return SimpleNamespace(st_mode=info.st_mode, st_uid=0) if p == path else info
    monkeypatch.setattr(module.Path, 'lstat', root_owned)
    return path, status, now


def test_backup_gate_accepts_fresh_verified_same_host(receipt):
    path, _, now = receipt
    assert module.verify_backup_status(path, now=now, hostname='synthetic-pi')['state'] == 'verified'


@pytest.mark.parametrize('field,value', [('state', 'copied'), ('hostname', 'other-pi'),
                                        ('recovery_check', 'hashes'), ('manifest_sha256', '')])
def test_backup_gate_rejects_incomplete_or_wrong_host_receipt(receipt, field, value):
    path, status, now = receipt
    status[field] = value; path.write_text(json.dumps(status))
    with pytest.raises(ValueError):
        module.verify_backup_status(path, now=now, hostname='synthetic-pi')


@pytest.mark.parametrize('token', ['a0' * 16, None, 'A0' * 16, 'a0' * 15, 123])
def test_backup_gate_validates_optional_retirement_batch_token(receipt, token):
    path, status, now = receipt
    status['replay_retirement_token'] = token
    path.write_text(json.dumps(status))
    if token == 'a0' * 16:
        assert module.verify_backup_status(path, now=now, hostname='synthetic-pi')['replay_retirement_token'] == token
    else:
        with pytest.raises(ValueError, match='replay retirement token'):
            module.verify_backup_status(path, now=now, hostname='synthetic-pi')


def test_backup_gate_rejects_stale_and_writable_receipts(receipt):
    path, _, now = receipt
    with pytest.raises(ValueError, match='stale'):
        module.verify_backup_status(path, now=now + timedelta(hours=2), hostname='synthetic-pi')
    path.chmod(0o666)
    with pytest.raises(ValueError, match='root-owned'):
        module.verify_backup_status(path, now=now, hostname='synthetic-pi')


def test_recent_verification_cannot_refresh_a_stale_snapshot_boundary(receipt):
    path, status, now = receipt
    status['snapshot_boundary_utc'] = (now - timedelta(hours=2)).isoformat()
    status['verified_utc'] = now.isoformat()
    path.write_text(json.dumps(status))
    with pytest.raises(ValueError, match='snapshot boundary is stale'):
        module.verify_backup_status(path, now=now, hostname='synthetic-pi')


def distribution(name, version):
    return SimpleNamespace(metadata={'Name': name}, version=version)


def test_baseline_constraints_normalize_sort_and_exclude_application_build_tools():
    installed = [distribution('Flask', '3.1.2'), distribution('Adafruit_CircuitPython.SHT4x', '1.0.28'),
                 distribution('numpy', '2.2.0'), distribution('Pillow', '12.0.0'),
                 distribution('Pendulum_Pi', '0.1.0'), distribution('pendulum-analysis', '0.1.0'),
                 distribution('pendulum-air-density', '0.1.0'), distribution('pendulum-runtime-support', '0.1.0'),
                 distribution('pip', '25.0'),
                 distribution('setuptools', '80.0'), distribution('wheel', '0.45')]
    assert module.baseline_constraints(installed) == (
        'adafruit-circuitpython-sht4x==1.0.28\nflask==3.1.2\nnumpy==2.2.0\npillow==12.0.0\n')


@pytest.mark.parametrize('name,version', [('flask\n--index-url', '3.1'), ('-r/secret', '1'),
                                        ('driver @ https://example.com/x', '1'),
                                        ('driver', 'https://example.com/x'), ('driver', '1\n--extra-index-url=x'),
                                        ('driver', '1;python_version>"3"')])
def test_baseline_constraints_reject_requirement_or_url_injection(name, version):
    with pytest.raises(ValueError, match='invalid'):
        module.baseline_constraints([distribution(name, version)])


def test_baseline_constraints_reject_conflicting_normalized_distributions():
    with pytest.raises(ValueError, match='Conflicting'):
        module.baseline_constraints([distribution('A_B', '1'), distribution('a-b', '2')])


def test_baseline_constraints_accept_pep440_epoch_prerelease_and_local_versions():
    assert module.baseline_constraints([distribution('driver', '1!2.0rc1.post2+pi.1')]) == 'driver==1!2.0rc1.post2+pi.1\n'


@pytest.mark.parametrize("extra", [
    {"schema": "pendulum-component-backup.v1"}, {"scopes": ["logbook"]},
])
def test_component_receipt_cannot_forge_full_recovery_proof(receipt, extra):
    path, status, now = receipt
    status.update(extra)
    # The full recovery-check label is deliberately preserved: scope/schema wins.
    path.write_text(json.dumps(status))
    with pytest.raises(ValueError, match="component backup"):
        module.verify_backup_status(path, now=now, hostname="synthetic-pi")
