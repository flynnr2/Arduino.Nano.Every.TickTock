"""Synthetic tests only: no hardware, package manager or installed services."""
import argparse
import copy
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/diagnostics_stress.py'
SPEC = importlib.util.spec_from_file_location('diagnostics_stress_test', SCRIPT)
stress = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stress)


@pytest.fixture
def runtime(tmp_path):
    status = dict(boot_id='synthetic-boot', source='synthetic', updated_monotonic=100,
                  connected=True, ready=True, capture_stale=False,
                  last_capture_age_seconds=.1,
                  logging=dict(active=True, session='synthetic-session', error=None, unrecorded=0,
                               committed_capture=dict(monotonic=99.9)),
                  counters=dict(accepted_CSW=100, accepted_CPS=200, pps_missing=0,
                                swing_missing=0, receiver_queue_drops=0,
                                storage_lost_CPS=0, storage_lost_CSW=0))
    (tmp_path / 'status.json').write_text(json.dumps(status))
    (tmp_path / 'receiver.json').write_text(json.dumps(dict(boot_id='synthetic-boot', updated_monotonic=100)))
    return tmp_path


def sample(runtime, now=100):
    return stress.guard_sample(runtime, 'synthetic-boot', now)


def mutate(runtime, **values):
    path = runtime / 'status.json'
    status = json.loads(path.read_text())
    status.update(values)
    path.write_text(json.dumps(status))


def test_valid_sample_is_small_and_does_not_retain_arbitrary_fields(runtime):
    mutate(runtime, secret='NEVER_RETAIN_THIS', transport={'credentials': 'NEVER_RETAIN_THIS'})
    value = sample(runtime)
    assert value['reasons'] == []
    assert value['accepted_CSW'] == 100
    assert 'NEVER_RETAIN_THIS' not in json.dumps(value)
    assert len(json.dumps(value)) < 1600


@pytest.mark.parametrize('field,value,reason', [
    ('updated_monotonic', 101, 'status_timestamp_invalid'),
    ('updated_monotonic', 95, 'status_stale'),
    ('updated_monotonic', float('nan'), 'status_timestamp_invalid'),
    ('capture_stale', True, 'status_capture_stale'),
    ('capture_stale', None, 'status_capture_stale'),
    ('connected', False, 'status_connected'),
    ('ready', False, 'status_ready'),
    ('stopped', True, 'status_stopped'),
    ('last_capture_age_seconds', 5, 'capture_stale'),
    ('last_capture_age_seconds', -1, 'capture_age_invalid'),
    ('boot_id', 'new-boot', 'status_boot_changed'),
])
def test_guard_fails_closed_for_unhealthy_or_invalid_status(runtime, field, value, reason):
    mutate(runtime, **{field: value})
    assert reason in sample(runtime)['reasons']


def test_frozen_false_stale_flag_still_aborts_on_effective_capture_age(runtime):
    mutate(runtime, last_capture_age_seconds=2)
    assert 'capture_stale' in sample(runtime, now=103)['reasons']
    # Fresh capture timestamp also cannot rescue a five-second-old publisher.
    mutate(runtime, last_capture_age_seconds=0)
    assert 'status_stale' in sample(runtime, now=105)['reasons']


def test_receiver_freshness_and_boot_are_required(runtime):
    (runtime / 'receiver.json').write_text(json.dumps(dict(boot_id='other', updated_monotonic=94)))
    reasons = sample(runtime)['reasons']
    assert 'receiver_boot_changed' in reasons and 'receiver_stale' in reasons


@pytest.mark.parametrize('contents', ['{', '[]', 'x' * (stress.DOCUMENT_LIMIT + 1)])
def test_malformed_missing_and_oversized_documents_fail(runtime, contents):
    (runtime / 'status.json').write_text(contents)
    with pytest.raises(ValueError):
        sample(runtime)
    (runtime / 'status.json').unlink()
    with pytest.raises(OSError):
        sample(runtime)


@pytest.mark.parametrize('key,value,reason', [
    ('boot_id', 'other', 'boot_id_changed'),
    ('source', 'other', 'source_changed'),
    ('recording_session', 'other', 'recording_session_changed'),
    ('accepted_CSW', 0, 'accepted_CSW_decreased'),
    ('accepted_CPS', 199, 'accepted_CPS_decreased'),
    ('status_updated_monotonic', 99, 'status_updated_monotonic_decreased'),
])
def test_continuity_detects_reset_or_changed_identity(runtime, key, value, reason):
    previous = sample(runtime)
    current = dict(previous, **{key: value})
    assert reason in stress.continuity(previous, current)


def test_counter_validation_rejects_boolean_and_negative(runtime):
    mutate(runtime, counters=dict(accepted_CSW=True, accepted_CPS=-1))
    assert {'accepted_CSW_invalid', 'accepted_CPS_invalid'} <= set(sample(runtime)['reasons'])


def test_resource_thresholds_are_inclusive_and_safe():
    good = dict(available_bytes=96 * stress.MIB, cpu_temperature_c=69.9,
                free_bytes=1024 * stress.MIB)
    assert stress.resource_reasons(good) == []
    assert stress.resource_reasons(dict(good, available_bytes=96 * stress.MIB - 1)) == ['memory_reserve']
    assert stress.resource_reasons(dict(good, cpu_temperature_c=70)) == ['cpu_temperature']
    assert stress.resource_reasons(dict(good, free_bytes=1024 * stress.MIB - 1)) == ['free_space']


def test_six_stages_and_final_settling_are_bounded():
    duration = 21600
    expected = [(), ('apt',), ('apt', 'cache'), ('apt', 'cpu'),
                ('apt', 'cache', 'memory_cpu'), ('apt', 'cache', 'memory_cpu')]
    for i, loads in enumerate(expected):
        assert stress.plan(i * 3600, duration)[0] == stress.PHASES[i]
        assert stress.plan(i * 3600, duration)[1] == loads
        assert stress.plan(i * 3600 + 25, duration)[1] == ()
    assert stress.plan(5 * 3600 + 1800, duration)[1] == ()


def args(**values):
    defaults = dict(duration_seconds=21600, baseline_seconds=60, burst_seconds=25,
                    cooldown_seconds=275, actual_daily=False, actual_daily_sha256=None,
                    load_until=None)
    defaults.update(values)
    return argparse.Namespace(**defaults)


@pytest.mark.parametrize('values', [dict(duration_seconds=0), dict(duration_seconds=40000),
                                   dict(burst_seconds=31), dict(cooldown_seconds=1),
                                   dict(baseline_seconds=0), dict(actual_daily=True),
                                   dict(load_until='2026-11-16T02:45:00')])
def test_unsafe_or_ambiguous_limits_refused(values):
    with pytest.raises(ValueError):
        stress.limits(args(**values))


def test_timezone_qualified_cutoff_and_smoke_limits():
    value = args(duration_seconds=6, baseline_seconds=1, load_until='2026-11-16T02:45:00Z')
    stress.limits(value)
    assert value.load_until_epoch == 1794797100


def test_actual_guard_accepts_reviewed_bytes_and_unset_zero_defaults():
    digest = stress.REVIEWED_APT_SHA256
    assert stress.validate_actual('', 'APT "";\nAPT::Architecture "arm64";', digest, digest) is None
    assert stress.validate_actual("P0='1';\nP1='0';", 'APT::Periodic "";', digest, digest) is None


