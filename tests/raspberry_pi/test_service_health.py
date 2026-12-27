import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import threading
import time

from pendulum_pi import service_health as health
from pendulum_pi.config import Settings, save_settings
from pendulum_pi.web import create_app


def test_fixed_unit_probe_reads_systemd_even_if_one_unit_is_missing(monkeypatch):
    def run(command, **options):
        assert command[:4] == ['/usr/bin/systemctl', 'show', '--no-pager', '--all']
        assert command[5:] == [*health.SERVICES, *health.TIMERS.values()]
        assert options['timeout'] == 2
        assert options['env']['TZ'] == 'UTC'
        return subprocess.CompletedProcess(command, 1, stdout=(
            b'Id=pendulum-raw.service\nLoadState=loaded\nActiveState=active\n'
            b'SubState=running\nNRestarts=3\nExecMainStartTimestampMonotonic=12000000\n\n'
            b'Id=gpsd.service\nLoadState=not-found\nActiveState=inactive\n\n'
            b'Id=unrequested.service\nActiveState=active\n'))
    monkeypatch.setattr(health.subprocess, 'run', run)

    units = health._read_units()
    assert set(units) == {'pendulum-raw.service', 'gpsd.service'}
    row = health._service_row('pendulum-raw.service', units['pendulum-raw.service'], {},
                              100, 72, root=health.STATION_ROOT, proc=health.PROC_ROOT)
    assert row['uptime_seconds'] == 60
    assert row['restart_count'] == 3
    assert row['active_state'] == 'active'
    row = health._service_row('gpsd.service', units['gpsd.service'], {},
                              100, 72, root=health.STATION_ROOT, proc=health.PROC_ROOT)
    assert row['active_state'] == 'not-found'
    assert row['restart_count'] is None


def test_timers_next_run_from_monotonic_or_realtime():
    assert health._systemd_seconds('4d 13h 2min 33.057913s') == 392553.057913
    assert health._next_run({'ActiveState': 'active', 'NextElapseUSecMonotonic': '7min 1s'},
                            1766239100, 401) == '2025-12-20T13:58:40.000+00:00'
    calendar = 'Sat 2025-12-20 14:00:00 UTC'
    assert health._next_run({'ActiveState': 'active', 'NextElapseUSecRealtime': calendar},
                            1766239100, 401) == '2025-12-20T14:00:00.000+00:00'
    assert health._next_run({'ActiveState': 'inactive', 'NextElapseUSecRealtime': calendar}, 0, 0) is None


def test_revisions_from_pinned_paths_match_the_actual_worker(tmp_path):
    root = tmp_path / 'opt'
    proc = tmp_path / 'proc'
    revisions = ['a' * 40, 'b' * 40]
    releases = [root / 'releases' / f'{sha[:12]}-20261226T140100Z-123' for sha in revisions]
    for release, sha in zip(releases, revisions):
        (release / 'venv').mkdir(parents=True)
        (release / 'source-revision.txt').write_text(sha + '\n')
    (root / 'venv').symlink_to(releases[1] / 'venv')
    (root / 'raw-venv').symlink_to(releases[0] / 'venv')
    (proc / '123').mkdir(parents=True)

    def state(venv, pid=0):
        return dict(ExecStart='{ path=' + str(venv / 'bin/python') + ' ; argv[]= --private-argument }',
                    MainPID=str(pid), ExecMainStartTimestamp='Sat 2026-12-26 14:00:00 UTC')

    assert health._revision(state(root / 'raw-venv'), root, proc) == revisions[0]
    assert health._revision(state(root / 'venv'), root, proc) == revisions[1]
    assert health._revision(state(Path('/usr/bin/python')), root, proc) is None
    cmdline = proc / '123' / 'cmdline'
    cmdline.write_bytes(os.fsencode(releases[0] / 'venv/bin/python') + b'\0-private\0')
    assert health._revision(state(root / 'venv', 123), root, proc) == revisions[0]
    cmdline.write_bytes(os.fsencode(root / 'venv/bin/python') + b'\0-private\0')
    assert health._revision(state(releases[0] / 'venv', 123), root, proc) == revisions[0]
    os.utime(root / 'venv', (1798293700, 1798293700), follow_symlinks=False)
    assert health._revision(state(root / 'venv', 123), root, proc) is None
    (releases[0] / 'source-revision.txt').write_text(revisions[1])
    assert health._revision(state(root / 'raw-venv'), root, proc) is None


