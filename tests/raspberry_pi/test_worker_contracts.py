"""Check selective worker boundaries against synthetic installations of the real sources."""
import hashlib
from pathlib import Path

import pytest


PI = Path(__file__).resolve().parents[2] / 'Raspberry.Pi'


@pytest.fixture
def contracts(monkeypatch):
    monkeypatch.syspath_prepend(str(PI / 'deploy'))
    import worker_contracts
    return worker_contracts


def installed(root, files):
    manifest = {'source': {}, 'environment': {}}
    for name, text in files.items():
        key = 'lib/python3.11/site-packages/pendulum_pi/' + name
        path = root / 'venv' / key
        path.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode()
        path.write_bytes(data)
        entry = {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
        manifest['environment'][key] = entry
        manifest['source']['pi/pendulum_pi/' + name] = entry
    return manifest


def releases(tmp_path, edits):
    before, after = {}, {}
    for module, (original, replacement) in edits.items():
        before[module] = (PI / 'pendulum_pi' / module).read_text()
        assert original in before[module]
        after[module] = before[module].replace(original, replacement, 1)
    old, new = tmp_path / 'old', tmp_path / 'candidate'
    return old, new, installed(old, before), installed(new, after)


@pytest.mark.parametrize('contract,module,previous,updated', [
    ('storage', 'storage.py', 'RECONCILE_SECONDS = 30 * 60', 'RECONCILE_SECONDS = 900'),
    ('storage', 'storage.py', 'not 0 <= age < 10', 'not 0 <= age < 8'),
    ('analysis', 'analysis.py', 'RECONCILE_SECONDS = 300', 'RECONCILE_SECONDS = 4 * 60'),
    ('analysis', 'analysis.py', 'stamp = (marker.st_ino,', 'stamp = (marker.st_size, marker.st_ino,'),
    ('analysis', 'analysis.py', 'count >= 128 else 1', 'count >= 128 else .75'),
    ('acquire', 'gps_health.py', "sky.get('nSat'), 128", "sky.get('nSat'), 200"),
    ('acquire', 'service.py', 'if isinstance(timestamp, (int, float))', 'if type(timestamp) in (int, float)'),
])
def test_worker_implementation_can_advance_and_roll_back(contracts, tmp_path, contract, module, previous, updated):
    old, new, baseline, candidate = releases(tmp_path, {module: (previous, updated)})
    check = getattr(contracts, contract + '_contract')
    check(old, new, baseline, candidate)
    check(new, old, candidate, baseline)


@pytest.mark.parametrize('contract,module,previous,updated', [
    ('storage', 'storage.py', 'RECONCILE_SECONDS = 30 * 60', 'RECONCILE_SECONDS = 0'),
    ('storage', 'storage.py', 'RECONCILE_SECONDS = 30 * 60', 'RECONCILE_SECONDS = 31 * 60'),
    ('storage', 'storage.py', 'REPLAY_AUDIT_SECONDS = 6', 'REPLAY_AUDIT_SECONDS = 2'),
    ('storage', 'storage.py', "'.storage.lock'", "'.other.lock'"),
    ('storage', 'storage.py', "'catalogue.json'", "'different.json'"),
    ('storage', 'storage.py', '_regular(original).unlink()', 'original.unlink()'),
    ('storage', 'storage.py', '_live_inputs(settings, receipt):', '_live_inputs(settings, receipt=None):'),
    ('storage', 'storage.py', 'backup = _fingerprint(receipt)', 'backup = receipt.unlink()'),
    ('analysis', 'analysis.py', 'RECONCILE_SECONDS = 300', 'RECONCILE_SECONDS = int("180")'),
    ('analysis', 'analysis.py', 'count >= 128 else 1', 'count >= 128 else 0'),
    ('analysis', 'analysis.py', 'count >= 128 else 1', 'count >= 64 else 1'),
    ('analysis', 'analysis.py', 'STATE_VERSION = (1,', 'STATE_VERSION = (2,'),
    ('analysis', 'analysis.py', 'PRAGMA synchronous=FULL', 'PRAGMA synchronous=OFF'),
    ('analysis', 'analysis.py', 'self._offset(path) < limit', 'self._offset(path) <= limit'),
    ('analysis', 'analysis.py', 'def step(self, max_records=128)', 'def step(self, max_records=256)'),
    ('analysis', 'analysis.py', 'stamp = None', 'self.connection.commit()'),
    ('acquire', 'gps_health.py', 'import socket', 'import socket, os'),
    ('acquire', 'gps_health.py', '127.0.0.1', '192.0.2.1'),
    ('acquire', 'gps_health.py', 'fix_mode=mode', 'fix=mode'),
    ('acquire', 'gps_health.py', 'def _age(value, epoch):', 'def _age(value, epoch=0):'),
    ('acquire', 'service.py', 'receipt_boot=receipt_boot', 'receipt_boot=None'),
    ('acquire', 'service.py', 'self.commands.observe(record, event)', 'pass'),
    ('acquire', 'service.py', 'self.reader.position >=', 'self.reader.position >'),
    ('acquire', 'service.py', 'self.recorder.raw(event.raw,', 'self.recorder.raw(None,'),
    ('acquire', 'service.py', 'fresh=bool(fresh)', 'valid=bool(fresh)'),
])
def test_boundary_or_interface_changes_need_full_release(contracts, tmp_path, contract, module, previous, updated):
    check = getattr(contracts, contract + '_contract')
    with pytest.raises(ValueError):
        check(*releases(tmp_path, {module: (previous, updated)}))


def test_gps_edit_cannot_hide_recording_change(contracts, tmp_path):
    args = releases(tmp_path, {
        'gps_health.py': ("sky.get('nSat'), 128", "sky.get('nSat'), 200"),
        'service.py': ('self.consume(event)', 'pass'),
    })
    with pytest.raises(ValueError, match='service.py'):
        contracts.acquire_contract(*args)


@pytest.mark.parametrize('which', [0, 1])
def test_comparison_requires_installed_bytes_on_both_sides(contracts, tmp_path, which):
    args = releases(tmp_path, {'analysis.py': ('RECONCILE_SECONDS = 300', 'RECONCILE_SECONDS = 240')})
    next(args[which].rglob('analysis.py')).write_text('# unverified edit')
    with pytest.raises(ValueError, match='canonical source'):
        contracts.analysis_contract(*args)