@pytest.mark.parametrize('shell,dump,actual,reason', [
    ('', '', 'wrong', 'unreviewed_apt_script'),
    (None, '', stress.REVIEWED_APT_SHA256, 'apt_config_unavailable'),
    ("P1='1';", '', stress.REVIEWED_APT_SHA256, 'periodic_setting_enabled'),
    ("P99='0';", '', stress.REVIEWED_APT_SHA256, 'unknown_periodic_setting'),
    ("P1='$(touch secret)';", '', stress.REVIEWED_APT_SHA256, 'unrecognized_periodic_configuration'),
    ('', 'DPkg::Pre-Invoke:: "anything";', stress.REVIEWED_APT_SHA256, 'apt_hooks_present'),
    ('', 'APT::Update::Post-Invoke "anything";', stress.REVIEWED_APT_SHA256, 'apt_hooks_present'),
    ('', 'APT::Periodic::Unknown "0";', stress.REVIEWED_APT_SHA256, 'unknown_periodic_setting'),
    ('', '#include "/secret";', stress.REVIEWED_APT_SHA256, 'unrecognized_apt_configuration'),
])
def test_actual_guard_refuses_unreviewed_hooks_intervals_and_shell_injection(shell, dump, actual, reason):
    assert stress.validate_actual(shell, dump, actual, stress.REVIEWED_APT_SHA256) == reason


def test_actual_refusal_never_runs_workload(tmp_path, monkeypatch):
    monkeypatch.setattr(stress, 'actual_guard', lambda digest: ('apt_hooks_present', digest))
    monkeypatch.setattr(stress, 'apt_child', lambda *a: pytest.fail('refused actual body executed'))
    output = tmp_path / 'worker.json'
    stress.load_worker('apt_actual', 1, output, stress.REVIEWED_APT_SHA256)
    value = json.loads(output.read_text())
    assert value['result'] == 'skipped' and value['reason'] == 'apt_hooks_present'


def test_real_body_uses_only_reviewed_update_and_no_system_unit_controls(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(stress, 'actual_guard', lambda digest: (None, digest))
    monkeypatch.setattr(stress, 'apt_child', lambda command, deadline: seen.append(tuple(command)) or 0)
    output = tmp_path / 'worker.json'
    stress.load_worker('apt_actual', 1, output, stress.REVIEWED_APT_SHA256)
    assert seen == [(str(stress.APT_SCRIPT), 'update')]
    value = json.loads(output.read_text())
    assert 'metadata/cache writes possible' in value['effect']
    assert 'wait-online' in value['omitted_unit_step']
    assert not any(word in stress.SIMULATED_CHECK for word in ('install', 'upgrade', 'update'))


def test_probe_has_only_one_worker_even_when_direct_read_hangs():
    import threading
    release = threading.Event()
    probe = stress.Probe(lambda: release.wait(2))
    try:
        probe.start(100)
        first = probe.thread
        probe.start(101)
        assert probe.thread is first and probe.poll() is None
        release.set()
        first.join(1)
        assert probe.poll() is True
    finally:
        release.set()


class FakeEvidence:
    def __init__(self, folder):
        self.folder, self.records = folder, []
    def write(self, event, **values):
        self.records.append(dict(event=event, **values))


def test_own_worker_process_group_is_cleaned_up_without_touching_external_process(tmp_path):
    evidence = FakeEvidence(tmp_path)
    workers = stress.Workloads(evidence)
    external = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'], start_new_session=True)
    try:
        workers.start('cpu', 10)
        pid = workers.children[0]['process'].pid
        time.sleep(.1)
        workers.stop(time.monotonic())
        deadline = time.monotonic() + 5
        while workers.children and time.monotonic() < deadline:
            workers.poll(time.monotonic())
            time.sleep(.02)
        assert workers.children == []
        assert external.poll() is None
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert evidence.records[-1]['event'] == 'workload_finished'
    finally:
        external.terminate()
        external.wait(timeout=2)
        workers.stop(time.monotonic())
        for item in workers.children:
            workers.signal(item, signal.SIGKILL)


def test_evidence_limit_does_not_grow_or_leak_arbitrary_data(tmp_path, monkeypatch):
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **kw:
                        'synthetic-boot' if str(path) == '/proc/sys/kernel/random/boot_id'
                        else original(path, *a, **kw))
    evidence = stress.Evidence(tmp_path / 'evidence', limit=500)
    try:
        evidence.write('synthetic', value='safe')
        previous = evidence.size
        with pytest.raises(RuntimeError, match='evidence_log_limit'):
            evidence.write('synthetic', value='x' * 1000)
        assert evidence.size == previous
        assert evidence.close()
        assert (evidence.folder / 'events.jsonl').stat().st_size <= 500
    finally:
        if evidence.writer.is_alive():
            evidence.close()


@pytest.mark.parametrize('key', stress.LOSS_COUNTERS)
def test_any_new_loss_aborts_continuity(runtime, key):
    before = sample(runtime)
    after = dict(before, **{key: before[key] + 1})
    assert key + '_increased' in stress.continuity(before, after)


@pytest.mark.parametrize('result', ['error', 'skipped', 'missing_worker_result', 'deadline', 'stopped'])
def test_one_success_cannot_hide_an_incomplete_later_workload(result):
    outcomes = {'apt_actual:completed': 1, 'apt_actual:' + result: 1}
    assert stress.workload_incomplete(outcomes, actual_daily=True)


def test_actual_replay_needs_completed_coverage_and_completed_loads_pass():
    assert stress.workload_incomplete({'cache:completed': 1}, actual_daily=True)
    assert not stress.workload_incomplete({'apt_actual:completed': 2, 'cache:completed': 1},
                                          actual_daily=True)


def test_durable_frontier_stale_even_when_capture_and_publisher_fresh(runtime):
    status = json.loads((runtime / 'status.json').read_text())
    status['logging']['committed_capture']['monotonic'] = 95
    mutate(runtime, logging=status['logging'])
    assert 'committed_capture_stale' in sample(runtime)['reasons']


def test_cutoff_compresses_stages_then_prohibits_all_loads():
    baseline_end, duration, cutoff = 100, 21600, 700
    for i in range(6):
        phase, loads, slot, seconds = stress.experiment_plan(100 + i * 100, baseline_end, duration, cutoff, 25, 275)
        assert phase == stress.PHASES[i]
        assert seconds <= 25
    for now in (700, 701, 1000, 20000):
        assert stress.experiment_plan(now, baseline_end, duration, cutoff, 25, 275)[1] == ()


@pytest.mark.parametrize('offset,seconds', [(24, 1), (49, 16)])
def test_broad_late_start_cannot_extend_past_its_active_slot(offset, seconds):
    phase, loads, slot, remaining = stress.experiment_plan(
        300 + offset, 100, 900, None, 25, 15, 'broad')
    assert phase == 'cpu_1' and loads
    assert remaining == seconds


def test_broad_quiet_resume_retains_the_remaining_slot_budget():
    phase, loads, slot, remaining = stress.experiment_plan(
        424, 100, 1000, None, 25, 15, 'broad', (324, 424))
    assert phase == 'cpu_1' and loads and slot == 0
    assert remaining == 1


def test_fixed_command_output_is_capped_and_deadline_is_bounded():
    assert stress.command([sys.executable, '-c', 'print("synthetic")']) == 'synthetic\n'
    assert stress.command([sys.executable, '-c', 'print("x" * 1000000)']) is None
    started = time.monotonic()
    assert stress.command([sys.executable, '-c', 'import time; time.sleep(10)'], timeout=.1) is None
    assert time.monotonic() - started < 2