def test_inventory_includes_installed_service_pins_and_recent_attempts(tmp_path, monkeypatch):
    units = {}
    root = tmp_path / 'opt'
    expected = {}
    for name, digit in [('acquire', '1'), ('storage', '2'), ('thingspeak', '3')]:
        revision = digit * 40
        release = root / 'releases' / f'{revision[:12]}-20261226T140100Z-123'
        (release / 'venv').mkdir(parents=True)
        (release / 'source-revision.txt').write_text(revision)
        unit = f'pendulum-{name}.service'
        expected[unit] = revision
        units[unit] = dict(ExecStart='{ path=' + str(release / 'venv/bin/python') + ' ; }',
                           ActiveState='inactive' if name == 'thingspeak' else 'active')
    monkeypatch.setattr(health, '_read_units', lambda: units)
    monkeypatch.setattr(health, '_evidence', lambda *args: ({}, {}))
    probe = health.ServiceHealth(tmp_path / 'config.json', root=root, proc=tmp_path / 'proc')
    probe._probe()
    assert probe.cached['deployments'] == []
    events = [dict(utc=f'2026-12-26T14:01:{i:02d}Z', revision='a' * 40, route='services',
                   result='activated', targets=['storage'], private='secret') for i in range(15)]
    events[-1].update(result='rolled_back', targets=['thingspeak'])
    events[-2].update(targets=['/private/path'])
    (root / 'deployment-history.json').write_text(json.dumps(dict(schema=1, events=events)))
    probe._probe()
    assert {row['unit']: row['revision'] for row in probe.cached['services']
            if row['unit'] in expected} == expected
    history = probe.cached['deployments']
    assert len(history) == 11
    assert history[0] == dict(utc='2026-12-26T14:01:14.000+00:00', revision='a' * 40,
                              targets=['thingspeak'], result='rolled_back', full=False)
    assert history[-1]['utc'] == '2026-12-26T14:01:03.000+00:00'


def test_inventory_ignores_oversized_history(tmp_path):
    history = tmp_path / 'deployment-history.json'
    history.write_bytes(b' ' * 65536 + b'{}')
    assert health._recent_deployments(tmp_path) == []


