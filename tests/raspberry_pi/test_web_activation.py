"""Web-only activation keeps the shared producer environment and lifecycle fixed."""
import copy
import importlib.util
import json
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from activation_fixtures import create_installation, record_systemctl

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
sys.path.insert(0, str(DEPLOY))
spec = importlib.util.spec_from_file_location('activate_web', DEPLOY / 'activate-web.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.path.remove(str(DEPLOY))


def manifest():
    return {'python': 'synthetic-python', 'platform': 'synthetic-pi', 'source_revision': 'a' * 40,
            'dependencies': [{'name': 'synthetic-runtime', 'version': '1', 'requires': []}],
            'deployment': {'pendulum.conf': {'sha256': 'fixed'},
                           'baseline-constraints.txt': {'sha256': 'a' * 64, 'size': 20}},
            'source': {'pi/pendulum_pi/history.py': {'sha256': 'old'},
                       'pi/pendulum_pi/acquire.py': {'sha256': 'fixed'},
                       'deployment/baseline-constraints.txt': {'sha256': 'a' * 64, 'size': 20}},
            'environment': {'lib/python3.11/site-packages/pendulum_pi/history.py': {'sha256': 'old'},
                            'lib/python3.11/site-packages/pendulum_pi/acquire.py': {'sha256': 'fixed'},
                            'lib/python3.11/site-packages/flask/__init__.py': {'sha256': 'fixed'}}}


def change_generated_constraints(candidate):
    entry = {'sha256': 'b' * 64, 'size': 10}
    candidate['deployment']['baseline-constraints.txt'] = entry.copy()
    candidate['source']['deployment/baseline-constraints.txt'] = entry.copy()


def test_generated_constraints_can_differ_with_identical_installed_runtime():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    change_generated_constraints(candidate)
    module.compatible(baseline, candidate)


@pytest.mark.parametrize('side', ['baseline', 'candidate'])
@pytest.mark.parametrize('section,key', [
    ('deployment', 'baseline-constraints.txt'),
    ('source', 'deployment/baseline-constraints.txt')])
def test_generated_constraints_cannot_be_added_or_removed(side, section, key):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    change_generated_constraints(candidate)
    (baseline if side == 'baseline' else candidate)[section].pop(key)
    with pytest.raises(ValueError, match='matching regular-file'):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('entry', [
    {'symlink': 'other.txt'}, {'sha256': 'b' * 64},
    {'sha256': 'invalid', 'size': 10}, {'sha256': 'b' * 64, 'size': -1}])
def test_generated_constraints_exception_requires_regular_file_inventory(entry):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    candidate['deployment']['baseline-constraints.txt'] = entry.copy()
    candidate['source']['deployment/baseline-constraints.txt'] = entry.copy()
    with pytest.raises(ValueError, match='matching regular-file'):
        module.compatible(baseline, candidate)


def test_generated_constraints_source_and_deployment_must_match():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    candidate['deployment']['baseline-constraints.txt'] = {'sha256': 'b' * 64, 'size': 10}
    with pytest.raises(ValueError, match='matching regular-file'):
        module.compatible(baseline, candidate)


def test_only_reader_and_static_source_and_installed_bytes_can_change():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    candidate['source']['pi/pendulum_pi/history.py'] = {'sha256': 'new'}
    candidate['source']['pi/pendulum_pi/static/test.js'] = {'sha256': 'new'}
    candidate['environment']['lib/python3.11/site-packages/pendulum_pi/history.py'] = {'sha256': 'new'}
    candidate['environment']['lib/python3.11/site-packages/pendulum_pi/static/test.js'] = {'sha256': 'new'}
    candidate['environment']['lib/python3.11/site-packages/pendulum_pi-1.dist-info/RECORD'] = {'sha256': 'generated'}
    module.compatible(baseline, candidate)


@pytest.mark.parametrize('canonical', [
    'pi/pendulum_pi/history.py', 'pi/pendulum_pi/web.py',
    'pi/pendulum_pi/static/app.js'])
def test_generated_web_build_copies_must_follow_canonical_source(canonical):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    build = 'pi/build/lib/' + canonical.removeprefix('pi/')
    for release, character in ((baseline, 'a'), (candidate, 'b')):
        entry = {'sha256': character * 64, 'size': 10}
        release['source'][canonical] = entry.copy()
        release['source'][build] = entry.copy()
    module.compatible(baseline, candidate)


@pytest.mark.parametrize('side', ['baseline', 'candidate'])
def test_changed_generated_web_build_copy_cannot_differ_from_canonical_source(side):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    for release, character in ((baseline, 'a'), (candidate, 'b')):
        entry = {'sha256': character * 64, 'size': 10}
        release['source']['pi/pendulum_pi/history.py'] = entry.copy()
        release['source']['pi/build/lib/pendulum_pi/history.py'] = entry.copy()
    (baseline if side == 'baseline' else candidate)['source'][
        'pi/build/lib/pendulum_pi/history.py'] = {'sha256': 'c' * 64, 'size': 10}
    with pytest.raises(ValueError, match='differs from canonical'):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('entry', [{'symlink': '../../../pendulum_pi/history.py'}, {'sha256': 'b' * 64}])
def test_generated_web_build_copy_must_be_a_regular_file(entry):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    candidate['source']['pi/pendulum_pi/history.py'] = entry.copy()
    candidate['source']['pi/build/lib/pendulum_pi/history.py'] = entry.copy()
    with pytest.raises(ValueError, match='differs from canonical'):
        module.compatible(baseline, candidate)


def test_generated_web_build_copy_can_follow_added_and_removed_web_source():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    for release, filename in ((baseline, 'old.js'), (candidate, 'new.js')):
        entry = {'sha256': 'a' * 64, 'size': 10}
        release['source']['pi/pendulum_pi/static/' + filename] = entry.copy()
        release['source']['pi/build/lib/pendulum_pi/static/' + filename] = entry.copy()
    module.compatible(baseline, candidate)


def test_generated_source_list_can_change_without_changing_package_metadata():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    for release, character in ((baseline, 'a'), (candidate, 'b')):
        release['source']['pi/pendulum_pi.egg-info/SOURCES.txt'] = {'sha256': character * 64, 'size': 10}
    module.compatible(baseline, candidate)


@pytest.mark.parametrize('entry', [None, {'symlink': 'other.txt'}, {'sha256': 'b' * 64}])
def test_generated_source_list_cannot_be_removed_or_replaced_with_non_regular_inventory(entry):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    baseline['source']['pi/pendulum_pi.egg-info/SOURCES.txt'] = {'sha256': 'a' * 64, 'size': 10}
    if entry is not None:
        candidate['source']['pi/pendulum_pi.egg-info/SOURCES.txt'] = entry
    with pytest.raises(ValueError, match='source list must retain regular-file'):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('section,key', [
    ('source', 'pi/pendulum_pi/acquire.py'), ('source', 'pi/pyproject.toml'),
    ('source', 'runtime/pendulum_analysis/air_density.py'), ('source', 'deployment/pendulum.conf'),
    ('source', 'pi/pendulum_pi/__main__.py'), ('source', 'pi/pendulum_pi/config.py'),
    ('environment', 'lib/python3.11/site-packages/pendulum_pi/acquire.py'),
    ('environment', 'lib/python3.11/site-packages/pendulum_analysis/air_density.py'),
    ('environment', 'lib/python3.11/site-packages/flask/__init__.py'),
    ('environment', 'lib/python3.11/site-packages/flask-1.dist-info/METADATA'),
    ('source', 'pi/build/lib/pendulum_pi/acquire.py'),
    ('source', 'pi/build/lib/pendulum_analysis/air_density.py'),
    ('source', 'pi/build/lib/other.py'),
    ('source', 'pi/pendulum_pi.egg-info/PKG-INFO'),
    ('source', 'pi/other.egg-info/SOURCES.txt'),
    ('deployment', 'pendulum-web.service')])
def test_producer_configuration_framework_or_metadata_byte_changes_are_rejected(section, key):
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    change_generated_constraints(candidate)
    candidate[section][key] = {'sha256': 'changed'}
    with pytest.raises(ValueError):
        module.compatible(baseline, candidate)


@pytest.mark.parametrize('key,value', [('python', 'other'), ('platform', 'other'), ('dependencies', [])])
def test_dependency_or_interpreter_change_is_rejected(key, value):
    baseline = manifest(); candidate = copy.deepcopy(baseline); candidate[key] = value
    change_generated_constraints(candidate)
    with pytest.raises(ValueError):
        module.compatible(baseline, candidate)


@pytest.fixture
def installation(tmp_path, monkeypatch):
    baseline_manifest = manifest()
    candidate_manifest = copy.deepcopy(baseline_manifest)
    candidate_manifest['source_revision'] = 'b' * 40
    change_generated_constraints(candidate_manifest)
    root, baseline, candidate, units, config = create_installation(
        tmp_path, {'synthetic': True}, (*module.PRODUCERS, module.WEB),
        baseline_manifest, candidate_manifest,
    )
    monkeypatch.setattr(module, 'ROOT', root)
    monkeypatch.setattr(module, 'CONFIG', config)
    monkeypatch.setattr(module, 'UNITS', units)
    monkeypatch.setattr(module, 'verify', lambda path, revision=None:
                        baseline_manifest if path == baseline else candidate_manifest)
    commands = record_systemctl(monkeypatch, module, units, {module.WEB: module.DROPIN})
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: None)
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(module, 'web_ready', lambda release: None)
    return root, baseline, candidate, units, config, commands