def test_standard_apt_config_escaped_ignore_patterns_are_accepted():
    dump = r'Dir::Ignore-Files-Silently:: "\\.disabled$";'
    digest = stress.REVIEWED_APT_SHA256
    assert stress.validate_actual('', dump, digest, digest) is None
    # Escaped values never hide a hook key or become shell/code input.
    assert stress.validate_actual('', r'APT::Update::Post-Invoke "\\.disabled$";', digest, digest) == 'apt_hooks_present'


def test_live_guard_observes_clock_after_both_runtime_reads(runtime, monkeypatch):
    reads = []
    original = stress.bounded_json
    def reading(path):
        reads.append(path.name)
        return original(path)
    def now():
        assert reads == ['status.json', 'receiver.json']
        return 100
    monkeypatch.setattr(stress, 'bounded_json', reading)
    monkeypatch.setattr(stress.time, 'monotonic', now)
    assert stress.guard_sample(runtime, 'synthetic-boot')['reasons'] == []


@pytest.mark.parametrize('setting', ['A0', 'A1', 'A2'])
def test_actual_refuses_archive_cleanup_overrides_even_with_zero_periodics(setting):
    digest = stress.REVIEWED_APT_SHA256
    assert stress.validate_actual(setting + "='1';", '', digest, digest) == 'archive_cleanup_policy_enabled'


def test_only_reviewed_inactive_dpkg_hook_lines_are_recognized(monkeypatch):
    digest = stress.REVIEWED_APT_SHA256
    parent = 'DPkg::Pre-Install-Pkgs "";'
    assert stress.validate_actual('', parent, digest, digest) is None
    assert stress.validate_actual('', 'DPkg::Pre-Install-Pkgs:: "unreviewed";', digest, digest) == 'apt_hooks_present'
    synthetic = 'DPkg::Pre-Install-Pkgs:: "synthetic-known-inactive";'
    monkeypatch.setattr(stress, 'INACTIVE_DPKG_HOOK_LINES', frozenset((stress.hashlib.sha256(synthetic.encode()).hexdigest(),)))
    assert stress.validate_actual('', synthetic, digest, digest) is None
    # Matching a value hash cannot permit an active hook scope.
    active = 'APT::Update::Post-Invoke "synthetic-known-inactive";'
    monkeypatch.setattr(stress, 'INACTIVE_DPKG_HOOK_LINES', frozenset((stress.hashlib.sha256(active.encode()).hexdigest(),)))
    assert stress.validate_actual('', active, digest, digest) == 'apt_hooks_present'


def test_blocked_evidence_writer_never_blocks_controller_and_deadline_aborts(tmp_path, monkeypatch):
    import threading
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **kw:
                        'synthetic-boot' if str(path) == '/proc/sys/kernel/random/boot_id'
                        else original(path, *a, **kw))
    evidence = stress.Evidence(tmp_path / 'blocked')
    release, entered = threading.Event(), threading.Event()
    underlying = evidence.stream
    class Blocked:
        def write(self, raw):
            entered.set()
            release.wait(2)
            return underlying.write(raw)
        def close(self):
            underlying.close()
    evidence.stream = Blocked()
    try:
        began = time.monotonic()
        evidence.write('guard', value='synthetic')
        assert time.monotonic() - began < .1
        assert entered.wait(1)
        evidence.last_progress = time.monotonic() - 3
        with pytest.raises(RuntimeError, match='evidence_writer_deadline'):
            evidence.check()
    finally:
        release.set()
        assert evidence.close()


def test_abort_snapshot_cleanup_runs_when_logging_raises_after_spawn(monkeypatch):
    class Process:
        def __init__(self):
            self.reaped = False
        def wait(self, timeout):
            self.reaped = True
    child = Process()
    seen = []
    class Manager:
        def __init__(self, evidence):
            self.children = []
        def start(self, kind, seconds):
            self.children.append({'process': child})
            raise RuntimeError('evidence_writer_deadline')
        def signal(self, item, signum):
            seen.append((item['process'], signum))
    monkeypatch.setattr(stress, 'Workloads', Manager)
    assert stress.abort_snapshot(object()) == 'RuntimeError'
    assert seen == [(child, signal.SIGKILL)]
    assert child.reaped


def test_final_event_enqueue_failure_cannot_leave_passing_summary(tmp_path):
    class FailedFinalEvent:
        def write(self, event, **values):
            assert event == 'test_end'
            raise RuntimeError('evidence_log_limit')
        def close(self):
            return True
    summary = dict(result='passed', guard_result='passed', abort_reasons=[])
    stress.finish_evidence(FailedFinalEvent(), summary, tmp_path)
    persisted = json.loads((tmp_path / 'summary.json').read_text())
    assert persisted['result'] == 'aborted'
    assert persisted['guard_result'] == 'passed'
    assert persisted['abort_reasons'] == ['final_event_failed']


def test_worker_startup_delay_consumes_absolute_burst_budget(tmp_path, monkeypatch):
    clock = [102.0]  # Parent launched at 100; two seconds of interpreter startup.
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    class Hash:
        def digest(self):
            clock[0] += 1
            return b'synthetic'
    monkeypatch.setattr(stress.hashlib, 'sha256', lambda data: Hash())
    output = tmp_path / 'worker.json'
    stress.load_worker('cpu', 5, output, work_deadline=105)
    value = json.loads(output.read_text())
    assert value['result'] == 'completed'
    assert value['iterations'] == 3
    assert value['budget_seconds_remaining_at_start'] == 3
    assert value['work_deadline_monotonic'] == 105
    assert value['elapsed_seconds'] == 3


def test_worker_starting_after_absolute_cutoff_never_allocates_or_runs_load(tmp_path, monkeypatch):
    monkeypatch.setattr(stress.time, 'monotonic', lambda: 106)
    monkeypatch.setattr(stress, 'bytearray', lambda *a: pytest.fail('load started after cutoff'), raising=False)
    output = tmp_path / 'worker.json'
    stress.load_worker('memory_cpu', 5, output, work_deadline=105)
    value = json.loads(output.read_text())
    assert value['result'] == 'skipped'
    assert value['reason'] == 'work_deadline_expired_before_worker_start'
    assert value['budget_seconds_remaining_at_start'] == 0


def test_absolute_deadline_cannot_extend_the_requested_worker_budget(tmp_path, monkeypatch):
    clock = [102.0]
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    class Hash:
        def digest(self):
            clock[0] += 1
            return b'synthetic'
    monkeypatch.setattr(stress.hashlib, 'sha256', lambda data: Hash())
    output = tmp_path / 'worker.json'
    stress.load_worker('cpu', 2, output, work_deadline=999)
    value = json.loads(output.read_text())
    assert value['work_deadline_monotonic'] == 104
    assert value['iterations'] == 2