def test_diagnostic_revisions_verify_only_fixed_files_for_each_loaded_service(tmp_path, monkeypatch):
    proc = tmp_path / 'proc'
    health_unit, clock_unit = health.DIAGNOSTICS_FILES
    health_script = health.DIAGNOSTICS_FILES[health_unit][1]
    receipt = dict(revision='a' * 40, files={'/untrusted/receipt/path': 'bad'})
    receipt_path = tmp_path / health.DIAGNOSTICS_RECEIPT.lstrip('/')
    receipt_path.parent.mkdir(parents=True)
    manager = {}
    for component, script, *units in health.DIAGNOSTICS_FILES.values():
        for path in (script, *units):
            installed = tmp_path / path.lstrip('/')
            installed.parent.mkdir(exist_ok=True, parents=True)
            installed.write_text(path)
            receipt['files'][path] = hashlib.sha256(installed.read_bytes()).hexdigest()
        for path in units:
            manager[Path(path).name] = dict(FragmentPath=path, DropInPaths='', LoadState='loaded',
                                            NeedDaemonReload='no', ActiveState='inactive')
        argv = f'/usr/bin/python3 -I {script}' + (' --save' if component == 'clock' else '')
        manager[Path(units[0]).name]['ExecStart'] = '{ path=/usr/bin/python3 ; argv[]=' + argv + ' ; }'
    manager[health_unit].update(ActiveState='active', MainPID='43',
                                ExecMainStartTimestamp='Sun 2090-01-01 00:00:00 UTC')
    (proc / '43').mkdir(parents=True)
    (proc / '43/cmdline').write_bytes(os.fsencode('/usr/bin/python3\0-I\0' + health_script + '\0'))
    receipt_path.write_text(json.dumps(receipt))
    cache = {}

    def read():
        return health._diagnostic_revisions(manager, proc, cache, filesystem=tmp_path, owner=os.geteuid())

    assert read() == {health_unit: ('a' * 40, 'running'), clock_unit: ('a' * 40, 'next_run')}
    assert len(cache) == 5
    with monkeypatch.context() as patch:
        def unexpected_hash(*args):
            raise AssertionError('Unchanged installed files were rehashed')
        patch.setattr(health.hashlib, 'sha256', unexpected_hash)
        assert read()[health_unit] == ('a' * 40, 'running')
    receipt['component_revisions'] = {'clock': 'b' * 40}
    receipt_path.write_text(json.dumps(receipt))
    assert read() == {clock_unit: ('b' * 40, 'next_run')}
    receipt['component_revisions']['health'] = 'c' * 40
    receipt_path.write_text(json.dumps(receipt))
    assert read()[health_unit] == ('c' * 40, 'running')
    manager[health_unit]['ExecMainStartTimestamp'] = 'Mon 2000-01-01 00:00:00 UTC'
    assert health_unit not in read()
    manager['pendulum-clock-save.timer']['DropInPaths'] = '/private/override'
    assert read() == {}
    manager['pendulum-clock-save.timer']['DropInPaths'] = ''
    clock_script = tmp_path / health.DIAGNOSTICS_FILES[clock_unit][1].lstrip('/')
    clock_script.write_text('changed')
    assert read() == {}
    clock_script.write_text(health.DIAGNOSTICS_FILES[clock_unit][1])
    assert read()[clock_unit] == ('b' * 40, 'next_run')
    receipt_path.chmod(0o666)
    assert read() == {}
    receipt_path.chmod(0o644)
    assert health._diagnostic_revisions(manager, proc, cache, filesystem=tmp_path, owner=os.geteuid()+1) == {}


def test_i2c_recovery_is_separate_from_systemd_liveness(tmp_path, monkeypatch):
    status = tmp_path / 'status.json'
    monkeypatch.setattr(health, 'RECOVERY_STATUS', status)
    properties = dict(ActiveState='active', SubState='running', ExecMainStartTimestampMonotonic='1000000')

    def sample():
        return health._service_row('pendulum-i2c-recovery.service', properties, {}, 1000, 900,
                                   root=tmp_path, proc=tmp_path)

    assert sample()['recovery'] is None
    data = dict(state='restore_failed', attempts=2, blocked=True, pending_restore=True,
                updated_monotonic=5, error='private backend exception')
    status.write_text(json.dumps(data))
    row = sample()
    assert row['active_state'] == 'active'
    assert row['last_success_label'] == 'Last watchdog heartbeat'
    assert row['recovery'] == dict(state='restore_failed', attempts=2, blocked=True,
                                   pending_restore=True, updated_utc=health._epoch_iso(105))
    for invalid in [dict(state='unrecognised'), dict(attempts=True), dict(blocked=0),
                    dict(updated_monotonic=0.5), dict(updated_monotonic=901)]:
        status.write_text(json.dumps(dict(data, **invalid)))
        assert sample()['recovery'] is None
    status.write_text(json.dumps(dict(state='idle', attempts=0, blocked=False, updated_monotonic=4)))
    assert sample()['recovery']['pending_restore'] is False
    properties['ActiveState'] = 'inactive'
    assert sample()['recovery'] is None