def test_activation_changes_only_web_override_and_separate_provenance(installation):
    root, baseline, candidate, units, config, commands = installation
    original_config = config.read_bytes()
    module.activate(candidate, 'b' * 40)
    assert (root / 'venv').resolve() == baseline / 'venv'
    assert (root / 'installed-manifest.json').resolve() == baseline / 'manifest.json'
    assert (root / 'source-revision.txt').read_text() == 'a' * 40
    assert config.read_bytes() == original_config
    assert (root / 'web-installed-manifest.json').resolve() == candidate / 'manifest.json'
    assert json.loads((root / 'web-activation.json').read_text())['producer_revision'] == 'a' * 40
    override = units / (module.WEB + '.d') / module.DROPIN
    assert f'{candidate}/venv/bin/python -I -m pendulum_pi web' in override.read_text()
    assert [call for call in commands if call[0] in {'start', 'stop', 'restart', 'enable', 'disable'}] == [('restart', module.WEB)]
    # A subsequent preflight accepts the supported managed override.
    module.activate(candidate, 'b' * 40, check_only=True)


def test_check_is_read_only(installation):
    root, _, candidate, units, _, commands = installation
    module.activate(candidate, 'b' * 40, check_only=True)
    assert not (units / (module.WEB + '.d')).exists()
    assert not (root / 'web-activation.json').exists()
    assert not any(call[0] in {'restart', 'daemon-reload'} for call in commands)


