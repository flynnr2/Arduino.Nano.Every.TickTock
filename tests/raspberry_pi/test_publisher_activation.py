"""A selective publisher release must preserve its timer and never publish on activation."""
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi' / 'deploy'
sys.path.insert(0, str(DEPLOY))
import publisher_activation as publisher  # noqa: E402


def packaged(tmp_path, name, source):
    release = tmp_path / name
    installed = 'lib/python3.13/site-packages/pendulum_pi/thingspeak.py'
    path = release / 'venv' / installed
    path.parent.mkdir(parents=True)
    raw = source.encode()
    path.write_bytes(raw)
    record = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    return release, {'environment': {installed: record}, 'source': {publisher.SOURCE: record}}


@pytest.fixture
def source():
    return (DEPLOY.parent / 'pendulum_pi/thingspeak.py').read_text()


@pytest.mark.parametrize('before,after', [
    ('{rate:.6f}', '{rate:.5f}'),
    ("    health = _mapping(snapshot.get('time_health'))",
     "    if not include_humidity and rate < 0:\n        return None, 'optional local filter'\n"
     "    health = _mapping(snapshot.get('time_health'))"),
])
def test_payload_presentation_and_extra_filters(tmp_path, source, before, after):
    old, left = packaged(tmp_path, 'old', source)
    assert before in source
    new, right = packaged(tmp_path, 'new', source.replace(before, after))
    publisher.publisher_contract(old, new, left, right)


@pytest.mark.parametrize('before,after', [
    ('api.thingspeak.com', 'other.example'),
    ('not _validated(publisher_path, config, key)', 'False'),
    ("snapshot.get('environment')", "snapshot.get('config')"),
    ("        return None, 'PPS correction unavailable or stale'", '        pass'),
    ('def read_write_key(config):', 'def read_write_key(config, extra=True):'),
    ('    health_age = health.get', '    if post_payload({}, "key", 1):\n'
     "        return None, 'side effect'\n    health_age = health.get"),
    ('{period_s:.6f}', '{settings.api_token}'),
])
def test_publisher_contract_keeps_private_inputs_network_and_state_fixed(tmp_path, source, before, after):
    old, left = packaged(tmp_path, 'old', source)
    assert before in source
    new, right = packaged(tmp_path, 'new', source.replace(before, after))
    with pytest.raises(ValueError):
        publisher.publisher_contract(old, new, left, right)


def test_installed_payload_must_match_inventory(tmp_path, source):
    old, left = packaged(tmp_path, 'old', source)
    new, right = packaged(tmp_path, 'new', source)
    only_file, = (new / 'venv').rglob('*.py')
    only_file.write_text(source + '# changed after preparation')
    with pytest.raises(ValueError, match='match'):
        publisher.publisher_contract(old, new, left, right)


def loaded(argv):
    python = argv.split()[0]
    return f'{{ path={python} ; argv[]={argv} ; ignore_errors=no ; start_time=[n/a] ; status=0 }}'


