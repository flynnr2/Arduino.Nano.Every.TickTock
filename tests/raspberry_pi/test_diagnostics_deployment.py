"""Selective host diagnostics updates against a synthetic, already provisioned Pi."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from types import SimpleNamespace

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
OLD = 'a' * 40
NEW = 'b' * 40


@pytest.fixture
def station(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEPLOY))
    import diagnostics_deployment as diagnostics

    monkeypatch.setattr(diagnostics, 'time', SimpleNamespace(monotonic=time.monotonic, time=time.time, sleep=lambda _: None))
    monkeypatch.setattr(diagnostics, 'ROOT_UID', os.geteuid())
    root, source = tmp_path / 'host', tmp_path / 'source'
    source.mkdir()
    files = {}
    for name, destination in diagnostics.FILES.items():
        path = files[name] = root / destination.lstrip('/')
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEPLOY / name, path)
        shutil.copyfile(path, source / name)
    receipt = root / diagnostics.RECEIPT.lstrip('/')
    receipt.parent.mkdir(parents=True)
    record = dict(revision=OLD, installed_utc='2026-12-26T00:00:00+00:00',
                  files={destination: hashlib.sha256(files[name].read_bytes()).hexdigest()
                         for name, destination in diagnostics.FILES.items()})
    receipt.write_text(json.dumps(record))
    last = root / diagnostics.LAST_STATE.lstrip('/')
    last.parent.mkdir(parents=True)
    for path in [root, *root.rglob('*')]:
        path.chmod(0o755 if path.is_dir() else 0o644)

    health, clock, timer = diagnostics.HEALTH, diagnostics.CLOCK, diagnostics.TIMER
    units = {unit: dict(LoadState='loaded', FragmentPath=str(files[unit]), DropInPaths='',
                        NeedDaemonReload='no', ActiveState='active', UnitFileState='enabled',
                        InvocationID='initial') for unit in (health, clock, timer)}
    units[clock].update(ActiveState='inactive', UnitFileState='static', InvocationID='')
    units[timer]['Unit'] = clock
    actions = []

    def system(*args):
        if args[0] == 'show':
            fields = args[-1].split('=', 1)[1].split(',')
            return '\n'.join(f'{key}={units[args[1]][key]}' for key in fields)
        actions.append(args)
        if args == ('restart', health):
            units[health]['InvocationID'] = f'restart-{len(actions)}'
            last.write_text(json.dumps({'event': 'health', 'monotonic': time.monotonic()}))
        else:
            assert args == ('daemon-reload',)

    def analyze(command, **kwargs):
        assert command[:2] == ['systemd-analyze', 'verify']
        assert set(command[2:]) == {files[name] for name in units}
        actions.append(('verify',))

    monkeypatch.setattr(diagnostics, '_system', system)
    monkeypatch.setattr(diagnostics.subprocess, 'run', analyze)

    def edit(*names):
        for name in names:
            with (source / name).open('a') as stream:
                stream.write('\n# synthetic release\n')

    def activate(*, guard=lambda: actions.append(('guard',)), **kwargs):
        return diagnostics.activate(source, NEW, root=root, guard=guard, **kwargs)

    def snapshot():
        return {p: p.read_bytes() for p in [receipt, *files.values()]}

    return SimpleNamespace(root=root, plan=lambda: diagnostics.plan(source, NEW, root=root), activate=activate,
                           edit=edit, files=files, receipt=receipt, source=source, snapshot=snapshot,
                           module=diagnostics, units=units, actions=actions)


def test_read_only_plan_and_noop_keep_legacy_revision_and_all_files(station):
    before = {p: p.stat() for p in station.snapshot()}
    plan = station.plan()
    assert plan['changed'] == [] and not station.actions
    assert station.activate(expected_plan=plan['plan_id'])['installed_revision'] == OLD
    assert station.actions == [('guard',)]
    assert json.loads(station.receipt.read_text())['revision'] == OLD
    for path, old in before.items():
        assert path.stat().st_ino == old.st_ino
        assert path.stat().st_mtime_ns == old.st_mtime_ns


@pytest.mark.parametrize('script,component', [
    ('diagnostics_clock.py', 'clock'), ('diagnostics_network.py', 'stress'),
    ('diagnostics_stress.py', 'stress'), ('reboot_health.py', 'health'),
])
def test_script_only_updates_touch_one_file_and_own_component(station, script, component):
    station.edit(script)
    prior = {name: path.stat().st_ino for name, path in station.files.items()}
    plan = station.plan()
    assert plan['changed'] == [script]
    assert plan['components'] == [component]
    assert not plan['daemon_reload']
    assert not station.actions
    result = station.activate(expected_plan=plan['plan_id'])
    assert station.actions == ([('restart', station.module.HEALTH)] if component == 'health' else []) + [('guard',)]
    assert station.files[script].read_bytes() == (station.source / script).read_bytes()
    assert all(path.stat().st_ino == prior[name] for name, path in station.files.items() if name != script)
    receipt = json.loads(station.receipt.read_text())
    assert receipt['revision'] == result['installed_revision'] == NEW
    assert receipt['component_revisions'] == {key: NEW if key == component else OLD
                                              for key in station.module.COMPONENTS}
    assert station.plan()['changed'] == []


@pytest.mark.parametrize('active,enabled', [('active', 'enabled'), ('inactive', 'disabled'),
                                            ('inactive', 'enabled'), ('active', 'disabled')])
def test_timer_and_clock_unit_changes_preserve_schedule_state_and_never_invoke_save(station, active, enabled):
    timer = station.units[station.module.TIMER]
    timer.update(ActiveState=active, UnitFileState=enabled)
    station.edit(station.module.CLOCK, station.module.TIMER)
    before = timer.copy()
    result = station.activate()
    assert timer == before
    assert not result['restart']
    assert station.actions == [('verify',), ('daemon-reload',), ('guard',)]


def test_inactive_health_is_not_started(station):
    station.units[station.module.HEALTH].update(ActiveState='inactive', UnitFileState='disabled', InvocationID='')
    station.edit('reboot_health.py')
    station.activate()
    assert station.actions == [('guard',)]


def test_changed_plan_after_review_is_refused_before_writing(station):
    station.edit('diagnostics_clock.py')
    reviewed = station.plan()['plan_id']
    station.edit('diagnostics_clock.py')
    before = station.snapshot()
    with pytest.raises(ValueError, match='plan changed'):
        station.activate(expected_plan=reviewed)
    assert station.snapshot() == before and not station.actions


@pytest.mark.parametrize('problem', ['drift', 'unknown_file', 'journal', 'unprovisioned', 'dropin',
                                     'writable', 'symlink', 'linked_directory', 'busy_clock'])
def test_refuse_unmanaged_or_unsafe_installation(station, problem):
    path = station.files['diagnostics_clock.py']
    station.edit('diagnostics_clock.py')
    if problem == 'drift':
        path.write_bytes(b'unmanaged edit')
    elif problem == 'unknown_file':
        value = json.loads(station.receipt.read_text())
        value['files']['/unexpected'] = 'a' * 64
        station.receipt.write_text(json.dumps(value))
    elif problem == 'journal':
        station.edit(station.module.JOURNAL)
    elif problem == 'unprovisioned':
        station.receipt.unlink()
    elif problem == 'dropin':
        station.units[station.module.HEALTH]['DropInPaths'] = '/etc/override.conf'
    elif problem == 'writable':
        path.chmod(0o666)
    elif problem == 'symlink':
        path.symlink_to(path.rename(path.with_suffix('.original')))
    elif problem == 'linked_directory':
        directory = path.parent
        directory.symlink_to(directory.rename(directory.with_name('redirected')))
    else:
        station.units[station.module.CLOCK]['ActiveState'] = 'active'
    expected = '--setup-host' if problem in ('unprovisioned', 'journal') else None
    with pytest.raises(ValueError, match=expected):
        station.activate()
    assert not station.actions


def test_continuity_failure_restores_scripts_units_and_health_before_repeat_check(station):
    before = station.snapshot()
    prior_times = {p: p.stat().st_mtime_ns for p in station.files.values()}
    station.edit(station.module.HEALTH, 'reboot_health.py', 'diagnostics_clock.py')

    def guard():
        station.actions.append(('guard',))
        if station.actions.count(('guard',)) == 1:
            assert station.receipt.read_bytes() == before[station.receipt]
            raise ValueError('recording continuity lost')
        assert station.snapshot() == before

    outcomes = []
    with pytest.raises(ValueError, match='recording continuity lost'):
        station.activate(guard=guard, on_rollback=lambda: outcomes.append('rolled_back'))
    assert outcomes == ['rolled_back']
    cycle = [('daemon-reload',), ('restart', station.module.HEALTH), ('guard',)]
    assert station.actions == [('verify',), *cycle, *cycle]
    assert prior_times == {p: p.stat().st_mtime_ns for p in station.files.values()}
    assert station.snapshot() == before


@pytest.mark.parametrize('failure', ['partial', 'receipt', 'reload', 'health'])
def test_failures_restore_previous_bytes_and_recheck_recording(station, monkeypatch, failure):
    before = station.snapshot()
    station.edit('diagnostics_clock.py', 'reboot_health.py', station.module.HEALTH)
    replace, system = station.module._replace, station.module._system
    failed = []

    def fail_once():
        if not failed:
            failed.append(True)
            raise OSError('synthetic failure')

    def write(path, data):
        replace(path, data)
        if ((failure == 'partial' and path == station.files['diagnostics_clock.py'])
                or (failure == 'receipt' and path == station.receipt)):
            fail_once()

    def command(*args):
        if (failure == 'reload' and args[0] == 'daemon-reload') or (failure == 'health' and args[0] == 'restart'):
            fail_once()
        return system(*args)

    monkeypatch.setattr(station.module, '_replace', write)
    monkeypatch.setattr(station.module, '_system', command)
    with pytest.raises(OSError, match='synthetic failure'):
        station.activate()
    assert station.snapshot() == before
    assert station.actions[-1] == ('guard',)


def test_unit_change_cannot_redirect_timer_or_attach_a_recorder(station):
    timer = station.source / station.module.TIMER
    timer.write_text(timer.read_text().replace(station.module.CLOCK, 'pendulum-raw.service'))
    with pytest.raises(ValueError, match='--setup-host'):
        station.activate()
    assert not station.actions


def test_calendar_interval_change_uses_reload_without_starting_clock_save(station):
    timer = station.source / station.module.TIMER
    timer.write_text(timer.read_text().replace('OnUnitActiveSec=15min', 'OnUnitActiveSec=20min'))
    station.activate()
    assert station.actions == [('verify',), ('daemon-reload',), ('guard',)]


def test_second_release_keeps_health_provenance_after_clock_update(station):
    station.edit('reboot_health.py')
    station.activate()
    station.edit('diagnostics_clock.py')
    current = 'c' * 40
    station.module.activate(station.source, current, root=station.root, guard=lambda: None)
    receipt = json.loads(station.receipt.read_text())
    assert receipt['component_revisions'] == dict(health=NEW, clock=current, stress=OLD, journald=OLD)
    assert receipt['revision'] == current


def test_stale_heartbeat_does_not_certify_new_health_process(station, monkeypatch):
    station.edit('reboot_health.py')
    before = station.snapshot()
    system = station.module._system

    def no_new_evidence(*args):
        result = system(*args)
        if args[0] == 'restart' and station.actions.count(args) == 1:
            last_state = station.root / station.module.LAST_STATE.lstrip('/')
            last_state.write_text(json.dumps({'event': 'health', 'monotonic': 0}))
        return result

    monkeypatch.setattr(station.module, '_system', no_new_evidence)
    with pytest.raises(ValueError, match='fresh diagnostic heartbeat'):
        station.activate()
    assert station.snapshot() == before
    assert station.actions == [('restart', station.module.HEALTH)] * 2 + [('guard',)]