def test_parent_allows_result_flush_after_shared_work_deadline(tmp_path, monkeypatch):
    clock, calls, signals = [100.0], [], []
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    class Child:
        pid = 999999
        returncode = None
        def poll(self):
            return self.returncode
    child = Child()
    monkeypatch.setattr(stress.subprocess, 'Popen', lambda command, **kw: calls.append(command) or child)
    evidence = FakeEvidence(tmp_path)
    workers = stress.Workloads(evidence)
    monkeypatch.setattr(workers, 'signal', lambda item, signum: signals.append(signum))
    workers.start('memory_cpu', 25, work_deadline=125)
    command = calls[0]
    assert command[command.index('--worker-deadline') + 1] == '125'
    for now in (125, 126, 129.9):
        clock[0] = now
        workers.poll(now)
        assert signals == []
    # A phase-clipped worker can finish/fsync its result without being marked stopped.
    stress.worker_result(workers.children[0]['result'], result='completed', elapsed_seconds=23)
    child.returncode = 0
    workers.poll(clock[0])
    assert workers.outcomes == {'memory_cpu:completed': 1}
    assert signal.SIGTERM not in signals


@pytest.mark.parametrize('profile,guard_fault', [
    (profile, fault)
    for profile in ('standard', 'broad', 'storage')
    for fault in (False, 'capture', 'resource')
] + [
    ('storage', fault)
    for fault in ('durable_warning', 'durable_hard', 'durable_resource',
                  'guard_deadline', 'no_workers', 'durable_25_recovers', 'durable_25_hard')
])
def test_normal_phase_changes_preserve_workers_finishing_their_results(tmp_path, monkeypatch, profile, guard_fault):
    clock, managers, order, recoveries = [100.0], [], [], []
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(stress.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda path, *a, **kw:
                        'synthetic-boot' if str(path) == '/proc/sys/kernel/random/boot_id'
                        else original(path, *a, **kw))
    class Evidence(FakeEvidence):
        def __init__(self, folder):
            folder.mkdir()
            super().__init__(folder)
            self.run_id, self.boot = 'synthetic-run', 'synthetic-boot'
        def check(self):
            pass
        def close(self):
            return True
    class Probe:
        def __init__(self, function):
            self.function, self.ready = function, False
        def start(self, now):
            self.ready = True
        def poll(self):
            if (guard_fault == 'durable_25_recovers' and self.function.__name__ == 'sample'
                    and clock[0] >= 124.9 and not getattr(self, 'recovery_delivered', False)):
                self.ready, self.recovery_delivered = True, True
            if self.ready:
                self.ready = False
                if guard_fault in ('resource', 'guard_deadline') and clock[0] >= 105 and self.function.__name__ == 'sample':
                    return None
                return self.function()
    class Manager:
        def __init__(self, evidence, expected_hash=None, network_endpoint=None):
            self.children, self.outcomes, self.stops = [], {}, []
            self.evidence = evidence
            managers.append(self)
        def start(self, kind, seconds, work_deadline=None):
            if guard_fault == 'no_workers':
                return
            self.children.append(dict(kind=kind, deadline=work_deadline + .4))
        def poll(self, now):
            for child in self.children[:]:
                if now >= child['deadline']:
                    self.children.remove(child)
                    self.outcomes[child['kind'] + ':completed'] = 1
        def stop(self, now):
            self.stops.append(now)
            order.append('stop_workloads')
            if guard_fault:
                self.children.clear()
        def signal(self, item, signum):
            pytest.fail('normal phase/result transition killed a worker')
    class Snapshot:
        def __init__(self, now):
            order.append('prepare_snapshot')
            self.started = False
        def start(self, now):
            if not self.started:
                order.append('start_snapshot')
                self.started = True
        def poll_warning(self, evidence, now, final=False):
            return 'synthetic_snapshot' if self.started else None
        def finish(self, evidence, event='abort_snapshot'):
            order.append('finish_snapshot')
            return 'synthetic_snapshot'
    monkeypatch.setattr(stress, 'PreparedSnapshot', Snapshot)
    monkeypatch.setattr(stress, 'Evidence', Evidence)
    monkeypatch.setattr(stress, 'Probe', Probe)
    monkeypatch.setattr(stress, 'Workloads', Manager)
    def capture_sample(*a):
        value = dict(reasons=['synthetic_guard_fault'] if guard_fault == 'capture' and clock[0] >= 105 else [],
                     boot_id='synthetic-boot', source='synthetic', recording_session='synthetic-session',
                     accepted_CSW=10, accepted_CPS=20, committed_capture_monotonic=clock[0] - 1,
                     committed_capture_age_seconds=1)
        if guard_fault in ('durable_warning', 'durable_hard', 'durable_resource',
                            'durable_25_recovers', 'durable_25_hard') and 105 <= clock[0]:
            mono = 100 if guard_fault in ('durable_hard', 'durable_25_recovers', 'durable_25_hard') else clock[0] - 5.5
            recovered = guard_fault == 'durable_25_recovers' and clock[0] >= 124.9
            if recovered and not recoveries:
                recoveries.append(clock[0] - 100)
            if not recovered and (guard_fault != 'durable_warning' or clock[0] < 110):
                value.update(reasons=['committed_capture_stale'],
                             committed_capture_monotonic=mono,
                             committed_capture_age_seconds=clock[0] - mono)
        return value
    monkeypatch.setattr(stress, 'guard_sample', capture_sample)
    monkeypatch.setattr(stress, 'resources', lambda *a: dict(available_bytes=200 * stress.MIB,
                        cpu_temperature_c=70.125 if (guard_fault == 'resource' and clock[0] >= 105) or
                        (guard_fault == 'durable_resource' and clock[0] >= 107) else 40,
                        free_bytes=2048 * stress.MIB))
    config = args(duration_seconds=405 if profile in ('broad', 'storage') else 12, baseline_seconds=1,
                  burst_seconds=20 if profile in ('broad', 'storage') else 1, profile=profile,
                  cooldown_seconds=15 if profile in ('broad', 'storage') else 275,
                  output=tmp_path / 'evidence', runtime=tmp_path,
                  stop_file=tmp_path / 'stop',
                  durable_stop_seconds=25 if guard_fault in ('durable_25_recovers', 'durable_25_hard') else None)
    expected_abort = bool(guard_fault) and guard_fault not in ('durable_warning', 'durable_25_recovers')
    assert stress.run(config) == int(expected_abort)
    if guard_fault == 'no_workers':
        summary = json.loads((config.output / 'summary.json').read_text())
        assert summary['workload_outcomes'] == {}
        assert summary['abort_reasons'] == ['workload_validation_incomplete']
        assert summary['result'] == 'aborted'
        return
    if guard_fault in ('durable_25_recovers', 'durable_25_hard'):
        summary = json.loads((config.output / 'summary.json').read_text())
        assert summary['committed_capture_abort_seconds'] == 25
        assert summary['durable_warning_episodes'] == 1
        assert set(summary['warning_snapshots']) == {'5', '8', '15', '20'}
        assert order.count('start_snapshot') == (5 if expected_abort else 4)
        if expected_abort:
            assert summary['abort_reasons'] == ['committed_capture_stale', 'workload_validation_incomplete']
            assert 25 <= summary['elapsed_seconds'] < 25.1
            assert summary['abort_snapshot'] == 'synthetic_snapshot'
        else:
            assert 24.9 <= recoveries[0] < 25
            assert summary['result'] == 'passed'
            assert not managers[0].stops
        return
    if guard_fault in ('durable_warning', 'durable_hard', 'durable_resource', 'guard_deadline'):
        summary = json.loads((config.output / 'summary.json').read_text())
        if guard_fault == 'guard_deadline':
            assert 'guard_healthy_read_deadline' in summary['abort_reasons']
            assert summary['elapsed_seconds'] < 9
            return
        assert summary['durable_warning_samples'] >= 1
        assert summary['durable_warning_episodes'] == 1
        assert summary['warning_snapshot'] == 'synthetic_snapshot'
        assert order.count('start_snapshot') == (2 if expected_abort else 1)
        events = managers[0].evidence.records
        warning = next(event for event in events if event['event'] == 'durable_progress_warning')
        assert warning['capture']['committed_capture_age_seconds'] >= 5
        if expected_abort:
            assert summary['abort_snapshot'] == 'synthetic_snapshot'
            assert order.index('start_snapshot') < order.index('stop_workloads')
            assert summary['abort_reasons'] == [
                'committed_capture_stale' if guard_fault == 'durable_hard' else 'cpu_temperature',
                'workload_validation_incomplete']
            if guard_fault == 'durable_hard':
                assert 8 <= summary['elapsed_seconds'] < 8.1
        else:
            assert managers[0].stops == []
            assert summary['result'] == 'passed'
        return
    if guard_fault:
        assert order.count('start_snapshot') == 1
        assert order.index('start_snapshot') < order.index('stop_workloads') < order.index('finish_snapshot')
        summary = json.loads((config.output / 'summary.json').read_text())
        assert summary['abort_snapshot'] == 'synthetic_snapshot'
        if guard_fault == 'resource':
            assert summary['abort_reasons'] == (['cpu_temperature', 'workload_validation_incomplete']
                                                if profile == 'storage' else ['cpu_temperature'])
            fault = summary['fault_evidence']
            assert fault['resource_limits']['cpu_temperature_abort_c'] == 70
            assert fault['resources']['last_result']['cpu_temperature_c'] == 70.125
            assert fault['resources']['sample_available']
            assert fault['resources']['probe_returned_on_fault_poll']
            assert fault['resources']['age_since_result_observed_seconds'] == 0
            assert fault['capture']['sample_available']
            assert not fault['capture']['probe_returned_on_fault_poll']
            assert fault['capture']['age_since_result_observed_seconds'] > 0
            assert fault['capture']['last_result']['recording_session'] == 'synthetic-session'
            events = managers[0].evidence.records
            abort_event = next(event for event in events if event['event'] == 'test_abort')
            assert abort_event['fault_evidence'] == fault
            last_guard = [event for event in events if event['event'] == 'guard'][-1]
            assert last_guard['resources']['cpu_temperature_c'] == 40
        return
    assert managers[0].stops == []
    assert managers[0].outcomes[{'broad': 'broad_combined:completed', 'storage': 'storage_combined:completed'}.get(profile, 'memory_cpu:completed')] == 1
    if profile == 'broad':
        summary = json.loads((config.output / 'summary.json').read_text())
        assert summary['planned_bursts_not_started'] > 0
        assert any(record['event'] == 'planned_burst_not_started' for record in managers[0].evidence.records)


