#!/usr/bin/env python3
"""Finite isolated acquisition watchdog trial; never opens a UART or controls production.

Run the controller unprivileged from a clean, merged Git checkout. Two unique
user services use the normal Acquisition/demo reader on owned tmpfs. GPS/UTC
health is explicitly simplified synthetic metadata, not real GPS qualification.
Only the main consumer's existing notify_watchdog() sends watchdog heartbeats.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid

SCRIPT = Path(__file__).resolve()
REPOSITORY = SCRIPT.parents[2]
CASES = (25, 28)
CASE_SECONDS = 65
PROPERTIES = ('MainPID', 'ActiveState', 'SubState', 'Result', 'ExecMainCode', 'ExecMainStatus',
              'WatchdogUSec', 'WatchdogTimestampMonotonic', 'NotifyAccess', 'Restart', 'NRestarts')
LOSS = ('pps_missing', 'swing_missing', 'receiver_queue_drops', 'storage_lost_CPS', 'storage_lost_CSW')


def command(args, timeout=2):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            stdin=subprocess.DEVNULL, check=True)
    return result.stdout


def verify_checkout(revision):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('expected revision must be a full merged Git commit')
    if command(['git', '-C', str(REPOSITORY), 'rev-parse', 'HEAD']).strip() != revision:
        raise ValueError('checkout revision differs from expected revision')
    if command(['git', '-C', str(REPOSITORY), 'status', '--porcelain', '--untracked-files=no']).strip():
        raise ValueError('tracked checkout changes present')
    command(['git', '-C', str(REPOSITORY), 'merge-base', '--is-ancestor', revision, 'origin/main'])
    return {str(path.relative_to(REPOSITORY)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in [SCRIPT, REPOSITORY/'Raspberry.Pi/deploy/diagnostics_stress.py',
                         *[REPOSITORY/'Raspberry.Pi/pendulum_pi'/name for name in
                           ('service.py', 'transport.py', 'recording.py', 'protocol.py',
                            'acquisition_diagnostics.py', 'common.py', 'config.py')]]}


def owned_tmpfs(path, mountinfo=Path('/proc/self/mountinfo')):
    path = Path(path)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ValueError('temporary root must be an owned real directory')
    path = path.resolve()
    mounts = []
    for line in mountinfo.read_text().splitlines():
        left, separator, right = line.partition(' - ')
        fields = left.split()
        if separator and len(fields) > 4:
            mount = Path(fields[4].replace('\\040', ' ').replace('\\134', '\\'))
            if path == mount or mount in path.parents:
                mounts.append((len(mount.parts), right.split()[0]))
    if not mounts or max(mounts)[1] != 'tmpfs':
        raise ValueError('shadow runtime and recordings require tmpfs')
    if shutil.disk_usage(path).free < 16 * 1024**2:
        raise ValueError('tmpfs reserve below 16 MiB')
    return path


def read_document(path):
    try:
        with path.open('rb') as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            return {'error': 'document_limit'}
        result = json.loads(raw)
        return result if isinstance(result, dict) else {'error': 'document_type'}
    except (OSError, ValueError) as exc:
        return {'error': type(exc).__name__}


def load_stress():
    spec = importlib.util.spec_from_file_location('shadow_guard_helpers', SCRIPT.with_name('diagnostics_stress.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unit_command(unit, python, case, duration, revision):
    if not re.fullmatch(r'pendulum-shadow-watchdog-[0-9a-f]{12}-(25|28)s.service', unit):
        raise ValueError('invalid owned shadow unit name')
    return ['systemd-run', '--user', '--unit=' + unit, '--quiet',
            '--property=Type=simple', '--property=WatchdogSec=30s', '--property=NotifyAccess=main',
            '--property=Restart=no', '--property=RemainAfterExit=yes', '--property=RuntimeMaxSec=75s', '--property=TimeoutStopSec=2s',
            '--property=KillMode=control-group', '--property=LimitCORE=0', '--property=CPUQuota=25%',
            '--property=MemoryMax=96M', '--property=MemorySwapMax=0', '--property=TasksMax=16',
            '--property=NoNewPrivileges=yes', '--property=UMask=0077',
            '--setenv=PYTHONDONTWRITEBYTECODE=1', '--setenv=PYTHONUNBUFFERED=1',
            str(Path(python).absolute()), str(SCRIPT), 'worker', '--case', str(case),
            '--seconds', str(duration), '--revision', revision]


def unit_state(unit):
    started = time.monotonic()
    output = command(['systemctl', '--user', 'show', unit, '--property=' + ','.join(PROPERTIES)], timeout=1)
    return dict(dict(line.split('=', 1) for line in output.splitlines() if '=' in line),
                query_started_monotonic=started, query_completed_monotonic=time.monotonic())


def stop_shadow(unit):
    # Only internally generated names are accepted; no production unit argument exists.
    if not re.fullmatch(r'pendulum-shadow-watchdog-[0-9a-f]{12}-(25|28)s.service', unit):
        raise ValueError('invalid owned shadow unit name')
    command(['systemctl', '--user', 'stop', '--no-block', unit])


class SyntheticHealth:
    def start(self): pass
    def close(self): pass
    def snapshot(self):
        return dict(status='synthetic', simulated=True, gps_valid=None,
                    scope='simplified metadata; no gpsd, chrony, GPS or UART access')


def wait_in_sync(stage, seconds, record):
    """One consumer only; no helper heartbeat, retry, reconnect or capture injection."""
    with stage.operation('shadow_injected_sync_wait'):
        started = time.monotonic()
        record('wait_started', started_monotonic=started, requested_seconds=seconds)
        time.sleep(seconds)
        ended = time.monotonic()
        record('wait_finished', started_monotonic=started, ended_monotonic=ended,
               actual_wait_seconds=ended - started, requested_seconds=seconds)


def worker(case, seconds, revision):
    # Full Git/hash verification runs in the controller before systemd starts
    # its watchdog. This worker only reads its small ownership/revision marker.
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('invalid expected revision')
    case = Path(case)
    if seconds not in CASES or case.name != str(seconds) + 's':
        raise ValueError('only the bounded 25s and 28s cases are supported')
    root = owned_tmpfs(case.parent)
    if not root.name.startswith('pendulum-shadow-watchdog-') or case.is_symlink() or case.resolve().parent != root:
        raise ValueError('invalid isolated case directory')
    owner = read_document(root/'owner.json')
    if owner.get('uid') != os.getuid() or owner.get('revision') != revision:
        raise ValueError('shadow ownership marker differs')
    if not os.environ.get('NOTIFY_SOCKET') or os.environ.get('WATCHDOG_USEC') != '30000000':
        raise ValueError('worker requires its real 30-second systemd watchdog')
    if int(os.environ.get('WATCHDOG_PID', str(os.getpid()))) != os.getpid():
        raise ValueError('worker is not watchdog main PID')
    sys.path.insert(0, str(REPOSITORY/'Raspberry.Pi'))
    from pendulum_pi.common import atomic_json
    from pendulum_pi.config import Settings
    from pendulum_pi.service import Acquisition
    from pendulum_pi.transport import Reader
    settings = Settings(data_dir=case/'data', runtime_dir=case/'runtime', min_free_mb=0,
                        storage_budget_mb=8, flush_seconds=1, queue_capacity=128,
                        sensors_enabled=False, oled_enabled=False, serial_port='/dev/null')
    app = Acquisition(settings, reader=Reader(settings, source='demo'))
    app.gps_health = SyntheticHealth()
    app.time_health = SyntheticHealth()
    events = []
    def record(event, **values):
        events.append(dict(event=event, monotonic=time.monotonic(), **values))
        atomic_json(case/'wait.json', dict(events=events))
    original_sync = app.recorder.sync
    injected = False
    released = threading.Event()
    def sync_with_wait():
        nonlocal injected
        if not injected and app.counters['accepted_CPS'] >= 5:
            injected = True
            wait_in_sync(app.recorder.diagnostic_stage, seconds, record)
            released.set()
        return original_sync()
    app.recorder.sync = sync_with_wait
    def finish():
        deadline = time.monotonic() + CASE_SECONDS
        while not app.stop.wait(.1):
            if time.monotonic() >= deadline:
                record('worker_deadline')
                app.stop.set()
                return
            if released.is_set() and time.monotonic() - events[-1]['monotonic'] >= 3 and app.reader.events.empty():
                committed = app.recorder.committed_capture
                if committed and committed['monotonic'] > events[-1]['ended_monotonic']:
                    record('catchup_finished')
                    app.stop.set()
    # The helper can stop this fixture; it never calls notify_watchdog().
    threading.Thread(target=finish, name='shadow-finish', daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: app.stop.set())
    app.run()
    logging = app.recorder.snapshot()
    validation = validate_frontier(app.recorder.path, logging)
    atomic_json(case/'worker-result.json', dict(injected=injected, events=events,
        synthetic=True, gps_utc_metadata='simplified synthetic only', source='demo',
        counters=app.counters, transport=app.reader.snapshot(), logging=logging, frontier_validation=validation))


def validate_frontier(segment, logging):
    committed = logging.get('committed_capture')
    manifest = read_document(segment/'manifest.json')
    def last_line(path):
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 16384))
            return stream.read(16384).splitlines()[-1]
    try:
        analysis = json.loads(last_line(segment/'ANALYSIS.jsonl'))
        derived = dict(tag=analysis['tag'], seq=analysis['values']['seq'],
                       monotonic=analysis['mono'], epoch=analysis['epoch'])
        canonical = 'PCPS.CSV' if analysis['tag'] == 'CPS' else 'PCSW.CSV'
        with (segment/canonical).open(newline='') as stream:
            header = next(csv.reader(stream))
        canonical_seq = int(next(csv.reader([last_line(segment/canonical).decode()]))[header.index('seq')])
        sizes_match = all((segment/name).stat().st_size == size
                          for name, size in manifest.get('committed_bytes', {}).items())
        return dict(verified=committed is not None and derived == committed == manifest.get('committed_capture')
                    and canonical_seq == derived['seq'] and sizes_match,
                    derived=derived, manifest_committed=manifest.get('committed_capture'),
                    canonical_seq=canonical_seq, committed_sizes_match=sizes_match)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        return dict(verified=False, error=type(exc).__name__)


def shadow_sample(case):
    runtime = case/'runtime'
    session = read_document(case/'data/last_session.json').get('session', '')
    manifest = read_document(case/'data'/session/'segment-000001/manifest.json') if re.fullmatch(r'[0-9]{8}T[0-9]{6}-[0-9a-f]{12}', session) else {}
    return dict(manifest=manifest, status=read_document(runtime/'status.json'), receiver=read_document(runtime/'receiver.json'),
                diagnostics=read_document(runtime/'acquisition-diagnostics.json'), wait=read_document(case/'wait.json'),
                worker=read_document(case/'worker-result.json'))


def wait_window(sample, service, now):
    """Only compare invariants well inside a bracketed, not-yet-finished wait.

    The independent stage document can lag release by one publication interval.
    Treat boundary/stale-stage samples as unknown, never as evidence that a
    helper sent a heartbeat during the injected wait.
    """
    waiting = sample.get('diagnostics', {}).get('stages', {}).get('recorder', {}).get('operation') == 'shadow_injected_sync_wait'
    if not waiting:
        return 'outside_wait'
    events = sample.get('wait', {}).get('events', [])
    start = next((event for event in events if event.get('event') == 'wait_started'), None)
    finished = any(event.get('event') == 'wait_finished' for event in events)
    if not start or finished:
        return 'boundary_or_stale_stage_unknown'
    began = start['started_monotonic']
    safe_end = began + start['requested_seconds'] - .2
    query_start = service.get('query_started_monotonic')
    query_end = service.get('query_completed_monotonic')
    if (not isinstance(query_start, (int, float)) or not isinstance(query_end, (int, float))
            or query_start < began + .2 or not query_start <= query_end <= now < safe_end):
        return 'boundary_or_stale_stage_unknown'
    return 'confirmed_wait'


def assess_case(samples, final, service):
    events = final.get('events', [])
    wait = next((item for item in events if item.get('event') == 'wait_finished'), {})
    reasons = []
    if not final.get('injected') or not wait:
        reasons.append('injection_incomplete')
    elif not wait['requested_seconds'] <= wait['actual_wait_seconds'] < wait['requested_seconds'] + 1:
        reasons.append('wait_timing_outside_one_second_tolerance')
    if not any(item.get('event') == 'catchup_finished' for item in events):
        reasons.append('catchup_incomplete')
    if service.get('Result') != 'success' or service.get('ExecMainStatus') != '0':
        reasons.append('shadow_service_failure')
    if service.get('NRestarts') != '0':
        reasons.append('unexpected_restart')
    counters = final.get('counters', {})
    if any(counters.get(key) != 0 for key in LOSS):
        reasons.append('capture_loss_or_missing_counters')
    if final.get('transport', {}).get('dropped_events') != 0:
        reasons.append('receiver_loss_or_missing_counter')
    if not samples.get('stack_during_wait'):
        reasons.append('wait_stack_not_observed')
    if not samples.get('watchdog_timestamp_available'):
        reasons.append('actual_watchdog_timestamp_missing')
    if wait and samples.get('maximum_watchdog_age_during_wait_seconds', 0) < wait.get('requested_seconds', 0) - 2:
        reasons.append('near_deadline_watchdog_evidence_missing')
    if not samples.get('heartbeat_constant_during_wait') or samples.get('heartbeat_advanced_during_wait'):
        reasons.append('heartbeat_wait_evidence_missing_or_advanced')
    if not final.get('frontier_validation', {}).get('verified'):
        reasons.append('final_committed_frontier_verification_failed')
    if not samples.get('durable_frontier_frozen_during_wait'):
        reasons.append('durable_frontier_wait_evidence_missing')
    if not samples.get('incoming_bytes_grew_during_wait'):
        reasons.append('incoming_bytes_wait_evidence_missing')
    if final.get('transport', {}).get('queued') != 0:
        reasons.append('backlog_not_drained')
    committed = final.get('logging', {}).get('committed_capture') or {}
    if wait and committed.get('monotonic', 0) <= wait.get('ended_monotonic', 0):
        reasons.append('durable_frontier_did_not_catch_up')
    if samples.get('peak_queue', 0) < 10:
        reasons.append('backlog_not_observed')
    return dict(passed=not reasons, reasons=reasons, wait=wait, observations=samples,
                final=final, final_service=service,
                qualification='tmpfs synthetic demo input; not SD latency, actual GPS, UART or production qualification')


def archive_root(root, output):
    members = [path for path in root.rglob('*') if path.is_file() and not path.is_symlink()]
    if any(path.is_symlink() for path in root.rglob('*')) or sum(path.stat().st_size for path in members) > 16 * 1024**2:
        raise ValueError('shadow archive exceeds regular-file/16-MiB bound')
    with tarfile.open(output/'isolated-shadow-evidence.tar.gz', 'w:gz') as archive:
        for path in sorted(members):
            archive.add(path, arcname=path.relative_to(root), recursive=False)


def controller(output, revision, python, tmp_parent):
    if sys.platform != 'linux' or os.getuid() == 0:
        raise ValueError('run controller as an unprivileged Linux user')
    source_hashes = verify_checkout(revision)
    output = Path(output).resolve()
    destination = REPOSITORY/'workbench/investigations/pi-controls-20261116'
    if not output.is_relative_to(destination) or output == destination:
        raise ValueError('output must be a new directory beneath workbench/investigations/pi-controls-20261116')
    parent = owned_tmpfs(tmp_parent)
    stress = load_stress()
    evidence = stress.Evidence(output, limit=8 * 1024**2)
    root = Path(tempfile.mkdtemp(prefix='pendulum-shadow-watchdog-', dir=parent))
    from_marker = dict(uid=os.getuid(), revision=revision, controller_pid=os.getpid(), run_id=evidence.run_id)
    (root/'owner.json').write_text(json.dumps(from_marker))
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    guard = stress.Probe(lambda: dict(capture=stress.guard_sample(Path('/run/pendulum'), boot,
                                        status_url='http://127.0.0.1:8080/api/status'),
                                     resources=stress.resources(output)))
    previous = None
    results = []
    active = None
    abort = []
    next_guard = 0
    def guard_tick():
        nonlocal previous, next_guard
        now = time.monotonic()
        result = guard.poll()
        if result is not None:
            evidence.write('production_guard', result=result)
            reasons = ['production_guard_error'] if result.get('error') else (
                result['capture']['reasons'] + stress.resource_reasons(result['resources']))
            if previous is not None and not result.get('error'):
                reasons += stress.continuity(previous, result['capture'])
            if reasons:
                raise RuntimeError(','.join(reasons))
            previous = result['capture']
        if guard.thread is not None and now - guard.started >= 3:
            raise RuntimeError('production_guard_deadline')
        if now >= next_guard and guard.thread is None:
            guard.start(now)
            next_guard = now + 1
        evidence.check()
    try:
        evidence.write('plan', revision=revision, hashes=source_hashes, temporary_root=str(root),
                       cases=list(CASES), watchdog_seconds=30, simplified_gps_utc=True,
                       scope='isolated synthetic acquisition; production read-only guards')
        # Require a healthy completed production observation before any shadow starts.
        deadline = time.monotonic() + 4
        while previous is None:
            guard_tick()
            if time.monotonic() >= deadline:
                raise RuntimeError('production_guard_preflight_deadline')
            time.sleep(.05)
        for seconds in CASES:
            case = root/(str(seconds)+'s')
            case.mkdir(mode=0o700)
            active = 'pendulum-shadow-watchdog-' + uuid.uuid4().hex[:12] + '-' + str(seconds) + 's.service'
            command(unit_command(active, python, case, seconds, revision))
            probe = stress.Probe(lambda unit=active: unit_state(unit))
            deadline = time.monotonic() + CASE_SECONDS + 5
            state = {}
            observations = dict(peak_queue=0, stack_during_wait=False, heartbeat_constant_during_wait=False,
                                heartbeat_advanced_during_wait=False, durable_frontier_frozen_during_wait=False,
                                incoming_bytes_grew_during_wait=False, watchdog_timestamp_available=False,
                                maximum_watchdog_age_during_wait_seconds=0, boundary_unknown_samples=0)
            wait_heartbeat = wait_frontier = wait_bytes = None
            next_service = 0
            stack_cursor = None
            while time.monotonic() < deadline:
                guard_tick()
                sampled = probe.poll()
                if sampled is not None:
                    state = sampled
                    if state.get('error'):
                        raise RuntimeError('shadow_service_query_error')
                    if state.get('WatchdogUSec') != '30s' or state.get('NotifyAccess') != 'main' or state.get('Restart') != 'no':
                        raise RuntimeError('shadow_watchdog_configuration_differs')
                    sample = shadow_sample(case)
                    transport = sample['receiver'].get('transport', {})
                    observations['peak_queue'] = max(observations['peak_queue'], transport.get('queued', 0))
                    window = wait_window(sample, state, time.monotonic())
                    sample['wait_comparison_window'] = window
                    waiting = window == 'confirmed_wait'
                    if window == 'boundary_or_stale_stage_unknown':
                        observations['boundary_unknown_samples'] += 1
                    heartbeat = state.get('WatchdogTimestampMonotonic')
                    if waiting:
                        if heartbeat and heartbeat.isdigit() and int(heartbeat) > 0:
                            age = time.monotonic() - int(heartbeat) / 1_000_000
                            if 0 <= age <= CASE_SECONDS:
                                observations['watchdog_timestamp_available'] = True
                                observations['maximum_watchdog_age_during_wait_seconds'] = max(
                                    observations['maximum_watchdog_age_during_wait_seconds'], age)
                        frontier = sample['manifest'].get('committed_capture')
                        received = transport.get('received_bytes')
                        if wait_heartbeat is not None:
                            observations['heartbeat_constant_during_wait'] |= heartbeat == wait_heartbeat
                            observations['heartbeat_advanced_during_wait'] |= heartbeat != wait_heartbeat
                            observations['durable_frontier_frozen_during_wait'] = frontier is not None and frontier == wait_frontier
                            observations['incoming_bytes_grew_during_wait'] |= isinstance(received, int) and received > (wait_bytes or 0)
                        else:
                            wait_heartbeat, wait_frontier, wait_bytes = heartbeat, frontier, received
                            observations['committed_frontier_before_wait'] = frontier
                    stacks = sample['diagnostics'].get('python_stacks', [])
                    for stack in stacks:
                        if stack.get('stages', {}).get('recorder', {}).get('operation') == 'shadow_injected_sync_wait':
                            observations['stack_during_wait'] |= any(frame.get('function') == 'wait_in_sync'
                                for thread in stack.get('threads', []) for frame in thread.get('frames', []))
                    if stacks:
                        marker = stacks[-1].get('observed_monotonic')
                        sample['diagnostics']['python_stacks'] = stacks[-1:] if marker != stack_cursor else []
                        stack_cursor = marker
                    evidence.write('shadow_sample', unit=active, service=state, sample=sample)
                    if state.get('ActiveState') in ('inactive', 'failed') or (state.get('SubState') == 'exited' and state.get('MainPID') == '0'):
                        break
                if probe.thread is not None and time.monotonic() - probe.started >= 3:
                    raise RuntimeError('shadow_service_query_deadline')
                if probe.thread is None and time.monotonic() >= next_service:
                    probe.start(time.monotonic())
                    next_service = time.monotonic() + 1
                time.sleep(.1)
            else:
                raise RuntimeError('shadow_case_deadline')
            result = assess_case(observations, read_document(case/'worker-result.json'), state)
            results.append(result)
            evidence.write('case_result', seconds=seconds, result=result)
            stop_shadow(active)
            active = None
            if not result['passed']:
                raise RuntimeError('shadow_case_failed')
    except Exception as exc:
        abort = [str(exc)[:512]]
        evidence.write('aborted', reasons=abort)
    finally:
        if active:
            try:
                stop_shadow(active)
            except Exception as exc:
                abort.append('shadow_stop_error:' + type(exc).__name__)
        # RuntimeMaxSec/TimeoutStopSec independently bound a vanished controller.
        stopped = active is None
        cleanup_deadline = time.monotonic() + 6
        while not stopped and time.monotonic() < cleanup_deadline:
            try:
                state = unit_state(active)
                stopped = state.get('MainPID') == '0'
            except Exception:
                # A collected transient service has no process left to query.
                try:
                    stopped = command(['systemctl', '--user', 'show', active, '--property=LoadState']).strip() == 'LoadState=not-found'
                except Exception:
                    stopped = False
            try:
                guard_tick()
            except Exception as exc:
                if not abort:
                    abort.append(str(exc)[:512])
            if not stopped:
                time.sleep(.1)
        if not stopped:
            abort.append('shadow_stop_unverified_tmpfs_retained')
        try:
            archive_root(root, output)
        except Exception as exc:
            abort.append('archive_error:' + type(exc).__name__)
        if stopped:
            shutil.rmtree(root)
        if not evidence.close():
            abort.append('evidence_writer_incomplete')
        summary = dict(passed=not abort and len(results) == len(CASES), abort_reasons=abort,
                       results=results, revision=revision, source_hashes=source_hashes,
                       synthetic=True, temporary_memory_removed=not root.exists(),
                       temporary_root=str(root) if root.exists() else None,
                       production_controls='read-only guards; only unique shadow units are stopped')
        stress.atomic_json(output/'summary.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    run = commands.add_parser('run')
    run.add_argument('--output', required=True)
    run.add_argument('--revision', required=True)
    run.add_argument('--python', default=sys.executable)
    run.add_argument('--tmp-parent', default=os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid())))
    child = commands.add_parser('worker')
    child.add_argument('--case', required=True)
    child.add_argument('--seconds', type=int, choices=CASES, required=True)
    child.add_argument('--revision', required=True)
    args = parser.parse_args()
    if args.mode == 'worker':
        worker(args.case, args.seconds, args.revision)
        return 0
    result = controller(args.output, args.revision, args.python, args.tmp_parent)
    print(json.dumps(dict(passed=result['passed'], abort_reasons=result['abort_reasons'])))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
