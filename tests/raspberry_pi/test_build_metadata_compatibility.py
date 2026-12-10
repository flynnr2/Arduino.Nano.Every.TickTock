"""Selective deployment ignores only recognized, non-runtime build metadata."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
sys.path.insert(0, str(DEPLOY))
try:
    import component_deployment as deployment
    spec = importlib.util.spec_from_file_location('build_metadata_web', DEPLOY / 'activate-web.py')
    web = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(web)
finally:
    sys.path.remove(str(DEPLOY))


def record(raw):
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}


def manifests():
    fixed = record(b'unchanged runtime')
    constraints = record(b'synthetic-framework==1\n')
    baseline = {
        'schema': 1, 'source_revision': 'a' * 40,
        'python': 'synthetic Python 3.13 with fixed compiler and build',
        'platform': 'Linux-6.18.50+rpt-rpi-v7-armv7l-with-glibc2.41',
        'dependencies': [{'name': 'synthetic-framework', 'version': '1', 'requires': []}],
        'source': {'pi/pendulum_pi/history.py': fixed.copy(),
                   'deployment/baseline-constraints.txt': constraints.copy()},
        'deployment': {'baseline-constraints.txt': constraints.copy()},
        'environment': {'lib/python3.13/site-packages/pendulum_pi/acquire.py': fixed.copy(),
                        'bin/python': {'symlink': '/usr/bin/python3'}},
    }
    candidate = copy.deepcopy(baseline)
    candidate['source_revision'] = 'b' * 40
    candidate['platform'] = 'Linux-6.18.60+rpt-rpi-v7-armv7l-with-glibc2.41'
    candidate['source']['pi/pendulum_pi/history.py'] = record(b'reviewed reader improvement')
    return baseline, candidate


def add_policy(manifest, **changes):
    policy = {
        'schema': 'pendulum-dependency-policy.v1',
        'policy': 'upgrade-compatible', 'opt_in': '--upgrade-dependencies',
        'baseline_constraints_applied': False,
        'baseline_constraints': 'baseline-constraints.txt',
        'baseline_constraints_sha256': manifest['deployment']['baseline-constraints.txt']['sha256'],
        'compatibility_source': 'pi/pyproject.toml',
    }
    policy.update(changes)
    item = record((json.dumps(policy, indent=2, sort_keys=True) + '\n').encode())
    manifest['deployment']['dependency-policy.json'] = item.copy()
    manifest['source']['deployment/dependency-policy.json'] = item.copy()


@pytest.mark.parametrize('policy_side', ['baseline', 'candidate', 'both'])
def test_known_build_receipt_and_kernel_patch_preserve_web_route_and_full_backup(policy_side):
    baseline, candidate = manifests()
    for side, manifest in [('baseline', baseline), ('candidate', candidate)]:
        if policy_side in (side, 'both'):
            add_policy(manifest)
    web.compatible(baseline, candidate)
    plan = deployment.plan_deployment(baseline, candidate)
    assert plan['route'] == 'web'
    assert plan['restart_services'] == ['web']
    assert not plan['capture_interruption']
    assert plan['backup_requirements']['policy'] == 'full'
    assert plan['backup_requirements']['max_age_seconds'] == 3600


@pytest.mark.parametrize('platform', [
    'Linux-6.19.60+rpt-rpi-v7-armv7l-with-glibc2.41',
    'Linux-7.18.60+rpt-rpi-v7-armv7l-with-glibc2.41',
    'Linux-6.18.60+rpt-rpi-v8-armv7l-with-glibc2.41',
    'Linux-6.18.60+rpt-rpi-v7-aarch64-with-glibc2.41',
    'Linux-6.18.60+rpt-rpi-v7-armv7l-with-glibc2.42',
    'Linux-6.18.60+rpt-rpi-v7-armv7l-with-musl2.41',
    'Darwin-6.18.60+rpt-rpi-v7-armv7l-with-glibc2.41',
    'unknown platform',
])
def test_platform_exception_rejects_family_suffix_architecture_and_libc_changes(platform):
    baseline, candidate = manifests()
    candidate['platform'] = platform
    with pytest.raises(ValueError, match='Python or platform'):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


@pytest.mark.parametrize('changes', [
    {'schema': 'unrecognized'}, {'opt_in': '--other'},
    {'baseline_constraints_applied': True}, {'baseline_constraints_sha256': '0' * 64},
    {'compatibility_source': 'other.toml'}, {'extra': 'unrecognized'},
])
def test_even_paired_regular_policy_must_have_exact_generated_content(changes):
    baseline, candidate = manifests()
    add_policy(baseline, **changes)
    with pytest.raises(ValueError, match='canonical build receipt'):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


@pytest.mark.parametrize('section,key', [
    ('source', 'deployment/dependency-policy.json'), ('deployment', 'dependency-policy.json'),
    ('source', 'deployment/baseline-constraints.txt'), ('deployment', 'baseline-constraints.txt'),
])
@pytest.mark.parametrize('replacement', [None, {'symlink': 'elsewhere'}, {'sha256': '0' * 64, 'size': 363}])
def test_receipt_requires_paired_regular_policy_and_constraint_inventories(section, key, replacement):
    baseline, candidate = manifests()
    add_policy(baseline)
    if replacement is None:
        baseline[section].pop(key)
    else:
        baseline[section][key] = replacement.copy()
    with pytest.raises(ValueError):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


@pytest.mark.parametrize('replacement', [
    None, {'symlink': 'elsewhere'}, {'sha256': 'a' * 64},
    {'sha256': 'a' * 64, 'size': -1}, {'sha256': 'a' * 64, 'size': True},
])
def test_paired_invalid_policy_records_are_not_absence_or_valid_generated_receipts(replacement):
    baseline, candidate = manifests()
    baseline['deployment']['dependency-policy.json'] = copy.deepcopy(replacement)
    baseline['source']['deployment/dependency-policy.json'] = copy.deepcopy(replacement)
    with pytest.raises(ValueError, match='canonical build receipt'):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


def test_paired_policy_size_must_equal_canonical_bytes():
    baseline, candidate = manifests()
    add_policy(baseline)
    baseline['deployment']['dependency-policy.json']['size'] += 1
    baseline['source']['deployment/dependency-policy.json']['size'] += 1
    with pytest.raises(ValueError, match='canonical build receipt'):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'


@pytest.mark.parametrize('kind', ['python', 'dependencies', 'interpreter', 'runtime', 'unit', 'config', 'producer'])
def test_metadata_exceptions_never_allow_protected_runtime_changes(kind):
    baseline, candidate = manifests()
    add_policy(baseline)
    altered = record(b'forbidden change')
    if kind == 'python':
        candidate['python'] += ' different compiler'
    elif kind == 'dependencies':
        candidate['dependencies'][0]['version'] = '2'
    elif kind == 'interpreter':
        candidate['environment']['bin/python'] = {'symlink': '/other/python'}
    elif kind == 'runtime':
        candidate['environment']['lib/python3.13/site-packages/pendulum_pi/acquire.py'] = altered
    elif kind == 'unit':
        candidate['deployment']['pendulum-web.service'] = altered
    elif kind == 'config':
        candidate['deployment']['pendulum.conf'] = altered
    else:
        candidate['source']['pi/pendulum_pi/acquire.py'] = altered
    with pytest.raises(ValueError):
        web.compatible(baseline, candidate)
    assert deployment.plan_deployment(baseline, candidate)['route'] == 'full'