def test_actual_apt_guard_time_counts_inside_absolute_burst_budget(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    def slow_guard(digest):
        clock[0] = 103
        return None, digest
    monkeypatch.setattr(stress, 'actual_guard', slow_guard)
    monkeypatch.setattr(stress, 'apt_child', lambda *a: pytest.fail('apt started after guard exhausted budget'))
    output = tmp_path / 'worker.json'
    stress.load_worker('apt_actual', 5, output, stress.REVIEWED_APT_SHA256, work_deadline=102)
    value = json.loads(output.read_text())
    assert value['result'] == 'skipped'
    assert value['reason'] == 'guard_exceeded_burst_deadline'
    assert value['work_deadline_monotonic'] == 102


def test_broad_profile_isolates_dimensions_then_combines_them():
    expected = [(), ('apt',), ('cpu_1',), ('cpu_2',), ('cpu_4',),
                ('memory_64m',), ('sd_scratch',), ('network',), ('apt', 'broad_combined')]
    for index, loads in enumerate(expected):
        phase, actual, slot, seconds = stress.experiment_plan(index * 100, 0, 900, None, 25, 275, 'broad')
        assert phase == stress.BROAD_PHASES[index]
        assert actual == loads and seconds <= 25
    assert stress.experiment_plan(850, 0, 900, None, 25, 275, 'broad')[1] == ()


def test_quiet_window_clips_bursts_pauses_phase_clock_then_resumes():
    # 900 active seconds plus a 300-second pause; no phase coverage is discarded.
    before = stress.experiment_plan(135, 0, 1200, None, 25, 275, 'broad', (150, 450))
    assert before[0] == 'apt_check' and before[3] == 15
    for now in (150, 200, 449.9):
        assert stress.experiment_plan(now, 0, 1200, None, 25, 275, 'broad', (150, 450))[1] == ()
    resumed = stress.experiment_plan(450, 0, 1200, None, 25, 275, 'broad', (150, 450))
    unpaused = stress.experiment_plan(150, 0, 900, None, 25, 275, 'broad')
    assert resumed == unpaused
    assert stress.experiment_plan(1200, 0, 1200, 1200, 25, 275, 'broad', (150, 450))[1] == ()


@pytest.mark.parametrize('count', [1, 2, 4])
def test_multi_cpu_worker_counts_threads_and_reports_measured_process_cpu(count):
    result = stress.cpu_threads(count, time.monotonic() + .06)
    assert result['result'] == 'completed'
    assert result['hash_threads'] == count and len(result['iterations']) == count
    assert all(value > 0 for value in result['iterations'])
    assert result['threads_pending'] == 0
    assert result['process_user_cpu_seconds'] + result['process_system_cpu_seconds'] > 0
    assert result['average_cpu_cores'] >= 0 and result['elapsed_seconds'] > 0
    assert len(result['thread_cpu_seconds']) == count
    with pytest.raises(ValueError):
        stress.cpu_threads(8, time.monotonic() + 1)


@pytest.mark.parametrize('available,expected', [(200, 64), (140, 28), (119, 0)])
def test_adaptive_memory_never_allocates_above_64_mib_or_reserved_headroom(monkeypatch, available, expected):
    import io
    clock = [0.0]
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(stress.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(stress, 'open', lambda *a: io.StringIO('MemAvailable: %d kB\n' % (available * 1024)), raising=False)
    result = stress.memory_pressure(.02)
    assert result['allocated_bytes'] == expected * stress.MIB
    if expected:
        assert available * stress.MIB - result['allocated_bytes'] >= 112 * stress.MIB
        assert result['touched_passes'] > 0
    else:
        assert result['result'] == 'skipped'


def test_scratch_io_caps_rate_bytes_and_removes_only_owned_file(tmp_path, monkeypatch):
    clock, calls = [0.0], []
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(stress.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    original_open, original_write = stress.os.open, stress.os.write
    def opening(path, flags, *a, **kw):
        calls.append((str(path), flags))
        return original_open(path, flags, *a, **kw)
    def writing(fd, data):
        assert len(data) <= 256 * 1024
        return original_write(fd, data)
    monkeypatch.setattr(stress.os, 'open', opening)
    monkeypatch.setattr(stress.os, 'write', writing)
    sentinel = tmp_path / 'capture-must-stay'
    sentinel.write_text('synthetic')
    result = stress.scratch_io(tmp_path, 25)
    assert result['written_bytes'] == result['read_bytes'] == 32 * stress.MIB
    assert result['written_bytes'] + result['read_bytes'] <= 64 * stress.MIB
    assert result['elapsed_seconds'] >= 16
    assert result['sync_count'] == 8
    assert list(tmp_path.iterdir()) == [sentinel]
    assert calls[1][1] & os.O_EXCL and calls[1][1] & os.O_NOFOLLOW
    assert calls[1][0].startswith('.stress-scratch-')


def test_scratch_refuses_symlink_directory_and_cleans_up_after_io_error(tmp_path, monkeypatch):
    folder = tmp_path / 'own'
    folder.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(folder, target_is_directory=True)
    with pytest.raises(OSError):
        stress.scratch_io(link, time.monotonic() + 1)
    monkeypatch.setattr(stress.os, 'write', lambda *a: (_ for _ in ()).throw(OSError('synthetic')))
    with pytest.raises(OSError):
        stress.scratch_io(folder, time.monotonic() + 1)
    assert list(folder.iterdir()) == []


def test_network_sibling_import_is_explicit_and_endpoint_is_absent_from_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    paths = []
    endpoint = 'http://192.0.2.1:1234'
    loader = SimpleNamespace(exec_module=lambda module: None)
    monkeypatch.setattr(stress.importlib.util, 'spec_from_file_location',
                        lambda name, path: paths.append(str(path)) or SimpleNamespace(loader=loader))
    module = SimpleNamespace(run_client=lambda value, deadline, stopped: dict(completed=True, sent_bytes=1, received_bytes=2))
    monkeypatch.setattr(stress.importlib.util, 'module_from_spec', lambda spec: module)
    result = stress.network_load(endpoint, time.monotonic() + 1)
    assert result['completed'] and paths == [str(SCRIPT.with_name('diagnostics_network.py'))]
    assert endpoint not in json.dumps(result)
    child = SimpleNamespace(pid=999999)
    monkeypatch.setattr(stress.subprocess, 'Popen', lambda *a, **kw: child)
    evidence = FakeEvidence(tmp_path)
    stress.Workloads(evidence, network_endpoint=endpoint).start('network', 1)
    assert endpoint not in json.dumps(evidence.records)


def test_broad_combined_reports_any_component_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(stress, 'memory_pressure', lambda deadline: dict(result='completed', allocated_bytes=8 * stress.MIB))
    monkeypatch.setattr(stress, 'scratch_io', lambda folder, deadline: dict(result='completed', written_bytes=1, read_bytes=1))
    monkeypatch.setattr(stress, 'network_load', lambda endpoint, deadline: dict(result='error', completed=False))
    monkeypatch.setattr(stress, 'cpu_threads', lambda count, deadline: dict(result='completed', hash_threads=count))
    result = stress.broad_combined(tmp_path, 'synthetic-private-endpoint', time.monotonic() + 1)
    assert result['result'] == 'error'
    assert set(result['components']) == {'memory', 'scratch', 'network', 'cpu'}
    assert result['components']['cpu']['hash_threads'] == 4


def test_quiet_window_requires_ordered_timezone_qualified_dates_and_broad_caps_bursts():
    for value in ('2026-11-16T02:45/2026-11-16T05:30',
                  '2026-11-16T05:30Z/2026-11-16T02:45Z'):
        with pytest.raises(ValueError):
            stress.limits(args(profile='broad', quiet_window=value))
    with pytest.raises(ValueError):
        stress.limits(args(profile='broad', burst_seconds=26))
    config = args(profile='broad', quiet_window='2026-11-16T02:45Z/2026-11-16T05:30Z')
    stress.limits(config)
    assert config.quiet_epoch[1] - config.quiet_epoch[0] == 9900


def test_aggressive_cooldown_is_opt_in_and_short_standard_cooldown_stays_refused():
    stress.limits(args(profile='broad', burst_seconds=25, cooldown_seconds=15))
    for config in (args(profile='broad', cooldown_seconds=14), args(cooldown_seconds=15)):
        with pytest.raises(ValueError, match='burst_or_cooldown'):
            stress.limits(config)


def test_warm_snapshot_preloads_once_starts_without_waiting_and_never_duplicates(tmp_path, monkeypatch):
    import threading
    entered, release = threading.Event(), threading.Event()
    calls = []
    def snapshot():
        calls.append('snapshot')
        entered.set()
        release.wait(2)
        return {'synthetic': True}
    monkeypatch.setattr(stress, 'load_snapshot_function', lambda: calls.append('preload') or snapshot)
    monkeypatch.setattr(stress, 'abort_snapshot', lambda evidence: pytest.fail('warm snapshot launched cold duplicate'))
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    try:
        began = time.monotonic()
        prepared.start(began)
        assert time.monotonic() - began < .1
        assert entered.wait(1)
        prepared.start(time.monotonic())
        assert calls == ['preload', 'snapshot']
        release.set()
        assert prepared.probe.done.wait(1)
        evidence = FakeEvidence(tmp_path)
        assert prepared.finish(evidence) == 'preloaded_snapshot'
        event = evidence.records[-1]
        assert event['fault_monotonic'] == began
        assert began <= event['snapshot']['snapshot_started_monotonic'] <= event['snapshot']['snapshot_finished_monotonic']
    finally:
        release.set()


def test_blocked_warm_snapshot_has_deadline_and_no_cold_duplicate(tmp_path, monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(stress, 'load_snapshot_function', lambda: lambda: release.wait(2))
    monkeypatch.setattr(stress, 'abort_snapshot', lambda evidence: pytest.fail('timeout launched duplicate snapshot'))
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    try:
        prepared.start(time.monotonic())
        monkeypatch.setattr(stress.time, 'monotonic', lambda: prepared.fault + 4.1)
        evidence = FakeEvidence(tmp_path)
        assert prepared.finish(evidence) == 'worker_deadline'
        assert evidence.records[-1]['snapshot']['error'] == 'worker_deadline'
    finally:
        release.set()


def test_failed_preload_uses_one_cold_fallback_with_explicit_reason(tmp_path, monkeypatch):
    def unavailable():
        raise FileNotFoundError('synthetic')
    calls = []
    monkeypatch.setattr(stress, 'load_snapshot_function', unavailable)
    monkeypatch.setattr(stress, 'abort_snapshot', lambda evidence: calls.append('cold') or 'cold_result')
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    prepared.start(time.monotonic())
    evidence = FakeEvidence(tmp_path)
    assert prepared.finish(evidence) == 'cold_result' and calls == ['cold']
    assert evidence.records[-1]['preload']['error'] == 'FileNotFoundError'


def test_warm_snapshot_read_failure_retains_timing_and_never_retries(tmp_path, monkeypatch):
    def failed():
        raise OSError('synthetic')
    monkeypatch.setattr(stress, 'load_snapshot_function', lambda: failed)
    monkeypatch.setattr(stress, 'abort_snapshot', lambda evidence: pytest.fail('read error retried snapshot'))
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    prepared.start(time.monotonic())
    assert prepared.probe.done.wait(1)
    evidence = FakeEvidence(tmp_path)
    assert prepared.finish(evidence) == 'snapshot_error'
    result = evidence.records[-1]['snapshot']
    assert result['error'] == 'OSError'
    assert result['snapshot_started_monotonic'] <= result['snapshot_finished_monotonic']


def http_document(runtime):
    value = json.loads((runtime / 'status.json').read_text())
    value['receiver'] = json.loads((runtime / 'receiver.json').read_text())
    return value


def install_http_reply(monkeypatch, raw=None, error=None):
    calls = []
    class Reply:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, limit):
            calls.append(('read', limit))
            return raw[:limit]
    class Opener:
        def open(self, url, timeout):
            calls.append(('open', url, timeout))
            if error:
                raise error
            return Reply()
    def build(*handlers):
        assert handlers[0].proxies == {}
        assert isinstance(handlers[1], stress.NoRedirect)
        return Opener()
    monkeypatch.setattr(stress.urllib.request, 'build_opener', build)
    return calls


def test_http_guard_keeps_original_timestamps_even_when_reply_is_fresh(runtime, monkeypatch):
    calls = install_http_reply(monkeypatch, json.dumps(http_document(runtime)).encode())
    value = stress.guard_sample(runtime, 'synthetic-boot', now=106, status_url=stress.STATUS_URL)
    assert {'status_stale', 'receiver_stale', 'capture_stale', 'committed_capture_stale'} <= set(value['reasons'])
    assert value['status_updated_monotonic'] == 100
    assert calls == [('open', stress.STATUS_URL, 1), ('read', stress.DOCUMENT_LIMIT + 1)]


@pytest.mark.parametrize('url', ['http://localhost:8080/api/status', 'https://127.0.0.1:8080/api/status',
                                  'http://127.0.0.1:8080/api/status?key=synthetic',
                                  'http://user:secret@127.0.0.1:8080/api/status',
                                  'http://192.0.2.1:8080/api/status', 'http://127.0.0.1:8081/api/status'])
def test_status_http_url_is_exactly_allowlisted_before_any_connection(monkeypatch, url):
    monkeypatch.setattr(stress.urllib.request, 'build_opener', lambda *a: pytest.fail('invalid URL connected'))
    with pytest.raises(ValueError, match='exact_loopback'):
        stress.http_status(url)
    with pytest.raises(ValueError, match='exact_loopback'):
        stress.limits(args(status_url=url))


@pytest.mark.parametrize('raw', [b'x' * (stress.DOCUMENT_LIMIT + 1), b'{}', b'[]', b'{',
                               b'{"receiver":null}'])
def test_http_guard_rejects_oversized_malformed_or_missing_receiver(monkeypatch, raw):
    install_http_reply(monkeypatch, raw)
    with pytest.raises(ValueError):
        stress.http_status(stress.STATUS_URL)


def test_http_timeout_is_fail_closed_and_never_falls_back_to_files(runtime, monkeypatch):
    install_http_reply(monkeypatch, error=TimeoutError('synthetic'))
    monkeypatch.setattr(stress, 'bounded_json', lambda *a: pytest.fail('HTTP failure fell back to stale files'))
    with pytest.raises(TimeoutError):
        stress.guard_sample(runtime, 'synthetic-boot', status_url=stress.STATUS_URL)
    assert stress.NoRedirect().redirect_request(None, None, 302, '', {}, 'http://192.0.2.1') is None


def test_http_guard_uses_same_future_identity_and_counter_rules(runtime, monkeypatch):
    document = http_document(runtime)
    document['updated_monotonic'] = 101
    document['receiver']['boot_id'] = 'other'
    document['counters']['accepted_CSW'] = -1
    install_http_reply(monkeypatch, json.dumps(document).encode())
    value = stress.guard_sample(runtime, 'synthetic-boot', now=100, status_url=stress.STATUS_URL)
    assert {'status_timestamp_invalid', 'receiver_boot_changed', 'accepted_CSW_invalid'} <= set(value['reasons'])


def test_cli_uses_explicit_user_lock_and_stop_paths_without_root_directory(tmp_path, monkeypatch):
    lock, stop = tmp_path / 'user-stress.lock', tmp_path / 'user-stress.stop'
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), '--output', str(tmp_path / 'evidence'),
                        '--lock-path', str(lock), '--stop-file', str(stop), '--status-url', stress.STATUS_URL])
    monkeypatch.setattr(stress.signal, 'signal', lambda *a: None)
    seen = []
    monkeypatch.setattr(stress, 'run', lambda config: seen.append(config) or 0)
    assert stress.main() == 0
    assert lock.is_file() and seen[0].lock_path == lock and seen[0].stop_file == stop
    assert seen[0].status_url == stress.STATUS_URL


