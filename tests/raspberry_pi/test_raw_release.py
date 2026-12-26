"""Check independent raw capture provenance and restart decisions."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from installer_fixtures import DEPLOY


@pytest.fixture
def raw_release(monkeypatch):
    monkeypatch.syspath_prepend(str(DEPLOY))
    import raw_release
    return raw_release


@pytest.fixture
def pinned_raw(tmp_path, raw_release, monkeypatch):
    import release_manifest

    monkeypatch.setattr(release_manifest.importlib.metadata, 'distributions', lambda: [
        SimpleNamespace(metadata={'Name': 'pyserial'}, version='3.5', requires=[])])
    root = tmp_path / 'pendulum'
    release = root / 'releases/synthetic'
    staged = tmp_path / 'stage'
    installed_unit = tmp_path / 'units' / raw_release.RAW_UNIT

    def file(path, contents):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    for module in raw_release.RAW_MODULES:
        for directory in (release / 'venv/lib/python3.11/site-packages', staged / 'pi'):
            file(directory / module, 'synthetic ' + module)
    file(release / 'venv/lib/python3.11/site-packages/serial/__init__.py', 'synthetic pyserial')
    file(release / 'venv/bin/python', 'synthetic Python')
    file(release / 'deployment' / raw_release.RAW_UNIT, 'synthetic raw unit')
    file(installed_unit, 'synthetic raw unit')
    (root / 'raw-venv').symlink_to(release / 'venv')
    manifest = release_manifest.create(release, 'a' * 40, staged)
    monkeypatch.setattr(raw_release, 'systemd_property', lambda unit, key: {
        'FragmentPath': str(installed_unit), 'DropInPaths': '', 'NeedDaemonReload': 'no',
    }[key])
    return root, installed_unit, release, manifest


@pytest.mark.parametrize('section,name', [
    ('source', 'pi/pendulum_pi/transport.py'),
    ('deployment', 'pendulum-raw.service'),
    ('environment', 'lib/python3.11/site-packages/pendulum_pi/raw_capture.py'),
    ('environment', 'lib/python3.11/site-packages/serial/__init__.py'),
    ('environment', 'bin/python'),
    ('dependencies', 'pyserial'),
    ('python', None),
])
def test_raw_runtime_changes_require_a_gap(raw_release, pinned_raw, section, name):
    root, unit, _, baseline = pinned_raw
    candidate = deepcopy(baseline)
    if section == 'python':
        candidate[section] = 'Python 3.11.11'
    elif section == 'dependencies':
        candidate[section][0]['version'] = '3.6'
    else:
        candidate[section][name] = {'sha256': '0' * 64, 'size': 15}
    mode = raw_release.capture_change(root, unit.parent, candidate)
    assert mode == 'restart'
    assert raw_release.capture_gap(mode)


def test_unrelated_runtime_changes_preserve_the_independently_verified_release(raw_release, pinned_raw):
    root, unit, release, baseline = pinned_raw
    candidate = deepcopy(baseline)
    candidate['source_revision'] = 'b' * 40
    candidate['environment']['lib/python3.11/site-packages/pendulum_pi/service.py'] = {'size': 12}
    candidate['deployment']['pendulum-acquire.service'] = {'size': 12}
    candidate['dependencies'].append({'name': 'Flask', 'version': '3.1.0'})
    mode = raw_release.capture_change(root, unit.parent, candidate)
    assert mode == 'preserve'
    assert not raw_release.capture_gap(mode)
    assert (root / 'raw-venv').resolve() == release / 'venv'


def test_raw_release_must_verify_its_own_installed_files(raw_release, pinned_raw):
    root, unit, release, baseline = pinned_raw
    (release / 'venv/bin/python').write_text('tampered')
    with pytest.raises(ValueError, match='environment differs'):
        raw_release.capture_change(root, unit.parent, baseline)


def test_unmanaged_raw_unit_refuses_cutover(raw_release, pinned_raw):
    root, unit, _, baseline = pinned_raw
    unit.write_text('tampered')
    with pytest.raises(ValueError, match='unit differs'):
        raw_release.capture_change(root, unit.parent, baseline)


@pytest.mark.parametrize('state,mode', [('active', 'handover'), ('activating', 'handover'),
                                        ('inactive', 'start'), ('failed', 'start')])
def test_first_raw_install_distinguishes_running_legacy(raw_release, pinned_raw, monkeypatch, state, mode):
    root, unit, _, baseline = pinned_raw
    (root / 'raw-venv').unlink()
    unit.unlink()
    monkeypatch.setattr(raw_release, 'systemd_property', lambda unit, key:
                        state if unit == raw_release.ACQUIRE_UNIT else 'inactive')
    assert raw_release.capture_change(root, unit.parent, baseline) == mode
    assert raw_release.capture_gap(mode) == (mode == 'handover')