def test_web_activation_preserves_continuous_motion_when_installed(installation):
    _, baseline, candidate, units, _, commands = installation
    for target in (baseline / 'deployment', units):
        (target / module.MOTION).write_text('synthetic motion unit\n')
    module.activate(candidate, 'b' * 40)
    assert module.MOTION in module.snapshot(baseline)
    assert all(module.MOTION not in call[1:] for call in commands if call[0] != 'show')


def execution_descriptor(*, recorded=True, path='/synthetic/python', argv='/synthetic/python -m synthetic', ignore_errors='no'):
    history = ('start_time=[Sun 2026-11-01 00:00:00 GMT] ; stop_time=[n/a] ; pid=123 ; code=(null) ; status=0/0'
               if recorded else 'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0')
    return f'{{ path={path} ; argv[]={argv} ; ignore_errors={ignore_errors} ; {history} }}'


@pytest.mark.parametrize('property', ['ExecStart', 'ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost', 'ExecReload'])
def test_unit_properties_ignore_only_execution_history_reset_by_reload(property):
    before = property + '=' + execution_descriptor()
    after = property + '=' + execution_descriptor(recorded=False)
    assert module.stable_unit_properties(before) == module.stable_unit_properties(after)
    for replacement in ({'path': '/changed/python'}, {'argv': '/synthetic/python -m changed'}, {'ignore_errors': 'yes'}):
        changed = property + '=' + execution_descriptor(recorded=False, **replacement)
        assert module.stable_unit_properties(before) != module.stable_unit_properties(changed)
    # A similar-looking value in another property is never normalized.
    assert module.stable_unit_properties('Environment=' + execution_descriptor()) != module.stable_unit_properties(
        'Environment=' + execution_descriptor(recorded=False))