def test_fault_observation_distinguishes_missing_failed_and_previous_samples():
    missing = stress.fault_observation(None, None, 100, False)
    assert not missing['sample_available'] and missing['last_result'] is None
    assert missing['age_since_result_observed_seconds'] is None
    failed = stress.fault_observation({'error': 'OSError'}, 99, 100, True)
    assert not failed['sample_available'] and failed['last_result']['error'] == 'OSError'
    assert failed['age_since_result_observed_seconds'] == 1
    previous = stress.fault_observation({'accepted_CSW': 42}, 97, 100, False)
    assert previous['sample_available'] and not previous['probe_returned_on_fault_poll']
    assert previous['age_since_result_observed_seconds'] == 3


@pytest.mark.parametrize('age,profile,hard,warning', [
    (4.99, 'storage', False, False), (5, 'storage', False, True),
    (7.999, 'storage', False, True), (8, 'storage', True, False),
    (5, 'standard', True, False), (5, 'broad', True, False),
])
def test_storage_only_durable_policy_keeps_other_failures_hard(age, profile, hard, warning):
    capture = dict(reasons=['committed_capture_stale', 'capture_stale', 'receiver_stale'],
                   committed_capture_age_seconds=age)
    # Ages below 5s never produce the durable-stale reason in a real document.
    if age < 5:
        capture['reasons'].remove('committed_capture_stale')
    reasons, warnings = stress.capture_policy(capture, profile)
    assert ('committed_capture_stale' in reasons) == hard
    assert bool(warnings) == warning
    assert 'capture_stale' in reasons and 'receiver_stale' in reasons
    assert capture['reasons'] != []  # Policy does not mutate the observed document.