def test_i2c_bus_monitor_validates_each_bus_and_current_invocation(tmp_path, monkeypatch):
    monkeypatch.setattr(health, 'RECOVERY_STATUS', tmp_path / 'status.json')
    monitor = tmp_path / 'monitor.json'
    properties = dict(ActiveState='active', ExecMainStartTimestampMonotonic='1000000')

    def sample():
        row = health._service_row('pendulum-i2c-recovery.service', properties, {}, 1000, 900,
                                  root=tmp_path, proc=tmp_path)
        assert row['recovery'] is None
        return row['recovery_buses']

    assert sample() is None
    first = dict(mode='monitor', state='persistent', faults=7, persistent=1, attempts=0,
                 releases=0, failures=0, resumed=1, last_event='resumed',
                 last_event_utc='1970-01-01T00:10:00Z', private='never publish')
    second = dict(first, mode='automatic', state='verifying', attempts=3, releases=2, failures=1)
    data = dict(updated_monotonic=5, buses={'0': first, '1': second})
    monitor.write_text(json.dumps(data))
    buses = sample()
    assert set(buses) == {'0', '1'}
    assert buses['0'] == {**{key: value for key, value in first.items() if key != 'private'},
                          'last_event_utc': health._epoch_iso(600)}
    assert buses['1']['attempts'] == 3  # Total across incidents.
    for key, bad in [('faults', True), ('attempts', -1), ('mode', []), ('state', {})]:
        monitor.write_text(json.dumps(dict(data, buses={'0': dict(first, **{key: bad}), '1': second})))
        assert set(sample()) == {'1'}
    for bad in [dict(last_event='private exception'), dict(last_event_utc='invalid'),
                dict(last_event_utc=health._epoch_iso(1001))]:
        monitor.write_text(json.dumps(dict(data, buses={'0': dict(first, **bad)})))
        assert sample()['0']['last_event'] is None
        assert sample()['0']['last_event_utc'] is None
    for bad in (.9, 901, None):
        monitor.write_text(json.dumps(dict(data, updated_monotonic=bad)))
        assert sample() is None
    monitor.write_text(json.dumps(data))
    properties['ActiveState'] = 'inactive'
    assert sample() is None


def test_evidence_uses_durable_frontier_weather_and_saved_upload(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run')
    settings.data_dir.mkdir()
    settings.runtime_dir.mkdir()
    epoch, monotonic = 1766239100, 100
    motion = tmp_path / 'motion'
    day = motion / '2025-12-20' / 'session-1766239001-321-abcdef12'
    day.mkdir(parents=True)
    chunk = day / 'raw-1766239001-321-1766239020.csv.gz'
    chunk.write_bytes(b'durable sample chunk')
    os.utime(chunk, (1766239080, 1766239080))
    monkeypatch.setattr(health, 'MOTION_ROOT', motion)

    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    db = sqlite3.connect(settings.data_dir / 'nano-inbox.sqlite3')
    try:
        with db:
            db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, epoch REAL)')
            db.execute('INSERT INTO events VALUES (?, ?)', (14, epoch - 1))
    finally:
        db.close()

    write(settings.runtime_dir / 'nano-receiver.json', dict(first_id=9, last_id=14, identity='test',
          logging_enabled=True, updated_monotonic=monotonic - 1, transport={'queued': 3}))
    write(settings.runtime_dir / 'nano-consumed.json', dict(id=12, identity='test'))
    write(settings.runtime_dir / 'status.json', dict(logging={'committed_capture': {'epoch': epoch - 2}},
          updated_utc=health._epoch_iso(epoch - 1),
          gps_health=dict(fresh=True, report_age_seconds=2.0),
          time_health=dict(fresh=True, reference_age_seconds=1.0, status='synchronized')))
    write(settings.runtime_dir / 'analysis.json', dict(
        published_monotonic=monotonic - 1, result=dict(observed_epoch=epoch - 3),
        health=dict(processing_lag_seconds=2.5)))
    write(settings.runtime_dir / 'sensors.json', dict(
        updated_monotonic=monotonic - 1, updated_utc=health._epoch_iso(epoch - 1),
        sht4x=dict(last_good_monotonic=96), bmp280=dict(last_good_monotonic=98)))
    write(tmp_path / 'thingspeak' / 'publication.json', dict(
        state='error', last_success=dict(updated_utc=health._epoch_iso(epoch - 6), entry_id=1)))
    success, backlog = health._evidence(settings, tmp_path, {
        'pendulum-motion.service': {'MainPID': '321'},
        'pendulum-i2c-recovery.service': {'ExecMainStartTimestampMonotonic': '91000000',
                                          'WatchdogTimestampMonotonic': '98000000'},
        'pendulum-health.service': {'ExecMainStartTimestampMonotonic': '91000000',
                                    'WatchdogTimestampMonotonic': '91000000'},
    }, epoch, monotonic)
    assert success['pendulum-raw.service'] == epoch - 1
    assert success['pendulum-acquire.service'] == epoch - 2
    assert success['pendulum-analyze.service'] == epoch - 3
    assert success['pendulum-sensors.service'] == epoch - 4
    assert success['pendulum-thingspeak.service'] == epoch - 6
    assert success['pendulum-motion.service'] == epoch - 20
    assert success['pendulum-i2c-recovery.service'] == epoch - 2
    assert success['pendulum-health.service'] is None
    assert success['gpsd.service'] == epoch - 3
    assert success['chrony.service'] == epoch - 2
    assert backlog['pendulum-raw.service'] == {'count': 3, 'unit': 'queued events'}
    assert backlog['pendulum-acquire.service'] == {'count': 2, 'unit': 'receipts'}
    assert backlog['pendulum-analyze.service'] == {'count': 2.5, 'unit': 'seconds of lag'}


