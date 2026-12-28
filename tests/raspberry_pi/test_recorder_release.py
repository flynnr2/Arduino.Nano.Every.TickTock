"""Independent environmental and motion lifecycle decisions using synthetic releases."""
import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
sys.path.insert(0, str(DEPLOY))
try:
    import recorder_release as recorders
finally:
    sys.path.remove(str(DEPLOY))


def entry(text):
    return {'size': len(text), 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def module(release, manifest, name, text):
    key = 'pendulum_pi/' + name + '.py'
    path = 'lib/python3.13/site-packages/' + key
    dest = release / 'venv' / path
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(text)
    manifest['source']['pi/' + key] = manifest['environment'][path] = entry(text)


@pytest.fixture
def station(tmp_path):
    root = tmp_path / 'app'
    units = tmp_path / 'units'
    units.mkdir()
    config = tmp_path / 'config.json'
    config.write_text('{}')
    previous = root / 'releases' / ('a' * 12 + '-20260101T000000Z-123')
    release = root / 'releases' / ('b' * 12 + '-20260101T010000Z-123')
    old = dict(schema=1, python='3.13', platform='test', source_revision='a' * 40,
               environment={'bin/python': {'symlink': 'python3'}}, dependencies=[], source={}, deployment={})
    for location in (previous, release):
        (location / 'deployment').mkdir(parents=True)
        (location / 'config.json').write_text('{}')
        for name in set.union(*recorders.MODULES.values()):
            module(location, old, name, 'def run_oled(): pass\n' if name == 'peripherals' else '# test')
    for service in recorders.RECORDERS:
        unit = f'pendulum-{service}.service'
        old['deployment'][unit] = entry(unit)
        for directory in (units, previous / 'deployment', release / 'deployment'):
            (directory / unit).write_text(unit)
    (previous / 'manifest.json').write_text(json.dumps(old))
    state = dict(producer_release=previous, producer=old,
                 active=dict.fromkeys(recorders.RECORDERS, old), releases=dict.fromkeys(recorders.RECORDERS, previous))
    candidate = copy.deepcopy(old)
    candidate['source_revision'] = 'b' * 40

    def show(unit, key):
        service = unit.removeprefix('pendulum-').removesuffix('.service')
        return dict(ActiveState='active', FragmentPath=str(units / unit),
                    ExecStart=f'argv[]={root}/venv/bin/python -m pendulum_pi {service} --config {config} ;',
                    DropInPaths='', NeedDaemonReload='no')[key]

    return state, release, candidate, dict(root=root, units=units, config=config, show=show)


@pytest.mark.parametrize('name,changed', [
    ('web', ()), ('analysis', ()), ('service_health', ()), ('raw_capture', ()),
    ('motion_logger', ('motion',)), ('motion_recording', ('motion',)),
    ('sensor_history', ('sensors',)), ('peripherals', ('sensors',)),
    ('i2c_bus', ('sensors', 'motion')), ('common', ('sensors', 'motion')),
])
def test_only_affected_recorders_change(station, name, changed):
    state, release, candidate, kwargs = station
    module(release, candidate, name, 'CHANGED = True')
    modes = recorders.actions(state, release, candidate, **kwargs)
    assert modes == {s: 'restart' if s in changed else 'preserve' for s in recorders.RECORDERS}


def test_preserved_releases_remain_discoverable_and_allow_next_targeted_update(station, tmp_path):
    state, release, candidate, kwargs = station
    module(release, candidate, 'peripherals', 'def run_oled(): return 42\n')
    module(release, candidate, 'analysis', 'def unrelated(): pass')
    modes = recorders.actions(state, release, candidate, **kwargs)
    assert modes == {'motion': 'preserve', 'sensors': 'preserve'}
    stage = tmp_path / 'pins'
    stage.mkdir()
    recorders.stage_pins(stage, modes, state, candidate, kwargs['config'])
    for service in recorders.RECORDERS:
        paths = recorders.deployment.service_paths(service, root=kwargs['root'], units=kwargs['units'])
        for src, dest in zip(('conf', 'json', 'manifest'), paths):
            dest.parent.mkdir(exist_ok=True)
            (stage / f'{service}.{src}').rename(dest)
        previous, actual, _ = recorders.deployment.service_release(
            service, release, candidate, root=kwargs['root'], units=kwargs['units'], config=kwargs['config'],
            verify=lambda path, revision: json.loads((path / 'manifest.json').read_text()))
        assert actual == state['producer']
        assert previous == state['producer_release']
    state.update(producer_release=release, producer=candidate)
    current = recorders.compare_active(state)
    assert current == dict.fromkeys(recorders.RECORDERS, candidate)
    assert state['active']['motion']['source_revision'] == 'a' * 40
    following = copy.deepcopy(candidate)
    module(tmp_path / 'following', following, 'web', 'def another(): pass')
    assert recorders.deployment.plan_deployment(candidate, following, current)['route'] == 'web'


def test_check_the_actual_worker_and_its_driver_and_settings(station):
    state, release, candidate, kwargs = station
    candidate['environment']['lib/python3.13/site-packages/adafruit_bmp280.py'] = entry('new')
    assert recorders.actions(state, release, candidate, **kwargs) == {'sensors': 'restart', 'motion': 'preserve'}
    (release / 'config.json').write_text('{"motion_bus": 2}')
    assert recorders.actions(state, release, candidate, **kwargs)['motion'] == 'restart'
    (release / 'config.json').write_text('{}')
    state['active']['sensors'] = candidate
    state['releases']['sensors'] = release
    assert recorders.actions(state, release, candidate, **kwargs)['sensors'] == 'preserve'


def test_inactive_disabled_and_first_install(station):
    state, release, candidate, kwargs = station
    (release / 'config.json').write_text('{"motion_enabled": false}')
    kwargs['show'] = lambda unit, key: 'inactive'
    assert recorders.actions(None, release, candidate, **kwargs) == {'sensors': 'start', 'motion': 'disabled'}


def test_running_recorder_cannot_be_preserved_with_its_flag_disabled(station):
    state, release, candidate, kwargs = station
    for location in (state['producer_release'], release):
        (location / 'config.json').write_text('{"sensors_enabled": false, "motion_enabled": false}')

    assert recorders.actions(state, release, candidate, **kwargs) == {'sensors': 'restart', 'motion': 'restart'}


def test_refuse_unexpected_unit_or_invalid_packaged_input(station):
    state, release, candidate, kwargs = station
    candidate['source']['pi/pendulum_pi/motion_logger.py'] = entry('wrong')
    with pytest.raises(ValueError, match='source and runtime differ'):
        recorders.actions(state, release, candidate, **kwargs)
    (kwargs['units'] / 'pendulum-sensors.service').write_text('unexpected')
    with pytest.raises(ValueError, match='Unverified installed unit'):
        recorders.actions(state, release, candidate, **kwargs)


def test_dedicated_coordinator_changes_only_its_motion_client(station):
    state, release, candidate, kwargs = station
    module(state['producer_release'], state['producer'], 'i2c_motion', 'INITIAL = True')
    module(release, candidate, 'i2c_motion', 'CHANGED = True')
    assert recorders.actions(state, release, candidate, **kwargs) == {
        'sensors': 'preserve', 'motion': 'restart'}