def test_storage_profile_plans_separate_dimensions_and_no_heat_or_network():
    duration = 800
    for offset, phase, loads in [(0, 'quiet_control', ()), (200, 'sd_scratch', ('sd_scratch',)),
                                 (400, 'metadata', ('metadata',)),
                                 (600, 'storage_mixed_then_settle', ('storage_combined',))]:
        assert stress.experiment_plan(offset, 0, duration, None, 25, 15, 'storage')[:2] == (phase, loads)
        assert stress.phase_dimensions(phase)['cpu_hash_threads'] == 0
        assert not stress.phase_dimensions(phase)['network_fixture']
    assert stress.experiment_plan(625, 0, duration, None, 25, 15, 'storage')[1] == ()
    assert stress.experiment_plan(700, 0, duration, None, 25, 15, 'storage')[1] == ()
    assert stress.experiment_plan(224, 0, duration, None, 25, 15, 'storage')[3] == 1
    stress.limits(args(profile='storage', burst_seconds=25, cooldown_seconds=15))
    for config in (args(profile='storage', burst_seconds=26),
                   args(profile='storage', actual_daily=True, actual_daily_sha256=stress.REVIEWED_APT_SHA256),
                   args(profile='storage', network_endpoint='http://example.invalid')):
        with pytest.raises(ValueError):
            stress.limits(config)


@pytest.mark.parametrize('outcomes', [{}, {'sd_scratch:completed': 1},
    {'sd_scratch:completed': 1, 'metadata:completed': 1, 'storage_combined:completed': 0},
    {'sd_scratch:completed': 1, 'metadata:completed': 1, 'storage_combined:completed': True},
    {'sd_scratch:completed': 1, 'metadata:completed': 1, 'storage_combined:completed': 1,
     'metadata:skipped': 1}])
