#!/usr/bin/env python3
"""Finite native-Pi load experiment; never controls acquisition or installs packages."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import queue
from pathlib import Path
import re
import resource
import signal
import selectors
import subprocess
import sys
import threading
import time
import uuid
import urllib.request

MIB = 1024 * 1024
LOG_LIMIT = 32 * MIB
RESULT_GRACE_SECONDS = 5
DOCUMENT_LIMIT = 256 * 1024
STATUS_URL = 'http://127.0.0.1:8080/api/status'
RESOURCE_LIMITS = dict(available_memory_min_bytes=96 * MIB, cpu_temperature_abort_c=70,
                       free_space_min_bytes=1024 * MIB)
PHASES = ('quiet_control', 'apt_check', 'apt_cache_walk', 'apt_cpu',
          'apt_cache_memory_cpu', 'combined_then_settle')
BROAD_PHASES = ('quiet_control', 'apt_check', 'cpu_1', 'cpu_2', 'cpu_4',
                'memory_64m', 'sd_scratch', 'network', 'broad_mixed_then_settle')
STORAGE_PHASES = ('quiet_control', 'sd_scratch', 'metadata', 'storage_mixed_then_settle')
STORAGE_LOADS = ((), ('sd_scratch',), ('metadata',), ('storage_combined',))
BROAD_LOADS = ((), ('apt',), ('cpu_1',), ('cpu_2',), ('cpu_4',),
               ('memory_64m',), ('sd_scratch',), ('network',), ('apt', 'broad_combined'))
SIMULATED_CHECK = ('apt-get', '--simulate', '-o', 'Debug::NoLocking=1',
                   '-o', 'Dir::Cache::pkgcache=', '-o', 'Dir::Cache::srcpkgcache=',
                   '-qq', 'check')
CACHE_FILES = ('/var/cache/apt/pkgcache.bin', '/var/cache/apt/srcpkgcache.bin')
APT_SCRIPT = Path('/usr/lib/apt/apt.systemd.daily')
REVIEWED_APT_SHA256 = '4949c220a844071ee4709115aadfc00684578d5c7dda9c1b5a5c65a75de9d50f'
# No shell evaluation: apt-config shell is parsed against these exact names/values.
PERIODIC = ('Enable', 'Update-Package-Lists', 'Download-Upgradeable-Packages',
            'Unattended-Upgrade', 'AutocleanInterval', 'CleanInterval',
            'BackupArchiveInterval', 'Verbose', 'RandomSleep', 'MaxAge', 'MinAge',
            'MaxSize')
LOSS_COUNTERS = ('pps_missing', 'swing_missing', 'receiver_queue_drops',
                 'storage_lost_CPS', 'storage_lost_CSW', 'unrecorded')
ARCHIVES = ('MaxAge', 'MinAge', 'MaxSize')
# Byte-reviewed inactive installation hooks: zero-periodic apt-get check never calls dpkg.
INACTIVE_DPKG_HOOK_LINES = frozenset((
    '65f110eec4a53e5925ce9690da650b98a95e094b8b42c4a2ab7bee48d66c54b4',
    '267e99d7456833ccfee68ce906c5a08dd0e729f412359dcac801d410e10596ea',
    'c26026540343e92294dd012ae819f6d7016f347ecbe1bf7e66abc77cbc96f14c',
))
STOP = False


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def bounded_json(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(DOCUMENT_LIMIT + 1)
    if len(raw) > DOCUMENT_LIMIT:
        raise ValueError('document_too_large')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('document_not_object')
    return value


def short_text(value):
    return value[:128] if isinstance(value, str) else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, newurl):
        return None


def http_status(url):
    if url != STATUS_URL:
        raise ValueError('status_url_must_be_exact_loopback_endpoint')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=1) as response:
        raw = response.read(DOCUMENT_LIMIT + 1)
    if len(raw) > DOCUMENT_LIMIT:
        raise ValueError('document_too_large')
    document = json.loads(raw)
    if not isinstance(document, dict) or not isinstance(document.get('receiver'), dict):
        raise ValueError('status_or_receiver_not_object')
    return document


def guard_sample(runtime, boot, now=None, status_url=None):
    """Select original capture identity/health; HTTP receipt never refreshes age."""
    status = http_status(status_url) if status_url else bounded_json(runtime / 'status.json')
    receiver = status['receiver'] if status_url else bounded_json(runtime / 'receiver.json')
    return guard_documents(status, receiver, boot, now)


def guard_documents(status, receiver, boot, now=None):
    if not isinstance(status, dict) or not isinstance(receiver, dict):
        raise ValueError('status_or_receiver_not_object')
    now = time.monotonic() if now is None else now
    logging = status.get('logging', {})
    counters = status.get('counters', {})
    if not isinstance(logging, dict) or not isinstance(counters, dict):
        raise ValueError('invalid_logging_or_counters')
    record = {'boot_id': boot, 'source': short_text(status.get('source')),
              'recording_session': short_text(logging.get('session')),
              'accepted_CSW': counters.get('accepted_CSW'),
              'accepted_CPS': counters.get('accepted_CPS')}
    reasons = []
    for name, doc in (('status', status), ('receiver', receiver)):
        updated = doc.get('updated_monotonic')
        record[name + '_updated_monotonic'] = updated if finite(updated) else None
        if doc.get('boot_id') != boot:
            reasons.append(name + '_boot_changed')
        if not finite(updated) or not 0 <= updated <= now:
            reasons.append(name + '_timestamp_invalid')
        elif now - updated >= 5:
            reasons.append(name + '_stale')
    age = status.get('last_capture_age_seconds')
    updated = status.get('updated_monotonic')
    if not finite(age) or age < 0:
        reasons.append('capture_age_invalid')
    elif finite(updated) and 0 <= updated <= now:
        record['effective_capture_age_seconds'] = age + now - updated
        if record['effective_capture_age_seconds'] >= 5:
            reasons.append('capture_stale')
    for key, expected in (('connected', True), ('ready', True), ('capture_stale', False)):
        if status.get(key) is not expected:
            reasons.append('status_' + key)
    if status.get('stopped', False) is not False:
        reasons.append('status_stopped')
    if logging.get('active') is not True or logging.get('error'):
        reasons.append('recording_unhealthy')
    if not record['recording_session'] or not record['source']:
        reasons.append('missing_capture_identity')
    for key in ('accepted_CSW', 'accepted_CPS'):
        value = record[key]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            record[key] = None
            reasons.append(key + '_invalid')
    for key in LOSS_COUNTERS:
        value = logging.get(key) if key == 'unrecorded' else counters.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            record[key] = None
            reasons.append(key + '_invalid')
        else:
            record[key] = value
    committed = logging.get('committed_capture')
    committed_mono = committed.get('monotonic') if isinstance(committed, dict) else None
    if not finite(committed_mono) or not 0 <= committed_mono <= now:
        reasons.append('committed_capture_timestamp_invalid')
    else:
        record['committed_capture_monotonic'] = committed_mono
        record['committed_capture_age_seconds'] = now - committed_mono
        if now - committed_mono >= 5:
            reasons.append('committed_capture_stale')
    for name, doc in (('status', status), ('receiver', receiver)):
        transport = doc.get('transport', {})
        if isinstance(transport, dict):
            record[name + '_queue'] = {key: value for key in
                ('queued', 'capacity', 'dropped_events', 'dropped_bytes', 'received_bytes')
                if isinstance((value := transport.get(key)), int) and not isinstance(value, bool)}
    record['reasons'] = reasons
    return record


def capture_policy(capture, profile, durable_stop_seconds=8):
    """Only storage trials soften durable age; capture/heartbeat guards stay hard."""
    reasons = list(capture['reasons'])
    warnings = []
    if profile == 'storage' and 'committed_capture_stale' in reasons:
        age = capture.get('committed_capture_age_seconds')
        if finite(age) and 5 <= age < durable_stop_seconds:
            reasons.remove('committed_capture_stale')
            warnings.append('committed_capture_stale')
    return reasons, warnings


def continuity(previous, current):
    reasons = []
    for key in ('boot_id', 'recording_session', 'source'):
        if previous.get(key) != current.get(key):
            reasons.append(key + '_changed')
    for key in ('accepted_CSW', 'accepted_CPS'):
        a, b = previous.get(key), current.get(key)
        if isinstance(a, int) and isinstance(b, int) and b < a:
            reasons.append(key + '_decreased')
    for key in LOSS_COUNTERS:
        a, b = previous.get(key), current.get(key)
        if isinstance(a, int) and isinstance(b, int) and b != a:
            reasons.append(key + ('_increased' if b > a else '_decreased'))
    for key in ('status_updated_monotonic', 'receiver_updated_monotonic'):
        a, b = previous.get(key), current.get(key)
        if finite(a) and finite(b) and b < a:
            reasons.append(key + '_decreased')
    return reasons


def resources(output):
    memory = {}
    with open('/proc/meminfo') as stream:
        for line in stream:
            key, _, rest = line.partition(':')
            if key == 'MemAvailable':
                memory['available_bytes'] = int(rest.split()[0]) * 1024
    temperature = int(Path('/sys/class/thermal/thermal_zone0/temp').read_text()) / 1000
    space = os.statvfs(output)
    return dict(memory, cpu_temperature_c=temperature,
                free_bytes=space.f_bavail * space.f_frsize,
                load_1m=os.getloadavg()[0])


def resource_reasons(value):
    reasons = []
    if value.get('available_bytes', 0) < RESOURCE_LIMITS['available_memory_min_bytes']:
        reasons.append('memory_reserve')
    if not finite(value.get('cpu_temperature_c')) or value['cpu_temperature_c'] >= RESOURCE_LIMITS['cpu_temperature_abort_c']:
        reasons.append('cpu_temperature')
    if value.get('free_bytes', 0) < RESOURCE_LIMITS['free_space_min_bytes']:
        reasons.append('free_space')
    return reasons


def fault_observation(result, observed, fault, returned):
    """Preserve the last completed result without claiming a new sample at fault."""
    return dict(sample_available=result is not None and 'error' not in result,
                last_result=result, result_observed_monotonic=observed,
                age_since_result_observed_seconds=fault - observed if observed is not None else None,
                probe_returned_on_fault_poll=returned)


class Probe:
    """At most one blocked direct-file probe; controller never waits for it."""
    def __init__(self, function):
        self.function = function
        self.thread = None
        self.done = threading.Event()
        self.started = 0
        self.result = None

    def start(self, now):
        if self.thread is not None:
            return
        self.started = now
        self.done.clear()
        def work():
            try:
                self.result = self.function()
            except Exception as exc:
                self.result = {'error': type(exc).__name__}
            finally:
                self.done.set()
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def poll(self):
        if self.thread is not None and self.done.is_set():
            self.thread = None
            return self.result
        return None


def atomic_json(path, value):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w') as stream:
        json.dump(value, stream, allow_nan=False, separators=(',', ':'))
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


class Evidence:
    def __init__(self, folder, limit=LOG_LIMIT):
        folder.mkdir(parents=True, exist_ok=False)
        self.folder, self.limit, self.size = folder, limit, 0
        self.run_id = uuid.uuid4().hex
        self.boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        self.stream = (folder / 'events.jsonl').open('wb', buffering=0)
        self.queue = queue.Queue(maxsize=64)
        self.submitted = self.completed = 0
        self.last_progress = time.monotonic()
        self.error = None
        def writer():
            try:
                while True:
                    item = self.queue.get()
                    if item is None:
                        break
                    raw, verbose = item
                    self.stream.write(raw)
                    if verbose:
                        print(raw.decode().strip(), flush=True)
                    self.completed += 1
                    self.last_progress = time.monotonic()
            except Exception as exc:
                self.error = type(exc).__name__
            finally:
                self.stream.close()
        self.writer = threading.Thread(target=writer, daemon=True)
        self.writer.start()

    def check(self):
        if self.error:
            raise RuntimeError('evidence_writer_error')
        if self.submitted > self.completed and time.monotonic() - self.last_progress >= 3:
            raise RuntimeError('evidence_writer_deadline')

    def close(self):
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            return False
        self.writer.join(timeout=2)
        return not self.writer.is_alive() and not self.error

    def write(self, event, **values):
        self.check()
        record = dict(event=event, run_id=self.run_id, boot_id=self.boot,
                      utc=datetime.now(timezone.utc).isoformat(), monotonic=time.monotonic(), **values)
        raw = (json.dumps(record, allow_nan=False, separators=(',', ':')) + '\n').encode()
        if self.size + len(raw) > self.limit:
            raise RuntimeError('evidence_log_limit')
        try:
            self.queue.put_nowait((raw, event != 'guard'))
        except queue.Full:
            raise RuntimeError('evidence_queue_full') from None
        self.submitted += 1
        self.size += len(raw)


def plan(elapsed, duration, burst=25, cooldown=275):
    phase_seconds = duration / len(PHASES)
    index = min(len(PHASES) - 1, int(elapsed / phase_seconds))
    within = elapsed - index * phase_seconds
    # First half of the final phase repeats combined load; second half settles quietly.
    active = index != 0 and not (index == 5 and within >= phase_seconds / 2)
    active = active and within % (burst + cooldown) < burst
    loads = []
    if active:
        loads.append('apt')
        if index in (2, 4, 5):
            loads.append('cache')
        if index == 3:
            loads.append('cpu')
        if index in (4, 5):
            loads.append('memory_cpu')
    return PHASES[index], tuple(loads), int(within // (burst + cooldown))


def experiment_plan(now, baseline_end, duration, load_deadline, burst, cooldown,
                    profile='standard', quiet_window=None):
    end = min(baseline_end + duration, load_deadline) if load_deadline is not None else baseline_end + duration
    if now >= end:
        return 'quiet_after_load_cutoff', (), 0, 0
    paused = total_pause = 0
    if quiet_window:
        begin, finish = quiet_window
        total_pause = max(0, min(end, finish) - max(baseline_end, begin))
        paused = max(0, min(now, finish) - max(baseline_end, begin))
        if begin <= now < finish:
            return 'quiet_backup_window', (), 0, 0
    elapsed, load_duration = now - baseline_end - paused, end - baseline_end - total_pause
    phases = {'broad': BROAD_PHASES, 'storage': STORAGE_PHASES}.get(profile, PHASES)
    if load_duration <= 0:
        return 'quiet_after_load_cutoff', (), 0, 0
    phase_seconds = load_duration / len(phases)
    index = min(len(phases) - 1, int(elapsed / phase_seconds))
    within = elapsed - index * phase_seconds
    if profile in ('broad', 'storage'):
        active = within % (burst + cooldown) < burst
        active = active and not (index == len(phases) - 1 and within >= phase_seconds / 2)
        load_sets = STORAGE_LOADS if profile == 'storage' else BROAD_LOADS
        phase, loads, slot = phases[index], load_sets[index] if active else (), int(within // (burst + cooldown))
    else:
        phase, loads, slot = plan(elapsed, load_duration, burst, cooldown)
    remaining = phase_seconds - within
    if profile in ('broad', 'storage') and loads:
        remaining = min(remaining, max(0, burst - within % (burst + cooldown)))
    if index == len(phases) - 1:
        remaining = min(remaining, phase_seconds / 2 - within)
    if quiet_window and now < quiet_window[0]:
        remaining = min(remaining, quiet_window[0] - now)
    return phase, loads, slot, max(0, min(burst, remaining))


def phase_dimensions(phase):
    return dict(cpu_hash_threads={'cpu_1': 1, 'cpu_2': 2, 'cpu_4': 4,
                                 'broad_mixed_then_settle': 4}.get(phase, 0),
                memory_target_bytes=64 * MIB if phase in ('memory_64m', 'broad_mixed_then_settle') else 0,
                scratch_io_max_bytes=64 * MIB if phase in ('sd_scratch', 'broad_mixed_then_settle', 'storage_mixed_then_settle') else 0,
                metadata_max_operations=100 if phase in ('metadata', 'storage_mixed_then_settle') else 0,
                metadata_bytes_per_operation=4096 if phase in ('metadata', 'storage_mixed_then_settle') else 0,
                network_fixture=phase in ('network', 'broad_mixed_then_settle'))


def command(args, timeout=2):
    """Fixed allowlisted commands only, capped output; never retain stderr or argv."""
    child = None
    try:
        child = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
        chunks, size, deadline = [], 0, time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline and not STOP:
                for key, _ in selector.select(.05):
                    raw = os.read(key.fileobj.fileno(), 4096)
                    if not raw:
                        code = child.wait(timeout=.2)
                        return b''.join(chunks).decode('utf-8') if code == 0 else None
                    size += len(raw)
                    if size > 65536:
                        return None
                    chunks.append(raw)
        return None
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    finally:
        if child is not None:
            if child.poll() is None:
                child.kill()
            try:
                child.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                pass
            child.stdout.close()


def validate_actual(shell, dump, actual_hash, expected_hash):
    """Only the byte-reviewed script and recognized zero-interval config may run."""
    if expected_hash != REVIEWED_APT_SHA256 or actual_hash != expected_hash:
        return 'unreviewed_apt_script'
    if shell is None or dump is None:
        return 'apt_config_unavailable'
    parsed = {}
    for line in shell.splitlines():
        match = re.fullmatch(r"([PA]\d+)='([0-9]+)';", line)
        if not match or match[1] in parsed:
            return 'unrecognized_periodic_configuration'
        parsed[match[1]] = match[2]
    allowed = {'P' + str(i) for i in range(len(PERIODIC))}
    allowed.update('A' + str(i) for i in range(len(ARCHIVES)))
    if not set(parsed).issubset(allowed):
        return 'unknown_periodic_setting'
    # This exact reviewed script defaults unset intervals/ages/sizes to zero.
    # Enable is special: the script defaults it to 1, but no work intervals are enabled.
    for i, key in enumerate(PERIODIC):
        value = parsed.get('P' + str(i), '1' if key == 'Enable' else '0')
        if value != '0' and not (key == 'Enable' and value == '1'):
            return 'periodic_setting_enabled'
    if any(parsed.get('A' + str(i), '0') != '0' for i in range(len(ARCHIVES))):
        return 'archive_cleanup_policy_enabled'
    for line in dump.splitlines():
        match = re.fullmatch(r'([A-Za-z0-9_:./-]+) "((?:[^"\\]|\\.)*)";', line.strip())
        if not match:
            return 'unrecognized_apt_configuration'
        key, value = match.groups()
        if re.search(r'(Invoke|Hook|Pre-Install|Post-Install)', key, re.I):
            inactive_install_hook = (key in ('DPkg::Pre-Install-Pkgs', 'DPkg::Pre-Install-Pkgs::')
                                    and hashlib.sha256(line.strip().encode()).hexdigest() in INACTIVE_DPKG_HOOK_LINES)
            if not inactive_install_hook:
                return 'apt_hooks_present'
        if key.startswith('APT::Periodic::') and (len(key.split('::')) != 3 or key.split('::')[2] not in PERIODIC):
            return 'unknown_periodic_setting'
        if key.startswith('APT::Archives::') and (len(key.split('::')) != 3 or key.split('::')[2] not in ARCHIVES):
            return 'unknown_archive_setting'
    return None


def actual_guard(expected_hash):
    try:
        with APT_SCRIPT.open('rb') as stream:
            raw = stream.read(MIB + 1)
        digest = hashlib.sha256(raw).hexdigest() if len(raw) <= MIB else None
    except OSError:
        digest = None
    args = ['apt-config', 'shell']
    for i, key in enumerate(PERIODIC):
        args.extend(['P' + str(i), 'APT::Periodic::' + key])
    for i, key in enumerate(ARCHIVES):
        args.extend(['A' + str(i), 'APT::Archives::' + key])
    reason = validate_actual(command(args), command(['apt-config', 'dump']), digest, expected_hash)
    return reason, digest


def worker_result(path, **value):
    atomic_json(path, value)


def apt_child(args, deadline):
    child = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
    try:
        while not STOP and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=.3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=.3)
        return child.returncode
    finally:
        if child.poll() is None:
            child.kill()


def cache_metadata():
    value = {}
    for name in CACHE_FILES:
        try:
            stat = os.stat(name)
            value[Path(name).name] = dict(size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)
        except OSError as exc:
            value[Path(name).name] = dict(error=type(exc).__name__)
    return value


def child_usage():
    value = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(user_cpu_seconds=value.ru_utime, system_cpu_seconds=value.ru_stime,
                minor_faults=value.ru_minflt, major_faults=value.ru_majflt,
                max_rss_native_units=value.ru_maxrss,
                block_input_operations=value.ru_inblock, block_output_operations=value.ru_oublock)


def cpu_threads(count, deadline):
    if count not in (1, 2, 4):
        raise ValueError('unsupported_cpu_thread_count')
    began, usage = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    per_thread = [None] * count
    counts, release = [0] * count, threading.Event()
    payload = bytes(65536)  # hashlib releases the GIL for these buffers.
    def work(index):
        before = (resource.getrusage(resource.RUSAGE_THREAD) if hasattr(resource, 'RUSAGE_THREAD') else None)
        while not STOP and not release.is_set() and time.monotonic() < deadline:
            hashlib.sha256(payload).digest()
            counts[index] += 1
        if before is not None:
            after = resource.getrusage(resource.RUSAGE_THREAD)
            per_thread[index] = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    threads = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(count)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()) + .2)
    finally:
        release.set()
    pending = sum(t.is_alive() for t in threads)
    after = resource.getrusage(resource.RUSAGE_SELF)
    elapsed = time.monotonic() - began
    user, system = after.ru_utime - usage.ru_utime, after.ru_stime - usage.ru_stime
    return dict(process_user_cpu_seconds=user, process_system_cpu_seconds=system,
                elapsed_seconds=elapsed, average_cpu_cores=(user + system) / elapsed if elapsed > 0 else 0,
                thread_cpu_seconds=list(per_thread), cpu_usage_scope='whole_worker_process',
                hash_threads=count, iterations=list(counts), threads_pending=pending,
                result='error' if pending else ('completed' if sum(counts) else 'skipped'))


def memory_pressure(deadline):
    if STOP or time.monotonic() >= deadline:
        return dict(result='skipped', reason='memory_deadline', allocated_bytes=0)
    with open('/proc/meminfo') as stream:
        available = next(int(line.split()[1]) * 1024 for line in stream if line.startswith('MemAvailable:'))
    allocated = min(64 * MIB, max(0, available - 112 * MIB))
    if STOP or time.monotonic() >= deadline or allocated < 8 * MIB:
        return dict(result='skipped', reason='memory_headroom', allocated_bytes=0)
    data, passes = bytearray(allocated), 0
    while not STOP and time.monotonic() < deadline:
        for offset in range(0, len(data), 4096):
            if offset % MIB == 0 and (STOP or time.monotonic() >= deadline):
                break
            data[offset] = (data[offset] + 1) % 256
        passes += 1
        time.sleep(.01)
    return dict(result='completed' if passes else 'skipped', allocated_bytes=allocated, target_bytes=64 * MIB,
                available_before_bytes=available, touched_passes=passes)


def scratch_io(folder, deadline):
    """One exclusive owned inode, <=64 MiB combined I/O, <=4 MiB/s, <=256 KiB buffers."""
    name, fd, directory = '.stress-scratch-' + uuid.uuid4().hex, None, None
    owned = None
    written = read = syncs = 0
    sync_seconds = 0.0
    started = time.monotonic()
    if STOP or started >= deadline:
        return dict(result='skipped', reason='scratch_deadline', written_bytes=0, read_bytes=0)
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        owned = os.fstat(fd)
        payload = bytes(256 * 1024)
        def ready(size):
            target = started + (written + read + size) / (4 * MIB)
            while not STOP and time.monotonic() < min(target, deadline):
                time.sleep(min(.02, max(0, min(target, deadline) - time.monotonic())))
            return not STOP and time.monotonic() < deadline
        while written < 32 * MIB:
            count = min(len(payload), 32 * MIB - written)
            if not ready(count):
                break
            size = os.write(fd, payload[:count])
            if size <= 0:
                raise OSError('scratch_write_no_progress')
            written += size
            if written % (4 * MIB) == 0 and not STOP and time.monotonic() < deadline:
                before = time.monotonic()
                os.fsync(fd)
                sync_seconds += time.monotonic() - before
                syncs += 1
        if written % (4 * MIB) and not STOP and time.monotonic() < deadline:
            before = time.monotonic()
            os.fsync(fd)
            sync_seconds += time.monotonic() - before
            syncs += 1
        os.lseek(fd, 0, os.SEEK_SET)
        while read < written and written + read < 64 * MIB:
            count = min(len(payload), written - read, 64 * MIB - written - read)
            if not ready(count):
                break
            data = os.read(fd, count)
            if not data:
                break
            read += len(data)
        return dict(result='completed' if written and read else 'skipped',
                    written_bytes=written, read_bytes=read, sync_count=syncs,
                    sync_seconds=sync_seconds, elapsed_seconds=time.monotonic() - started)
    finally:
        if fd is not None:
            os.close(fd)
            try:
                current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if owned is not None and (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                    os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        if directory is not None:
            os.close(directory)


def network_load(endpoint, deadline):
    if STOP or time.monotonic() >= deadline:
        return dict(result='skipped', reason='network_deadline')
    if not endpoint:
        return dict(result='skipped', reason='network_endpoint_missing')
    spec = importlib.util.spec_from_file_location('stress_network', Path(__file__).with_name('diagnostics_network.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    metrics = module.run_client(endpoint, deadline, lambda: STOP)
    if not metrics.get('completed'):
        metrics['result'] = 'stopped' if STOP else 'error'
    return metrics


def metadata_io(folder, deadline):
    """Owned namespace only: <=100 atomic 4-KiB replacements, <=4 operations/s."""
    started = time.monotonic()
    operations = written = syncs = 0
    next_operation = started + .25
    sync_seconds = 0.0
    root = directory = fd = None
    name = '.stress-metadata-' + uuid.uuid4().hex
    owned = None
    prefix, suffix = b'{"synthetic":true,"padding":"', b'"}\n'
    payload = prefix + b'x' * (4096 - len(prefix) - len(suffix)) + suffix
    try:
        root = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if STOP or started >= deadline:
            return dict(result='skipped', reason='metadata_deadline', operations=0, written_bytes=0)
        os.mkdir(name, 0o700, dir_fd=root)
        directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        owned = os.fstat(directory)
        while operations < 100:
            target = next_operation
            while not STOP and time.monotonic() < min(target, deadline):
                time.sleep(min(.02, max(0, min(target, deadline) - time.monotonic())))
            if STOP or time.monotonic() >= deadline:
                break
            fd = os.open('pending', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            remaining = memoryview(payload)
            while remaining:
                if STOP or time.monotonic() >= deadline:
                    break
                count = os.write(fd, remaining)
                if count <= 0:
                    raise OSError('metadata_write_no_progress')
                written += count
                remaining = remaining[count:]
            if remaining or STOP or time.monotonic() >= deadline:
                break
            before = time.monotonic()
            os.fsync(fd)
            sync_seconds += time.monotonic() - before
            syncs += 1
            os.close(fd)
            fd = None
            if STOP or time.monotonic() >= deadline:
                break
            os.replace('pending', 'state.json', src_dir_fd=directory, dst_dir_fd=directory)
            before = time.monotonic()
            os.fsync(directory)
            sync_seconds += time.monotonic() - before
            syncs += 1
            operations += 1
            # A slow sync never earns a later catch-up burst.
            next_operation = time.monotonic() + .25
        return dict(result='stopped' if STOP else 'completed' if operations else 'skipped',
                    operations=operations, written_bytes=written, sync_count=syncs,
                    sync_seconds=sync_seconds, elapsed_seconds=time.monotonic() - started)
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            for leaf in ('pending', 'state.json'):
                try:
                    os.unlink(leaf, dir_fd=directory)
                except FileNotFoundError:
                    pass
            os.close(directory)
        if root is not None:
            try:
                if owned is not None:
                    current = os.stat(name, dir_fd=root, follow_symlinks=False)
                    if (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                        os.rmdir(name, dir_fd=root)
            finally:
                os.close(root)


def storage_combined(folder, deadline):
    components = {}
    def work():
        try:
            components['scratch'] = scratch_io(folder, deadline)
        except Exception as exc:
            components['scratch'] = dict(result='error', reason=type(exc).__name__)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        components['metadata'] = metadata_io(folder, deadline)
    except Exception as exc:
        components['metadata'] = dict(result='error', reason=type(exc).__name__)
    thread.join(timeout=max(0, deadline - time.monotonic()) + .3)
    pending = int(thread.is_alive())
    return dict(components=dict(components), threads_pending=pending,
                result='completed' if not pending and len(components) == 2 and
                all(value.get('result') == 'completed' for value in components.values()) else 'error')


def broad_combined(folder, endpoint, deadline):
    components = {}
    def work(name, function):
        try:
            components[name] = function()
        except Exception as exc:
            components[name] = dict(result='error', reason=type(exc).__name__)
    threads = [threading.Thread(target=work, args=(name, function), daemon=True) for name, function in (
        ('memory', lambda: memory_pressure(deadline)),
        ('scratch', lambda: scratch_io(folder, deadline)),
        ('network', lambda: network_load(endpoint, deadline)))]
    for thread in threads:
        thread.start()
    components['cpu'] = cpu_threads(4, deadline)
    for thread in threads:
        thread.join(timeout=max(0, deadline - time.monotonic()) + .3)
    components = dict(components)
    incomplete = any(value.get('result') in ('error', 'skipped', 'stopped') for value in components.values())
    pending = sum(thread.is_alive() for thread in threads)
    return dict(components=components, threads_pending=pending,
                result='error' if incomplete or pending else 'completed')


def load_worker(kind, seconds, result_path, expected_hash=None, work_deadline=None, network_endpoint=None):
    started = time.monotonic()
    deadline = min(started + seconds, work_deadline) if work_deadline is not None else started + seconds
    outcome = dict(kind=kind, result='completed', work_started_monotonic=started,
                   work_deadline_monotonic=deadline,
                   budget_seconds_remaining_at_start=max(0, deadline - started))
    if started >= deadline:
        outcome.update(result='skipped', reason='work_deadline_expired_before_worker_start',
                       elapsed_seconds=0)
        worker_result(result_path, **outcome)
        return
    if kind in ('apt', 'apt_actual'):
        outcome.update(cache_before=cache_metadata(), child_usage_before=child_usage())
    try:
        if kind in ('cpu_1', 'cpu_2', 'cpu_4'):
            outcome.update(cpu_threads(int(kind[-1]), deadline))
            if outcome['threads_pending']:
                outcome['result'] = 'error'
        elif kind == 'memory_64m':
            outcome.update(memory_pressure(deadline))
        elif kind == 'sd_scratch':
            outcome.update(scratch_io(result_path.parent, deadline))
        elif kind == 'metadata':
            outcome.update(metadata_io(result_path.parent, deadline))
        elif kind == 'storage_combined':
            outcome.update(storage_combined(result_path.parent, deadline))
        elif kind == 'network':
            outcome.update(network_load(network_endpoint, deadline))
        elif kind == 'broad_combined':
            outcome.update(broad_combined(result_path.parent, network_endpoint, deadline))
        elif kind == 'apt_actual':
            reason, digest = actual_guard(expected_hash)
            outcome.update(script_sha256=digest,
                           effect='reviewed apt.systemd.daily update body; metadata/cache writes possible',
                           omitted_unit_step='apt-helper wait-online; not replayed',
                           normal_path='extended_states backup if changed; apt-get -qq check; zero-interval exit')
            if reason or STOP:
                outcome.update(result='skipped', reason=reason or 'stop_requested')
            elif time.monotonic() >= deadline:
                outcome.update(result='skipped', reason='guard_exceeded_burst_deadline')
            else:
                # Own process group inherits to script/apt descendants. Never stop natural apt units.
                outcome['returncode'] = apt_child([str(APT_SCRIPT), 'update'], deadline)
        elif kind == 'apt':
            outcome.update(returncode=apt_child(SIMULATED_CHECK, deadline),
                           effect='simulated check, disabled package caches; different I/O from apt-daily')
        elif kind == 'cache':
            total = 0
            # Fixed files only; no acquisition directory walk and no cache eviction.
            for name in CACHE_FILES:
                if STOP or time.monotonic() >= deadline:
                    break
                with open(name, 'rb', buffering=0) as stream:
                    while not STOP and time.monotonic() < deadline and total < 96 * MIB:
                        raw = stream.read(min(MIB, 96 * MIB - total))
                        if not raw:
                            break
                        total += len(raw)
                        # <=8 MiB/s over every chunk, buffers <=1 MiB.
                        target = time.monotonic() + len(raw) / (8 * MIB)
                        while not STOP and time.monotonic() < min(target, deadline):
                            time.sleep(.02)
            outcome['bytes_read'] = total
        elif kind in ('cpu', 'memory_cpu'):
            data = bytearray(32 * MIB) if kind == 'memory_cpu' else bytearray(65536)
            view = memoryview(data)
            iterations = 0
            while not STOP and time.monotonic() < deadline:
                # One process, one core, no additional workers or affinity changes.
                hashlib.sha256(view).digest()
                if kind == 'memory_cpu':
                    for offset in range(0, len(data), 4096):
                        data[offset] = (data[offset] + 1) % 256
                iterations += 1
            outcome.update(allocated_bytes=len(data), iterations=iterations)
        elif kind == 'snapshot':
            worker_result(result_path, result='completed', snapshot=load_snapshot_function()())
            return
        else:
            raise ValueError('unknown_worker')
        if STOP:
            outcome['result'] = 'stopped'
        elif outcome.get('returncode', 0) != 0:
            outcome['result'] = 'error'
        elif outcome['result'] == 'completed' and time.monotonic() >= deadline and kind in ('apt', 'apt_actual'):
            outcome['result'] = 'deadline'
    except Exception as exc:
        outcome.update(result='error', reason=type(exc).__name__)
    if kind in ('apt', 'apt_actual'):
        outcome.update(cache_after=cache_metadata(), child_usage_after=child_usage())
    outcome['elapsed_seconds'] = time.monotonic() - started
    worker_result(result_path, **outcome)


class Workloads:
    """Own process groups only. TERM then KILL on a deadline, no blocking waits."""
    def __init__(self, evidence, expected_hash=None, network_endpoint=None):
        self.evidence, self.expected_hash = evidence, expected_hash
        self.network_endpoint = network_endpoint
        self.children = []
        self.counter = 0
        self.outcomes = {}

    def start(self, kind, seconds, work_deadline=None):
        work_deadline = time.monotonic() + seconds if work_deadline is None else work_deadline
        self.counter += 1
        result = self.evidence.folder / ('worker-%05d.json' % self.counter)
        args = [sys.executable, str(Path(__file__).resolve()), '--worker', kind,
                '--worker-seconds', str(seconds), '--worker-deadline', str(work_deadline),
                '--worker-result', str(result)]
        if self.expected_hash:
            args.extend(['--actual-daily-sha256', self.expected_hash])
        if self.network_endpoint and kind in ('network', 'broad_combined'):
            args.extend(['--network-endpoint', self.network_endpoint])
        child = subprocess.Popen(args, start_new_session=True, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True)
        self.children.append(dict(process=child, kind=kind, result=result,
                                  deadline=work_deadline + RESULT_GRACE_SECONDS,
                                  work_deadline=work_deadline,
                                  term_at=None))
        try:
            self.evidence.write('workload_started', kind=kind, pid=child.pid, seconds=seconds,
                                work_deadline_monotonic=work_deadline,
                                result_grace_seconds=RESULT_GRACE_SECONDS)
        except Exception:
            self.signal(self.children[-1], signal.SIGKILL)
            raise

    def stop(self, now):
        for item in self.children:
            if item['term_at'] is None:
                self.signal(item, signal.SIGTERM)
                item['term_at'] = now

    @staticmethod
    def signal(item, signum):
        try:
            os.killpg(item['process'].pid, signum)
        except ProcessLookupError:
            pass

    def poll(self, now):
        for item in self.children[:]:
            child = item['process']
            if item['term_at'] is None and now >= item['deadline']:
                self.signal(item, signal.SIGTERM)
                item['term_at'] = now
            if item['term_at'] is not None and now - item['term_at'] >= 3:
                self.signal(item, signal.SIGKILL)
            code = child.poll()
            if code is not None:
                # Even if the leader exited, terminate any descendant in its own group.
                self.signal(item, signal.SIGKILL)
                try:
                    outcome = bounded_json(item['result'])
                except (OSError, ValueError):
                    outcome = {'result': 'missing_worker_result'}
                label = item['kind'] + ':' + str(outcome.get('result', 'unknown'))
                self.outcomes[label] = self.outcomes.get(label, 0) + 1
                self.evidence.write('workload_finished', kind=item['kind'], returncode=code,
                                    outcome=outcome)
                item['result'].unlink(missing_ok=True)
                self.children.remove(item)


def load_snapshot_function():
    spec = importlib.util.spec_from_file_location('installed_reboot_health', '/usr/local/lib/pendulum-diagnostics/reboot_health.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.snapshot


class PreparedSnapshot:
    """Import off the guard, then start one warm snapshot before undoing load."""
    def __init__(self, now):
        self.prepare, self.probe, self.fault = Probe(load_snapshot_function), None, None
        self.prepare.start(now)

    def start(self, now):
        if self.fault is not None:
            return
        self.fault = now
        function = self.prepare.poll()
        self.preload_error = None if callable(function) else (function or {'error': 'preload_pending'})
        if callable(function):
            def capture():
                began = time.monotonic()
                try:
                    return dict(snapshot=function(), snapshot_started_monotonic=began,
                                snapshot_finished_monotonic=time.monotonic())
                except Exception as exc:
                    return dict(error=type(exc).__name__, snapshot_started_monotonic=began,
                                snapshot_finished_monotonic=time.monotonic())
            self.probe = Probe(capture)
            self.probe.start(now)

    def poll_warning(self, evidence, now, final=False):
        """Enqueue a completed warning snapshot without ever waiting on the guard."""
        if self.fault is None:
            return None
        if self.probe is None:
            value = {'error': 'snapshot_preload_unavailable', 'preload': self.preload_error}
        else:
            value = self.probe.poll()
            if value is None and not final and now < self.fault + 4:
                return None
        evidence.write('warning_snapshot', fault_monotonic=self.fault,
                       durable_age_milestone_seconds=getattr(self, 'milestone_seconds', 5),
                       snapshot=value or {'error': 'worker_deadline'})
        return 'worker_deadline' if value is None else ('snapshot_error' if 'error' in value else 'preloaded_snapshot')

    def finish(self, evidence, event='abort_snapshot'):
        if self.probe is None:
            evidence.write('snapshot_preload_unavailable', fault_monotonic=self.fault,
                           preload=self.preload_error if self.fault is not None else {'error': 'no_hard_guard_fault'})
            return abort_snapshot(evidence)
        value = self.probe.poll()
        while value is None and time.monotonic() < self.fault + 4:
            time.sleep(.05)
            value = self.probe.poll()
        evidence.write(event, fault_monotonic=self.fault,
                       snapshot=value or {'error': 'worker_deadline'})
        return 'worker_deadline' if value is None else ('snapshot_error' if 'error' in value else 'preloaded_snapshot')


class DurableWarningSnapshots:
    """At most one snapshot per durable-age milestone for the entire finite run."""
    def __init__(self, now, stop_seconds):
        self.snapshots = {age: PreparedSnapshot(now) for age in (5, 8, 15, 20) if age < stop_seconds}
        self.started = set()
        self.results = {}
        for age, snapshot in self.snapshots.items():
            snapshot.milestone_seconds = age

    def observe(self, age_seconds, now, evidence):
        if not finite(age_seconds):
            return
        for age, snapshot in self.snapshots.items():
            if age_seconds >= age and age not in self.started:
                # Start off-thread before logging; never wait for any prior snapshot.
                snapshot.start(now)
                self.started.add(age)
                evidence.write('durable_warning_snapshot_started', durable_age_milestone_seconds=age,
                               committed_capture_age_seconds=age_seconds)

    def poll(self, evidence, now, final=False):
        for age in sorted(self.started):
            key = str(age)
            if key not in self.results:
                value = self.snapshots[age].poll_warning(evidence, now, final=final)
                if value is not None:
                    self.results[key] = value
        return dict(self.results)


def abort_snapshot(evidence):
    """A logging failure after spawn must still reap/kill the snapshot group."""
    snapshot = Workloads(evidence)
    try:
        snapshot.start('snapshot', 2)
        deadline = time.monotonic() + 4
        while snapshot.children and time.monotonic() < deadline:
            snapshot.poll(time.monotonic())
            time.sleep(.05)
        return 'worker_deadline' if snapshot.children else 'see_workload_finished'
    except Exception as exc:
        return type(exc).__name__
    finally:
        for item in snapshot.children:
            snapshot.signal(item, signal.SIGKILL)
            try:
                item['process'].wait(timeout=.2)
            except (OSError, subprocess.TimeoutExpired):
                pass


def finish_evidence(evidence, summary, output):
    atomic_json(output / 'summary.json', summary)
    try:
        evidence.write('test_end', summary=summary)
    except RuntimeError:
        summary['result'] = 'aborted'
        summary['abort_reasons'].append('final_event_failed')
    if not evidence.close():
        summary['result'] = 'aborted'
        summary['abort_reasons'].append('evidence_writer_incomplete')
    # Re-persist final status even when the event stream is unavailable/full.
    atomic_json(output / 'summary.json', summary)


def workload_incomplete(outcomes, actual_daily=False, profile='standard'):
    incomplete = any(key.endswith((':error', ':skipped', ':missing_worker_result',
                                   ':deadline', ':stopped')) for key in outcomes)
    required = ('sd_scratch', 'metadata', 'storage_combined') if profile == 'storage' else ()
    missing = any(not isinstance(outcomes.get(kind + ':completed'), int) or
                  isinstance(outcomes.get(kind + ':completed'), bool) or
                  outcomes[kind + ':completed'] <= 0 for kind in required)
    return incomplete or missing or (actual_daily and not outcomes.get('apt_actual:completed', 0))


def stopped(signum, frame):
    global STOP
    STOP = True


def limits(args):
    args.profile = getattr(args, 'profile', 'standard')
    args.status_url = getattr(args, 'status_url', None)
    if args.status_url is not None and args.status_url != STATUS_URL:
        raise ValueError('status_url_must_be_exact_loopback_endpoint')
    if args.profile not in ('standard', 'broad', 'storage'):
        raise ValueError('unknown_profile')
    if args.profile == 'storage' and (args.actual_daily or getattr(args, 'network_endpoint', None)):
        raise ValueError('storage_profile_has_no_apt_or_network')
    requested_durable_stop = getattr(args, 'durable_stop_seconds', None)
    if args.profile != 'storage' and requested_durable_stop is not None:
        raise ValueError('durable_stop_requires_storage_profile')
    args.durable_stop_seconds = 8 if requested_durable_stop is None else requested_durable_stop
    if not finite(args.durable_stop_seconds) or not 8 <= args.durable_stop_seconds <= 25:
        raise ValueError('durable_stop_must_be_between_8_and_25_seconds')
    minimum_cooldown = 15 if args.profile in ('broad', 'storage') else 180
    if not 1 <= args.duration_seconds <= 9 * 3600 or not 1 <= args.baseline_seconds <= 600:
        raise ValueError('duration_or_baseline_out_of_bounds')
    if not 1 <= args.burst_seconds <= 30 or not minimum_cooldown <= args.cooldown_seconds <= 3600:
        raise ValueError('burst_or_cooldown_out_of_bounds')
    if args.duration_seconds + args.baseline_seconds > 9 * 3600:
        raise ValueError('total_duration_out_of_bounds')
    if args.actual_daily and args.actual_daily_sha256 != REVIEWED_APT_SHA256:
        raise ValueError('actual_daily_requires_reviewed_script_hash')
    args.profile = getattr(args, 'profile', 'standard')
    args.quiet_window = getattr(args, 'quiet_window', None)
    args.network_endpoint = getattr(args, 'network_endpoint', None)
    args.quiet_epoch = None
    if args.quiet_window:
        begin, finish = args.quiet_window.split('/', 1)
        parsed = [datetime.fromisoformat(value.replace('Z', '+00:00')) for value in (begin, finish)]
        if any(value.tzinfo is None for value in parsed) or parsed[0] >= parsed[1]:
            raise ValueError('invalid_quiet_window')
        args.quiet_epoch = tuple(value.timestamp() for value in parsed)
    if args.profile in ('broad', 'storage') and args.burst_seconds > 25:
        raise ValueError('broad_burst_exceeds_25_seconds')
    if args.load_until:
        cutoff = datetime.fromisoformat(args.load_until.replace('Z', '+00:00'))
        if cutoff.tzinfo is None:
            raise ValueError('load_until_requires_timezone')
        args.load_until_epoch = cutoff.timestamp()
    else:
        args.load_until_epoch = None


def run(args):
    limits(args)
    evidence = Evidence(args.output)
    workloads = (Workloads(evidence, args.actual_daily_sha256, network_endpoint=args.network_endpoint)
                 if args.profile == 'broad' else Workloads(evidence, args.actual_daily_sha256))
    start = time.monotonic()
    epoch_at_start = time.time()
    quiet_window = (tuple(start + epoch - epoch_at_start for epoch in args.quiet_epoch)
                    if args.quiet_epoch else None)
    load_deadline = (start + max(0, args.load_until_epoch - epoch_at_start)
                     if args.load_until_epoch is not None else None)
    summary = dict(run_id=evidence.run_id, boot_id=evidence.boot, result='aborted',
                   started_utc=datetime.now(timezone.utc).isoformat(),
                   duration_seconds=args.duration_seconds, baseline_seconds=args.baseline_seconds,
                   burst_seconds=args.burst_seconds, cooldown_seconds=args.cooldown_seconds,
                   apt_mode='guarded_actual_daily_script_body' if args.actual_daily else 'simulated_check',
                   load_until=args.load_until, profile=args.profile, quiet_window=args.quiet_window,
                   guard_transport='loopback_http_original_timestamps' if args.status_url else 'direct_runtime_files',
                   script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   limitation='A pass covers only logged loads and this run; skipped/failed loads are not tested.',
                   resource_limits=RESOURCE_LIMITS, phases=[],
                   planned_bursts_not_started=0, abort_reasons=[],
                   durable_warning_samples=0, durable_warning_episodes=0,
                   committed_capture_warning_seconds=5,
                   committed_capture_abort_seconds=args.durable_stop_seconds if args.profile == 'storage' else 5,
                   durable_age_semantics='age of latest committed capture; not systemd watchdog heartbeat',
                   warning_snapshots={})
    atomic_json(args.output / 'summary.json', summary)
    evidence.write('test_start', configuration=summary)
    def sample():
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return (guard_sample(args.runtime, boot, status_url=args.status_url) if args.status_url
                else guard_sample(args.runtime, boot))
    probe = Probe(sample)
    resource_probe = Probe(lambda: resources(args.output))
    prepared_snapshot = PreparedSnapshot(start)
    warning_snapshots = DurableWarningSnapshots(start, args.durable_stop_seconds) if args.profile == 'storage' else None
    warning_active = False
    current_resources = None
    latest_resource = latest_capture = resource_observed = capture_observed = None
    resource_healthy = start
    previous, last_healthy, healthy_start = None, start, None
    phase, burst_id = None, None
    baseline_end = None
    failures = 0
    next_probe = start
    try:
        while True:
            now = time.monotonic()
            evidence.check()
            workloads.poll(now)
            reasons = []
            if STOP or args.stop_file.exists():
                reasons.append('user_stop')
            if now - start >= args.baseline_seconds + args.duration_seconds + 30:
                reasons.append('hard_internal_deadline')
            resource_result = resource_probe.poll()
            if resource_result is not None:
                latest_resource, resource_observed = resource_result, time.monotonic()
                if 'error' in resource_result:
                    reasons.append('resource_read_error')
                else:
                    current_resources = resource_result
                    reasons.extend(resource_reasons(resource_result))
                    if not reasons:
                        resource_healthy = now
            if now - resource_healthy >= 3:
                reasons.append('resource_healthy_read_deadline')
            result = probe.poll()
            if result is not None:
                latest_capture, capture_observed = result, time.monotonic()
                if 'error' in result:
                    failures += 1
                    evidence.write('guard_read_error', error=result['error'], streak=failures)
                    # A single malformed/unavailable sample is enough to stop work.
                    reasons.append('guard_read_error')
                else:
                    capture = result
                    capture_reasons, warnings = capture_policy(capture, args.profile, args.durable_stop_seconds)
                    reasons.extend(capture_reasons)
                    if warnings:
                        # Snapshot startup never waits; hard guards remain independent.
                        if not warning_active:
                            summary['durable_warning_episodes'] += 1
                        summary['durable_warning_samples'] += 1
                        warning_snapshots.observe(capture.get('committed_capture_age_seconds'), time.monotonic(), evidence)
                        evidence.write('durable_progress_warning', warnings=warnings, capture=capture)
                    warning_active = bool(warnings)
                    if previous is not None:
                        reasons.extend(continuity(previous, capture))
                    evidence.write('guard', capture=capture, resources=current_resources)
                    if not reasons and current_resources is not None:
                        previous, last_healthy, failures = capture, now, 0
                        if healthy_start is None:
                            healthy_start = now
                        if baseline_end is None and now - healthy_start >= args.baseline_seconds:
                            baseline_end = now
                            evidence.write('baseline_complete', capture=capture)
            if warning_snapshots is not None:
                summary['warning_snapshots'] = warning_snapshots.poll(evidence, now)
                if '5' in summary['warning_snapshots']:
                    summary['warning_snapshot'] = summary['warning_snapshots']['5']
            if now - last_healthy >= 3:
                reasons.append('guard_healthy_read_deadline')
            # Do not wait for another probe to enforce the absolute durable ceiling.
            if args.profile == 'storage' and latest_capture is not None:
                committed_mono = latest_capture.get('committed_capture_monotonic')
                if finite(committed_mono) and time.monotonic() - committed_mono >= args.durable_stop_seconds:
                    reasons.append('committed_capture_stale')
            if reasons:
                fault = time.monotonic()
                prepared_snapshot.start(fault)
                workloads.stop(time.monotonic())
                summary['abort_reasons'] = sorted(set(reasons))
                summary['fault_evidence'] = dict(fault_monotonic=fault, resource_limits=RESOURCE_LIMITS,
                    resources=fault_observation(latest_resource, resource_observed, fault, resource_result is not None),
                    capture=fault_observation(latest_capture, capture_observed, fault, result is not None))
                evidence.write('test_abort', reasons=summary['abort_reasons'],
                               fault_evidence=summary['fault_evidence'])
                break
            if baseline_end is not None:
                elapsed = now - baseline_end
                if elapsed >= args.duration_seconds:
                    summary['result'] = 'passed'
                    break
                current, loads, slot, seconds = experiment_plan(
                    now, baseline_end, args.duration_seconds, load_deadline,
                    args.burst_seconds, args.cooldown_seconds, args.profile, quiet_window)
                if current != phase:
                    # Workers already share a cutoff clipped to their phase; allow result flush.
                    phase, burst_id = current, None
                    summary['phases'].append(current)
                    evidence.write('phase_start', phase=phase, elapsed_seconds=elapsed,
                                   dimensions=phase_dimensions(phase), planned_loads=loads)
                key = (current, slot)
                if loads and key != burst_id and not workloads.children:
                    burst_id = key
                    if args.profile in ('broad', 'storage') and seconds < 15:
                        summary['planned_bursts_not_started'] += 1
                        evidence.write('planned_burst_not_started', phase=phase,
                                       reason='less_than_15_seconds_budget', seconds=seconds)
                        continue
                    for kind in loads:
                        workloads.start('apt_actual' if kind == 'apt' and args.actual_daily else kind,
                                        seconds, work_deadline=now + seconds)
            if now >= next_probe:
                probe.start(now)
                resource_probe.start(now)
                next_probe = now + 1
            time.sleep(.05)
    except Exception as exc:
        summary['abort_reasons'] = [type(exc).__name__]
    finally:
        if summary['result'] == 'aborted':
            workloads.stop(time.monotonic())
        cleanup_deadline = time.monotonic() + RESULT_GRACE_SECONDS
        while workloads.children and time.monotonic() < cleanup_deadline:
            try:
                workloads.poll(time.monotonic())
            except Exception:
                # A full evidence log must never prevent process cleanup.
                for item in workloads.children:
                    workloads.signal(item, signal.SIGKILL)
                break
            time.sleep(.05)
        if workloads.children:
            for item in workloads.children:
                workloads.signal(item, signal.SIGKILL)
            summary['cleanup_pending_pids'] = [x['process'].pid for x in workloads.children]
            summary['result'] = 'aborted'
        summary['guard_result'] = summary['result']
        summary['workload_outcomes'] = workloads.outcomes
        incomplete = workload_incomplete(workloads.outcomes, args.actual_daily, args.profile)
        summary['workload_validation'] = 'incomplete' if incomplete else 'complete'
        if incomplete:
            summary['result'] = 'aborted'
            summary['abort_reasons'].append('workload_validation_incomplete')
        if summary['result'] == 'aborted':
            try:
                summary['abort_snapshot'] = prepared_snapshot.finish(evidence)
            except Exception as exc:
                summary['abort_snapshot'] = type(exc).__name__
        if warning_snapshots is not None:
            try:
                summary['warning_snapshots'] = warning_snapshots.poll(evidence, time.monotonic(), final=True)
                if '5' in summary['warning_snapshots']:
                    summary['warning_snapshot'] = summary['warning_snapshots']['5']
            except Exception as exc:
                summary['warning_snapshot'] = type(exc).__name__
        summary['ended_utc'] = datetime.now(timezone.utc).isoformat()
        summary['elapsed_seconds'] = time.monotonic() - start
        summary['last_capture'] = previous
        finish_evidence(evidence, summary, args.output)
    return 0 if summary['result'] == 'passed' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration-seconds', type=float, default=6 * 3600)
    parser.add_argument('--baseline-seconds', type=float, default=60)
    parser.add_argument('--burst-seconds', type=float, default=25)
    parser.add_argument('--cooldown-seconds', type=float, default=275)
    parser.add_argument('--runtime', type=Path, default=Path('/run/pendulum'))
    parser.add_argument('--status-url', help='Optional exact http://127.0.0.1:8080/api/status read-only fallback')
    parser.add_argument('--lock-path', type=Path, default=Path('/run/pendulum-diagnostics-stress.lock'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--stop-file', type=Path, default=Path('/run/pendulum-diagnostics-stress.stop'))
    parser.add_argument('--load-until', help='Timezone-qualified ISO timestamp; monitor quietly after this cutoff')
    parser.add_argument('--profile', choices=('standard', 'broad', 'storage'), default='standard')
    parser.add_argument('--durable-stop-seconds', type=float,
                        help='Storage profile only: committed capture age hard stop, 8–25s (default 8); not heartbeat age')
    parser.add_argument('--quiet-window', help='Timezone-qualified ISO start/end; pauses added load and phase clock')
    parser.add_argument('--network-endpoint', help='Private fixture HTTP endpoint; never written to evidence')
    parser.add_argument('--actual-daily', action='store_true')
    parser.add_argument('--actual-daily-sha256')
    parser.add_argument('--worker', choices=('apt', 'apt_actual', 'cache', 'cpu', 'memory_cpu', 'snapshot',
                                                  'cpu_1', 'cpu_2', 'cpu_4', 'memory_64m',
                                                  'sd_scratch', 'metadata', 'storage_combined', 'network', 'broad_combined'), help=argparse.SUPPRESS)
    parser.add_argument('--worker-seconds', type=float, default=25, help=argparse.SUPPRESS)
    parser.add_argument('--worker-result', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--worker-deadline', type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, stopped)
    if args.worker:
        if (not args.worker_result or not 0 < args.worker_seconds <= 30
                or (args.worker_deadline is not None and not finite(args.worker_deadline))):
            parser.error('invalid worker bounds')
        load_worker(args.worker, args.worker_seconds, args.worker_result,
                    args.actual_daily_sha256, args.worker_deadline, args.network_endpoint)
        return 0
    if not args.output:
        parser.error('--output must name a new evidence directory')
    # Single native experiment; lock lifetime equals process lifetime.
    with args.lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return run(args)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))


if __name__ == '__main__':
    sys.exit(main())
