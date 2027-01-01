"""Synthetic host flight-recorder checks; never contact hardware or service managers."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import threading

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/reboot_health.py'
SPEC = importlib.util.spec_from_file_location('reboot_health_test', SCRIPT)
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    (root / '1').mkdir(parents=True)
    (root / 'pressure').mkdir()
    for name, value in {
        'uptime': '123.5 42.0',
        'meminfo': 'MemAvailable: 1234 kB\nMemFree: 23 kB\nSwapTotal: 0 kB\nDirty: 7 kB\n',
        'vmstat': 'oom_kill 2\npgmajfault 3\npswpin 0\npswpout 0\n',
        '1/status': 'Name:\tsystemd\nState:\tD (disk sleep)\nThreads:\t1\nSecret:\tprivate\n',
        '1/stat': '1 (systemd) D', '1/wchan': 'io_schedule', '1/schedstat': '1 2 3',
        '1/stack': 'synthetic stack', '1/io': 'read_bytes: 17',
        '1/comm': 'systemd', '1/cmdline': 'NEVER_READ_SECRET',
        '1/environ': 'PASSWORD=NEVER_READ_SECRET',
        'pressure/cpu': 'some avg10=0.00',
    }.items():
        (root / name).write_text(value)
    original = health.read
    monkeypatch.setattr(health, 'read', lambda p, limit=32768:
                        'synthetic-boot' if str(p) == '/proc/sys/kernel/random/boot_id'
                        else original(p, limit))
    return root


def test_sample_is_independent_of_external_probes_and_private_process_data(proc, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('heartbeat attempted an external probe')
    monkeypatch.setattr(health.subprocess, 'run', forbidden)
    monkeypatch.setattr(health.urllib.request, 'urlopen', forbidden)
    monkeypatch.setattr(health.shutil, 'disk_usage', forbidden)
    opened = []
    original = health.read
    monkeypatch.setattr(health, 'read', lambda path, limit=32768:
                        (opened.append(str(path)), original(path, limit))[1])
    record = health.sample(proc)
    assert record['event'] == 'health'
    assert record['memory']['MemAvailable_kB'] == 1234
    assert record['vm']['oom_kill'] == 2
    assert record['manager']['status']['State'] == 'D (disk sleep)'
    assert not any(p.endswith(('cmdline', 'environ')) for p in opened)
    assert 'NEVER_READ_SECRET' not in json.dumps(record)
    assert 'Secret' not in record['manager']['status']


def test_stalled_probe_is_reported_once_and_never_replaced_while_heartbeat_works(proc):
    release = threading.Event()
    entered = threading.Event()
    calls = []
    def hanging():
        calls.append(1)
        entered.set()
        release.wait()
        return {'returncode': 0}
    probe = health.Probe(hanging, timeout=3)
    try:
        assert probe.start(10)
        assert entered.wait(1)
        assert probe.poll(12) is None
        assert probe.poll(13)['worker_still_pending']
        assert probe.poll(100) is None
        assert not probe.start(100)
        assert len(calls) == 1
        assert health.sample(proc)['event'] == 'health'
        release.set()
        assert probe.done.wait(1)
        assert probe.poll(101) == {'returncode': 0}
        assert probe.thread is None
    finally:
        release.set()


@pytest.mark.parametrize('partial', [b'partial\xff', 'partial text'])
def test_command_timeout_keeps_bounded_partial_stdout(monkeypatch, partial):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 2, output=partial)
    monkeypatch.setattr(health.subprocess, 'run', timeout)
    result = health.command(['synthetic'], timeout=2)
    assert result['error'] == 'timeout'
    assert result['timeout_seconds'] == 2
    assert result['output'].startswith('partial')
    assert result['elapsed_seconds'] >= 0


def test_snapshot_bounds_processes_and_never_reads_credentials(proc, monkeypatch):
    for pid in range(2, 270):
        folder = proc / str(pid)
        folder.mkdir()
        (folder / 'comm').write_text('synthetic')
        (folder / 'status').write_text('State:\tD (disk sleep)\n')
        (folder / 'stack').write_text('x' * 60000)
    paths = []
    original = health.observed
    monkeypatch.setattr(health, 'observed', lambda path, limit=4096:
                        (paths.append(str(path)), original(path, limit))[1])
    value = health.snapshot(proc)
    assert len(value['processes']) == 256
    assert len(value['details']) <= 16
    assert value['process_limit_reached']
    assert len(json.dumps(value).encode()) <= health.SNAPSHOT_BYTES
    assert not any(p.endswith(('cmdline', 'environ')) for p in paths)
    assert 'NEVER_READ_SECRET' not in json.dumps(value)


@pytest.fixture
def sensor_stall(proc, tmp_path, monkeypatch):
    pid = 7857
    worker = proc / str(pid)
    descriptors = worker / 'fd'
    descriptors.mkdir(parents=True)
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    cgroup = tmp_path / 'cgroup.procs'
    cgroup.write_text(f'{pid}\n')
    (worker / 'cgroup').write_text(f'0::/system.slice/{health.SENSORS}\n')
    (worker / 'status').write_text('Name:\tpython\nState:\tD (disk sleep)\n')
    (worker / 'stack').write_text('bcm2835_i2c_xfer\ni2cdev_ioctl\n')
    (worker / 'wchan').write_text('wait_for_completion_timeout\n')
    (worker / 'syscall').write_text('54 0x4 0x707 0x0\n')
    (descriptors / '4').symlink_to('/dev/i2c-1')
    (descriptors / '5').symlink_to('/some/private/dir/sensor-history.sqlite3-wal (deleted)')
    (descriptors / '6').symlink_to('/some/private/dir/NEVER_READ_SECRET')
    capture = health.SensorStallCapture(runtime, proc=proc, cgroup=cgroup)
    start_ticks = 100 * capture.ticks_per_second
    stat_prefix = f'{pid} (sensor (worker)) D' + ' 0' * 18
    (worker / 'stat').write_text(f'{stat_prefix} {start_ticks}\n')
    monkeypatch.setattr(health.time, 'monotonic', lambda: 123.5)
    return capture, worker, stat_prefix, start_ticks


def test_fresh_sensor_snapshot_skips_proc_probe(sensor_stall, monkeypatch):
    capture, _, _, _ = sensor_stall
    capture.path.write_text('{"updated_monotonic": 120}')

    def unexpected_proc_read(*args, **kwargs):
        pytest.fail('fresh sensor snapshot triggered a proc read')

    monkeypatch.setattr(health, 'read', unexpected_proc_read)
    assert capture.sample() == {}


def test_stale_sensor_snapshot_captures_only_relevant_process_evidence(sensor_stall):
    capture, worker, _, start_ticks = sensor_stall
    capture.path.write_text('{"updated_monotonic": 110}')
    snapshot = capture.sample()
    assert snapshot['service'] == health.SENSORS
    assert snapshot['sensor_snapshot_age_seconds'] == 13.5
    assert snapshot['sample_number'] == 1
    target, = snapshot['processes']
    assert target['pid'] == int(worker.name) and target['start_ticks'] == start_ticks
    assert target['status']['State'] == 'D (disk sleep)'
    assert 'bcm2835_i2c_xfer' in target['stack']['value']
    assert target['wchan']['value'] == 'wait_for_completion_timeout'
    assert target['syscall']['value'] == '54 0x4 0x707 0x0'
    assert target['descriptors']['targets'] == {'4': 'i2c-1', '5': 'sensor-history.sqlite3-wal'}
    assert '/some/private/dir' not in json.dumps(snapshot)
    assert 'NEVER_READ_SECRET' not in json.dumps(snapshot)


def test_stale_sensor_snapshot_budget_rearms_after_recovery_or_pid_reuse(sensor_stall):
    capture, worker, stat_prefix, start_ticks = sensor_stall
    capture.path.write_text('{"updated_monotonic": 110}')
    assert [capture.sample()['sample_number'] for _ in range(2)] == [1, 2]
    assert capture.sample() == {}

    capture.path.write_text('{"updated_monotonic": 120}')
    assert capture.sample() == {}
    capture.path.write_text('{"updated_monotonic": 110}')
    assert [capture.sample()['sample_number'] for _ in range(2)] == [1, 2]
    assert capture.sample() == {}

    (worker / 'stat').write_text(f'{stat_prefix} {start_ticks + 1}\n')
    snapshot = capture.sample()
    assert snapshot['sample_number'] == 1
    assert snapshot['processes'][0]['start_ticks'] == start_ticks + 1


def test_missing_sensor_stack_keeps_syscall_but_rejects_changed_cgroup(sensor_stall):
    capture, worker, _, _ = sensor_stall
    capture.path.write_text('{"updated_monotonic": 110}')
    (worker / 'stack').write_text('')
    target, = capture.sample()['processes']
    assert target['stack'] == {'error': 'empty_kernel_stack'}
    assert target['syscall']['value'] == '54 0x4 0x707 0x0'

    (worker / 'cgroup').write_text('0::/system.slice/other.service\n')
    assert capture.sample() == {}


def test_missing_sensor_snapshot_waits_for_startup_grace(sensor_stall, monkeypatch):
    capture, worker, stat_prefix, _ = sensor_stall
    start_ticks = 120 * capture.ticks_per_second
    (worker / 'stat').write_text(f'{stat_prefix} {start_ticks}\n')
    assert capture.sample() == {}
    (capture.proc / 'uptime').write_text('131.0 42.0')
    monkeypatch.setattr(health.time, 'monotonic', lambda: 131.0)
    snapshot = capture.sample()
    assert snapshot['sensor_snapshot_error'] == 'FileNotFoundError'
    assert snapshot['processes'][0]['start_ticks'] == start_ticks


class ImmediateProbe:
    def __init__(self):
        self.pending = None
        self.starts = []
    def start(self, now):
        if self.pending is not None:
            return False
        self.starts.append(now)
        self.pending = {'synthetic_snapshot': now}
        return True
    def poll(self, now):
        value, self.pending = self.pending, None
        return value


def test_incident_cadence_recovery_debounce_and_single_episode(tmp_path, monkeypatch):
    monkeypatch.setattr(health, 'read', lambda *args: 'synthetic-boot')
    incidents = health.Incidents(tmp_path)
    incidents.probe = probe = ImmediateProbe()
    incidents.control_result({'error': 'worker_deadline'}, 100)
    first = incidents.active
    assert first is not None
    assert health.tail_records(first / 'events.jsonl')[0]['event'] == 'incident_started'
    for now in (100, 101, 109, 110, 111, 125, 126, 140, 141, 200):
        incidents.poll(now)
    assert probe.starts == [100, 110, 125, 140]
    incidents.control_result({'error': 'timeout'}, 201)
    assert incidents.active == first
    incidents.control_result({'returncode': 0}, 210)
    incidents.control_result({'returncode': 0}, 269)
    assert incidents.active == first
    incidents.control_result({'error': 'timeout'}, 270)
    incidents.control_result({'returncode': 0}, 280)
    incidents.control_result({'returncode': 0}, 340)
    assert incidents.active is None
    events = health.tail_records(first / 'events.jsonl')
    assert [x['event'] for x in events].count('incident_started') == 1
    assert [x['event'] for x in events].count('incident_snapshot') == 4
    assert events[-1]['event'] == 'incident_recovered'


def test_incident_bundle_size_and_retention_do_not_depend_on_wall_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(health, 'BUNDLE_COUNT', 2)
    monkeypatch.setattr(health, 'INCIDENT_BYTES', 100)
    a = health.new_bundle(tmp_path, 'incidents', 'boot-a')
    b = health.new_bundle(tmp_path, 'incidents', 'boot-b')
    # Filesystem timestamps deliberately run backwards.
    health.os.utime(a, (500, 500))
    health.os.utime(b, (100, 100))
    c = health.new_bundle(tmp_path, 'incidents', 'boot-c')
    assert not a.exists() and b.exists() and c.exists()
    assert c.name.startswith('00000003-')
    incidents = health.Incidents(tmp_path)
    incidents.active = c
    incidents.emit({'event': 'synthetic', 'payload': 'x' * 101})
    assert not (c / 'events.jsonl').exists()
    assert health.tail_records(tmp_path / 'health.jsonl')[0]['event'] == 'synthetic'


def test_append_rotation_and_last_heartbeat_are_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(health, 'MAX_BYTES', 100)
    health.append(tmp_path, {'event': 'health', 'record_id': 'heartbeat'})
    health.append(tmp_path, {'event': 'service_probe', 'payload': 'x' * 80}, last_state=False)
    assert json.loads((tmp_path / 'last-state.json').read_text())['record_id'] == 'heartbeat'
    assert health.tail_records(tmp_path / 'health.jsonl.1')[0]['event'] == 'health'


def test_archive_preserves_previous_health_and_caps_pstore(tmp_path, monkeypatch):
    output = tmp_path / 'output'
    output.mkdir()
    pstore = tmp_path / 'pstore'
    pstore.mkdir()
    for index in range(12):
        (pstore / f'crash-{index:02}').write_bytes(b'x' * 70000)
    # Do not inspect real host pstore paths.
    monkeypatch.setattr(health, 'Path', lambda path: pstore)
    original = health.read
    monkeypatch.setattr(health, 'read', lambda p, limit=32768:
                        'synthetic-boot' if str(p) == '/proc/sys/kernel/random/boot_id'
                        else original(p, limit))
    health.append(output, {'event': 'health', 'boot_id': 'previous'})
    previous = {'boot_id': 'previous', 'event': 'health'}
    health.archive_boot(output, previous)
    bundles = list((output / 'boots').iterdir())
    assert len(bundles) == 1
    archived = json.loads((bundles[0] / 'boot.json').read_text())
    assert archived['previous_state'] == previous
    assert archived['preceding_health'][0]['boot_id'] == 'previous'
    crashes = list(bundles[0].glob('*crash.json'))
    assert len(crashes) == 8
    assert all(json.loads(p.read_text())['record']['truncated'] for p in crashes)
    health.archive_boot(output, previous)
    assert len(list((output / 'boots').iterdir())) == 1


@pytest.fixture
def inert_journal(monkeypatch):
    """A live inert pipe is selectable without launching a real journal process."""
    read_fd, write_fd = os.pipe()
    class Journal:
        returncode = None
        stdout = os.fdopen(read_fd, 'rb')
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode = -9
        def wait(self, timeout):
            return self.returncode
    journal = Journal()
    monkeypatch.setattr(health.subprocess, 'Popen', lambda *args, **kwargs: journal)
    try:
        yield journal
    finally:
        journal.stdout.close()
        os.close(write_fd)


def test_stream_backfill_partial_line_and_inode_rotation(tmp_path, inert_journal):
    stop = threading.Event()
    path = tmp_path / 'health.jsonl'
    path.write_text(json.dumps({'event': 'health', 'record_id': 'saved'}) + '\n')
    stream = health.stream_records(tmp_path, stop)
    try:
        assert next(stream)['source_id'] == 'saved'
        assert next(stream)['data']['event'] == 'stream_heartbeat'
        with path.open('a') as handle:
            handle.write('{"event":"health","record_id":"partial"')
        # Rotation preserves the old handle until its complete last line is drained.
        path.rename(tmp_path / 'health.jsonl.1')
        with (tmp_path / 'health.jsonl.1').open('a') as handle:
            handle.write('}\n')
        path.write_text('{"event":"health","record_id":"new-inode"}\n')
        assert next(stream)['source_id'] == 'partial'
        assert next(stream)['source_id'] == 'new-inode'
    finally:
        stop.set()
        stream.close()


def test_envelope_uses_monotonic_order_and_stable_legacy_identity():
    record = {'event': 'incident_started', 'boot_id': 'boot', 'monotonic': 1.25,
              'utc': 'clock moved backwards'}
    value = health.envelope(record)
    assert value['monotonic_ns'] == 1250000000
    assert value['stream'] == 'incident'
    assert value['source_id'] == health.envelope(dict(reversed(list(record.items()))))['source_id']


class BoundedStop:
    def __init__(self, polls=5):
        self.remaining = polls
    def is_set(self):
        return self.remaining <= 0
    def wait(self, seconds):
        self.remaining -= 1


def test_stream_drains_more_than_one_batch_before_closing_rotated_inode(tmp_path, inert_journal):
    path = tmp_path / 'health.jsonl'
    path.write_text('')
    stop = BoundedStop()
    stream = health.stream_records(tmp_path, stop)
    try:
        assert next(stream)['data']['event'] == 'stream_heartbeat'
        with path.open('a') as handle:
            for index in range(201):
                handle.write(json.dumps({'event': 'health', 'record_id': f'old-{index}'}) + '\n')
        path.rename(tmp_path / 'health.jsonl.1')
        path.write_text('{"event":"health","record_id":"new"}\n')
        ids = [r['source_id'] for r in stream]
        assert ids == [f'old-{index}' for index in range(201)] + ['new']
    finally:
        stream.close()


def test_stream_retries_startup_partial_line_when_completed(tmp_path, inert_journal):
    path = tmp_path / 'health.jsonl'
    path.write_text('{"event":"health","record_id":"saved"}\n'
                    '{"event":"health","record_id":"partial"')
    stream = health.stream_records(tmp_path, BoundedStop())
    try:
        assert next(stream)['source_id'] == 'saved'
        assert next(stream)['data']['event'] == 'stream_heartbeat'
        with path.open('a') as handle:
            handle.write('}\n')
        assert [r['source_id'] for r in stream] == ['partial']
    finally:
        stream.close()


def test_stream_missing_journal_reports_failure_then_ends_for_reconnect(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError('synthetic journal unavailable')
    monkeypatch.setattr(health.subprocess, 'Popen', unavailable)
    values = list(health.stream_records(tmp_path, BoundedStop()))
    assert len(values) == 1
    assert values[0]['data']['event'] == 'journal_unavailable'
    assert values[0]['data']['error'] == 'synthetic journal unavailable'


def test_stream_exited_journal_reports_failure_then_ends_for_reconnect(tmp_path, inert_journal):
    inert_journal.returncode = 7
    values = list(health.stream_records(tmp_path, BoundedStop()))
    assert len(values) == 1
    assert values[0]['data']['event'] == 'journal_unavailable'
    assert values[0]['data']['returncode'] == 7


def test_envelope_preserves_zero_monotonic_timestamp():
    assert health.envelope({'event': 'health', 'monotonic': 0.0})['monotonic_ns'] == 0
    assert health.envelope({'event': 'health'})['monotonic_ns'] is None


def test_kernel_batch_splits_unicode_records_and_rotates_under_bounds(tmp_path, monkeypatch):
    # JSON escaping expands these strings well beyond their character counts.
    records = [dict(event='kernel', record_id=f'kernel-{i}', message='☃' * 10000)
               for i in range(14)]
    monkeypatch.setattr(health, 'MAX_BYTES', 300 * 1024)
    original = health.write_batch
    batch_sizes = []
    def tracked(directory, data, name, backups):
        batch_sizes.append(len(data))
        return original(directory, data, name, backups)
    monkeypatch.setattr(health, 'write_batch', tracked)
    health.append_batch(tmp_path, records, name='kernel.jsonl', backups=3)
    assert len(batch_sizes) > 1
    assert max(batch_sizes) <= 256 * 1024
    paths = [tmp_path / f'kernel.jsonl.{i}' for i in (3, 2, 1)] + [tmp_path / 'kernel.jsonl']
    stored = []
    for path in paths:
        if path.exists():
            assert path.stat().st_size <= health.MAX_BYTES
            stored.extend(json.loads(line) for line in path.read_text().splitlines())
    assert stored == records
    assert not (tmp_path / 'last-state.json').exists()
    with pytest.raises(ValueError, match='record exceeds bound'):
        health.append_batch(tmp_path, [dict(event='kernel', message='☃' * 50000)],
                            name='kernel.jsonl', backups=3)


def runtime_files(runtime, updated=100, boot='synthetic-boot', **status):
    runtime.mkdir(exist_ok=True)
    capture = dict(boot_id=boot, updated_monotonic=updated, capture_stale=False,
                   last_capture_age_seconds=0.2, connected=True, ready=True)
    capture.update(status)
    (runtime / 'status.json').write_text(json.dumps(capture))
    (runtime / 'receiver.json').write_text(json.dumps(dict(boot_id=boot, updated_monotonic=updated)))


def service_result(**changes):
    service = dict(Id=health.ACQUISITION, ActiveState='active', SubState='running',
                   Result='success', ExecMainStatus='0', NRestarts='0', MainPID='522',
                   InvocationID='synthetic-invocation')
    service.update(changes)
    return dict(returncode=0, services=[service])


def test_frozen_status_cannot_claim_fresh_capture_and_needs_no_http(tmp_path, monkeypatch):
    runtime_files(tmp_path)
    (tmp_path / 'receiver.json').write_text(json.dumps(dict(boot_id='synthetic-boot',
                                                          updated_monotonic=111)))
    def forbidden(*args, **kwargs):
        pytest.fail('direct acquisition probe used an external operation')
    monkeypatch.setattr(health.subprocess, 'run', forbidden)
    monkeypatch.setattr(health.urllib.request, 'urlopen', forbidden)
    result = health.acquisition_probe(tmp_path, now=111, boot='synthetic-boot')
    assert result['healthy'] is False
    assert result['status']['capture_stale'] is False
    assert result['status']['effective_capture_age_seconds'] == 11.2
    assert set(result['reasons']) == {'status.stale', 'status.capture_stalled'}
    assert result['receiver']['age_seconds'] == 0


def test_capture_age_is_extrapolated_even_while_publisher_is_fresh(tmp_path):
    runtime_files(tmp_path, updated=109, last_capture_age_seconds=9.5)
    result = health.acquisition_probe(tmp_path, now=110, boot='synthetic-boot')
    assert result['reasons'] == ['status.capture_stalled']


@pytest.mark.parametrize('changes,reason', [
    ({'boot_id': 'previous-boot'}, 'status.boot_mismatch'),
    ({'updated_monotonic': 101}, 'status.timestamp_invalid'),
    ({'updated_monotonic': -1}, 'status.timestamp_invalid'),
    ({'updated_monotonic': True}, 'status.timestamp_invalid'),
    ({'updated_monotonic': float('nan')}, 'status.timestamp_invalid'),
    ({'last_capture_age_seconds': float('inf')}, 'status.capture_age_invalid'),
    ({'last_capture_age_seconds': None}, 'status.capture_age_invalid'),
    ({'last_capture_age_seconds': -1}, 'status.capture_age_invalid'),
    ({'last_capture_age_seconds': 10 ** 400}, 'status.capture_age_invalid'),
    ({'capture_stale': 'false'}, 'status.capture_stale_invalid'),
])
def test_runtime_values_must_be_valid_for_this_boot(tmp_path, changes, reason):
    runtime_files(tmp_path, **changes)
    result = health.acquisition_probe(tmp_path, now=100, boot='synthetic-boot')
    assert not result['healthy']
    assert reason in result['reasons']
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('content,error', [
    (None, 'FileNotFoundError'), ('{', 'JSONDecodeError'), ('[]', 'not_an_object'),
    ('x' * (health.RUNTIME_BYTES + 1), 'exceeds_byte_limit'),
])
def test_missing_malformed_and_oversized_files_are_explicit(tmp_path, content, error):
    runtime_files(tmp_path)
    status = tmp_path / 'status.json'
    status.unlink()
    if content is not None:
        status.write_text(content)
    result = health.acquisition_probe(tmp_path, now=100, boot='synthetic-boot')
    assert result['status']['error'] == error
    assert result['reasons'] == ['status.unavailable']
    assert not result['healthy']


def test_direct_probe_whitelists_fields_and_independent_receiver_freshness(tmp_path):
    runtime_files(tmp_path, updated=100, private='NEVER_READ_SECRET',
                  transport={'error': 'NEVER_READ_SECRET'}, latest={'secret': 'NEVER_READ_SECRET'})
    (tmp_path / 'receiver.json').write_text(json.dumps(dict(boot_id='previous-boot',
                                                          updated_monotonic=100,
                                                          private='NEVER_READ_SECRET')))
    result = health.acquisition_probe(tmp_path, now=100, boot='synthetic-boot')
    assert result['reasons'] == ['receiver.boot_mismatch']
    assert 'NEVER_READ_SECRET' not in json.dumps(result)


def test_acquisition_startup_grace_ends_after_first_health_or_thirty_seconds(tmp_path):
    incidents = health.Incidents(tmp_path)
    missing = dict(healthy=False, reasons=['status.unavailable'])
    assert incidents.acquisition_result(missing, 100)['startup_grace']
    assert incidents.acquisition_result(missing, 129)['startup_grace']
    assert incidents.active is None
    assert not incidents.acquisition_result(missing, 130)['startup_grace']
    assert set(incidents.causes) == {'acquisition_health'}
    other = tmp_path / 'other'
    other.mkdir()
    started_healthy = health.Incidents(other)
    started_healthy.acquisition_result({'healthy': True}, 100)
    assert not started_healthy.acquisition_result(missing, 101)['startup_grace']
    assert started_healthy.active is not None


def test_a_stuck_direct_file_worker_is_bounded_and_warns_even_during_startup(proc, tmp_path):
    release, entered = threading.Event(), threading.Event()
    def hanging():
        entered.set()
        release.wait()
        return {'healthy': True}
    probe = health.Probe(hanging)
    incidents = health.Incidents(tmp_path)
    try:
        assert probe.start(100) and entered.wait(1)
        failure = probe.poll(103)
        assert failure['worker_still_pending']
        assert not incidents.acquisition_result(failure, 103)['startup_grace']
        assert 'acquisition_health' in incidents.causes
        assert probe.poll(200) is None and not probe.start(200)
        assert health.sample(proc)['event'] == 'health'
    finally:
        release.set()
        assert probe.done.wait(1)


@pytest.mark.parametrize('changes,reason', [
    ({'Result': 'watchdog'}, 'result_failure'),
    ({'ActiveState': 'failed', 'SubState': 'failed', 'Result': 'signal'}, 'not_running'),
    ({'ExecMainStatus': '9'}, 'main_exit_failure'),
])
def test_successful_query_still_reports_acquisition_failure(tmp_path, changes, reason):
    incidents = health.Incidents(tmp_path)
    incidents.control_result(service_result(**changes), 100)
    assert set(incidents.causes) == {'acquisition_service'}
    assert reason in incidents.causes['acquisition_service']['reasons']
    assert incidents.acquisition_hint['MainPID'] == '522'


def test_restarted_between_polls_is_detected_and_unrelated_oneshots_are_ignored(tmp_path):
    incidents = health.Incidents(tmp_path)
    first = service_result(NRestarts='4')
    first['services'].append(dict(Id='pendulum-storage.service', ActiveState='inactive',
                                  SubState='dead', Result='success', ExecMainStatus='0'))
    incidents.control_result(first, 100)
    assert incidents.active is None
    incidents.control_result(service_result(NRestarts='5', MainPID='623'), 110)
    assert incidents.causes['acquisition_service']['reasons'] == ['restart_counter_changed']
    assert incidents.causes['acquisition_service']['previous_restarts'] == 4
    assert incidents.acquisition_hint['MainPID'] == '623'


def test_overlapping_incident_sources_require_their_own_debounced_recovery(tmp_path):
    incidents = health.Incidents(tmp_path)
    incidents.acquisition_result({'healthy': True}, 99)
    incidents.acquisition_result(dict(healthy=False, reasons=['status.stale']), 100)
    episode = incidents.active
    incidents.control_result({'error': 'timeout'}, 101)
    incidents.control_result(service_result(Result='watchdog'), 110)
    assert len(incidents.causes) == 3
    incidents.control_result(service_result(), 120)
    incidents.control_result(service_result(), 180)
    assert incidents.active == episode
    assert set(incidents.causes) == {'acquisition_health'}
    incidents.acquisition_result({'healthy': True}, 181)
    incidents.control_result(service_result(), 300)
    assert incidents.active == episode  # A service query cannot complete file-health recovery.
    incidents.acquisition_result(dict(healthy=False, reasons=['status.stale']), 301)
    incidents.acquisition_result({'healthy': True}, 310)
    incidents.acquisition_result({'healthy': True}, 369)
    assert incidents.active == episode
    incidents.acquisition_result({'healthy': True}, 370)
    assert incidents.active is None


def test_snapshot_targets_running_acquisition_and_all_bounded_threads_first(proc, tmp_path, monkeypatch):
    pid = 522  # Beyond the generic process-list limit.
    for n in range(2, 270):
        (proc / str(n)).mkdir()
    base = proc / str(pid)
    base.mkdir()
    (base / 'status').write_text('Name:\tpython\nState:\tS (sleeping)\nThreads:\t20\n')
    (base / 'cgroup').write_text('0::/system.slice/pendulum-acquire.service\n')
    for name in ('wchan', 'stack', 'syscall', 'io'):
        (base / name).write_text('synthetic main ' + name)
    for tid in range(pid, pid + 20):
        task = base / 'task' / str(tid)
        task.mkdir(parents=True)
        for name in ('stat', 'wchan', 'stack', 'syscall', 'io', 'schedstat'):
            (task / name).write_text('synthetic thread ' + name)
        (task / 'status').write_text('Name:\tpython\nState:\tS (sleeping)\n')
        (task / 'cmdline').write_text('NEVER_READ_SECRET')
        (task / 'environ').write_text('NEVER_READ_SECRET')
    cgroup = tmp_path / 'cgroup.procs'
    cgroup.write_text(str(pid) + '\n')
    paths = []
    original = health.observed
    monkeypatch.setattr(health, 'observed', lambda path, limit=4096:
                        (paths.append(str(path)), original(path, limit))[1])
    result = health.snapshot(proc, {'MainPID': str(pid)}, cgroup)
    target = result['acquisition']['processes'][0]
    assert target['pid'] == pid and target['status']['State'].startswith('S')
    assert target['thread_count_observed'] == 20 and target['thread_limit_reached']
    assert len(target['threads']) == 16
    assert all(set(('stack', 'syscall', 'wchan', 'io')) <= set(t) for t in target['threads'])
    assert paths.index(str(base / 'stack')) < paths.index(str(proc / '1/stack'))
    assert len(json.dumps(result).encode()) <= health.SNAPSHOT_BYTES
    assert not any(p.endswith(('cmdline', 'environ', '/mem')) for p in paths)
    assert 'NEVER_READ_SECRET' not in json.dumps(result)


def test_snapshot_can_find_service_without_query_but_rejects_reused_main_pid(proc, tmp_path):
    stale = proc / '522'
    stale.mkdir()
    (stale / 'cgroup').write_text('0::/system.slice/other.service\n')
    current = proc / '623'
    current.mkdir()
    (current / 'status').write_text('Name:\tpython\nState:\tS (sleeping)\n')
    cgroup = tmp_path / 'cgroup.procs'
    cgroup.write_text('623\n')
    target = health.snapshot(proc, {'MainPID': '522'}, cgroup)['acquisition']
    assert [p['pid'] for p in target['processes']] == [623]
    cgroup.unlink()
    target = health.snapshot(proc, {'MainPID': '522'}, cgroup)['acquisition']
    assert target['processes'] == [] and 'error' in target['cgroup_members']
    (current / 'cgroup').write_text('0::/system.slice/pendulum-acquire.service\n')
    target = health.snapshot(proc, {'MainPID': '623'}, cgroup)['acquisition']
    assert [p['pid'] for p in target['processes']] == [623]


def test_snapshot_events_preserve_trigger_causes_and_healthy_queries_do_not_add_bursts(tmp_path):
    incidents = health.Incidents(tmp_path)
    incidents.probe = probe = ImmediateProbe()
    incidents.control_result(service_result(Result='watchdog'), 100)
    for now in (100, 101, 110, 111, 125, 126, 140, 141):
        incidents.poll(now)
    records = health.tail_records(incidents.active / 'events.jsonl')
    snapshots = [record for record in records if record['event'] == 'incident_snapshot']
    assert len(snapshots) == 4
    assert all('acquisition_service' in record['causes'] for record in snapshots)
    incidents.control_result(service_result(), 150)
    incidents.poll(200)
    assert probe.starts == [100, 110, 125, 140]


def test_new_warning_after_burst_gets_one_snapshot_per_source_not_unbounded_rearming(tmp_path):
    incidents = health.Incidents(tmp_path)
    incidents.probe = probe = ImmediateProbe()
    incidents.acquisition_result({'healthy': True}, 99)
    incidents.control_result({'error': 'timeout'}, 100)
    for now in (100, 101, 110, 111, 125, 126, 140, 141):
        incidents.poll(now)
    incidents.acquisition_result(dict(healthy=False, reasons=['status.stale']), 200)
    incidents.poll(200)
    incidents.poll(201)
    assert probe.starts == [100, 110, 125, 140, 200]
    incidents.acquisition_result({'healthy': True}, 210)
    incidents.acquisition_result({'healthy': True}, 270)
    incidents.acquisition_result(dict(healthy=False, reasons=['status.stale']), 280)
    incidents.poll(280)
    assert len(probe.starts) == 5  # Reappearing same-source warning shares this episode.
    incidents.control_result(service_result(Result='watchdog'), 290)
    incidents.poll(290)
    incidents.poll(291)
    assert len(probe.starts) == 6
    snapshot = health.tail_records(incidents.active / 'events.jsonl')[-1]
    assert snapshot['event'] == 'incident_snapshot'
    assert 'acquisition_service' in snapshot['causes']


def test_late_snapshot_is_preserved_with_original_incident_after_recovery(tmp_path):
    incidents = health.Incidents(tmp_path)
    incidents.probe = probe = ImmediateProbe()
    incidents.control_result(service_result(Result='watchdog'), 100)
    original = incidents.active.name
    incidents.poll(100)
    incidents.control_result(service_result(), 110)
    incidents.control_result(service_result(), 170)
    assert incidents.active is None
    incidents.poll(171)
    last = health.tail_records(tmp_path / 'health.jsonl')[-1]
    assert last['event'] == 'incident_snapshot' and last['late']
    assert last['incident_id'] == original
    assert 'acquisition_service' in last['causes']
    assert len(probe.starts) == 1


def test_stream_follows_stress_phase_journal_but_does_not_health_check_oneshot(tmp_path, inert_journal,
                                                                          monkeypatch):
    calls = []
    monkeypatch.setattr(health.subprocess, 'Popen', lambda args, **kwargs:
                        (calls.append(args), inert_journal)[1])
    list(health.stream_records(tmp_path, BoundedStop(1)))
    assert '_SYSTEMD_UNIT=pendulum-diagnostics-stress.service' in calls[0]
    assert 'pendulum-diagnostics-stress.service' not in health.SERVICES


def test_acquisition_probe_completion_cannot_recover_using_an_old_observation(tmp_path):
    incidents = health.Incidents(tmp_path)
    incidents.acquisition_result({'healthy': True, 'observed_monotonic': 99}, 100)
    incidents.acquisition_result({'error': 'worker_deadline', 'worker_still_pending': True}, 110)
    incidents.acquisition_result({'healthy': True, 'observed_monotonic': 111}, 150)
    assert 'acquisition_health' in incidents.causes
    assert incidents.causes['acquisition_health']['reasons'] == ['probe.observation_stale_or_invalid']


def test_run_validates_completion_at_dispatch_time_after_heartbeat_write(tmp_path, monkeypatch):
    # The loop starts at 100; a heartbeat write takes until 102 while a pending
    # acquisition worker observes healthy files at 101. That observation is valid.
    clock, records, samples = [100], [], []
    def sample():
        samples.append(1)
        if len(samples) > 1:
            clock[0] = 102
        return {'event': 'health'}
    class ReadyProbe:
        def __init__(self, function, timeout=3):
            self.function, self.returned = function, False
            self.done = BoundedStop(0)
        def start(self, now):
            return True
        def poll(self, now):
            if self.returned:
                return None
            self.returned = True
            return self.function()
    class InertThread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
    monkeypatch.setattr(health, 'Probe', ReadyProbe)
    monkeypatch.setattr(health.threading, 'Thread', InertThread)
    monkeypatch.setattr(health.threading, 'Event', lambda: BoundedStop(1))
    monkeypatch.setattr(health.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(health.signal, 'signal', lambda *args: None)
    monkeypatch.setattr(health, 'read', lambda *args: None)
    monkeypatch.setattr(health, 'sample', sample)
    monkeypatch.setattr(health, 'archive_boot', lambda *args: {})
    monkeypatch.setattr(health, 'service_probe', lambda: service_result())
    monkeypatch.setattr(health, 'optional_probe', lambda: {})
    monkeypatch.setattr(health, 'condition_probe', lambda: {})
    monkeypatch.setattr(health, 'acquisition_probe', lambda runtime:
                        {'healthy': True, 'observed_monotonic': 101})
    monkeypatch.setattr(health, 'command', lambda *args, **kwargs: {'output': 'running'})
    monkeypatch.setattr(health, 'append', lambda directory, record, **kwargs: records.append(record))
    health.run(tmp_path)
    result = next(record['result'] for record in records if record['event'] == 'acquisition_probe')
    assert result['healthy'] and not result['startup_grace']
    assert not any(record['event'] == 'incident_started' for record in records)


def test_snapshot_unicode_expansion_and_target_threads_remain_within_byte_limit(proc, tmp_path):
    base = proc / '522'
    base.mkdir()
    for folder in [base, *[base / 'task' / str(tid) for tid in range(522, 538)]]:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'status').write_text('Name:\t' + '☃' * 4000)
        for name in ('stat', 'stack', 'syscall', 'io', 'wchan', 'schedstat'):
            (folder / name).write_text('☃' * 9000)
    for name in ('stat', 'diskstats', 'meminfo', 'vmstat', 'interrupts'):
        (proc / name).write_text('☃' * 9000)
    cgroup = tmp_path / 'cgroup.procs'
    cgroup.write_text('522\n')
    result = health.snapshot(proc, {}, cgroup)
    assert len(json.dumps(result).encode()) <= health.SNAPSHOT_BYTES
    assert result['truncated']
    assert result['acquisition']['processes'][0]['thread_limit_reached']
    assert result['acquisition']['processes'][0]['pid'] == 522


def test_service_probe_requests_acquisition_main_pid_without_extra_commands(monkeypatch):
    calls = []
    def command(args):
        calls.append(args)
        return dict(returncode=0, output='Id=pendulum-acquire.service\nMainPID=522\n')
    monkeypatch.setattr(health, 'command', command)
    result = health.service_probe()
    assert len(calls) == 1 and '--property=MainPID' in calls[0]
    assert result['services'][0]['MainPID'] == '522'


@pytest.fixture
def condition_roots(tmp_path):
    proc, sys = tmp_path / 'proc', tmp_path / 'sys'
    files = {
        sys / 'firmware/devicetree/base/model': 'Raspberry Pi Zero 2 W Rev 1.0\x00',
        sys / 'class/thermal/thermal_zone0/temp': '43500',
        sys / 'devices/system/cpu/cpufreq/policy0/scaling_cur_freq': '900000',
        sys / 'devices/system/cpu/cpufreq/policy0/scaling_governor': 'ondemand',
        sys / 'block/mmcblk0/stat': ' '.join(str(i) for i in range(1, 18)),
        proc / 'stat': 'cpu  1 2 3 4 5 6 7 8 9 10\ncpu0 0 0\n',
        proc / 'net/wireless': ('Inter-| sta\n'
                              ' wlan0: 0000 58. -52. -256. 0 1 2 3 4 5\n'
                              ' PRIVATE_NETWORK_SECRET: never preserve this text\n'),
    }
    for name in ('rx_bytes', 'tx_bytes', 'rx_errors', 'tx_errors', 'rx_dropped', 'tx_dropped'):
        files[sys / 'class/net/wlan0/statistics' / name] = '123'
    for path, value in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    return proc, sys


def synthetic_firmware(args, timeout):
    if args[1] == 'get_throttled':
        output = 'throttled=0x8009000d'
    elif args[1] == 'measure_volts':
        output = 'volt=1.2500V'
    elif args[1] == 'measure_temp':
        output = "temp=43.5'C"
    else:
        output = 'frequency(48)=900000000'
    return dict(returncode=0, output=output, error=None,
                started_monotonic=100, elapsed_seconds=0.001)


def test_condition_units_throttle_capabilities_and_private_kernel_allowlists(condition_roots, monkeypatch):
    calls = []
    def command(args, timeout):
        calls.append((args, timeout))
        return synthetic_firmware(args, timeout)
    monkeypatch.setattr(health, 'command', command)
    monkeypatch.setattr(health.os, 'sysconf', lambda key: 100)
    result = health.condition_probe(*condition_roots)
    assert len(calls) == 9 and all(0 < timeout <= 0.3 for _, timeout in calls)
    assert result['temperature']['value'] == 43.5
    assert result['cpufreq']['scaling_cur_freq']['value'] == 900000000
    assert result['cpufreq']['cpuinfo_cur_freq']['error']
    assert result['voltages']['core']['value'] == 1.25
    assert result['voltages']['core']['unit'] == 'V'
    assert result['clocks']['arm']['value'] == 900000000
    assert result['firmware_temperature']['unit'] == 'C'
    throttle = result['throttled']
    assert throttle['value'] == 0x8009000d
    assert throttle['current']['under_voltage'] is None
    assert throttle['since_boot']['under_voltage'] is None
    assert throttle['current']['throttled'] is True
    assert throttle['since_boot']['soft_temperature_limit'] is True
    assert throttle['since_boot']['arm_frequency_capped'] is False
    assert throttle['unknown_bits'] == 0x80000000
    assert result['capabilities']['low_voltage_detector'] == 'absent'
    assert result['capabilities']['input_5V_measurement'] == 'unavailable'
    assert result['mmcblk0']['counters']['discard_ios'] == 12
    assert result['mmcblk0']['counters']['flush_ios'] == 16
    assert result['mmcblk0']['counters']['flush_ticks_ms'] == 17
    assert result['mmcblk0']['sector_bytes'] == 512
    assert result['cpu']['counters']['iowait'] == 5
    assert result['cpu']['unit'] == 'USER_HZ_ticks' and result['cpu']['ticks_per_second'] == 100
    wireless = result['wlan0']['wireless']
    assert wireless['raw']['noise'] == -256 and wireless['noise_valid'] is False
    assert wireless['raw']['level'] == -52 and wireless['radio_unit'] == 'driver_dependent'
    assert 'PRIVATE_NETWORK_SECRET' not in json.dumps(result)
    assert result['completed_monotonic'] >= result['started_monotonic']
    assert not result['sampling_exceeded_deadline']


@pytest.mark.parametrize('output,pattern,unit', [
    ('volt=1.2mV', r'volt=([0-9]+(?:\.[0-9]+)?)V', 'V'),
    ('volt=nanV', r'volt=([0-9]+(?:\.[0-9]+)?)V', 'V'),
    ('volt=' + '9' * 400 + 'V', r'volt=([0-9]+(?:\.[0-9]+)?)V', 'V'),
    ('frequency(48)=123Hz', r'frequency\([0-9]+\)=([0-9]+)', 'Hz'),
    ('throttled=0x100000000', r'throttled=0x([0-9a-fA-F]+)', 'bitmask'),
    ("temp=--1'C", r"temp=(-?[0-9]+(?:\.[0-9]+)?)'C", 'C'),
])
def test_firmware_rejects_malformed_nonfinite_or_wrong_unit_output(monkeypatch, output, pattern, unit):
    monkeypatch.setattr(health, 'command', lambda *args, **kwargs:
                        dict(returncode=0, output=output))
    value = health.firmware_observation(['synthetic'], pattern, unit, health.time.monotonic() + 1)
    assert value['error'].startswith('invalid_firmware_') and 'value' not in value
    assert value['command']['output'] == output


@pytest.mark.parametrize('failure', [
    dict(error='timeout', output='volt=1.2V', timeout_seconds=0.3),
    dict(returncode=1, output='volt=1.2V'),
    dict(error='not found'),
])
def test_firmware_command_failures_never_become_valid_measurements(monkeypatch, failure):
    monkeypatch.setattr(health, 'command', lambda *args, **kwargs: failure)
    result = health.firmware_observation(['synthetic'], r'volt=([0-9.]+)V', 'V',
                                        health.time.monotonic() + 1)
    assert result['error'] == 'command_failed' and 'value' not in result
    assert result['command'] == failure


def test_condition_shares_one_budget_and_reports_each_skipped_query(condition_roots, monkeypatch):
    clock, calls = [100], []
    monkeypatch.setattr(health.time, 'monotonic', lambda: clock[0])
    def command(args, timeout):
        calls.append(timeout)
        clock[0] += 1  # Synthetic scheduling delay, including timeout cleanup.
        return dict(error='timeout', timeout_seconds=timeout)
    monkeypatch.setattr(health, 'command', command)
    result = health.condition_probe(*condition_roots)
    assert calls == [0.3, 0.3, 0.3]
    assert result['voltages']['sdram_i']['error'] == 'probe_budget_exhausted'
    assert all(value['error'] == 'probe_budget_exhausted' for value in result['clocks'].values())
    assert result['elapsed_seconds'] == 3


def test_condition_missing_and_malformed_kernel_paths_are_explicit(condition_roots, monkeypatch):
    proc, sys = condition_roots
    (sys / 'class/thermal/thermal_zone0/temp').write_text('nan')
    (sys / 'block/mmcblk0/stat').write_text('1 2 3 bad')
    (proc / 'stat').write_text('cpu 1 2\n')
    (proc / 'net/wireless').write_text('wlan0: invalid\n')
    (sys / 'class/net/wlan0/statistics/rx_bytes').unlink()
    monkeypatch.setattr(health, 'command', synthetic_firmware)
    result = health.condition_probe(proc, sys)
    assert result['temperature']['error'] == 'invalid_integer'
    assert result['mmcblk0']['error'] == 'invalid_block_stat'
    assert result['cpu']['error'] == 'invalid_cpu_stat'
    assert result['wlan0']['wireless']['error'] == 'invalid_or_missing_wlan0_wireless_stat'
    assert result['wlan0']['rx_bytes']['error']
    assert result['voltages']['core']['value'] == 1.25


@pytest.mark.parametrize('count', [11, 15])
def test_condition_supports_older_block_counter_layouts(condition_roots, monkeypatch, count):
    proc, sys = condition_roots
    (sys / 'block/mmcblk0/stat').write_text(' '.join(str(i) for i in range(count)))
    monkeypatch.setattr(health, 'command', synthetic_firmware)
    result = health.condition_probe(proc, sys)['mmcblk0']
    assert len(result['counters']) == count and 'error' not in result
    assert 'flush_ios' not in result['counters']


def test_stuck_condition_worker_keeps_core_and_acquisition_cadence(tmp_path, monkeypatch):
    clock, records, calls = [100], [], []
    release, entered = threading.Event(), threading.Event()
    real_event = threading.Event
    def hanging():
        calls.append(1)
        entered.set()
        release.wait()
        return {}
    class LoopStop:
        def is_set(self):
            return clock[0] >= 181
        def wait(self, seconds):
            clock[0] += 1
            # Give the real worker threads time to publish their results.
            real_event().wait(0.002)
    events = [LoopStop()]
    monkeypatch.setattr(health.threading, 'Event', lambda: events.pop() if events else real_event())
    monkeypatch.setattr(health.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(health.signal, 'signal', lambda *args: None)
    monkeypatch.setattr(health, 'sample', lambda: {'event': 'health', 'monotonic': clock[0]})
    monkeypatch.setattr(health, 'read', lambda *args: None)
    monkeypatch.setattr(health, 'archive_boot', lambda *args: {})
    monkeypatch.setattr(health, 'kernel_loop', lambda *args: None)
    monkeypatch.setattr(health, 'service_probe', lambda: service_result())
    monkeypatch.setattr(health, 'optional_probe', lambda: {})
    monkeypatch.setattr(health, 'condition_probe', hanging)
    monkeypatch.setattr(health, 'acquisition_probe', lambda runtime:
                        {'healthy': True, 'observed_monotonic': clock[0]})
    monkeypatch.setattr(health, 'command', lambda *args, **kwargs: {'output': 'running'})
    monkeypatch.setattr(health, 'append', lambda directory, record, **kwargs: records.append(record))
    try:
        health.run(tmp_path)
        assert entered.is_set() and calls == [1]
        conditions = [r for r in records if r['event'] == 'condition_probe']
        assert len(conditions) == 1 and conditions[0]['result']['worker_still_pending']
        core = [r['monotonic'] for r in records if r['event'] == 'health']
        assert core == list(range(100, 181, 10))
        acquisition = [r for r in records if r['event'] == 'acquisition_probe']
        assert len(acquisition) >= 8 and all(r['result']['healthy'] for r in acquisition)
        assert not any(r['event'] == 'incident_started' for r in records)
    finally:
        release.set()


def test_delayed_condition_result_marks_collection_span_and_skips_expired_queries(condition_roots, monkeypatch):
    clock = [100]
    original = health.observed
    def delayed(path, limit=4096):
        value = original(path, limit)
        if str(path).endswith('/model'):
            clock[0] += 5
        return value
    monkeypatch.setattr(health, 'observed', delayed)
    monkeypatch.setattr(health.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(health, 'command', lambda *args, **kwargs:
                        pytest.fail('expired condition budget launched a command'))
    result = health.condition_probe(*condition_roots)
    assert result['started_monotonic'] == 100 and result['completed_monotonic'] == 105
    assert result['elapsed_seconds'] == 5 and result['sampling_exceeded_deadline']
    assert result['throttled']['error'] == 'probe_budget_exhausted'
    assert result['temperature']['value'] == 43.5


def test_signed_temperature_is_a_valid_celsius_measurement(condition_roots, monkeypatch):
    proc, sys = condition_roots
    (sys / 'class/thermal/thermal_zone0/temp').write_text('-1500')
    def command(args, timeout):
        result = synthetic_firmware(args, timeout)
        if args[1] == 'measure_temp':
            result['output'] = "temp=-1.5'C"
        return result
    monkeypatch.setattr(health, 'command', command)
    result = health.condition_probe(proc, sys)
    assert result['temperature']['value'] == -1.5
    assert result['firmware_temperature']['value'] == -1.5