def test_storage_profile_cannot_pass_without_completed_work_in_every_stage(outcomes):
    assert stress.workload_incomplete(outcomes, profile='storage')


def test_storage_profile_coverage_accepts_all_three_completed_workers():
    assert not stress.workload_incomplete({kind + ':completed': 1 for kind in
        ('sd_scratch', 'metadata', 'storage_combined')}, profile='storage')


def test_metadata_worker_is_rate_size_sync_and_namespace_bounded(tmp_path, monkeypatch):
    clock, syncs, writes, replacements = [0.0], [], [], []
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(stress.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    real_write, real_replace = os.write, os.replace
    monkeypatch.setattr(stress.os, 'fsync', lambda fd: syncs.append(fd))
    def write(fd, payload):
        writes.append(len(payload))
        return real_write(fd, payload)
    def replace(*a, **kw):
        replacements.append(a)
        return real_replace(*a, **kw)
    monkeypatch.setattr(stress.os, 'write', write)
    monkeypatch.setattr(stress.os, 'replace', replace)
    sentinel = tmp_path / 'capture'
    sentinel.write_text('synthetic')
    result = stress.metadata_io(tmp_path, 100)
    assert result['operations'] == 100
    assert result['written_bytes'] == 409600
    assert result['elapsed_seconds'] >= 25
    assert result['sync_count'] == len(syncs) == 200
    assert writes == [4096] * 100
    assert replacements == [('pending', 'state.json')] * 100
    assert list(tmp_path.iterdir()) == [sentinel]


def test_metadata_deadline_stop_symlink_and_error_cleanup(tmp_path, monkeypatch):
    folder = tmp_path / 'own'
    folder.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(folder, target_is_directory=True)
    with pytest.raises(OSError):
        stress.metadata_io(link, time.monotonic() + 1)
    result = stress.metadata_io(folder, time.monotonic() - 1)
    assert result['result'] == 'skipped' and not list(folder.iterdir())
    monkeypatch.setattr(stress.os, 'fsync', lambda fd: (_ for _ in ()).throw(OSError('synthetic')))
    with pytest.raises(OSError):
        stress.metadata_io(folder, time.monotonic() + 1)
    assert not list(folder.iterdir())
    monkeypatch.setattr(stress, 'STOP', True)
    assert stress.metadata_io(folder, time.monotonic() + 1)['result'] == 'skipped'
    assert not list(folder.iterdir())


def test_storage_mixed_worker_cannot_hide_component_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(stress, 'scratch_io', lambda *a: dict(result='skipped'))
    monkeypatch.setattr(stress, 'metadata_io', lambda *a: dict(result='completed', operations=1))
    assert stress.storage_combined(tmp_path, time.monotonic() + 1)['result'] == 'error'


def test_warning_snapshot_poll_never_waits_and_preserves_early_result(tmp_path, monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(stress, 'load_snapshot_function', lambda: lambda: release.wait(2) or {'synthetic': True})
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    evidence = FakeEvidence(tmp_path)
    try:
        began = time.monotonic()
        prepared.start(began)
        assert prepared.poll_warning(evidence, began) is None
        assert time.monotonic() - began < .1
        release.set()
        assert prepared.probe.done.wait(1)
        assert prepared.poll_warning(evidence, time.monotonic()) == 'preloaded_snapshot'
        assert evidence.records[-1]['event'] == 'warning_snapshot'
        assert evidence.records[-1]['fault_monotonic'] == began
    finally:
        release.set()


def test_warning_snapshot_timeout_does_not_wait_or_start_cold_work(tmp_path, monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(stress, 'load_snapshot_function', lambda: lambda: release.wait(2))
    monkeypatch.setattr(stress, 'abort_snapshot', lambda *a: pytest.fail('warning launched blocking cold fallback'))
    prepared = stress.PreparedSnapshot(time.monotonic())
    assert prepared.prepare.done.wait(1)
    evidence = FakeEvidence(tmp_path)
    try:
        began = time.monotonic()
        prepared.start(began)
        assert prepared.poll_warning(evidence, began + 4) == 'worker_deadline'
        assert time.monotonic() - began < .1
        assert evidence.records[-1]['snapshot']['error'] == 'worker_deadline'
    finally:
        release.set()


def test_metadata_slow_sync_never_causes_catchup_bursts(tmp_path, monkeypatch):
    clock, write_times = [0.0], []
    monkeypatch.setattr(stress.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(stress.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(stress.os, 'fsync', lambda fd: clock.__setitem__(0, clock[0] + 1))
    real_write = os.write
    def write(fd, payload):
        write_times.append(clock[0])
        return real_write(fd, payload)
    monkeypatch.setattr(stress.os, 'write', write)
    result = stress.metadata_io(tmp_path, 6)
    assert result['operations'] > 0
    assert all(b - a >= 2.25 for a, b in zip(write_times, write_times[1:]))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('ceiling', [8, 15, 20, 25])
def test_explicit_durable_ceiling_is_storage_only_and_recorded(ceiling):
    config = args(profile='storage', durable_stop_seconds=ceiling)
    stress.limits(config)
    assert config.durable_stop_seconds == ceiling
    for profile in ('standard', 'broad'):
        with pytest.raises(ValueError, match='requires_storage'):
            stress.limits(args(profile=profile, durable_stop_seconds=ceiling))


@pytest.mark.parametrize('ceiling', [7.99, 25.01, float('inf'), float('nan'), True])
def test_durable_ceiling_refuses_out_of_bounds_or_invalid_values(ceiling):
    with pytest.raises(ValueError, match='durable_stop'):
        stress.limits(args(profile='storage', durable_stop_seconds=ceiling))


def test_25_second_durable_policy_still_stops_capture_or_heartbeat_at_five():
    capture = dict(reasons=['committed_capture_stale', 'capture_stale', 'status_stale', 'receiver_stale'],
                   committed_capture_age_seconds=24.9)
    reasons, warnings = stress.capture_policy(capture, 'storage', 25)
    assert reasons == ['capture_stale', 'status_stale', 'receiver_stale']
    assert warnings == ['committed_capture_stale']
    capture['committed_capture_age_seconds'] = 25
    assert 'committed_capture_stale' in stress.capture_policy(capture, 'storage', 25)[0]
    capture['committed_capture_age_seconds'] = 1
    capture['reasons'] = []
    assert stress.capture_policy(capture, 'storage', 25) == ([], [])


def test_durable_milestones_are_bounded_across_repeated_excursions(tmp_path, monkeypatch):
    calls = []
    class Snapshot:
        def __init__(self, now):
            pass
        def start(self, now):
            calls.append(self.milestone_seconds)
        def poll_warning(self, evidence, now, final=False):
            return 'synthetic_snapshot'
    monkeypatch.setattr(stress, 'PreparedSnapshot', Snapshot)
    snapshots = stress.DurableWarningSnapshots(0, 25)
    evidence = FakeEvidence(tmp_path)
    for age in (5, 5.9, 1, 8, 1, 20, 21, 24.9, 1, 24.9):
        snapshots.observe(age, 100 + age, evidence)
        snapshots.poll(evidence, 100 + age)
    assert calls == [5, 8, 15, 20]
    assert set(snapshots.results) == {'5', '8', '15', '20'}
    assert len(evidence.records) == 4
    assert [event['durable_age_milestone_seconds'] for event in evidence.records] == calls
