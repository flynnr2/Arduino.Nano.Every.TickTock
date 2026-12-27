"""Synthetic, offline checks of deployment impact and active release provenance."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
SPEC = importlib.util.spec_from_file_location('component_deployment_tests', DEPLOY / 'component_deployment.py')
deployment = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deployment)


def entry(letter='a', size=12):
    return {'sha256': letter * 64, 'size': size}


def manifest(revision='a'):
    return {
        'schema': 1, 'source_revision': revision * 40,
        'python': 'synthetic-python-3.11', 'platform': 'synthetic-arm64',
        'dependencies': [{'name': 'synthetic-package', 'version': '1'}],
        'source': {}, 'environment': {}, 'deployment': {},
    }


def changed(path, *, section='source'):
    baseline = manifest()
    baseline[section][path] = entry()
    candidate = copy.deepcopy(baseline)
    candidate['source_revision'] = 'b' * 40
    candidate[section][path] = entry('b')
    return baseline, candidate


@pytest.mark.parametrize('staged,canonical', [
    ('pi/pendulum_pi/logbook.py', 'Raspberry.Pi/pendulum_pi/logbook.py'),
    ('pi/build/lib/pendulum_pi/static/logbook.js', 'Raspberry.Pi/pendulum_pi/static/logbook.js'),
    ('runtime/pendulum_analysis/operator_context.py', 'pendulum_analysis/operator_context.py'),
    ('runtime/build/lib/pendulum_analysis/operator_context.py', 'pendulum_analysis/operator_context.py'),
    ('pi/pendulum_analysis/air_density.py', 'pendulum_analysis/air_density.py'),
    ('pi/pyproject.toml', 'Raspberry.Pi/pyproject.toml'),
    ('deployment/pendulum-motion.service', 'Raspberry.Pi/deploy/pendulum-motion.service'),
    ('unclassified/input.py', None),
])
def test_source_path(staged, canonical):
    assert deployment.source_path(staged) == canonical


@pytest.mark.parametrize('path,route,affected,backup', [
    ('pi/pendulum_pi/static/logbook.js', 'web', ['web'], 'none'),
    ('pi/pendulum_pi/static/live.js', 'web', ['web'], 'none'),
    ('pi/pendulum_pi/web.py', 'web', ['web'], 'component'),
    ('pi/pendulum_pi/history.py', 'web', ['web'], 'full'),
    ('pi/pendulum_pi/logbook.py', 'analysis-web', ['analyze', 'web'], 'component'),
    ('runtime/pendulum_analysis/operator_context.py', 'analysis-web', ['analyze', 'web'], 'none'),
    ('pi/pendulum_pi/service.py', 'acquire', ['acquire'], 'none'),
    ('pi/pendulum_pi/gps_health.py', 'acquire', ['acquire'], 'none'),
    ('pi/pendulum_pi/storage.py', 'storage', ['storage'], 'full'),
    ('pi/pendulum_pi/thingspeak.py', 'thingspeak', ['thingspeak'], 'none'),
    ('pi/pendulum_pi/motion_logger.py', 'motion', ['motion'], 'full'),
    ('pi/pendulum_pi/motion_recording.py', 'motion', ['motion'], 'full'),
    ('pi/pendulum_pi/peripherals.py', 'full', ['sensors', 'oled'], 'full'),
    ('pi/pendulum_pi/font5x7.py', 'oled', ['oled'], 'none'),
    ('pi/pendulum_pi/service_health.py', 'web', ['web'], 'component'),
    ('pi/pendulum_pi/analysis.py', 'analyze', ['analyze'], 'full'),
    ('pi/pendulum_pi/sensor_history.py', 'full', list(deployment.SERVICE_NAMES), 'full'),
    ('pi/pendulum_pi/time_health.py', 'full', ['acquire', 'analyze', 'oled', 'web', 'thingspeak'], 'full'),
    ('pi/pendulum_pi/arbitrary_new_module.py', 'full', list(deployment.SERVICE_NAMES), 'full'),
])
def test_component_routes_preserve_lifecycle_and_backup_policies(path, route, affected, backup):
    plan = deployment.plan_deployment(*changed(path))
    assert plan['route'] == route
    assert plan['affected_services'] == affected
    assert plan['backup_policy'] == backup
    assert plan['backup_requirements']['policy'] == backup
    scopes = (['configuration', 'logbook'] if path.endswith(('/web.py', '/service_health.py')) else ['logbook']) if backup == 'component' else []
    assert plan['backup_requirements']['scopes'] == scopes
    expected = list(deployment.SERVICE_NAMES) if route == 'full' else affected
    assert plan['target_services'] == expected
    assert plan['restart_services'] == ([] if route == 'thingspeak' else expected)
    if route == 'thingspeak':
        assert plan['actions']['thingspeak'] == 'next_scheduled_run'
    assert plan['capture_interruption'] == (route == 'full')
    assert plan['protected_services'] == [s for s in deployment.SERVICE_NAMES if s not in expected]
    assert plan['optional_services'] == ['thingspeak']
    assert plan['contract_status'] == 'not_checked'


def test_revision_difference_alone_does_not_restart_services():
    baseline = manifest('f')
    candidate = manifest('a')
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'none'
    assert plan['restart_services'] == []
    assert plan['backup_policy'] == 'none'
    assert plan['producer_revision'] != plan['candidate_revision']
    assert plan == deployment.plan_deployment(baseline, candidate)


@pytest.mark.parametrize('route', ['none', 'web', 'analysis-web', 'full'])
def test_packaged_source_with_empty_runtime_impact_requires_full_review(monkeypatch, route):
    monkeypatch.setitem(deployment.COMPONENTS, 'synthetic-empty-impact', dict(
        paths=('Raspberry.Pi/pendulum_pi/synthetic.py',), requires=(), python=(), dashboard=(),
        deployment=dict(services=(), route=route)))
    plan = deployment.plan_deployment(*changed('pi/pendulum_pi/synthetic.py'))
    assert plan['route'] == 'full'
    assert any('no deployment contract' in reason for reason in plan['full_reasons'])


def test_rollback_uses_inventory_difference_not_revision_order():
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    baseline['source_revision'], candidate['source_revision'] = 'f' * 40, 'a' * 40
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'web'


def test_active_service_inventories_do_not_reintroduce_unrelated_producer_drift():
    baseline = manifest()
    baseline['source'] = {
        'pi/pendulum_pi/logbook.py': entry(),
        'pi/pendulum_pi/static/logbook.js': entry(),
    }
    current = copy.deepcopy(baseline)
    current['source_revision'] = 'b' * 40
    current['source']['pi/pendulum_pi/logbook.py'] = entry('b')
    candidate = copy.deepcopy(current)
    candidate['source_revision'] = 'c' * 40
    candidate['source']['pi/pendulum_pi/static/logbook.js'] = entry('c')
    plan = deployment.plan_deployment(baseline, candidate, {'analyze': current, 'web': current})
    assert plan['route'] == 'web'
    assert plan['components'] == ['logbook-ui']
    assert plan['affected_services'] == ['web']
    assert plan['service_revisions']['analyze'] == 'b' * 40
    assert {reason['current_revision'] for reason in plan['reasons']} == {'b' * 40}


def test_service_baseline_can_require_change_when_producer_matches_candidate():
    baseline, old_web = changed('pi/pendulum_pi/static/logbook.js')
    plan = deployment.plan_deployment(baseline, baseline, {'web': old_web})
    assert plan['route'] == 'web'
    assert plan['affected_services'] == ['web']


def test_mixed_sources_union_runtime_ownership_without_validation_dependencies():
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    candidate['source']['pi/pendulum_pi/logbook.py'] = entry('b')
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'analysis-web'
    assert set(plan['components']) == {'logbook-ui', 'logbook'}
    assert plan['affected_services'] == ['analyze', 'web']
    assert 'analysis-contracts' not in plan['components']


@pytest.fixture
def release_source(tmp_path):
    def write(label, filename, text):
        source = 'pi/pendulum_pi/' + filename
        inventory_name = 'lib/python3.11/site-packages/pendulum_pi/' + filename
        root = tmp_path / label
        installed = root / 'venv' / inventory_name
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_text(text)
        digest = {'sha256': hashlib.sha256(text.encode()).hexdigest(), 'size': len(text.encode())}
        contents = manifest(label)
        contents['source'][source] = digest.copy()
        contents['environment'][inventory_name] = digest.copy()
        return root, contents

    return write


SENSOR_EDIT = ('values = {"pressure_hPa": pressure}', 'values = {"pressure_hPa": round(pressure, 2)}')
OLED_EDIT = ('next_attempt = last_good + 1', 'next_attempt = last_good + 2')


@pytest.mark.parametrize('extra,route,targets', [
    (None, 'sensors-motion-oled', ['sensors', 'motion', 'oled']),
    ('static/live.js', 'web-sensors-motion-oled', ['web', 'sensors', 'motion', 'oled']),
    ('analysis.py', 'analyze-sensors-motion-oled', ['analyze', 'sensors', 'motion', 'oled']),
    ('logbook.py', 'analysis-web-sensors-motion-oled', ['analyze', 'web', 'sensors', 'motion', 'oled']),
])
def test_worker_routes_combine_without_mapping_to_full(release_source, extra, route, targets):
    original = (DEPLOY.parent / 'pendulum_pi/peripherals.py').read_text()
    old_root, old = release_source('a', 'peripherals.py', original)
    new_root, new = release_source('b', 'peripherals.py', original.replace(*SENSOR_EDIT).replace(*OLED_EDIT))
    new['source']['pi/pendulum_pi/motion_recording.py'] = entry('b')
    if extra:
        new['source']['pi/pendulum_pi/' + extra] = entry('b')
    plan = deployment.plan_deployment(old, new, source_releases={'producer': old_root, 'candidate': new_root})
    assert plan['route'] == route
    assert plan['restart_services'] == targets
    assert {'raw', 'acquire', 'i2c-recovery', 'storage'} <= set(plan['protected_services'])
    assert plan['capture_interruption'] is False


def test_worker_sources_are_compared_with_each_active_release(release_source):
    original = (DEPLOY.parent / 'pendulum_pi/peripherals.py').read_text()
    old_root, old = release_source('a', 'peripherals.py', original)
    sensors_root, sensors = release_source('b', 'peripherals.py', original.replace(*SENSOR_EDIT))
    new_root, new = release_source('c', 'peripherals.py', original.replace(*SENSOR_EDIT).replace(*OLED_EDIT))
    new['source']['pi/pendulum_pi/motion_logger.py'] = entry('c')
    plan = deployment.plan_deployment(old, new, {'sensors': sensors},
                                      source_releases={'producer': old_root, 'candidate': new_root,
                                                       'sensors': sensors_root})
    assert plan['route'] == 'motion-oled'
    assert plan['affected_services'] == plan['restart_services'] == ['motion', 'oled']
    assert plan['service_revisions']['sensors'] == sensors['source_revision']


@pytest.mark.parametrize('edit,route', [
    (SENSOR_EDIT, 'sensors'),
    (OLED_EDIT, 'oled'),
    (('"updated_utc": utc_now()', '"updated_utc": None'), 'full'),
    (('return bus, sensor', 'return None, sensor'), 'full'),
])
def test_shared_peripherals_changes_require_verified_worker_body(release_source, edit, route):
    original = (DEPLOY.parent / 'pendulum_pi/peripherals.py').read_text()
    modified = original.replace(*edit)
    assert modified != original
    old_root, old = release_source('a', 'peripherals.py', original)
    new_root, new = release_source('b', 'peripherals.py', modified)
    if edit[0] == 'return bus, sensor':
        # Recorded source, installed inventory and file bytes need to agree.
        new['environment']['lib/python3.11/site-packages/pendulum_pi/peripherals.py'] = entry('c')
    plan = deployment.plan_deployment(old, new, source_releases={'producer': old_root, 'candidate': new_root})
    assert plan['route'] == route
    if route != 'full':
        assert plan['restart_services'] == [route]
        assert {'raw', 'acquire'} <= set(plan['protected_services'])


@pytest.mark.parametrize('edit,route', [
    (("raise ValueError('Expected a 128x64", "raise ValueError('Expected a 128×64"), 'oled'),
    (('import math', 'import math\nprint("import side effect")'), 'full'),
])
def test_oled_display_changes_preserve_sensor_imports(release_source, edit, route):
    original = (DEPLOY.parent / 'pendulum_pi/oled.py').read_text()
    updated = original.replace(*edit)
    assert updated != original
    old_root, old = release_source('a', 'oled.py', original)
    new_root, new = release_source('b', 'oled.py', updated)
    plan = deployment.plan_deployment(old, new, source_releases={'producer': old_root, 'candidate': new_root})
    assert plan['route'] == route
    if route == 'oled':
        assert {'raw', 'acquire', 'sensors', 'motion'} <= set(plan['protected_services'])
        assert plan['backup_policy'] == 'none'


@pytest.mark.parametrize('section,path', [
    ('environment', 'lib/python3.11/site-packages/pendulum_pi/static/logbook.js'),
    ('source', 'pi/pendulum_pi/static/logbook.js'),
])
def test_actual_source_or_installed_environment_change_is_counted(section, path):
    assert deployment.plan_deployment(*changed(path, section=section))['route'] == 'web'


def test_packaged_motion_unit_requires_full_activation():
    baseline = manifest()
    candidate = manifest('b')
    candidate['deployment']['pendulum-motion.service'] = entry()
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'full'
    assert plan['affected_services'] == ['motion']
    assert 'motion' in plan['restart_services']


@pytest.mark.parametrize('field,value', [
    ('python', 'synthetic-python-3.12'), ('platform', 'synthetic-other-platform'),
    ('dependencies', [{'name': 'synthetic-package', 'version': '2'}]),
])
def test_runtime_prerequisites_require_full_route(field, value):
    baseline = manifest()
    candidate = copy.deepcopy(baseline)
    candidate[field] = value
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'full'
    assert any(field in reason for reason in plan['full_reasons'])


@pytest.mark.parametrize('section,path', [
    ('deployment', 'pendulum.conf'), ('deployment', 'pendulum-web.service'),
    ('environment', 'bin/python3.11'),
    ('environment', 'lib/python3.11/site-packages/third_party/module.py'),
    ('source', 'unexpected/source.py'),
])
def test_unclassified_or_interpreter_inputs_require_full_route(section, path):
    plan = deployment.plan_deployment(*changed(path, section=section))
    assert plan['route'] == 'full'
    assert plan['full_reasons']


@pytest.mark.parametrize('path', [
    'bin/pendulum', 'pyvenv.cfg',
    'lib/python3.11/site-packages/synthetic.dist-info/RECORD',
    'lib/python3.11/site-packages/synthetic.dist-info/direct_url.json',
])
def test_existing_environment_relocation_exceptions(path):
    assert deployment.plan_deployment(*changed(path, section='environment'))['route'] == 'none'


def test_generated_source_must_match_canonical_copy():
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    key = 'pi/build/lib/pendulum_pi/static/logbook.js'
    baseline['source'][key] = entry()
    candidate['source'][key] = entry('b')
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'web'
    candidate['source'][key] = entry('c')
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'full'
    assert any('Generated source' in reason for reason in plan['full_reasons'])


def test_paired_constraints_regeneration_preserves_runtime_route():
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    for value, item in ((baseline, entry()), (candidate, entry('b'))):
        value['source']['deployment/baseline-constraints.txt'] = item.copy()
        value['deployment']['baseline-constraints.txt'] = item.copy()
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'web'
    candidate['deployment']['baseline-constraints.txt'] = entry('c')
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


def test_new_registry_component_uses_generic_planner_without_granting_preflight(monkeypatch):
    monkeypatch.setitem(deployment.COMPONENTS, 'synthetic-feature', {
        'paths': ('Raspberry.Pi/pendulum_pi/synthetic.py',),
        'requires': ('pi',), 'deployment': {'services': ('web',), 'route': 'web'},
    })
    plan = deployment.plan_deployment(*changed('pi/pendulum_pi/synthetic.py'))
    assert plan['components'] == ['synthetic-feature']
    assert plan['route'] == 'web'
    assert plan['contract_status'] == 'not_checked'
    assert plan['affected_services'] == ['web']


def test_missing_runtime_contract_is_conservative(monkeypatch):
    monkeypatch.setitem(deployment.COMPONENTS, 'synthetic-no-contract', {
        'paths': ('Raspberry.Pi/pendulum_pi/synthetic.py',), 'requires': (),
    })
    plan = deployment.plan_deployment(*changed('pi/pendulum_pi/synthetic.py'))
    assert plan['route'] == 'full'
    assert any('No deployment contract' in reason for reason in plan['full_reasons'])


def test_longest_registry_prefix_owns_new_packaged_source(monkeypatch):
    monkeypatch.setitem(deployment.COMPONENTS, 'synthetic-prefix', {
        'paths': (), 'prefixes': ('Raspberry.Pi/pendulum_pi/synthetic/',),
        'requires': ('pi',), 'deployment': {'services': ('web',), 'route': 'web'},
    })
    plan = deployment.plan_deployment(*changed('pi/pendulum_pi/synthetic/feature.py'))
    assert plan['components'] == ['synthetic-prefix']
    assert plan['route'] == 'web'


def test_removed_runtime_source_is_a_change():
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    candidate['source'].clear()
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'web'


@pytest.mark.parametrize('bad', [
    {'sha256': 'invalid', 'size': 12}, {'sha256': 'b' * 64, 'size': -1},
    {'symlink': 'elsewhere'},
])
def test_changed_runtime_source_requires_regular_file_inventory(bad):
    baseline, candidate = changed('pi/pendulum_pi/static/logbook.js')
    candidate['source']['pi/pendulum_pi/static/logbook.js'] = bad
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


@pytest.mark.parametrize('field,value', [
    ('schema', 2), ('source_revision', 'uncommitted'), ('source', []),
    ('environment', None), ('deployment', []), ('dependencies', None),
    ('python', None), ('platform', None),
    ('source', {'../escape': entry()}),
])
def test_malformed_manifest_cannot_produce_plan(field, value):
    candidate = manifest()
    candidate[field] = value
    with pytest.raises(ValueError):
        deployment.plan_deployment(manifest(), candidate)


def test_unknown_active_service_is_refused():
    with pytest.raises(ValueError, match='Unknown active service'):
        deployment.plan_deployment(manifest(), manifest(), {'synthetic-service': manifest()})


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'a' * 40, None])
def test_release_path_rejects_invalid_ids(tmp_path, name):
    with pytest.raises(ValueError, match='release ID'):
        deployment.release_path(tmp_path, name)


RELEASE_ID = 'bbbbbbbbbbbb-20261110T120000Z-42'


@pytest.mark.parametrize('level', ['root', 'releases', 'release'])
def test_release_path_rejects_managed_directory_symlinks(tmp_path, level):
    root = tmp_path / 'app'
    path = root / 'releases' / RELEASE_ID
    path.mkdir(parents=True)
    selected = {'root': root, 'releases': root / 'releases', 'release': path}[level]
    moved = selected.with_name(selected.name + '-actual')
    selected.rename(moved)
    selected.symlink_to(moved)
    with pytest.raises(ValueError, match='symlink'):
        deployment.release_path(root, RELEASE_ID)


@pytest.fixture
def provenance(tmp_path):
    def create(service):
        root = tmp_path / 'app'
        units = tmp_path / 'units'
        release = root / 'releases' / RELEASE_ID
        release.mkdir(parents=True)
        current = manifest('b')
        payload = json.dumps(current).encode()
        (release / 'manifest.json').write_bytes(payload)
        label = 'analysis' if service == 'analyze' else service
        directory = units / f'pendulum-{service}.service.d'
        directory.mkdir(parents=True)
        drop = directory / f'90-pendulum-{label}-release.conf'
        config = tmp_path / 'pendulum.conf'
        drop.write_text(deployment.override_text(release, service, config))
        receipt = root / f'{label}-activation.json'
        receipt.write_text(json.dumps({
            'release_id': RELEASE_ID, 'producer_revision': 'a' * 40,
            f'{label}_revision': 'b' * 40,
            'manifest_sha256': hashlib.sha256(payload).hexdigest(),
        }))
        pointer = root / f'{label}-installed-manifest.json'
        pointer.symlink_to(release / 'manifest.json')
        calls = []

        def verify(path, revision):
            calls.append((path, revision))
            assert path == release
            assert revision == 'b' * 40
            return current

        return dict(root=root, units=units, release=release, config=config, drop=drop,
                    receipt=receipt, pointer=pointer, current=current, verify=verify, calls=calls)
    return create


def resolve(service, state):
    return deployment.service_release(service, state['root'] / 'baseline', manifest(),
                                      **{key: state[key] for key in ('root', 'config', 'units', 'verify')})


@pytest.mark.parametrize('service', ['web', 'analyze', 'sensors', 'motion', 'oled'])
def test_verified_active_service_release(provenance, service):
    state = provenance(service)
    assert resolve(service, state) == (state['release'], state['current'], str(state['drop']))
    assert state['calls'] == [(state['release'], 'b' * 40)]


@pytest.mark.parametrize('service', ['web', 'analyze'])
@pytest.mark.parametrize('revision', ['absent', None, 'b' * 39, 'B' * 40, 'not-a-commit'])
def test_active_receipt_requires_complete_commit_revision(provenance, service, revision):
    state = provenance(service)
    label = 'analysis' if service == 'analyze' else service
    receipt = json.loads(state['receipt'].read_text())
    if revision == 'absent':
        receipt.pop(f'{label}_revision')
    else:
        receipt[f'{label}_revision'] = revision
    state['receipt'].write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match='activation revision'):
        resolve(service, state)
    assert state['calls'] == []


@pytest.mark.parametrize('service', ['web', 'analyze'])
def test_verified_manifest_must_match_receipt_revision(provenance, service):
    state = provenance(service)
    calls = []

    def wrong_revision(path, revision):
        calls.append((path, revision))
        return manifest('c')

    state['verify'] = wrong_revision
    with pytest.raises(ValueError, match='differs from its activation revision'):
        resolve(service, state)
    assert calls == [(state['release'], 'b' * 40)]


def test_packaged_analysis_module_without_runtime_ownership_requires_full():
    plan = deployment.plan_deployment(*changed('runtime/pendulum_analysis/synthetic.py'))
    assert plan['route'] == 'full'
    assert any('no deployment contract' in reason for reason in plan['full_reasons'])


@pytest.mark.parametrize('service', ['web', 'analyze'])
def test_absent_service_override_uses_producer(tmp_path, service):
    baseline = manifest()
    def must_not_verify(*args):
        pytest.fail('No selective release should be verified')
    result = deployment.service_release(service, tmp_path / 'baseline', baseline, root=tmp_path,
                                        config=tmp_path / 'config', units=tmp_path / 'units',
                                        verify=must_not_verify)
    assert result == (tmp_path / 'baseline', baseline, None)


@pytest.mark.parametrize('fault', ['missing-drop', 'missing-receipt', 'dangling-pointer',
                                  'forged-hash', 'forged-producer', 'modified-override',
                                  'extra-override', 'receipt-symlink', 'directory-symlink',
                                  'release-symlink'])
def test_inconsistent_activation_provenance_refused_before_verification(provenance, fault):
    state = provenance('web')
    if fault.startswith('missing-'):
        state['drop' if fault == 'missing-drop' else 'receipt'].unlink()
    elif fault == 'dangling-pointer':
        state['pointer'].unlink()
        state['pointer'].symlink_to(state['root'] / 'missing.json')
    elif fault in {'forged-hash', 'forged-producer'}:
        receipt = json.loads(state['receipt'].read_text())
        receipt['manifest_sha256' if fault == 'forged-hash' else 'producer_revision'] = 'f' * 64
        state['receipt'].write_text(json.dumps(receipt))
    elif fault == 'modified-override':
        state['drop'].write_text(state['drop'].read_text() + '# unexpected\n')
    elif fault == 'extra-override':
        (state['drop'].parent / '99-extra.conf').write_text('[Service]\n')
    elif fault == 'receipt-symlink':
        target = state['receipt'].with_suffix('.original')
        state['receipt'].rename(target)
        state['receipt'].symlink_to(target)
    elif fault == 'directory-symlink':
        directory = state['drop'].parent
        target = directory.with_suffix('.original')
        directory.rename(target)
        directory.symlink_to(target)
    elif fault == 'release-symlink':
        target = state['release'].with_name('actual-release')
        state['release'].rename(target)
        state['release'].symlink_to(target)
    with pytest.raises(ValueError):
        resolve('web', state)
    assert state['calls'] == []