@pytest.fixture
def station(tmp_path, monkeypatch):
    service, timer = publisher.SERVICE, publisher.TIMER
    base, new = (tmp_path / 'app' / 'releases' / n for n in ('base', 'new'))
    units, config = tmp_path / 'units', tmp_path / 'config.json'
    for directory in (units, base/'deployment', new/'deployment'):
        directory.mkdir(parents=True)
        for name in (service, timer):
            (directory/name).write_bytes((DEPLOY/name).read_bytes())
    timer_drop = units / (timer + '.d') / 'override.conf'
    timer_drop.parent.mkdir()
    timer_drop.write_text('[Timer]\nOnActiveSec=\nOnUnitInactiveSec=\nOnCalendar=*-*-* *:30:00\n')
    shared = {'LoadState': 'loaded', 'NeedDaemonReload': 'no'}
    timers = dict(shared, FragmentPath=str(units/timer), DropInPaths=str(timer_drop), UnitFileState='enabled',
                  ActiveState='active', ActiveEnterTimestampMonotonic='1234', Unit=service)
    shared_python = base.parent.parent / 'venv/bin/python'
    def commands(python, pinned):
        command = publisher._command(python, config, pinned)
        return {'ExecStart': loaded(command), 'ExecCondition': loaded(command + ' --check-ready')}
    services = dict(shared, FragmentPath=str(units/service), DropInPaths='', **commands(shared_python, False))
    calls = []
    processes = []
    def show(action, unit, *args):
        calls.append((action, unit))
        assert action == 'show'
        name = next(a for a in args if a.startswith('--property='))[11:]
        values = timers if unit == timer else services
        if '--value' in args:
            return values.get(name, 'inactive')
        return '\n'.join(f'{key}={values[key]}' for key in name.split(','))
    monkeypatch.setattr(publisher.subprocess, 'run', lambda argv, **kwargs: processes.append(argv))
    drop = units / (service + '.d') / publisher.DROPIN
    def pin(release):
        drop.parent.mkdir(exist_ok=True)
        drop.write_text(publisher.override_text(release, config))
        services.update(commands(release/'venv/bin/python', True), DropInPaths=str(drop))
    return SimpleNamespace(timers=timers, services=services, show=show, base=base, new=new, config=config,
                           units=units, pin=pin, timer_drop=timer_drop, calls=calls, processes=processes)


@pytest.mark.parametrize('enabled', [True, False])
def test_switch_both_commands_and_preserve_existing_timer(station, enabled):
    s = station
    if not enabled:
        s.timers.update(UnitFileState='disabled', ActiveState='inactive')
    guard = publisher.preflight(s.show, s.base, s.base, s.new, s.config, s.units)
    assert len(s.processes) == 1
    argv = s.processes[0]
    assert argv[:5] == ['runuser', '-u', 'pendulum', '--', str(s.new/'venv/bin/python')]
    assert argv[-1] == ('armed' if enabled else 'inactive')
    assert '--validate-key' not in argv
    s.pin(s.new)
    publisher.verify(s.show, s.new, s.config, s.units, guard)
    assert {action for action, _ in s.calls} == {'show'}
    assert 'ExecCondition=\nExecCondition=' in publisher.override_text(s.new, s.config)
    assert 'ExecStart=\nExecStart=' in publisher.override_text(s.new, s.config)
    publisher.preflight(s.show, s.base, s.new, s.new, s.config, s.units)


@pytest.mark.parametrize('mutation', ['exec-condition', 'second-command', 'enablement', 'timer-restart',
                                      'schedule', 'unit', 'unrecognised-drop'])
def test_cutover_verification_rejects_loaded_or_schedule_drift(station, mutation):
    s = station
    guard = publisher.preflight(s.show, s.base, s.base, s.new, s.config, s.units)
    s.pin(s.new)
    if mutation == 'exec-condition':
        s.services['ExecCondition'] = s.services['ExecStart']
    elif mutation == 'second-command':
        s.services['ExecStart'] += s.services['ExecStart']
    elif mutation == 'enablement':
        s.timers['UnitFileState'] = 'disabled'
    elif mutation == 'timer-restart':
        s.timers['ActiveEnterTimestampMonotonic'] = '5678'
    elif mutation == 'schedule':
        s.timer_drop.write_text('[Timer]\nOnCalendar=daily\n')
    elif mutation == 'unit':
        s.timers['Unit'] = 'other.service'
    else:
        s.timer_drop.write_text('[Unit]\nRequires=other.service\n')
    with pytest.raises(ValueError):
        publisher.verify(s.show, s.new, s.config, s.units, guard)


def test_wait_lets_live_invocation_finish_without_changing_units(monkeypatch):
    states = iter(['activating', 'deactivating', 'inactive'])
    monkeypatch.setattr(publisher.time, 'sleep', lambda seconds: None)
    def systemctl(*args):
        assert args == ('show', publisher.SERVICE, '--property=ActiveState', '--value')
        return next(states)
    publisher.wait_idle(systemctl)
    clocks = iter([0, 26])
    monkeypatch.setattr(publisher.time, 'monotonic', lambda: next(clocks))
    with pytest.raises(ValueError, match='Timed out'):
        publisher.wait_idle(lambda *args: 'activating')