@pytest.fixture
def storage_installation(installation, monkeypatch):
    root, baseline, candidate, units, config, commands = installation
    archive = '/var/lib/synthetic-archive/recordings'
    config.write_text(json.dumps({'archive_dir': archive}) + '\n')
    for release in (baseline, candidate):
        (release / 'config.json').write_bytes(config.read_bytes())
        (release / 'config-input.sha256').write_text(module.digest(config))
        (release / 'deployment' / module.STORAGE).write_text(
            '[Service]\nReadWritePaths=/var/lib/pendulum /run/pendulum\n')
    (units / module.STORAGE).write_bytes((baseline / 'deployment' / module.STORAGE).read_bytes())
    directory = units / (module.STORAGE + '.d'); directory.mkdir(mode=0o755)
    override = directory / 'override.conf'
    override.write_text('# Local archive access\n[Service]\nReadWritePaths=' + archive + '\n')
    override.chmod(0o644)
    # Fixtures belong to the test user; model root ownership for these three
    # paths while retaining real file type, permissions and inode information.
    original_lstat = Path.lstat
    def root_lstat(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        if path in (units, directory, override):
            values = list(info); values[4] = 0
            return os.stat_result(values)
        return info
    monkeypatch.setattr(Path, 'lstat', root_lstat)
    original_systemctl = module.systemctl
    def systemctl(*args):
        result = original_systemctl(*args)
        if args[:2] == ('show', module.STORAGE):
            if '--property=DropInPaths' in args:
                return str(override)
            if '--property=ReadWritePaths' in args:
                return '/var/lib/pendulum /run/pendulum ' + archive
            if '--property=NeedDaemonReload' in args:
                return 'no'
            if any(arg.startswith('--property=FragmentPath,') for arg in args):
                return 'Environment=PYTHONUNBUFFERED=1\nReadWritePaths=' + archive
        return result
    monkeypatch.setattr(module, 'systemctl', systemctl)
    return installation, override


@pytest.mark.parametrize('check_only', [False, True])
def test_storage_archive_override_is_preserved_without_producer_lifecycle_changes(storage_installation, check_only):
    installation, override = storage_installation
    root, baseline, candidate, _, _, commands = installation
    before = override.read_bytes(), override.stat().st_ino
    module.activate(candidate, 'b' * 40, check_only=check_only)
    assert (override.read_bytes(), override.stat().st_ino) == before
    assert (root / 'venv').resolve() == baseline / 'venv'
    lifecycle = [call for call in commands if call[0] in {'start', 'stop', 'restart', 'enable', 'disable'}]
    assert lifecycle == ([] if check_only else [('restart', module.WEB)])


@pytest.mark.parametrize('text', [
    '[Service]\nReadWritePaths=/somewhere/else\n',
    '[Service]\nReadWritePaths=\nReadWritePaths=/var/lib/synthetic-archive/recordings\n',
    '[Service]\nReadWritePaths=/var/lib/synthetic-archive/recordings\nExecStart=/bad\n',
    '[Service]\nEnvironment=BAD=1\nReadWritePaths=/var/lib/synthetic-archive/recordings\n',
    '[Unit]\nDescription=changed\n[Service]\nReadWritePaths=/var/lib/synthetic-archive/recordings\n'])
def test_storage_override_rejects_every_other_directive_or_path(storage_installation, text):
    installation, override = storage_installation
    override.write_text(text)
    with pytest.raises(ValueError, match='may only grant ReadWritePaths'):
        module.activate(installation[2], 'b' * 40, check_only=True)
    assert not any(call[0] in {'restart', 'daemon-reload'} for call in installation[-1])


@pytest.mark.parametrize('target', ['parent', 'file'])
def test_storage_override_rejects_writable_parent_or_file(storage_installation, target):
    installation, override = storage_installation
    (override.parent if target == 'parent' else override).chmod(0o777)
    with pytest.raises(ValueError, match='root-owned non-writable'):
        module.activate(installation[2], 'b' * 40, check_only=True)


@pytest.mark.parametrize('mode,owner,directory', [
    (stat.S_IFREG | 0o644, 1000, False), (stat.S_IFDIR | 0o755, 1000, True),
    (stat.S_IFLNK | 0o777, 0, False), (stat.S_IFLNK | 0o777, 0, True)])
def test_storage_trust_check_rejects_non_root_ownership_and_symlinks(mode, owner, directory):
    path = SimpleNamespace(lstat=lambda: SimpleNamespace(st_mode=mode, st_uid=owner))
    with pytest.raises(ValueError, match='root-owned non-writable'):
        module.trusted_storage_path(path, directory=directory)


def test_storage_override_rejects_additional_files(storage_installation):
    installation, override = storage_installation
    (override.parent / 'extra.conf').write_text('[Service]\nExecStart=/bad\n')
    with pytest.raises(ValueError, match='unexpected override files'):
        module.activate(installation[2], 'b' * 40, check_only=True)


@pytest.mark.parametrize('property,value,message', [
    ('ReadWritePaths', '/var/lib/pendulum /run/pendulum /unexpected', 'Loaded storage write paths'),
    ('NeedDaemonReload', 'yes', 'pending configuration')])
def test_storage_override_requires_expected_loaded_configuration(storage_installation, monkeypatch, property, value, message):
    installation, _ = storage_installation
    original = module.systemctl
    monkeypatch.setattr(module, 'systemctl', lambda *args:
                        value if args[:2] == ('show', module.STORAGE) and '--property=' + property in args
                        else original(*args))
    with pytest.raises(ValueError, match=message):
        module.activate(installation[2], 'b' * 40, check_only=True)


def test_storage_override_hash_change_during_preflight_is_rejected(storage_installation, monkeypatch):
    installation, override = storage_installation
    def changed(*args, **kwargs):
        override.write_text(override.read_text() + '# changed during preflight\n')
    monkeypatch.setattr(module.subprocess, 'run', changed)
    with pytest.raises(ValueError, match='changed during preflight'):
        module.activate(installation[2], 'b' * 40, check_only=True)
    assert not any(call[0] in {'restart', 'daemon-reload'} for call in installation[-1])


def test_storage_effective_settings_change_on_reload_rejects_without_touching_storage(storage_installation, monkeypatch):
    installation, override = storage_installation
    original = module.systemctl
    reloaded = False
    def systemctl(*args):
        nonlocal reloaded
        result = original(*args)
        if args == ('daemon-reload',):
            reloaded = True
        if reloaded and args[:2] == ('show', module.STORAGE) and any(
                arg.startswith('--property=FragmentPath,') for arg in args):
            return result + '\nEnvironment=UNEXPECTED=1'
        return result
    monkeypatch.setattr(module, 'systemctl', systemctl)
    before = override.read_bytes()
    with pytest.raises(ValueError, match='effective settings changed during daemon-reload'):
        module.activate(installation[2], 'b' * 40)
    assert override.read_bytes() == before
    assert all(call[1] == module.WEB for call in installation[-1] if call[0] in {'start', 'stop', 'restart'})


@pytest.mark.parametrize('target', [module.STORAGE, 'pendulum-acquire.service'])
@pytest.mark.parametrize('change', [None, 'path', 'argv', 'ignore_errors', 'MainPID', 'InvocationID', 'ExecMainStartTimestampMonotonic'])
def test_reload_bookkeeping_reset_preserves_commands_and_separate_producer_identity_gates(
        storage_installation, monkeypatch, target, change):
    installation, override = storage_installation
    original = module.systemctl
    reloaded = False
    def systemctl(*args):
        nonlocal reloaded
        result = original(*args)
        if args == ('daemon-reload',):
            reloaded = True
        if args[:1] != ('show',) or args[1] not in module.PRODUCERS:
            return result
        changed = reloaded and args[1] == target
        replacements = {}
        if changed and change in {'path', 'argv', 'ignore_errors'}:
            replacements[change] = {'path': '/changed/python', 'argv': '/synthetic/python -m changed',
                                    'ignore_errors': 'yes'}[change]
        descriptor = execution_descriptor(recorded=not reloaded, **replacements)
        if '--property=MainPID,InvocationID,ActiveState,ExecMainStartTimestampMonotonic,ExecStart' in args:
            values = {'MainPID': '123', 'InvocationID': 'synthetic-fixed', 'ActiveState': 'active',
                      'ExecMainStartTimestampMonotonic': '456'}
            if changed and change in values:
                values[change] = '999'
            return '\n'.join(key + '=' + value for key, value in values.items()) + '\nExecStart=' + descriptor
        if any(arg.startswith('--property=FragmentPath,') for arg in args):
            return result + '\n' + '\n'.join(name + '=' + descriptor for name in (
                'ExecStart', 'ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecReload'))
        return result
    monkeypatch.setattr(module, 'systemctl', systemctl)
    before = override.read_bytes()
    if change is None:
        module.activate(installation[2], 'b' * 40)
        assert json.loads((installation[0] / 'web-activation.json').read_text())['web_revision'] == 'b' * 40
    else:
        with pytest.raises(ValueError, match='changed during'):
            module.activate(installation[2], 'b' * 40)
    assert override.read_bytes() == before
    assert all(call[1] == module.WEB for call in installation[-1] if call[0] in {'start', 'stop', 'restart'})


def test_configuration_change_since_preparation_rejects_without_restart(installation):
    _, _, candidate, _, config, commands = installation
    config.write_text('changed')
    with pytest.raises(ValueError, match='Configuration differs'):
        module.activate(candidate, 'b' * 40)
    assert not commands


def test_unknown_web_override_is_rejected(installation):
    _, _, candidate, units, _, commands = installation
    directory = units / (module.WEB + '.d'); directory.mkdir()
    (directory / 'custom.conf').write_text('synthetic')
    with pytest.raises(ValueError, match='Unmanaged'):
        module.activate(candidate, 'b' * 40)
    assert not commands


def test_web_restart_failure_rolls_back_without_touching_producers(installation, monkeypatch):
    root, baseline, candidate, units, _, commands = installation
    original = module.systemctl
    failed = False
    def fail_once(*args):
        nonlocal failed
        result = original(*args)
        if args == ('restart', module.WEB) and not failed:
            failed = True
            raise subprocess.CalledProcessError(1, ['systemctl', *args])
        return result
    monkeypatch.setattr(module, 'systemctl', fail_once)
    with pytest.raises(subprocess.CalledProcessError):
        module.activate(candidate, 'b' * 40)
    assert not (units / (module.WEB + '.d') / module.DROPIN).exists()
    assert not (root / 'web-activation.json').exists()
    assert (root / 'venv').resolve() == baseline / 'venv'
    assert [call for call in commands if call[0] in {'start', 'stop', 'restart'}] == [('restart', module.WEB), ('restart', module.WEB)]


def test_failed_readiness_restores_existing_managed_web_release(installation, monkeypatch):
    root, _, candidate, units, _, commands = installation
    module.activate(candidate, 'b' * 40)
    old_receipt = (root / 'web-activation.json').read_bytes()
    old_override = (units / (module.WEB + '.d') / module.DROPIN).read_bytes()
    def unavailable(release):
        raise ValueError('synthetic HTTP failure')
    monkeypatch.setattr(module, 'web_ready', unavailable)
    with pytest.raises(ValueError, match='synthetic HTTP failure'):
        module.activate(candidate, 'b' * 40)
    assert (root / 'web-activation.json').read_bytes() == old_receipt
    assert (units / (module.WEB + '.d') / module.DROPIN).read_bytes() == old_override
    assert (root / 'web-installed-manifest.json').resolve() == candidate / 'manifest.json'
    assert all(call[1] == module.WEB for call in commands if call[0] in {'start', 'stop', 'restart'})


def test_readiness_refuses_a_loaded_command_from_another_release(monkeypatch):
    monkeypatch.setattr(module, 'systemctl', lambda *args: 'path=/wrong/venv/bin/python ; argv[]=wrong ;')
    with pytest.raises(ValueError, match='Loaded web ExecStart'):
        module.web_ready(Path('/synthetic-release'))


@pytest.mark.parametrize('payload,success', [(b'{"synthetic": true}', True), (b'[]', False)])
def test_readiness_requires_status_object_from_configured_local_http_endpoint(tmp_path, monkeypatch, payload, success):
    release = Path('/synthetic-release')
    config = tmp_path / 'config.json'
    config.write_text('{"web_host": "0.0.0.0", "web_port": 8088}')
    monkeypatch.setattr(module, 'CONFIG', config)
    monkeypatch.setattr(module, 'systemctl', lambda *args:
                        f'{{ path={release}/venv/bin/python ; argv[]={release}/venv/bin/python -I -m pendulum_pi web --config {config} ; }}')
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    calls = []
    class Opener:
        def open(self, url, timeout):
            calls.append((url, timeout))
            response = io.BytesIO(payload); response.status = 200
            return response
    monkeypatch.setattr(module.urllib.request, 'build_opener', lambda *args: Opener())
    if success:
        module.web_ready(release)
        assert len(calls) == 1
    else:
        with pytest.raises(ValueError, match='did not become ready'):
            module.web_ready(release)
        assert len(calls) == 10
    assert all(url == 'http://127.0.0.1:8088/api/status' and timeout == 2 for url, timeout in calls)


@pytest.fixture
def mixed_installation(installation, monkeypatch):
    """Synthetic full baseline plus existing logbook analysis/web overrides."""
    root, baseline, candidate, units, config, commands = installation
    active = root / 'releases' / ('c' * 12 + '-20261108T123000Z-3')
    active.mkdir(); (active / 'manifest.json').write_text('{"synthetic": "logbook"}')
    base_manifest = manifest()
    active_manifest = copy.deepcopy(base_manifest)
    active_manifest['source_revision'] = 'c' * 40
    for section, prefix in [('source', 'pi/'), ('environment', 'lib/python3.11/site-packages/')]:
        active_manifest[section][prefix + 'pendulum_pi/analysis.py'] = {'sha256': 'logbook-observer'}
        active_manifest[section][prefix + 'pendulum_pi/logbook.py'] = {'sha256': 'logbook-module'}
    next_manifest = copy.deepcopy(active_manifest)
    next_manifest['source_revision'] = 'b' * 40
    next_manifest['source']['pi/pendulum_pi/history.py'] = {'sha256': 'new-web'}
    next_manifest['environment']['lib/python3.11/site-packages/pendulum_pi/history.py'] = {'sha256': 'new-web'}
    manifests = {baseline: base_manifest, active: active_manifest, candidate: next_manifest}
    def verify(path, revision=None):
        value = manifests[path]
        if revision is not None and value['source_revision'] != revision:
            raise ValueError('Synthetic revision mismatch')
        return value
    monkeypatch.setattr(module, 'verify', verify)
    analysis_override = units / 'pendulum-analyze.service.d' / '90-pendulum-analysis-release.conf'
    web_override = units / (module.WEB + '.d') / module.DROPIN
    for label, service, override in [('analysis', 'analyze', analysis_override), ('web', 'web', web_override)]:
        override.parent.mkdir()
        override.write_text(module.dropin_text(active) if service == 'web' else
                            '# Managed by activate-logbook.py; full activation removes this override.\n'
                            '[Service]\nExecStart=\n'
                            f'ExecStart={active}/venv/bin/python -I -m pendulum_pi analyze --config {config}\n')
        (root / f'{label}-installed-manifest.json').symlink_to(active / 'manifest.json')
        (root / f'{label}-activation.json').write_text(json.dumps({
            'schema': 1, 'release_id': active.name, f'{label}_revision': 'c' * 40,
            'producer_revision': 'a' * 40, 'manifest_sha256': module.digest(active / 'manifest.json'),
            'config_sha256': module.digest(config), 'activated_utc': '2026-11-08T12:30:00Z'}))
    original = module.systemctl
    def systemctl(*args):
        if args[:2] == ('show', 'pendulum-analyze.service'):
            if '--property=DropInPaths' in args:
                commands.append(args)
                return str(analysis_override)
            if '--property=ExecStart' in args:
                commands.append(args)
                return (f'{{ path={active}/venv/bin/python ; argv[]={active}/venv/bin/python '
                        f'-I -m pendulum_pi analyze --config {config} ; ignore_errors=no ; }}')
            if '--property=NeedDaemonReload' in args:
                commands.append(args)
                return 'no'
        return original(*args)
    monkeypatch.setattr(module, 'systemctl', systemctl)
    protected = {path: path.read_bytes() for path in [analysis_override, root / 'analysis-activation.json']}
    protected[root / 'analysis-installed-manifest.json'] = os.readlink(root / 'analysis-installed-manifest.json')
    return installation, active, protected, manifests


def assert_mixed_analysis_preserved(mixed):
    installation, active, protected, _ = mixed
    root, baseline, _, _, _, commands = installation
    for path, value in protected.items():
        assert (os.readlink(path) if path.is_symlink() else path.read_bytes()) == value
    assert (root / 'venv').resolve() == baseline / 'venv'
    assert (root / 'installed-manifest.json').resolve() == baseline / 'manifest.json'
    assert (root / 'source-revision.txt').read_text() == 'a' * 40
    assert all(call[1] == module.WEB for call in commands if call[0] in {'start', 'stop', 'restart', 'enable', 'disable'})


@pytest.mark.parametrize('check_only', [True, False])
def test_web_after_logbook_uses_active_web_baseline_and_protects_analysis(mixed_installation, check_only):
    installation, active, _, _ = mixed_installation
    root, baseline, candidate, _, _, commands = installation
    before = (root / 'web-activation.json').read_bytes()
    module.activate(candidate, 'b' * 40, check_only=check_only)
    assert_mixed_analysis_preserved(mixed_installation)
    if check_only:
        assert (root / 'web-activation.json').read_bytes() == before
        assert (root / 'web-installed-manifest.json').resolve() == active / 'manifest.json'
        assert not any(call[0] in {'restart', 'daemon-reload'} for call in commands)
    else:
        assert (root / 'web-installed-manifest.json').resolve() == candidate / 'manifest.json'
        assert [call for call in commands if call[0] == 'restart'] == [('restart', module.WEB)]


def test_web_after_logbook_readiness_failure_restores_only_previous_web(mixed_installation, monkeypatch):
    installation, active, _, _ = mixed_installation
    root, _, candidate, units, _, commands = installation
    override = units / (module.WEB + '.d') / module.DROPIN
    old_override, old_receipt = override.read_bytes(), (root / 'web-activation.json').read_bytes()
    monkeypatch.setattr(module, 'web_ready', lambda release: (_ for _ in ()).throw(ValueError('synthetic HTTP failure')))
    with pytest.raises(ValueError, match='synthetic HTTP failure'):
        module.activate(candidate, 'b' * 40)
    assert override.read_bytes() == old_override
    assert (root / 'web-activation.json').read_bytes() == old_receipt
    assert (root / 'web-installed-manifest.json').resolve() == active / 'manifest.json'
    assert_mixed_analysis_preserved(mixed_installation)
    assert [call for call in commands if call[0] == 'restart'] == [('restart', module.WEB)] * 2


@pytest.mark.parametrize('fault', ['missing_pointer', 'forged_hash', 'wrong_revision', 'wrong_override', 'loaded_dropin', 'loaded_command', 'pending_reload'])
def test_web_after_logbook_rejects_invalid_analysis_before_mutation(mixed_installation, monkeypatch, fault):
    installation, _, protected, _ = mixed_installation
    root, _, candidate, _, _, commands = installation
    receipt = root / 'analysis-activation.json'
    if fault == 'missing_pointer':
        (root / 'analysis-installed-manifest.json').unlink()
    elif fault in {'forged_hash', 'wrong_revision'}:
        value = json.loads(receipt.read_text())
        value['manifest_sha256' if fault == 'forged_hash' else 'analysis_revision'] = 'f' * (64 if fault == 'forged_hash' else 40)
        receipt.write_text(json.dumps(value))
    elif fault == 'wrong_override':
        next(path for path in protected if path.name.endswith('.conf')).write_text('[Service]\nExecStart=/wrong\n')
    else:
        original = module.systemctl
        property_name, rejected = {
            'loaded_dropin': ('--property=DropInPaths', '/unexpected.conf'),
            'loaded_command': ('--property=ExecStart', 'path=/wrong ; argv[]=wrong ;'),
            'pending_reload': ('--property=NeedDaemonReload', 'yes'),
        }[fault]
        monkeypatch.setattr(module, 'systemctl', lambda *args: rejected if
                            args[:2] == ('show', 'pendulum-analyze.service') and property_name in args
                            else original(*args))
    before_web = (root / 'web-activation.json').read_bytes()
    with pytest.raises(ValueError):
        module.activate(candidate, 'b' * 40)
    assert (root / 'web-activation.json').read_bytes() == before_web
    assert not any(call[0] in {'restart', 'daemon-reload'} for call in commands)


@pytest.mark.parametrize('stage', ['preflight', 'cutover'])
@pytest.mark.parametrize('metadata', ['receipt', 'override'])
def test_web_after_logbook_rejects_analysis_metadata_mutation(mixed_installation, monkeypatch, stage, metadata):
    installation, active, protected, _ = mixed_installation
    root, _, candidate, units, _, commands = installation
    path = root / 'analysis-activation.json' if metadata == 'receipt' else next(
        path for path in protected if path.name.endswith('.conf'))
    original = module.subprocess.run if stage == 'preflight' else module.web_ready
    def mutate(*args, **kwargs):
        result = original(*args, **kwargs)
        # Keep JSON semantically equivalent: byte changes must still be noticed.
        path.write_bytes(path.read_bytes() + b'\n')
        return result
    monkeypatch.setattr(module.subprocess if stage == 'preflight' else module,
                        'run' if stage == 'preflight' else 'web_ready', mutate)
    old_web = (root / 'web-activation.json').read_bytes()
    with pytest.raises(ValueError):
        module.activate(candidate, 'b' * 40)
    assert (root / 'web-activation.json').read_bytes() == old_web
    assert (root / 'web-installed-manifest.json').resolve() == active / 'manifest.json'
    assert all(call[1] == module.WEB for call in commands if call[0] in {'start', 'stop', 'restart'})
    if stage == 'preflight':
        assert not any(call[0] in {'restart', 'daemon-reload'} for call in commands)


def test_newer_python_interpreter_symlink_change_is_rejected():
    baseline = manifest(); candidate = copy.deepcopy(baseline)
    baseline['environment']['bin/python3.13'] = {'symlink': '/synthetic/original'}
    candidate['environment']['bin/python3.13'] = {'symlink': '/synthetic/replacement'}
    with pytest.raises(ValueError, match='interpreter differs'):
        module.compatible(baseline, candidate)


def component_recovery_evidence():
    return {'policy':'component-backup', 'state':'satisfied', 'required_scopes':['configuration'],
            'receipts':[{'schema':'pendulum-component-backup.v1', 'scopes':['configuration'],
                         'snapshot_id':'d'*64}], 'checked_utc':'2026-11-10T15:00:00+00:00'}


@pytest.mark.parametrize('check_only', [False, True])
def test_component_recovery_gate_is_rechecked_and_recorded_without_producer_changes(installation, check_only):
    root, baseline, candidate, units, config, commands = installation
    events = []
    evidence = component_recovery_evidence()
    def check():
        events.append(list(commands))
        return evidence.copy()
    before_config = config.read_bytes()
    module.activate(candidate, 'b'*40, check_only=check_only, recovery_check=check)
    assert len(events) == (1 if check_only else 2)
    assert not any(call[0] in {'restart','daemon-reload'} for prior in events for call in prior)
    assert config.read_bytes() == before_config
    assert (root/'venv').resolve() == baseline/'venv'
    if check_only:
        assert not (root/'web-activation.json').exists()
        assert not (units/(module.WEB+'.d')).exists()
    else:
        receipt = json.loads((root/'web-activation.json').read_text())
        assert receipt['recovery'] == evidence
        assert [call for call in commands if call[0] == 'restart'] == [('restart',module.WEB)]


@pytest.mark.parametrize('failed_call', [1, 2])
def test_component_recovery_failure_prevents_web_cutover(installation, failed_call):
    root, baseline, candidate, units, config, commands = installation
    before = config.read_bytes()
    count = 0
    def check():
        nonlocal count
        count += 1
        if count == failed_call:
            raise ValueError('Synthetic missing or stale component proof')
        return component_recovery_evidence()
    with pytest.raises(ValueError, match='component proof'):
        module.activate(candidate, 'b'*40, recovery_check=check)
    assert count == failed_call
    assert not any(call[0] in {'restart','daemon-reload','stop','start'} for call in commands)
    assert not (units/(module.WEB+'.d')).exists()
    assert not (root/'web-activation.json').exists()
    assert (root/'venv').resolve() == baseline/'venv'
    assert config.read_bytes() == before


@pytest.mark.parametrize('check_only', [False, True])
def test_legacy_web_cli_routes_through_shared_component_gate(monkeypatch, check_only):
    calls = []
    release_id, revision = 'b'*12+'-20261110T150000Z-3', 'b'*40
    def forbidden(*args, **kwargs):
        raise AssertionError('Legacy CLI must delegate before direct activation or filesystem access')
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    monkeypatch.setattr(module.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(module.sys, 'argv', ['activate-web.py','--activate',release_id,
                                           '--revision',revision] + (['--check'] if check_only else []))
    monkeypatch.setattr(module, 'dispatch_legacy', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(module, 'activate', forbidden)
    monkeypatch.setattr(module, 'validate_paths', forbidden)
    monkeypatch.setattr(module, 'Path', forbidden)
    monkeypatch.setattr(module, 'ROOT', object())
    module.main()
    assert calls == [(('web',release_id,revision), {'check_only':check_only})]