def test_unverified_acknowledgement_and_older_journal_identity_leave_backlog_unknown():
    raw = dict(logging_enabled=True, first_id=23, last_id=24, identity='current')
    assert health._nano_backlog(raw, {}) is None
    assert health._nano_backlog(raw, {'id': 23, 'identity': 'old'}) is None
    assert health._nano_backlog(raw, {'id': 2, 'identity': 'current'}) is None
    assert health._nano_backlog(raw, {'id': 22, 'identity': 'current'}) == {'count': 2, 'unit': 'receipts'}
    assert health._nano_backlog(raw, {'id': 25, 'identity': 'current'}) == {'count': 0, 'unit': 'receipts'}


def test_health_route_starts_one_nonblocking_probe_and_excludes_command_details(tmp_path, monkeypatch):
    cfg = tmp_path / 'config.json'
    save_settings(cfg, Settings(runtime_dir=tmp_path / 'runtime', data_dir=tmp_path / 'data'))
    started = threading.Event()
    pending = threading.Event()
    hidden = 'secret-test-argument'
    calls = 0

    def read_units():
        nonlocal calls
        calls += 1
        started.set()
        assert pending.wait(timeout=2)
        return {'pendulum-raw.service': {'ActiveState': 'active', 'SubState': 'running',
                                        'ExecStart': '{ path=/usr/bin/python ; argv[]= ' + hidden + ' }'}}

    monkeypatch.setattr(health, '_read_units', read_units)
    client = create_app(cfg).test_client()
    assert client.get('/api/status').status_code == 200
    assert calls == 0
    response = client.get('/api/health/services')
    assert started.wait(timeout=2)
    assert response.json['sampled_utc'] is None
    assert response.json['refreshing'] is True
    assert {row['unit'] for row in response.json['services']} == set(health.SERVICES)
    assert client.get('/api/health/services').json['sampled_utc'] is None
    assert calls == 1
    pending.set()

    for _ in range(100):
        response = client.get('/api/health/services')
        if response.json['sampled_utc']:
            break
        time.sleep(.01)
    assert response.json['sampled_utc'] is not None
    raw = next(row for row in response.json['services'] if row['unit'] == 'pendulum-raw.service')
    assert raw['active_state'] == 'active'
    assert raw['last_success_utc'] is None
    assert raw['revision'] is None
    assert hidden not in response.get_data(as_text=True)
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == 1
