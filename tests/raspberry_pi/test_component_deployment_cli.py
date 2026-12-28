"""Exercise the generic deployment CLI without contacting or changing a Pi."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
sys.path.insert(0, str(DEPLOY))
try:
    SPEC = importlib.util.spec_from_file_location('deployment_cli_tests', DEPLOY / 'deploy-components.py')
    cli = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(cli)
finally:
    sys.path.remove(str(DEPLOY))

REVISION = 'b' * 40
RELEASE_ID = 'bbbbbbbbbbbb-20261110T120000Z-42'
RUN_SUBPROCESS = subprocess.run


def manifest(revision='a', content='a', source='pi/pendulum_pi/static/logbook.js'):
    return {
        'schema': 1, 'source_revision': revision * 40,
        'python': 'synthetic-python', 'platform': 'synthetic-arm64', 'dependencies': [],
        'source': {source: {'sha256': content * 64, 'size': 12}},
        'environment': {}, 'deployment': {},
    }


def plan(route):
    owners = {'none': [], 'web': ['logbook-ui'], 'analysis-web': ['logbook'], 'full': ['pi'],
              'sensors-motion': ['pi-sensors', 'pi-motion']}[route]
    requirements = cli._registry.backup_requirements(owners, route=route)
    return {
        'route': route, 'plan_id': 'synthetic-plan', 'full_reasons': [],
        'restart_services': list(cli.route_policy(route)['restarts']),
        'protected_services': [], 'capture_interruption': route == 'full',
        'components': owners, 'backup_requirements': requirements,
        'backup_policy': requirements['policy'],
    }


def forbidden(*args, **kwargs):
    pytest.fail('Unexpected system/backend action')


@pytest.fixture
def offline(tmp_path, monkeypatch):
    baseline = tmp_path / 'baseline.json'
    candidate = tmp_path / 'candidate.json'
    baseline.write_text(json.dumps(manifest()))
    candidate.write_text(json.dumps(manifest('b', 'b')))
    monkeypatch.setattr(cli, 'live_plan', forbidden)
    monkeypatch.setattr(cli, 'backend', forbidden)
    monkeypatch.setattr(cli, 'source_revision', forbidden)
    monkeypatch.setattr(cli.subprocess, 'run', forbidden)
    return ['--baseline-manifest', str(baseline), '--candidate-manifest', str(candidate)]


def test_offline_defaults_to_readonly_inventory_plan(offline, tmp_path, capsys):
    before = {str(path): path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    cli.main(offline)
    report = json.loads(capsys.readouterr().out)
    assert report['route'] == 'web'
    assert report['mode'] == 'offline_inventory_plan_only'
    assert report['contract_status'] == 'not_checked'
    assert 'backup_status' not in report
    assert {str(path): path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()} == before


def test_offline_service_manifest_overrides_producer_baseline(offline, tmp_path, capsys):
    active = tmp_path / 'web.json'
    active.write_text(json.dumps(manifest('c', 'b')))
    cli.main(offline + ['--service-manifest', f'web={active}'])
    report = json.loads(capsys.readouterr().out)
    assert report['route'] == 'none'
    assert report['service_revisions']['web'] == 'c' * 40


@pytest.mark.parametrize('extra', [
    ['--check'], ['--activate', '--route', 'web'], ['--route', 'web'],
    ['--release', RELEASE_ID], ['--revision', REVISION], ['--expect-plan', 'old'],
])
def test_offline_cannot_authorize_live_actions(offline, extra):
    with pytest.raises(SystemExit) as error:
        cli.main(offline + extra)
    assert error.value.code == 2


@pytest.mark.parametrize('service_args', [
    ['--service-manifest', 'web'],
    ['--service-manifest', 'web=one', '--service-manifest', 'web=two'],
])
def test_offline_service_arguments_must_be_unique_and_well_formed(offline, service_args, tmp_path):
    # Duplicate detection follows reading the first manifest, so use a valid file.
    values = [value.replace('=one', '=' + str(tmp_path / 'baseline.json')) for value in service_args]
    with pytest.raises(SystemExit) as error:
        cli.main(offline + values)
    assert error.value.code == 2


def test_offline_refuses_symlink_manifests(offline, tmp_path):
    link = tmp_path / 'linked.json'
    link.symlink_to(tmp_path / 'candidate.json')
    with pytest.raises(ValueError, match='regular file'):
        cli.main(offline[:2] + ['--candidate-manifest', str(link)])


@pytest.mark.parametrize('unit_changed', [False, True])
def test_offline_full_plan_classifies_raw_impact(offline, capsys, unit_changed):
    baseline = manifest(source='pi/pendulum_pi/recording.py')
    candidate = manifest('b', 'b', source='pi/pendulum_pi/recording.py')
    baseline['deployment'][cli.RAW_UNIT] = {'sha256': 'a' * 64, 'size': 10}
    candidate['deployment'][cli.RAW_UNIT] = {'sha256': ('b' if unit_changed else 'a') * 64, 'size': 10}
    Path(offline[1]).write_text(json.dumps(baseline))
    Path(offline[3]).write_text(json.dumps(candidate))
    cli.main(offline)
    report = json.loads(capsys.readouterr().out)
    assert report['route'] == 'full'
    assert report['capture_mode'] == ('restart' if unit_changed else 'preserve')
    assert report['capture_interruption'] is unit_changed
    assert ('raw' in report['restart_services']) is unit_changed


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / 'app'
    root.mkdir()
    monkeypatch.setattr(cli.recording_guard, 'snapshot', lambda **kw: {})
    monkeypatch.setattr(cli, 'ROOT', root)
    monkeypatch.setattr(cli, 'CONFIG', tmp_path / 'config.json')
    monkeypatch.setattr(cli, 'UNITS', tmp_path / 'units')
    monkeypatch.setattr(cli.sys, 'platform', 'linux')
    monkeypatch.setattr(cli.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(cli, 'source_revision', lambda checkout, revision: revision)
    monkeypatch.setattr(cli, 'backend', forbidden)
    monkeypatch.setattr(cli, 'check_recovery', lambda *args, **kwargs: {'state': 'satisfied'})
    monkeypatch.setattr(cli.subprocess, 'run', forbidden)
    return root, ['--release', RELEASE_ID, '--revision', REVISION]


def test_live_default_plan_does_not_create_or_open_lock(live, monkeypatch, capsys):
    root, args = live
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan('web'))
    original = Path.open

    def guarded_open(path, *args, **kwargs):
        assert path.name != 'install.lock'
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded_open)
    cli.main(args)
    assert json.loads(capsys.readouterr().out)['route'] == 'web'
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('route,expected_backend', [
    ('web', 'web'), ('analysis-web', 'logbook'), ('sensors-motion', 'logbook'),
])
@pytest.mark.parametrize('mode', ['--check', '--activate'])
def test_selective_actions_only_use_existing_route_backend(live, monkeypatch, route, expected_backend, mode):
    root, args = live
    lock = root / 'install.lock'
    lock.write_bytes(b'stable lock inode')
    inode = lock.stat().st_ino
    calls = []
    opened = []
    original_open = Path.open

    def record_open(path, *args, **kwargs):
        if path == lock:
            opened.append(args[0] if args else kwargs.get('mode', 'r'))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', record_open)
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan(route))

    def backend(name):
        assert name == expected_backend
        return SimpleNamespace(activate=lambda *args, **kwargs: calls.append((args, kwargs)))

    monkeypatch.setattr(cli, 'backend', backend)
    cli.main(args + [mode, '--route', route])
    assert opened == ['rb']
    assert len(calls) == 1
    args_called, kwargs_called = calls[0]
    assert args_called == (root / 'releases' / RELEASE_ID, REVISION)
    assert kwargs_called['check_only'] == (mode == '--check')
    assert kwargs_called['capture_guard'] is True
    assert kwargs_called.get('route') == (None if route == 'web' else route)
    assert callable(kwargs_called['recovery_check'])
    assert kwargs_called['recovery_check']() == {'state': 'satisfied'}
    assert lock.read_bytes() == b'stable lock inode'
    assert lock.stat().st_ino == inode
    assert list(root.iterdir()) == [lock]


def test_preflight_requires_existing_lock_without_creating_metadata(live, monkeypatch):
    root, args = live
    monkeypatch.setattr(cli, 'live_plan', forbidden)
    with pytest.raises(FileNotFoundError):
        cli.main(args + ['--check'])
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('extra', [['--activate'], ['--activate', '--route', 'web'],
                                  ['--check', '--expect-plan', 'stale-plan']])
def test_review_guards_stop_activation_or_stale_preflight(live, monkeypatch, extra):
    root, args = live
    (root / 'install.lock').write_bytes(b'')
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan('full'))
    expected = SystemExit if extra == ['--activate'] else ValueError
    with pytest.raises(expected):
        cli.main(args + extra)


def test_full_check_does_not_run_installer_check_or_backup(live, monkeypatch):
    root, args = live
    (root / 'install.lock').write_bytes(b'')
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan('full'))
    with pytest.raises(ValueError, match='not an activation preflight'):
        cli.main(args + ['--check'])


@pytest.mark.parametrize('mode', ['--check', '--activate'])
def test_noop_does_not_call_any_backend(live, monkeypatch, mode):
    root, args = live
    (root / 'install.lock').write_bytes(b'')
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan('none'))
    cli.main(args + [mode, '--route', 'none'])


def test_full_activation_releases_same_lock_before_existing_installer(live, monkeypatch):
    root, args = live
    lock = root / 'install.lock'
    lock.write_bytes(b'unchanged')
    inode = lock.stat().st_ino
    monkeypatch.setattr(cli, 'live_plan', lambda release, revision: plan('full'))
    calls = []

    def installer(command, *, check):
        assert command == ['bash', str(DEPLOY / 'install.sh'), '--revision', REVISION, '--activate', RELEASE_ID]
        assert check is True
        # A separate process proves the installer's lock can be acquired.
        result = RUN_SUBPROCESS([sys.executable, '-c',
                               'import fcntl,sys; f=open(sys.argv[1], "rb"); '
                               'fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)', str(lock)],
                              capture_output=True, check=True)
        calls.append(result.returncode)

    monkeypatch.setattr(cli.subprocess, 'run', installer)
    cli.main(args + ['--activate', '--route', 'full', '--expect-plan', 'synthetic-plan'])
    assert calls == [0]
    assert lock.stat().st_ino == inode
    assert lock.read_bytes() == b'unchanged'


def test_full_activation_with_capture_gap_requires_explicit_opt_in(live, monkeypatch):
    root, args = live
    (root / 'install.lock').write_bytes(b'')
    monkeypatch.setattr(cli, 'live_plan', lambda *args: dict(plan('full'), capture_mode='handover'))
    with pytest.raises(ValueError, match='explicitly authorized raw capture gap'):
        cli.main(args + ['--activate', '--route', 'full'])
    calls = []
    monkeypatch.setattr(cli.subprocess, 'run', lambda command, *, check: calls.append(command))
    cli.main(args + ['--activate', '--route', 'full', '--allow-capture-gap'])
    assert calls[0][-1] == '--allow-capture-gap'


def test_live_full_plan_reports_preserved_raw_release(monkeypatch, tmp_path):
    producer, candidate = manifest(), manifest('b')
    candidate['deployment'][cli.RAW_UNIT] = {'sha256': 'b' * 64, 'size': 10}
    raw = manifest('c')
    raw_release = tmp_path / 'raw'
    release = tmp_path / 'candidate'
    monkeypatch.setattr(cli, 'installed_state', lambda **kwargs: {'producer': producer, 'active': {}})
    monkeypatch.setattr(cli, 'verify', lambda path, revision=None: raw if path == raw_release else candidate)
    monkeypatch.setattr(cli, 'recovery_status', lambda *args, **kwargs: {'status': 'ready'})
    def capture_change(root, units, candidate, *, verify):
        assert verify(raw_release) == raw
        return 'preserve'
    monkeypatch.setattr(cli, 'capture_change', capture_change)
    report = cli.live_plan(release, REVISION)
    assert report['route'] == 'full'
    assert report['capture_mode'] == 'preserve'
    assert report['capture_interruption'] is False
    assert report['service_revisions']['raw'] == 'c' * 40
    assert 'raw' in report['protected_services']
    assert 'raw' not in report['restart_services']


@pytest.mark.parametrize('unit_changed', [False, True])
def test_live_full_plan_reports_recovery_disabled_on_receiver_only_station(monkeypatch, tmp_path, unit_changed):
    producer, candidate = manifest(), manifest('b')
    if unit_changed:
        candidate['deployment']['pendulum-i2c-recovery.service'] = {'sha256': 'b' * 64, 'size': 10}
    (tmp_path / 'config.json').write_text('{"motion_enabled": false, "sensors_enabled": false, "oled_enabled": false}')
    state = {'producer': producer, 'active': {}, 'releases': {}, 'producer_release': tmp_path / 'baseline'}
    monkeypatch.setattr(cli, 'installed_state', lambda **kwargs: state)
    monkeypatch.setattr(cli, 'verify', lambda *args: candidate)
    monkeypatch.setattr(cli, 'recovery_status', lambda *args, **kwargs: {'status': 'ready'})
    monkeypatch.setattr(cli, 'systemd_property', lambda unit, key:
                        {'UnitFileState': 'enabled-runtime', 'ActiveState': 'active'}[key])
    monkeypatch.setattr(cli.recorder_release, 'actions', lambda *args, **kwargs:
                        {'sensors': 'disabled', 'motion': 'disabled'})

    report = cli.live_plan(tmp_path, REVISION)

    assert report['route'] == 'full'
    assert report['actions']['i2c-recovery'] == 'disable'
    assert 'i2c-recovery' in report['target_services']
    assert 'i2c-recovery' not in report['restart_services']


def test_web_source_contract_uses_active_web_not_producer(monkeypatch, tmp_path):
    producer, web, candidate = manifest(), manifest('c'), manifest('b')
    calls = []
    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(
        compatible=lambda left, right: calls.append((name, left, right))))
    report = cli.source_contract(plan('web'), {'producer': producer, 'active': {'web': web}},
                                 tmp_path / 'release', candidate)
    assert calls == [('web', web, candidate)]
    assert report['route'] == 'web'
    assert report['contract_status'] == 'source_compatible_live_preflight_required'
    assert report['plan_id'] == cli.fingerprint({key: value for key, value in report.items() if key != 'plan_id'})


def test_logbook_source_contract_runs_global_and_ast_checks(monkeypatch, tmp_path):
    producer, candidate = manifest(), manifest('b')
    old, new = tmp_path / 'old', tmp_path / 'new'
    calls = []
    activator = SimpleNamespace(
        compatible=lambda *args: calls.append(('global', args)),
        analysis_contract=lambda *args: calls.append(('ast', args)))
    monkeypatch.setattr(cli, 'backend', lambda name: activator if name == 'logbook' else forbidden())
    report = cli.source_contract(plan('analysis-web'), {'producer': producer, 'producer_release': old}, new, candidate)
    assert calls == [('global', (producer, candidate)), ('ast', (old, new, producer, candidate))]
    assert report['route'] == 'analysis-web'


@pytest.mark.parametrize('route', ['web', 'analysis-web'])
def test_selective_contract_rejection_returns_explicit_full_report(monkeypatch, tmp_path, route):
    def reject(*args):
        raise ValueError('synthetic incompatible input')

    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(compatible=reject))
    report = cli.source_contract(plan(route), {'producer': manifest(), 'active': {'web': manifest()}},
                                 tmp_path, manifest('b'))
    assert report['route'] == 'full'
    assert report['restart_services'] == list(cli.route_policy('full')['restarts'])
    assert report['backup_policy'] == 'full'
    assert report['backup_requirements']['policy'] == 'full'
    assert report['capture_interruption'] is True
    assert report['contract_status'] == 'full_installer_required'
    assert any('synthetic incompatible input' in reason for reason in report['full_reasons'])


def test_logbook_ast_rejection_also_requires_full_review(monkeypatch, tmp_path):
    def reject(*args):
        raise SyntaxError('synthetic forbidden AST change')

    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(
        compatible=lambda *args: None, analysis_contract=reject))
    report = cli.source_contract(plan('analysis-web'),
                                 {'producer': manifest(), 'producer_release': tmp_path / 'old'},
                                 tmp_path / 'new', manifest('b'))
    assert report['route'] == 'full'
    assert any('forbidden AST change' in reason for reason in report['full_reasons'])


def test_live_plan_uses_verified_installed_state_and_candidate(monkeypatch, tmp_path):
    producer, active, candidate = manifest(), manifest('c'), manifest('b')
    state = {'producer': producer, 'active': {'web': active}, 'producer_release': tmp_path / 'producer'}
    release = tmp_path / 'candidate'
    calls = []
    monkeypatch.setattr(cli, 'installed_state', lambda **kwargs: state)
    monkeypatch.setattr(cli, 'verify', lambda path, revision: candidate)
    monkeypatch.setattr(cli, 'plan_deployment', lambda *args: calls.append(args) or plan('web'))
    monkeypatch.setattr(cli, 'source_contract', lambda report, actual, path, item: (
        calls.append((actual, path, item)) or report))
    assert cli.live_plan(release, REVISION)['route'] == 'web'
    assert calls == [(producer, candidate, {'web': active}), (state, release, candidate)]


def test_receipt_availability_changes_status_without_invalidating_plan(monkeypatch, tmp_path):
    source = 'pi/pendulum_pi/web.py'
    baseline = manifest(source=source)
    state = {'producer': baseline, 'active': {'web': baseline}}
    monkeypatch.setattr(cli, 'installed_state', lambda **kwargs: state)
    monkeypatch.setattr(cli, 'verify', lambda *args: manifest('b', 'b', source))
    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(compatible=lambda *args: None))
    statuses = iter([{'status': 'required'}, {'status': 'ready', 'evidence': {'snapshot_id': 'synthetic'}}])
    monkeypatch.setattr(cli, 'recovery_status', lambda *args, **kwargs: next(statuses))
    before = cli.live_plan(tmp_path, REVISION)
    after = cli.live_plan(tmp_path, REVISION)
    assert before['backup_status']['status'] == 'required'
    assert after['backup_status']['status'] == 'ready'
    assert before['backup_status']['next_step']['action'] == 'capture_backup'
    assert before['backup_status']['next_step']['argv'][-3:] == [
        '--scopes', 'configuration,logbook', '--publish-receipt']
    assert after['backup_status']['next_step'] == {'action': 'reuse_verified_receipts'}
    assert before['plan_id'] == after['plan_id']
    assert {key: value for key, value in before.items() if key != 'backup_status'} == {
        key: value for key, value in after.items() if key != 'backup_status'}


@pytest.mark.parametrize('route,owners,scope_args', [
    ('analysis-web', ['logbook'], ['--scopes', 'logbook']),
    ('web', ['pi-web'], ['--scopes', 'configuration,logbook']),
    ('web', ['pi-history'], []),
    ('full', ['pi'], []),
])
def test_backup_guidance_uses_policy_independently_of_restart_route(route, owners, scope_args):
    requirements = cli._registry.backup_requirements(owners, route=route)
    assert cli.backup_next_step(requirements, {'status': 'required'}) == {
        'action': 'capture_backup',
        'run_on': 'backup_computer',
        'argv': [
            'python3', 'Raspberry.Pi/deploy/backup_client.py',
            '--host', 'YOUR_SSH_ACCOUNT@YOUR_PI',
            '--destination', '/PATH/TO/Backups/Pendulum0',
            '--password-file', '/PRIVATE/PATH/pendulum-backup.key',
            *scope_args, '--publish-receipt',
        ],
    }
    assert cli.backup_next_step(requirements, {'status': 'ready'}) == {
        'action': 'reuse_verified_receipts'}


def test_static_web_guidance_needs_no_backup_even_when_web_restarts():
    requirements = cli._registry.backup_requirements(['logbook-ui'], route='web')
    assert cli.backup_next_step(requirements, {'status': 'ready'}) == {'action': 'no_backup_required'}


@pytest.mark.parametrize('route', ['web', 'analysis-web', 'full'])
@pytest.mark.parametrize('mode', ['--check', '--activate'])
def test_missing_recovery_proof_blocks_backend_and_installer(live, monkeypatch, route, mode):
    root, args = live
    (root / 'install.lock').write_bytes(b'')
    monkeypatch.setattr(cli, 'live_plan', lambda *args: plan(route))
    checked = []

    def reject(requirements, **kwargs):
        checked.append(requirements)
        raise ValueError('Synthetic recovery proof required')

    monkeypatch.setattr(cli, 'check_recovery', reject)
    with pytest.raises(ValueError, match='recovery proof required'):
        cli.main(args + [mode, '--route', route])
    assert checked == [plan(route)['backup_requirements']]


@pytest.mark.parametrize('service', ['motion', 'sensors'])
def test_full_activation_does_not_infer_other_recorder_consent(live, monkeypatch, service):
    root, args = live
    (root / 'install.lock').touch()
    current = plan('full')
    current['recorder_modes'] = {service: 'restart'}
    monkeypatch.setattr(cli, 'live_plan', lambda *args: current)
    options = args + ['--activate', '--route', 'full']
    flag = f'--allow-{service}-gap'
    with pytest.raises(ValueError, match=flag):
        cli.main(options + ['--allow-capture-gap'])
    calls = []
    monkeypatch.setattr(cli.subprocess, 'run', lambda command, *, check: calls.append(command))
    cli.main(options + [flag])
    assert calls[0][-1] == flag


@pytest.mark.parametrize('mode,outcome', [('--check', None), ('--activate', 'activated'),
                                         ('--activate', 'rolled_back'), ('--activate', 'failed')])
def test_history_records_verified_selective_result_only(live, monkeypatch, mode, outcome):
    root, args = live
    (root / 'install.lock').touch()
    events = []
    monkeypatch.setattr(cli, 'live_plan', lambda *args: plan('web'))
    monkeypatch.setattr(cli.deployment_history, 'record', lambda *args: events.append(args))
    def activate(*args, on_rollback, **kwargs):
        if outcome == 'rolled_back':
            on_rollback()
        if outcome in ('rolled_back', 'failed'):
            raise ValueError('synthetic failure')
    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(activate=activate))
    if outcome in ('rolled_back', 'failed'):
        with pytest.raises(ValueError, match='synthetic failure'):
            cli.main(args + [mode, '--route', 'web'])
    else:
        cli.main(args + [mode, '--route', 'web'])
    assert events == ([] if mode == '--check' else [(root, REVISION, 'web', ('web',), outcome)])


@pytest.mark.parametrize('route,excluded', [('web', ('web',)), ('sensors-motion', ('sensors', 'motion'))])
def test_guard_only_excludes_explicit_targets(live, monkeypatch, route, excluded):
    root, args = live
    (root / 'install.lock').touch()
    calls = []
    def snapshot(*, config, exclude):
        assert config == cli.CONFIG and exclude == excluded
        return {'example': 1}
    def activate(*args, verify_recorders, on_rollback, **kwargs):
        verify_recorders()
        on_rollback()
        raise ValueError('synthetic rollback')
    monkeypatch.setattr(cli.recording_guard, 'snapshot', snapshot)
    monkeypatch.setattr(cli.recording_guard, 'progress', calls.append)
    monkeypatch.setattr(cli, 'backend', lambda name: SimpleNamespace(activate=activate))
    monkeypatch.setattr(cli, 'live_plan', lambda *args: plan(route))
    with pytest.raises(ValueError, match='synthetic rollback'):
        cli.main(args + ['--activate', '--route', route])
    assert calls == [{'example': 1}] * 2
