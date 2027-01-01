#!/usr/bin/env python3
"""Bounded host flight recorder, independent of service-manager and HTTP probes."""
import argparse
from collections import deque, OrderedDict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
import queue
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
import uuid

SERVICES = tuple(f'pendulum-{name}.service' for name in
                 ('acquire', 'analyze', 'web', 'sensors', 'oled', 'storage'))
MAX_BYTES = 4 * 1024 * 1024
BACKUPS = 31
SNAPSHOT_BYTES = 128 * 1024
INCIDENT_BYTES = 1024 * 1024
BUNDLE_COUNT = 8
ACQUISITION = 'pendulum-acquire.service'
RUNTIME_BYTES = 256 * 1024
STALE_SECONDS = 10
STARTUP_GRACE_SECONDS = 30
RECOVERY_SECONDS = 60
ACQUISITION_CGROUP = Path('/sys/fs/cgroup/system.slice/pendulum-acquire.service/cgroup.procs')
SENSORS = 'pendulum-sensors.service'
SENSOR_CGROUP = Path('/sys/fs/cgroup/system.slice') / SENSORS / 'cgroup.procs'
SENSOR_CHECK_SECONDS = 5
SENSOR_STALL_SECONDS = 10
STATUS_FIELDS = ('Name', 'State', 'PPid', 'Threads', 'VmRSS', 'VmSwap',
                 'voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches')


def read(path, limit=32768):
    try:
        with open(path, 'rb') as stream:
            return stream.read(limit).decode('utf-8', 'replace').strip()
    except OSError:
        return None


def observed(path, limit=4096):
    try:
        with open(path, 'rb') as stream:
            data = stream.read(limit + 1)
        return {'value': data[:limit].decode('utf-8', 'replace').strip(),
                'truncated': len(data) > limit}
    except OSError as exc:
        return {'error': str(exc)}


def identity(event, **values):
    return dict(event=event, utc=datetime.now(timezone.utc).isoformat(),
                monotonic=time.monotonic(), boot_id=read('/proc/sys/kernel/random/boot_id'),
                record_id=uuid.uuid4().hex, **values)


def command(args, timeout=2):
    """Only called inside bounded-count daemon workers, never by the heartbeat."""
    start = time.monotonic()
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                env={**os.environ, 'LC_ALL': 'C'})
        value = {'returncode': result.returncode, 'output': result.stdout[:16384].strip(),
                 'error': result.stderr[:2048].strip() or None}
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout or b''
        if isinstance(partial, bytes):
            partial = partial.decode('utf-8', 'replace')
        value = {'error': 'timeout', 'timeout_seconds': timeout, 'output': partial[:16384]}
    except OSError as exc:
        value = {'error': str(exc)}
    return dict(value, started_monotonic=start, elapsed_seconds=time.monotonic() - start)


class Probe:
    """One worker maximum, even if its child cannot be killed during a kernel stall."""
    def __init__(self, function, timeout=3):
        self.function, self.timeout = function, timeout
        self.thread, self.result = None, None
        self.done = threading.Event()
        self.started, self.reported = 0, False

    def start(self, now):
        if self.thread is not None:
            return False
        self.done.clear()
        self.started, self.reported = now, False
        function = self.function

        def worker():
            try:
                self.result = function()
            except Exception as exc:
                self.result = {'error': f'{type(exc).__name__}: {exc}'}
            finally:
                self.done.set()
        self.thread = threading.Thread(target=worker, daemon=True)
        self.thread.start()
        return True

    def poll(self, now):
        if self.thread is None:
            return None
        if self.done.is_set():
            self.thread = None
            return self.result
        if not self.reported and now - self.started >= self.timeout:
            self.reported = True
            return {'error': 'worker_deadline', 'started_monotonic': self.started,
                    'elapsed_seconds': now - self.started, 'worker_still_pending': True}
        return None


def process(pid, proc=Path('/proc'), stack=False):
    base = proc / str(pid)
    status = {}
    for line in (read(base / 'status', 8192) or '').splitlines():
        key, _, value = line.partition(':')
        if key in STATUS_FIELDS:
            status[key] = value.strip()
    value = dict(pid=int(pid), status=status, stat=observed(base / 'stat', 2048),
                 wchan=observed(base / 'wchan', 512), schedstat=observed(base / 'schedstat', 512))
    if stack:
        value.update(stack=observed(base / 'stack', 2048), syscall=observed(base / 'syscall', 512),
                     io=observed(base / 'io', 2048))
    return value


def sample(proc=Path('/proc')):
    """No systemctl, D-Bus, HTTP, subprocess, filesystem capacity query or worker wait."""
    memory, vm = {}, {}
    for line in (read(proc / 'meminfo') or '').splitlines():
        key, _, value = line.partition(':')
        if key in ('MemAvailable', 'MemFree', 'SwapTotal', 'SwapFree', 'Dirty', 'Writeback'):
            memory[key + '_kB'] = int(value.split()[0])
    for line in (read(proc / 'vmstat') or '').splitlines():
        key, _, value = line.partition(' ')
        if key in ('oom_kill', 'pgmajfault', 'pswpin', 'pswpout'):
            vm[key] = int(value)
    return identity('health', uptime=read(proc / 'uptime'), load=os.getloadavg(),
                    memory=memory, vm=vm, manager=process(1, proc),
                    pressure={name: observed(proc / 'pressure' / name)
                              for name in ('cpu', 'memory', 'io')})


def service_probe():
    result = command(['systemctl', 'show', *SERVICES, '--property=Id',
                      '--property=ActiveState', '--property=SubState', '--property=NRestarts',
                      '--property=Result', '--property=ExecMainStatus', '--property=InvocationID',
                      '--property=MainPID'])
    output = result.pop('output', '')
    result['services'] = [{line.partition('=')[0]: line.partition('=')[2]
                           for line in block.splitlines() if '=' in line}
                          for block in output.split('\n\n') if block]
    return result


def number(value):
    return (isinstance(value, int) and not isinstance(value, bool) or
            isinstance(value, float) and math.isfinite(value))


def runtime_document(path, fields):
    """Bound the read and retain only scalar health fields, never arbitrary application text."""
    try:
        with path.open('rb') as stream:
            raw = stream.read(RUNTIME_BYTES + 1)
        if len(raw) > RUNTIME_BYTES:
            return {'error': 'exceeds_byte_limit'}
        value = json.loads(raw)
        if not isinstance(value, dict):
            return {'error': 'not_an_object'}
        selected = {}
        for key in fields:
            item = value.get(key)
            if item is None or isinstance(item, bool) or number(item):
                selected[key] = item
            elif isinstance(item, str):
                selected[key] = item[:128]
            else:
                selected[key] = None
        return selected
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        return {'error': type(exc).__name__}


def sensor_process_start(base):
    membership = read(base / 'cgroup', 4096) or ''
    if not any(line.rpartition(':')[2] == '/system.slice/' + SENSORS
               for line in membership.splitlines()):
        return None
    fields = (read(base / 'stat', 2048) or '').rpartition(')')[2].split()
    return int(fields[19]) if len(fields) > 19 and fields[19].isdigit() else None


def sensor_descriptors(base):
    """Only retain descriptors relevant to the two candidate blocking paths."""
    result = {}
    try:
        with os.scandir(base / 'fd') as entries:
            for index, entry in enumerate(entries):
                if index >= 64:
                    return dict(targets=result, truncated=True)
                try:
                    target = os.readlink(entry.path).removesuffix(' (deleted)')
                except FileNotFoundError:
                    continue
                name = Path(target).name
                if (re.fullmatch(r'/dev/i2c-[0-9]+', target) or
                        name in ('sensor-history.sqlite3', 'sensor-history.sqlite3-wal',
                                 'sensor-history.sqlite3-shm', 'sensor-history.sqlite3-journal') or
                        name.startswith('.sensors.json.')):
                    result[entry.name] = name
    except OSError as exc:
        return dict(targets=result, error=str(exc))
    return dict(targets=result)


class SensorStallCapture:
    """Capture at most two snapshots of a stalled sensor invocation."""
    def __init__(self, runtime, proc=Path('/proc'), cgroup=SENSOR_CGROUP):
        self.path = runtime / 'sensors.json'
        self.proc, self.cgroup = proc, cgroup
        self.ticks_per_second = os.sysconf('SC_CLK_TCK')
        self.invocation = ()
        self.samples = 0

    def sample(self):
        saved = runtime_document(self.path, ('updated_monotonic',))
        now = time.monotonic()
        updated = saved.get('updated_monotonic')
        age = now - updated if number(updated) and 0 < updated <= now else None
        if age is not None and age < SENSOR_STALL_SECONDS:
            self.samples = 0
            return {}

        members = (read(self.cgroup, 512) or '').split()
        if not members:
            return {}  # The sensor service is optional.
        try:
            uptime = float((read(self.proc / 'uptime', 128) or '').split()[0])
        except (ValueError, IndexError):
            return {}
        candidates = sorted({int(pid) for pid in members if pid.isdigit() and 0 < int(pid)})
        invocation = []
        for pid in candidates[:4]:
            started = sensor_process_start(self.proc / str(pid))
            if started is not None and uptime - started / self.ticks_per_second >= SENSOR_STALL_SECONDS:
                invocation.append((pid, started))
        invocation = tuple(invocation)
        if invocation != self.invocation:
            self.invocation, self.samples = invocation, 0
        if not invocation or self.samples >= 2:
            return {}

        processes = []
        for pid, started in invocation:
            base = self.proc / str(pid)
            detail = process(pid, self.proc, stack=True)
            detail['descriptors'] = sensor_descriptors(base)
            if detail['stack'].get('value') == '':
                detail['stack'] = {'error': 'empty_kernel_stack'}
            if sensor_process_start(base) == started:
                processes.append(dict(detail, start_ticks=started))
        if not processes:
            return {}
        self.samples += 1
        return dict(service=SENSORS, sampled_monotonic=now, sensor_snapshot_age_seconds=age,
                    sensor_snapshot_error=saved.get('error'), sample_number=self.samples,
                    kernel=os.uname().release, architecture=os.uname().machine, processes=processes)


# Only the direct probe updates this bounded cursor; incident snapshots retain history.
_ACQUISITION_STACK_CURSOR = None


def _acquisition_counters(base):
    """Cumulative counters permit offline deltas without persistent probe state."""
    value = {}
    raw = observed(base / 'stat', 2048)
    try:
        if raw.get('truncated'):
            raise ValueError('truncated_stat')
        fields = raw['value'].rsplit(')', 1)[1].split()
        value.update(state=fields[0], minor_faults=int(fields[7]), major_faults=int(fields[9]),
                     user_ticks=int(fields[11]), system_ticks=int(fields[12]),
                     start_ticks=fields[19], threads=int(fields[17]))
    except (KeyError, IndexError, ValueError):
        value['stat_error'] = raw.get('error', 'invalid_stat')
    scheduling = observed(base / 'schedstat', 512)
    try:
        tokens = scheduling['value'].split()
        value['scheduling'] = dict(zip(('run_ns', 'runqueue_wait_ns', 'timeslices'),
                                       map(int, tokens[:3])))
        if len(tokens) != 3:
            raise ValueError('invalid_schedstat')
    except (KeyError, ValueError):
        value['scheduling_error'] = scheduling.get('error', 'invalid_schedstat')
    io = observed(base / 'io', 2048)
    value['io'] = {}
    if io.get('error'):
        value['io_error'] = io['error']
    else:
        for line in io.get('value', '').splitlines():
            key, _, raw = line.partition(':')
            if key in ('rchar', 'wchar', 'syscr', 'syscw', 'read_bytes', 'write_bytes', 'cancelled_write_bytes'):
                try:
                    value['io'][key] = int(raw.strip())
                except ValueError:
                    value['io_error'] = 'invalid_io_counter'
    return value


def _acquisition_trends(proc, cgroup):
    members = observed(cgroup, 4096)
    pids = sorted({int(item) for item in members.get('value', '').split() if item.isdigit()})
    result = dict(processes=[], process_limit_reached=len(pids) > 4 or members.get('truncated', False))
    if members.get('error'):
        result['error'] = members['error']
    remaining = 8
    for pid in pids[:4]:
        base = proc / str(pid)
        # Revalidate membership after enumeration to reject departed/reused PIDs.
        membership = observed(base / 'cgroup', 4096)
        if not any(line.rpartition(':')[2].rstrip('/').endswith('/' + ACQUISITION)
                   for line in membership.get('value', '').splitlines()):
            continue
        item = dict(pid=pid, **_acquisition_counters(base))
        item['threads_sampled'] = []
        try:
            tasks = sorted(int(path.name) for path in (base / 'task').iterdir() if path.name.isdigit())
            item['thread_limit_reached'] = len(tasks) > remaining
            for tid in tasks[:remaining]:
                item['threads_sampled'].append(dict(tid=tid, **_acquisition_counters(base / 'task' / str(tid))))
            remaining -= len(item['threads_sampled'])
        except OSError as exc:
            item['threads_error'] = str(exc)
        result['processes'].append(item)
    return result


def _acquisition_document(runtime, trends, now, boot):
    """Optional v1 application evidence; absence never changes legacy health policy.

    Never signal an application. Match boot/PID/start ticks and cgroup before
    accepting its evidence, and bound nonblocking regular-file reads and content.
    """
    try:
        import stat
        fd = os.open(runtime / 'acquisition-diagnostics.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {'error': 'not_regular_file'}
            raw = stream.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            return {'error': 'exceeds_byte_limit'}
        value = json.loads(raw)
        # The publisher may replace its document during collection. Observe age
        # after this read, unless the caller supplied a synthetic fixed cutoff.
        now = time.monotonic() if now is None else now
        if not isinstance(value, dict) or value.get('version') != 1:
            return {'error': 'unsupported_document'}
        if value.get('boot_id') != boot or not boot:
            return {'error': 'boot_mismatch'}
        if type(value.get('pid')) is not int:
            return {'error': 'process_identity_invalid'}
        if not any(item['pid'] == value.get('pid') and item.get('start_ticks') == value.get('process_start_ticks')
                   and item.get('start_ticks') is not None for item in trends['processes']):
            return {'error': 'process_identity_mismatch'}
        updated = value.get('updated_monotonic')
        if not number(updated) or not 0 <= updated <= now:
            return {'error': 'timestamp_invalid'}
        def scalars(source, keys):
            if not isinstance(source, dict):
                return {}
            return {key: item[:128] if isinstance(item, str) else item for key in keys
                    if (item := source.get(key)) is None or isinstance(item, (str, bool)) or number(item)}
        def stages(source):
            if not isinstance(source, dict):
                return {}
            return {name: scalars(source.get(name), ('operation', 'started_monotonic', 'age_seconds',
                         'sequence', 'thread_id', 'native_id', 'last_completed_monotonic'))
                    for name in ('main', 'recorder', 'reader')}
        result = scalars(value, ('version', 'pid', 'process_start_ticks', 'boot_id', 'updated_monotonic', 'truncated'))
        result.update(age_seconds=now - updated, stages=stages(value.get('stages')), python_stacks=[])
        stacks = value.get('python_stacks')
        for stack in stacks[-3:] if isinstance(stacks, list) else []:
            if not isinstance(stack, dict):
                continue
            entry = scalars(stack, ('observed_monotonic', 'reason', 'thread_limit_reached', 'frame_limit'))
            entry.update(stages=stages(stack.get('stages')), threads=[])
            threads = stack.get('threads')
            for thread in threads[:8] if isinstance(threads, list) else []:
                if not isinstance(thread, dict):
                    continue
                detail = scalars(thread, ('thread_id', 'native_id', 'name', 'frames_truncated'))
                frames = thread.get('frames')
                detail['frames'] = [scalars(frame, ('file', 'function', 'line'))
                                    for frame in (frames[:12] if isinstance(frames, list) else [])]
                entry['threads'].append(detail)
            result['python_stacks'].append(entry)
        while len(json.dumps(result).encode()) > 48 * 1024 and result['python_stacks']:
            result['python_stacks'].pop(0)
            result['truncated'] = True
        return result
    except FileNotFoundError:
        return {'available': False}
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        return {'error': type(exc).__name__}


def acquisition_probe(runtime=Path('/run/pendulum'), now=None, boot=None,
                      proc=Path('/proc'), cgroup=ACQUISITION_CGROUP):
    """Direct files only; called by its own single worker, never the heartbeat."""
    fixed_now = now is not None
    status = runtime_document(runtime / 'status.json',
                              ('boot_id', 'updated_monotonic', 'capture_stale',
                               'last_capture_age_seconds', 'connected', 'ready', 'stopped'))
    receiver = runtime_document(runtime / 'receiver.json',
                                ('boot_id', 'updated_monotonic', 'diagnostic_schema', 'diagnostic_error'))
    boot = read('/proc/sys/kernel/random/boot_id') if boot is None else boot
    now = time.monotonic() if now is None else now
    reasons = []
    for name, value in (('status', status), ('receiver', receiver)):
        if value.get('error'):
            reasons.append(name + '.unavailable')
            continue
        if not boot or value.get('boot_id') != boot:
            reasons.append(name + '.boot_mismatch')
            continue
        updated = value.get('updated_monotonic')
        if not number(updated) or not 0 <= updated <= now:
            reasons.append(name + '.timestamp_invalid')
            continue
        value['age_seconds'] = now - updated
        if value['age_seconds'] >= STALE_SECONDS:
            reasons.append(name + '.stale')
    age = status.get('last_capture_age_seconds')
    if not status.get('error'):
        if not number(age) or not 0 <= age <= now:
            reasons.append('status.capture_age_invalid')
        elif 'age_seconds' in status:
            # A frozen publisher can keep saying capture_stale=false forever.
            status['effective_capture_age_seconds'] = age + status['age_seconds']
            if status['effective_capture_age_seconds'] >= STALE_SECONDS:
                reasons.append('status.capture_stalled')
        if not isinstance(status.get('capture_stale'), bool):
            reasons.append('status.capture_stale_invalid')
        elif status['capture_stale']:
            reasons.append('status.capture_stale')
        if status.get('stopped') is True:
            reasons.append('status.stopped')
    trends = _acquisition_trends(proc, cgroup)
    evidence = _acquisition_document(runtime, trends, now if fixed_now else None, boot)
    # Persist each Python sample once, rather than repeating a 3-sample history
    # every ten seconds and consuming the existing durable retention budget.
    global _ACQUISITION_STACK_CURSOR
    stacks = evidence.get('python_stacks', [])
    if stacks:
        latest = stacks[-1]
        marker = (boot, evidence.get('pid'), evidence.get('process_start_ticks'),
                  latest.get('observed_monotonic'))
        evidence['latest_python_stack_monotonic'] = latest.get('observed_monotonic')
        evidence['python_stacks'] = [latest] if marker != _ACQUISITION_STACK_CURSOR else []
        _ACQUISITION_STACK_CURSOR = marker
    return dict(healthy=not reasons, reasons=reasons, status=status, receiver=receiver,
                observed_monotonic=now, stale_after_seconds=STALE_SECONDS,
                process_trends=trends, application_diagnostics=evidence)


def optional_probe():
    temp = read('/sys/class/thermal/thermal_zone0/temp')
    result = {'temperature_C': int(temp) / 1000 if temp else None,
              'root_free_bytes': shutil.disk_usage('/').free,
              'throttled': command(['/usr/bin/vcgencmd', 'get_throttled']),
              'watchdog_bootstatus': read('/sys/class/watchdog/watchdog0/bootstatus')}
    try:
        with urllib.request.urlopen('http://127.0.0.1:8080/api/status', timeout=1) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError('status exceeds limit')
        status = json.loads(raw)
        result['pendulum'] = {key: status.get(key) for key in
                              ('boot_id', 'healthy', 'capture_stale', 'counters', 'analysis')}
        result['pendulum']['history'] = {key: status.get('history', {}).get(key)
                                         for key in ('state', 'error', 'dropped_points')}
    except (OSError, ValueError) as exc:
        result['pendulum'] = {'error': str(exc)}
    return result


def numeric_observation(path, scale=1, unit='count', signed=False):
    value = observed(path, 4096)
    raw = value.get('value', '')
    if not value.get('error'):
        if value.get('truncated') or not re.fullmatch(r'-?[0-9]{1,20}' if signed else r'[0-9]{1,20}', raw):
            value['error'] = 'invalid_integer' if signed else 'invalid_nonnegative_integer'
        else:
            value.update(value=int(raw) * scale, unit=unit)
            value['raw'] = raw
    return value


def firmware_observation(args, pattern, unit, deadline):
    """Share one deadline: a slow command cannot multiply the minute's budget."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {'error': 'probe_budget_exhausted', 'unit': unit}
    result = command(['/usr/bin/vcgencmd', *args], timeout=min(0.3, remaining))
    value = {'command': result, 'unit': unit}
    if result.get('error') or result.get('returncode') != 0:
        value['error'] = 'command_failed'
        return value
    match = re.fullmatch(pattern, result.get('output', ''))
    if match is None:
        value['error'] = 'invalid_firmware_output'
        return value
    raw = match.group(1)
    try:
        parsed = int(raw, 16) if unit == 'bitmask' else float(raw) if unit in ('V', 'C') else int(raw)
        valid = (number(parsed) and (unit == 'C' or parsed >= 0) and
                 (unit != 'bitmask' or parsed <= 0xffffffff))
    except (ValueError, OverflowError):
        valid = False
    if not valid:
        value['error'] = 'invalid_firmware_value'
    else:
        value['value'] = parsed
    return value


def condition_probe(proc=Path('/proc'), sys=Path('/sys')):
    """Minute-scale self-condition evidence; never run on the heartbeat thread."""
    started = time.monotonic()
    deadline = started + 3
    model = observed(sys / 'firmware/devicetree/base/model', 128)
    if 'value' in model:
        model['value'] = model['value'].rstrip('\x00')
    zero = model.get('value', '').startswith('Raspberry Pi Zero')
    result = dict(started_monotonic=started, command_budget_seconds=3,
                  model=model,
                  capabilities={'input_5V_measurement': 'unavailable' if zero else 'not_measured',
                                'low_voltage_detector': 'absent' if zero else 'not_verified',
                                'voltage_scope': 'firmware_internal_rails_only'})
    result['temperature'] = numeric_observation(sys / 'class/thermal/thermal_zone0/temp',
                                                 scale=0.001, unit='C', signed=True)
    policy = sys / 'devices/system/cpu/cpufreq/policy0'
    result['cpufreq'] = {name: numeric_observation(policy / name, scale=1000, unit='Hz')
                         for name in ('scaling_cur_freq', 'scaling_min_freq', 'scaling_max_freq',
                                      'cpuinfo_cur_freq', 'cpuinfo_min_freq', 'cpuinfo_max_freq')}
    result['cpufreq'].update({name: observed(policy / name, 128)
                             for name in ('scaling_governor', 'scaling_driver')})
    block = observed(sys / 'block/mmcblk0/stat', 4096)
    fields = ('read_ios', 'read_merges', 'read_sectors', 'read_ticks_ms',
              'write_ios', 'write_merges', 'write_sectors', 'write_ticks_ms',
              'in_flight', 'io_ticks_ms', 'time_in_queue_ms', 'discard_ios',
              'discard_merges', 'discard_sectors', 'discard_ticks_ms',
              'flush_ios', 'flush_ticks_ms')
    tokens = block.get('value', '').split()
    if not block.get('error'):
        if (block.get('truncated') or len(tokens) not in (11, 15, 17) or
                any(not re.fullmatch(r'[0-9]+', item) for item in tokens)):
            block['error'] = 'invalid_block_stat'
        else:
            block['counters'] = dict(zip(fields, map(int, tokens)))
            block['sector_bytes'] = 512
    result['mmcblk0'] = block
    result['wlan0'] = {name: numeric_observation(sys / 'class/net/wlan0/statistics' / name,
                                                unit='bytes' if name.endswith('_bytes') else 'count')
                       for name in ('rx_bytes', 'tx_bytes', 'rx_errors', 'tx_errors',
                                    'rx_dropped', 'tx_dropped')}
    wireless = observed(proc / 'net/wireless', 4096)
    if not wireless.get('error'):
        line = next((line.partition(':')[2].split() for line in wireless['value'].splitlines()
                     if line.partition(':')[0].strip() == 'wlan0'), None)
        # Keep only this interface's numeric observations, never other network text.
        wireless.pop('value', None)
        if (wireless.get('truncated') or not line or len(line) != 10 or
                not re.fullmatch(r'[0-9a-fA-F]+', line[0]) or
                any(not re.fullmatch(r'-?[0-9]+\.?', item) for item in line[1:])):
            wireless['error'] = 'invalid_or_missing_wlan0_wireless_stat'
        else:
            names = ('quality', 'level', 'noise', 'discard_nwid', 'discard_crypt',
                     'discard_frag', 'discard_retry', 'discard_misc', 'missed_beacon')
            wireless['raw'] = dict(zip(names, (int(item.rstrip('.')) for item in line[1:])))
            wireless.update(radio_unit='driver_dependent',
                            noise_valid=wireless['raw']['noise'] != -256)
    result['wlan0']['wireless'] = wireless
    cpu = observed(proc / 'stat', 4096)
    tokens = next((line.split()[1:] for line in cpu.get('value', '').splitlines()
                   if line.startswith('cpu ')), [])
    cpu.pop('value', None)
    if not cpu.get('error'):
        if len(tokens) != 10 or any(not re.fullmatch(r'[0-9]+', item) for item in tokens):
            cpu['error'] = 'invalid_cpu_stat'
        else:
            cpu['counters'] = dict(zip(('user', 'nice', 'system', 'idle', 'iowait',
                                        'irq', 'softirq', 'steal', 'guest', 'guest_nice'),
                                       map(int, tokens)))
            cpu['unit'] = 'USER_HZ_ticks'
            try:
                cpu['ticks_per_second'] = os.sysconf('SC_CLK_TCK')
            except (ValueError, OSError) as exc:
                cpu['clock_error'] = str(exc)
    result['cpu'] = cpu
    throttle = firmware_observation(['get_throttled'], r'throttled=0x([0-9a-fA-F]+)',
                                     'bitmask', deadline)
    if 'value' in throttle:
        names = ('under_voltage', 'arm_frequency_capped', 'throttled', 'soft_temperature_limit')
        mask = throttle['value']
        throttle['current'] = {name: bool(mask & (1 << bit)) for bit, name in enumerate(names)}
        throttle['since_boot'] = {name: bool(mask & (1 << (bit + 16)))
                                  for bit, name in enumerate(names)}
        throttle['unknown_bits'] = mask & ~0x000f000f
        if zero:
            # These clear bits cannot describe supply health on a detector-less Zero.
            throttle['current']['under_voltage'] = None
            throttle['since_boot']['under_voltage'] = None
    result['throttled'] = throttle
    result['voltages'] = {rail: firmware_observation(['measure_volts', rail],
                           r'volt=([0-9]+(?:\.[0-9]+)?)V', 'V', deadline)
                          for rail in ('core', 'sdram_c', 'sdram_i', 'sdram_p')}
    result['firmware_temperature'] = firmware_observation(['measure_temp'],
                                        r"temp=(-?[0-9]+(?:\.[0-9]+)?)'C", 'C', deadline)
    result['clocks'] = {name: firmware_observation(['measure_clock', name],
                         r'frequency\([0-9]+\)=([0-9]+)', 'Hz', deadline)
                        for name in ('arm', 'core', 'emmc')}
    result.update(completed_monotonic=time.monotonic())
    result['elapsed_seconds'] = result['completed_monotonic'] - started
    result['sampling_exceeded_deadline'] = result['elapsed_seconds'] >= 4
    return result


def acquisition_snapshot(proc, hint, cgroup, runtime=Path('/run/pendulum')):
    """Identify current service members without command lines or another control query."""
    trends = _acquisition_trends(proc, cgroup)
    value = dict(service=ACQUISITION, hint=hint or {}, processes=[], process_trends=trends,
                 application_diagnostics=_acquisition_document(runtime, trends, None,
                     read('/proc/sys/kernel/random/boot_id')))
    members = observed(cgroup, 4096)
    value['cgroup_members'] = members
    pids = {int(item) for item in members.get('value', '').split() if item.isdigit()}
    main = str((hint or {}).get('MainPID', ''))
    if main.isdigit() and int(main) > 0:
        # The last query may predate a restart. Never mistake a reused PID for acquisition.
        membership = observed(proc / main / 'cgroup', 4096)
        value['main_pid_membership'] = membership
        if any(line.rpartition(':')[2].rstrip('/').endswith('/' + ACQUISITION)
               for line in membership.get('value', '').splitlines()):
            pids.add(int(main))
    ordered = sorted(pids, key=lambda pid: (str(pid) != main, pid))
    value['process_limit_reached'] = len(ordered) > 4 or members.get('truncated', False)
    remaining = 16
    for pid in ordered[:4]:
        detail = process(pid, proc, stack=True)
        detail['threads'] = []
        try:
            tasks = sorted(int(p.name) for p in (proc / str(pid) / 'task').iterdir()
                           if p.name.isdigit())
            detail['thread_count_observed'] = len(tasks)
            for tid in tasks[:remaining]:
                task = process(tid, proc / str(pid) / 'task', stack=True)
                task['tid'] = task.pop('pid')
                detail['threads'].append(task)
            detail['thread_limit_reached'] = len(tasks) > remaining
            remaining -= len(detail['threads'])
        except OSError as exc:
            detail['threads_error'] = str(exc)
        value['processes'].append(detail)
    return value


def snapshot(proc=Path('/proc'), acquisition=None, cgroup=ACQUISITION_CGROUP):
    # Acquire the diagnostic target first: unrelated tasks must not consume its budget.
    target = acquisition_snapshot(proc, acquisition, cgroup)
    result = {'acquisition': target, 'manager': process(1, proc, stack=True),
              'processes': [], 'details': []}
    try:
        tasks = sorted(p for p in (proc / '1/task').iterdir() if p.name.isdigit())[:16]
        result['manager_tasks'] = [dict(tid=int(p.name), stat=observed(p / 'stat'),
                    wchan=observed(p / 'wchan'), stack=observed(p / 'stack', 2048)) for p in tasks]
    except OSError as exc:
        result['manager_tasks_error'] = str(exc)
    try:
        pids = sorted(int(p.name) for p in proc.iterdir() if p.name.isdigit())
    except OSError as exc:
        result['error'], pids = str(exc), []
    for pid in pids[:256]:
        name = read(proc / str(pid) / 'comm', 256)
        status = read(proc / str(pid) / 'status', 8192) or ''
        state = next((line.split(':', 1)[1].strip() for line in status.splitlines()
                      if line.startswith('State:')), None)
        result['processes'].append(dict(pid=pid, name=name, state=state,
                                        wchan=observed(proc / str(pid) / 'wchan', 512)))
        if len(result['details']) < 16 and pid != 1 and (
                name in ('dbus-daemon', 'dbus-broker', 'systemd-journal', 'systemctl') or
                (state or '').startswith('D')):
            result['details'].append(process(pid, proc, stack=True))
    result['process_limit_reached'] = len(pids) > 256
    for name in ('stat', 'diskstats', 'meminfo', 'vmstat', 'interrupts'):
        result[name] = observed(proc / name, 8192)
    while len(json.dumps(result).encode()) > SNAPSHOT_BYTES and result['details']:
        result['details'].pop()
        result['truncated'] = True
    while len(json.dumps(result).encode()) > SNAPSHOT_BYTES and result['processes']:
        result['processes'].pop()
        result['truncated'] = True
    while len(json.dumps(result).encode()) > SNAPSHOT_BYTES and result.get('manager_tasks'):
        result['manager_tasks'].pop()
        result['truncated'] = True
    for name in ('interrupts', 'vmstat', 'meminfo', 'diskstats', 'stat'):
        if len(json.dumps(result).encode()) > SNAPSHOT_BYTES:
            result[name] = {'error': 'snapshot_byte_limit'}
            result['truncated'] = True
    if len(json.dumps(result).encode()) > SNAPSHOT_BYTES:
        result['manager'] = {'pid': 1, 'error': 'snapshot_byte_limit'}
        result['truncated'] = True
    for detail in reversed(target['processes']):
        while len(json.dumps(result).encode()) > SNAPSHOT_BYTES and detail['threads']:
            detail['threads'].pop()
            detail['thread_limit_reached'] = result['truncated'] = True
    while len(json.dumps(result).encode()) > SNAPSHOT_BYTES and target['processes']:
        target['processes'].pop()
        target['process_limit_reached'] = result['truncated'] = True
    return result


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, value):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w') as stream:
        json.dump(value, stream, separators=(',', ':'), allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def append(directory, record, name='health.jsonl', backups=BACKUPS, last_state=True):
    append_batch(directory, [record], name, backups)
    if last_state:
        atomic_json(directory / 'last-state.json', record)


def append_batch(directory, records, name='health.jsonl', backups=BACKUPS):
    batch = bytearray()
    for record in records:
        data = (json.dumps(record, separators=(',', ':'), allow_nan=False) + '\n').encode()
        if len(data) > 256 * 1024:
            raise ValueError('diagnostic record exceeds bound')
        if batch and len(batch) + len(data) > 256 * 1024:
            write_batch(directory, batch, name, backups)
            batch.clear()
        batch.extend(data)
    if batch:
        write_batch(directory, batch, name, backups)


def write_batch(directory, data, name, backups):
    path = directory / name
    if path.exists() and path.stat().st_size + len(data) > MAX_BYTES:
        for index in range(backups, 0, -1):
            old = path if index == 1 else directory / f'{name}.{index - 1}'
            if old.exists():
                os.replace(old, directory / f'{name}.{index}')
    with path.open('ab') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


class DiagnosticWriter:
    """Bounded, independently stalled live and durable sinks; producer never waits for I/O."""
    def __init__(self, directory, live_directory, capacity=128, max_bytes=4 * 1024 * 1024):
        self.directory, self.live_directory = directory, live_directory
        self.capacity, self.max_bytes = capacity, max_bytes
        self.queues = {name: queue.Queue(maxsize=capacity) for name in ('disk', 'live')}
        self.lock = threading.Lock()
        self.pending = {'disk': 0, 'live': 0}
        self.dropped = {'disk': 0, 'live': 0}
        self.errors = {'disk': 0, 'live': 0}
        self.completed = {'disk': 0, 'live': 0}
        self.inflight = {'disk': None, 'live': None}
        self.last_error = {'disk': None, 'live': None}
        self.failing = {'disk': False, 'live': False}
        self.recoveries = {'disk': 0, 'live': 0}
        self.incident_omitted = 0
        self.closing = threading.Event()
        self.bundles = OrderedDict()
        self.threads = [threading.Thread(target=self._worker, args=(name,), daemon=True,
                                         name='diagnostic-' + name) for name in self.queues]
        for thread in self.threads:
            thread.start()

    def _put(self, sink, job, size, count=1):
        with self.lock:
            if size > self.max_bytes or self.pending[sink] + size > self.max_bytes:
                self.dropped[sink] += count
                return False
            try:
                self.queues[sink].put_nowait((job, size))
            except queue.Full:
                self.dropped[sink] += count
                return False
            self.pending[sink] += size
            return True

    def emit(self, record, *, name='health.jsonl', last_state=False, incident=None):
        # Validate and measure before either sink accepts a record. The exact same
        # immutable serialized bytes/identity reach both paths.
        raw = (json.dumps(record, separators=(',', ':'), allow_nan=False) + '\n').encode()
        if len(raw) > 256 * 1024:
            raise ValueError('diagnostic record exceeds bound')
        job = (record, raw, name, last_state, incident)
        self._put('live', job, len(raw))
        self._put('disk', job, len(raw))

    def emit_kernel_batch(self, records):
        # Keep each disk batch at the existing 256 KiB fsync boundary. Loss and
        # completion counters count records, not batches.
        batch, encoded = [], bytearray()
        def submit():
            if not batch:
                return
            job = (tuple(batch), bytes(encoded), 'kernel.jsonl', False, None)
            self._put('live', job, len(encoded), len(batch))
            self._put('disk', job, len(encoded), len(batch))
        for record in records:
            raw = (json.dumps(record, separators=(',', ':'), allow_nan=False) + '\n').encode()
            if len(raw) > 256 * 1024:
                raise ValueError('diagnostic record exceeds bound')
            if batch and len(encoded) + len(raw) > 256 * 1024:
                submit()
                batch.clear()
                encoded.clear()
            batch.append(record)
            encoded.extend(raw)
        submit()

    def _incident_path(self, incident, record):
        path = self.bundles.get(incident)
        if path is not None and path.is_dir():
            self.bundles.move_to_end(incident)
            return path
        root = self.directory / 'incidents'
        # Resolve a still-retained bundle after cache eviction or worker restart.
        # UUIDs are produced locally, never provided by the stream client.
        matches = list(root.glob('[0-9]' * 8 + '-' + incident)) if root.exists() else []
        if matches:
            path = matches[0]
        elif record.get('event') == 'incident_started':
            path = new_bundle(self.directory, 'incidents', incident)
        else:
            return None  # A lost start or retention expiry must not create a new identity.
        self.bundles[incident] = path
        self.bundles.move_to_end(incident)
        while len(self.bundles) > BUNDLE_COUNT:
            self.bundles.popitem(last=False)
        return path

    def status(self):
        with self.lock:
            now = time.monotonic()
            return {sink: dict(pending_bytes=self.pending[sink], queue_depth=self.queues[sink].qsize(),
                               dropped=self.dropped[sink], errors=self.errors[sink],
                               completed=self.completed[sink], last_error=self.last_error[sink],
                               failing=self.failing[sink], recoveries=self.recoveries[sink],
                               incident_omitted=self.incident_omitted if sink == 'disk' else 0,
                               inflight_seconds=(now - self.inflight[sink] if self.inflight[sink] is not None else None))
                    for sink in self.queues}

    def _worker(self, sink):
        while not self.closing.is_set() or not self.queues[sink].empty():
            try:
                job, size = self.queues[sink].get(timeout=0.2)
            except queue.Empty:
                continue
            with self.lock:
                self.inflight[sink] = time.monotonic()
            try:
                record, raw, name, last_state, incident = job
                if sink == 'live':
                    self._live_write(name, raw)
                else:
                    if isinstance(record, tuple):
                        append_batch(self.directory, record, name=name, backups=3)
                    else:
                        append(self.directory, record, name=name,
                               backups=3 if name == 'kernel.jsonl' else BACKUPS, last_state=last_state)
                    if incident:
                        bundle = self._incident_path(incident, record)
                        path = bundle / 'events.jsonl' if bundle is not None else None
                        if path is not None and (path.stat().st_size if path.exists() else 0) + len(raw) <= INCIDENT_BYTES:
                            with path.open('ab') as stream:
                                stream.write(raw)
                                stream.flush()
                                os.fsync(stream.fileno())
                            sync_directory(path.parent)
                        else:
                            with self.lock:
                                self.incident_omitted += 1
            except Exception as exc:
                with self.lock:
                    self.errors[sink] += 1
                    self.failing[sink] = True
                    self.last_error[sink] = f'{type(exc).__name__}: {exc}'[:512]
            else:
                with self.lock:
                    self.completed[sink] += len(record) if isinstance(record, tuple) else 1
                    if self.failing[sink]:
                        self.failing[sink] = False
                        self.recoveries[sink] += 1
            finally:
                with self.lock:
                    self.pending[sink] -= size
                    self.inflight[sink] = None
                self.queues[sink].task_done()

    def _live_write(self, name, raw):
        self.live_directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        path = self.live_directory / name
        if path.exists() and path.stat().st_size + len(raw) > 1024 * 1024:
            for index in range(3, 0, -1):
                old = path if index == 1 else self.live_directory / f'{name}.{index - 1}'
                if old.exists():
                    os.replace(old, self.live_directory / f'{name}.{index}')
        with path.open('ab') as stream:
            stream.write(raw)

    def close(self, timeout=2):
        self.closing.set()
        deadline = time.monotonic() + timeout
        for thread in self.threads:
            thread.join(max(0, deadline - time.monotonic()))
        return self.status()


def tail_records(path, count=100, limit=512 * 1024):
    try:
        with path.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - limit))
            lines = stream.read(limit).splitlines()
        if size > limit:
            lines = lines[1:]
        result = []
        for line in lines[-count:]:
            try:
                result.append(json.loads(line))
            except ValueError:
                pass
        return result
    except OSError:
        return []


def new_bundle(directory, kind, boot_id):
    root = directory / kind
    root.mkdir(exist_ok=True)
    names = sorted(p for p in root.iterdir() if p.is_dir() and
                   len(p.name.split('-', 1)[0]) == 8 and p.name[:8].isdigit())
    serial = int(names[-1].name[:8]) + 1 if names else 1
    path = root / f'{serial:08d}-{boot_id}'
    path.mkdir()
    for old in names[:max(0, len(names) + 1 - BUNDLE_COUNT)]:
        shutil.rmtree(old)
    sync_directory(root)
    return path


class Incidents:
    def __init__(self, directory, writer=None):
        self.writer = writer
        self.directory, self.active, self.started = directory, None, 0
        self.scheduled = deque()
        self.probe = Probe(snapshot, timeout=2)
        self.probe_incident = None
        self.probe_started = None
        self.probe_causes = {}
        self.snapshot_sources = set()
        self.causes, self.recovery = {}, {}
        self.acquisition_hint, self.restart_count = {}, None
        self.acquisition_first_observed, self.acquisition_seen_healthy = None, False

    def observe(self, source, failed, evidence, now):
        """Only observations from the same source can clear a cause, after debounce."""
        if failed:
            self.recovery.pop(source, None)
            fresh = source not in self.causes
            changed = self.causes.get(source) != evidence
            self.causes[source] = evidence
            if self.active is None:
                self.active = (Path(uuid.uuid4().hex) if self.writer else
                               new_bundle(self.directory, 'incidents',
                                          read('/proc/sys/kernel/random/boot_id') or 'unknown'))
                self.started, self.scheduled = now, deque((0, 10, 25, 40))
                self.snapshot_sources = {source}
                self.emit(identity('incident_started', incident_id=self.active.name,
                                   reason=source, cause=evidence, causes=dict(self.causes)))
            elif fresh or changed:
                self.emit(identity('incident_cause', incident_id=self.active.name,
                                   reason=source, cause=evidence))
                if source not in self.snapshot_sources:
                    self.snapshot_sources.add(source)
                    # An independent warning after the original burst still deserves
                    # evidence. At most one extra snapshot per new source per episode.
                    if not self.scheduled:
                        self.scheduled.append(now - self.started)
        elif source in self.causes:
            if source not in self.recovery:
                self.recovery[source] = now
            elif now - self.recovery[source] >= RECOVERY_SECONDS:
                del self.causes[source]
                del self.recovery[source]
                self.emit(identity('incident_cause_recovered', incident_id=self.active.name,
                                   reason=source))
            if not self.causes:
                self.emit(identity('incident_recovered', incident_id=self.active.name))
                self.active = None
                self.scheduled.clear()

    def control_result(self, value, now):
        failed = bool(value.get('error')) or value.get('returncode', 0) != 0
        self.observe('service_probe_failed', failed,
                     {key: value[key] for key in ('error', 'returncode', 'worker_still_pending')
                      if key in value}, now)
        if failed or 'services' not in value:
            return
        service = next((item for item in value['services'] if item.get('Id') == ACQUISITION), None)
        if service is None:
            self.observe('acquisition_service', True, {'reason': 'service_missing'}, now)
            return
        self.acquisition_hint = {key: str(service.get(key, ''))[:128] for key in
                                 ('Id', 'MainPID', 'InvocationID', 'NRestarts')}
        count = service.get('NRestarts', '')
        count = int(count) if str(count).isdigit() and len(str(count)) <= 20 else None
        changed = count is not None and self.restart_count is not None and count != self.restart_count
        previous, self.restart_count = self.restart_count, count
        reasons = []
        if service.get('Result') not in ('success', ''):
            reasons.append('result_failure')
        if service.get('ActiveState') != 'active' or service.get('SubState') != 'running':
            reasons.append('not_running')
        if service.get('ExecMainStatus') not in ('0', 0, ''):
            reasons.append('main_exit_failure')
        if changed:
            reasons.append('restart_counter_changed')
        if count is None:
            reasons.append('restart_counter_invalid')
        evidence = dict(service={key: str(service.get(key, ''))[:128] for key in
                                ('Id', 'MainPID', 'ActiveState', 'SubState', 'Result',
                                 'ExecMainStatus', 'NRestarts', 'InvocationID')}, reasons=reasons)
        if changed:
            evidence['previous_restarts'] = previous
        self.observe('acquisition_service', bool(reasons), evidence, now)

    def acquisition_result(self, value, now):
        if self.acquisition_first_observed is None:
            self.acquisition_first_observed = now
        if 'observed_monotonic' in value:
            observed_at = value['observed_monotonic']
            if not number(observed_at) or not 0 <= now - observed_at < STALE_SECONDS:
                value = dict(value, healthy=False,
                             reasons=[*value.get('reasons', []), 'probe.observation_stale_or_invalid'])
        healthy = value.get('healthy') is True and not value.get('error')
        if healthy:
            self.acquisition_seen_healthy = True
        remaining = max(0, STARTUP_GRACE_SECONDS - (now - self.acquisition_first_observed))
        # An unresponsive diagnostics read is not application startup; its worker
        # reports its deadline only once, so do not defer that warning indefinitely.
        grace = (not self.acquisition_seen_healthy and remaining > 0 and
                 not value.get('worker_still_pending'))
        value = dict(value, startup_grace=grace,
                     startup_grace_remaining_seconds=remaining if grace else 0)
        if not grace:
            # Evidence is summarized to avoid a changing age creating an event every poll.
            evidence = dict(reasons=value.get('reasons', []), error=value.get('error'))
            self.observe('acquisition_health', not healthy, evidence, now)
        return value

    def emit(self, record):
        if self.writer:
            self.writer.emit(record, incident=self.active.name if self.active else None)
            return
        append(self.directory, record, last_state=False)
        if self.active is not None:
            path = self.active / 'events.jsonl'
            data = (json.dumps(record, separators=(',', ':')) + '\n').encode()
            if (path.stat().st_size if path.exists() else 0) + len(data) <= INCIDENT_BYTES:
                with path.open('ab') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                sync_directory(self.active)

    def poll(self, now):
        result = self.probe.poll(now)
        if result is not None:
            record = identity('incident_snapshot', incident_id=self.probe_incident,
                              snapshot_started_monotonic=self.probe_started,
                              causes=self.probe_causes, snapshot=result)
            if self.active is not None and self.probe_incident == self.active.name:
                self.emit(record)
            else:
                # A delayed prior worker must never be attributed to a later episode.
                if self.writer:
                    self.writer.emit(dict(record, late=True), incident=self.probe_incident)
                else:
                    append(self.directory, dict(record, late=True), last_state=False)
        if self.active is not None and self.scheduled and now - self.started >= self.scheduled[0]:
            hint = dict(self.acquisition_hint)
            self.probe.function = lambda: snapshot(acquisition=hint)
            if self.probe.start(now):
                self.probe_incident = self.active.name
                self.probe_started = now
                self.probe_causes = dict(self.causes)
                self.scheduled.popleft()


def archive_boot(directory, previous):
    boot = read('/proc/sys/kernel/random/boot_id') or 'unknown'
    root = directory / 'boots'
    if root.exists() and any(p.name.endswith('-' + boot) for p in root.iterdir()):
        return
    bundle = new_bundle(directory, 'boots', boot)
    atomic_json(bundle / 'boot.json', identity('boot_archive', previous_state=previous,
                preceding_health=tail_records(directory / 'health.jsonl', 100)))
    for source in (Path('/sys/fs/pstore'), Path('/var/lib/systemd/pstore')):
        try:
            paths = sorted(source.iterdir())[:8]
        except OSError as exc:
            atomic_json(bundle / (source.parent.name + '-pstore-error.json'), {'error': str(exc)})
            continue
        for index, path in enumerate(paths):
            if path.is_file() and not path.is_symlink():
                atomic_json(bundle / f'{source.parent.name}-{index}-crash.json',
                            dict(name=path.name, record=observed(path, 64 * 1024)))


def kernel_loop(directory, stop, writer=None):
    try:
        fd = os.open('/dev/kmsg', os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        record = identity('kernel_unavailable', error=str(exc))
        if writer:
            writer.emit(record, name='kernel.jsonl')
        else:
            append(directory, record, name='kernel.jsonl', backups=3, last_state=False)
        return
    try:
        while not stop.is_set():
            batch = []
            for _ in range(100):
                try:
                    raw = os.read(fd, 8192).decode('utf-8', 'replace')
                except BlockingIOError:
                    break
                except OSError as exc:
                    if exc.errno == 32:
                        batch.append(identity('kernel_overrun', error='kernel ring overrun; messages lost'))
                        continue
                    raise
                metadata, _, message = raw.partition(';')
                parts = metadata.split(',')
                batch.append(identity('kernel', kernel_sequence=parts[1] if len(parts) > 1 else None,
                       kernel_monotonic_us=parts[2] if len(parts) > 2 else None,
                       message=message[:2048], truncated=len(message) > 2048))
            if batch:
                if writer:
                    writer.emit_kernel_batch(batch)
                else:
                    append_batch(directory, batch, name='kernel.jsonl', backups=3)
            stop.wait(0.5)
    except OSError as exc:
        print(json.dumps({'event': 'kernel_error', 'error': str(exc)}), flush=True)
    finally:
        os.close(fd)


def envelope(record, stream=None):
    event = record.get('event', '')
    stream = stream or ('incident' if event.startswith('incident_') else
                        'kernel' if event.startswith('kernel') else 'health')
    mono = record.get('monotonic')
    return dict(stream=stream, source_id=record.get('record_id') or
                'legacy-' + hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest(),
                boot_id=record.get('boot_id'), monotonic_ns=int(mono * 1e9) if mono is not None else None,
                data=record)


REPLAY_LINE = 1024 * 1024
SPOOL_NAMES = ('health.jsonl', 'kernel.jsonl')


def replay_gap(channel, reason, **details):
    return envelope(identity('replay_gap', channel=channel, reason=reason, **details))


class SpoolFollower:
    """Read the same open inode for both the anchor and its subsequent records."""
    def __init__(self, directory, name, channel, backups, anchor=None):
        self.directory, self.name, self.channel = directory, name, channel
        self.backups, self.anchor = backups, anchor
        self.current = None

    def close(self):
        if self.current:
            self.current.close()
            self.current = None

    def segments(self):
        # Rotated .1 is immediately before the current file. Writers may rename
        # between stat and open, so recheck the identity on the opened handle.
        files = []
        for index in range(self.backups, -1, -1):
            path = self.directory / (f'{self.name}.{index}' if index else self.name)
            try:
                files.append((path.stat().st_ino, path))
            except FileNotFoundError:
                continue
        return files

    def open_segment(self, item):
        inode, path = item
        try:
            handle = path.open('rb')
        except FileNotFoundError:
            return False
        if os.fstat(handle.fileno()).st_ino != inode:
            handle.close()
            return False
        self.close()
        self.current, self.inode = handle, inode
        return True

    def anchor_matches(self, anchor):
        _, offset, digest = anchor
        self.current.seek(offset)
        line = self.current.readline(REPLAY_LINE + 1)
        return line.endswith(b'\n') and hashlib.sha256(line).hexdigest() == digest

    def start(self):
        files = self.segments()
        if not files:
            return
        if self.anchor:
            anchor = self.anchor
            matches = [item for item in files if item[0] == anchor[0]]
            if matches:
                if not self.open_segment(matches[0]):
                    return
                if self.anchor_matches(anchor):
                    self.anchor = None
                    return
            if not self.open_segment(files[0]):
                self.close()
                return
            self.anchor = None
            yield replay_gap(self.channel, 'cursor_outside_retained_files')
        elif self.open_segment(files[-1]):
            # Limit initial enrollment to the newest complete records. Reconnects
            # with a valid cursor instead replay every retained successor.
            end = self.current.seek(0, os.SEEK_END)
            start = max(0, end - 512 * 1024)
            self.current.seek(start)
            data = self.current.read(end - start)
            if start:
                first = data.find(b'\n')
                start += first + 1 if first >= 0 else len(data)
                data = data[first + 1:] if first >= 0 else b''
            lines = data.splitlines(keepends=True)
            self.current.seek(start + sum(map(len, lines[:-100])))

    def poll(self, limit=200):
        if self.current is None:
            yield from self.start()
        for _ in range(limit):
            if self.current is None:
                return
            offset = self.current.tell()
            raw = self.current.readline(REPLAY_LINE + 1)
            if len(raw) > REPLAY_LINE:
                # Never allocate a whole malformed line. Valid recorder output is
                # independently capped below this size.
                while raw and not raw.endswith(b'\n'):
                    raw = self.current.readline(REPLAY_LINE + 1)
                yield replay_gap(self.channel, 'oversize_record', offset=offset)
                continue
            if raw.endswith(b'\n'):
                try:
                    item = envelope(json.loads(raw))
                except (ValueError, TypeError, AttributeError):
                    yield replay_gap(self.channel, 'invalid_record', offset=offset)
                    continue
                item['resume'] = {self.channel: [self.inode, offset, hashlib.sha256(raw).hexdigest()]}
                yield item
                continue
            self.current.seek(offset)
            path = self.directory / self.name
            try:
                if path.stat().st_ino == self.inode:
                    return
            except FileNotFoundError:
                return
            files = self.segments()
            index = next((i for i, item in enumerate(files) if item[0] == self.inode), None)
            if index is None:
                yield replay_gap(self.channel, 'rotation_exceeded_retention')
                index = -1
            if index + 1 >= len(files) or not self.open_segment(files[index + 1]):
                return
            if raw:
                yield replay_gap(self.channel, 'incomplete_rotated_record', offset=offset)


def resume_state(token):
    try:
        state = json.loads(token) if token and len(token) <= 8192 else {}
    except ValueError:
        return {}
    if not isinstance(state, dict):
        return {}
    result = {}
    for channel in ('disk_health', 'disk_kernel', 'ram_health', 'ram_kernel'):
        value = state.get(channel)
        if (isinstance(value, list) and len(value) == 3
                and all(type(v) is int and 0 <= v < 2 ** 63 for v in value[:2])
                and isinstance(value[2], str) and re.fullmatch('[0-9a-f]{64}', value[2])):
            result[channel] = value
    cursor = state.get('journal')
    if isinstance(cursor, str) and re.fullmatch(r'[A-Za-z0-9;=_:-]{1,1024}', cursor):
        result['journal'] = cursor
    return result


def stream_checkpoint(explicit, original):
    """A forced SSH command discards argv. Read only the exact receiver's token."""
    if explicit is not None or not original or len(original) > 12288:
        return explicit
    try:
        words = shlex.split(original)
    except ValueError:
        return None
    expected = ['/usr/bin/python3', '-I', '/usr/local/lib/pendulum-diagnostics/reboot_health.py',
                '--stream', '--since-token']
    if len(words) == 6 and words[:-1] == expected and len(words[-1]) <= 8192:
        return words[-1]
    return None


def spool_followers(directory, prefix, state):
    followers = []
    for name in SPOOL_NAMES:
        channel = prefix + '_' + name.split('.')[0]
        backups = BACKUPS if channel == 'disk_health' else 3
        followers.append(SpoolFollower(directory, name, channel, backups, state.get(channel)))
    return followers


def disk_backfill(directory, state, output, done):
    """Disk reads may block in MMC. The RAM/journal export keeps its own loop."""
    followers = spool_followers(directory, 'disk', state)
    try:
        while not done.is_set():
            for follower in followers:
                for record in follower.poll(32):
                    while not done.is_set():
                        try:
                            output.put(record, timeout=.25)
                            break
                        except queue.Full:
                            continue
                    if done.is_set():
                        return
            done.wait(.25)
    except OSError as exc:
        # Reconnect from the last durable receiver checkpoint.
        while not done.is_set():
            try:
                output.put(('backfill_failed', type(exc).__name__), timeout=.25)
                return
            except queue.Full:
                continue
    finally:
        for follower in followers:
            follower.close()


def stream_records(directory, stop, since_token=None, live_directory=None):
    """Multiplex live samples, selected journal, and cursor-based durable replay."""
    state = resume_state(since_token)
    followers = spool_followers(live_directory or directory, 'ram' if live_directory else 'disk', state)
    output, done = queue.Queue(maxsize=16), threading.Event()
    if live_directory is not None:
        threading.Thread(target=disk_backfill, args=(directory, state, output, done), daemon=True).start()
    journal, selector, buffered = None, selectors.DefaultSelector(), b''
    cursor = state.get('journal')
    # Inclusive lookup lets us check the first returned entry against the
    # requested cursor. journalctl can seek to a neighbour after vacuuming.
    start = ['--cursor=' + cursor, '--no-tail'] if cursor else ['--lines=50']
    args = ['journalctl', '--follow', *start, '--no-pager', '--output=json', '_PID=1']
    # Independent evidence if the /dev/kmsg reader fails, plus its own diagnostic
    # errors. Keep this as an OR branch; kernel messages have no service unit.
    args.extend(('+', '_TRANSPORT=kernel'))
    for unit in ('systemd-journald.service', 'dbus.service', 'pendulum-health.service',
                 'pendulum-diagnostics-stress.service', *SERVICES):
        args.extend(('+', '_SYSTEMD_UNIT=' + unit))
    try:
        try:
            journal = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            os.set_blocking(journal.stdout.fileno(), False)
            selector.register(journal.stdout, selectors.EVENT_READ)
        except OSError as exc:
            yield envelope(identity('journal_unavailable', error=str(exc)))
            return
        if since_token and not state:
            yield replay_gap('receiver', 'no_usable_checkpoint_initial_tail_only')
        next_live = 0
        while not stop.is_set():
            for follower in followers:
                yield from follower.poll()
            for _ in range(32):
                try:
                    item = output.get_nowait()
                except queue.Empty:
                    break
                if isinstance(item, tuple):
                    yield replay_gap('disk', item[0], error=item[1])
                    return
                yield item
            if journal.poll() is not None:
                if cursor:
                    yield dict(replay_gap('journal', 'cursor_seek_failed'), reset_cursor='journal')
                yield envelope(identity('journal_unavailable', returncode=journal.returncode))
                return
            for key, _ in selector.select(0):
                buffered += os.read(key.fileobj.fileno(), 65536)
                while b'\n' in buffered:
                    line, buffered = buffered.split(b'\n', 1)
                    try:
                        item = json.loads(line)
                        position = item['__CURSOR']
                        selected = {k: item[k] for k in ('MESSAGE', 'SYSLOG_IDENTIFIER', '_PID',
                                    '_SYSTEMD_UNIT', '__REALTIME_TIMESTAMP', '__MONOTONIC_TIMESTAMP')
                                    if k in item}
                        event = dict(stream='journal', source_id='journal-' + position,
                                     boot_id=str(uuid.UUID(item['_BOOT_ID'])),
                                     monotonic_ns=int(item.get('__MONOTONIC_TIMESTAMP', 0)) * 1000,
                                     data=selected, resume={'journal': position})
                    except (ValueError, KeyError, TypeError):
                        yield replay_gap('journal', 'invalid_entry')
                        continue
                    if cursor is not None:
                        matched, cursor = position == cursor, None
                        if matched:
                            continue
                        yield replay_gap('journal', 'requested_entry_no_longer_retained')
                    yield event
                if len(buffered) > REPLAY_LINE:
                    buffered = b''
                    yield replay_gap('journal', 'oversize_entry')
            if time.monotonic() >= next_live:
                yield envelope(identity('stream_heartbeat', uptime=read('/proc/uptime')))
                next_live = time.monotonic() + 10
            stop.wait(.25)
    finally:
        done.set()
        for follower in followers:
            follower.close()
        selector.close()
        if journal and journal.poll() is None:
            journal.kill()
            try:
                journal.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass


def run(directory, once=False, runtime=Path('/run/pendulum'), live_directory=None):
    directory.mkdir(parents=True, exist_ok=True)
    os.umask(0o027)
    lock = (directory / 'recorder.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    stop, received = threading.Event(), []

    def stopping(signum, frame):
        received.append(signum)
        stop.set()
    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    try:
        previous = json.loads(read(directory / 'last-state.json') or 'null')
        if isinstance(previous, dict):
            previous = {key: previous.get(key) for key in
                        ('event', 'utc', 'monotonic', 'boot_id', 'system_state', 'signal')}
    except ValueError:
        previous = {'error': 'previous state could not be decoded'}
    writer = DiagnosticWriter(directory, live_directory) if live_directory is not None else None
    def emit(record, last_state=False):
        if writer:
            writer.emit(record, last_state=last_state)
        else:
            append(directory, record, last_state=last_state)
    record = sample()
    record.update(event='recorder_started', previous_state=previous)
    emit(record, last_state=True)
    if once:
        if writer:
            writer.close()
        return
    archive = Probe(lambda: archive_boot(directory, previous), timeout=3)
    archive.start(time.monotonic())
    threading.Thread(target=kernel_loop, args=(directory, stop, writer) if writer else (directory, stop), daemon=True).start()
    control, optional = Probe(service_probe), Probe(optional_probe, timeout=4)
    condition = Probe(condition_probe, timeout=4)
    acquisition = Probe(lambda: acquisition_probe(runtime))
    sensors = Probe(SensorStallCapture(runtime).sample, timeout=2)
    incidents = Incidents(directory, writer)
    heartbeat_due = control_due = optional_due = acquisition_due = condition_due = sensors_due = 0
    while not stop.is_set():
        now = time.monotonic()
        try:
            if now >= heartbeat_due:
                heartbeat = sample()
                if writer:
                    heartbeat['persistence'] = writer.status()
                emit(heartbeat, last_state=True)
                heartbeat_due = now + 10
            for probe, kind in ((control, 'service_probe'), (optional, 'optional_probe'),
                                (acquisition, 'acquisition_probe'), (condition, 'condition_probe')):
                value = probe.poll(now)
                if value is not None:
                    if probe is control:
                        incidents.control_result(value, now)
                    elif probe is acquisition:
                        value = incidents.acquisition_result(value, time.monotonic())
                    emit(identity(kind, result=value))
            sensor_snapshot = sensors.poll(now)
            if sensor_snapshot:
                emit(identity('sensor_stall_snapshot', result=sensor_snapshot))
            if now >= control_due and control.start(now):
                control_due = now + 10
            if now >= optional_due and optional.start(now):
                optional_due = now + 60
            if now >= acquisition_due and acquisition.start(now):
                acquisition_due = now + 10
            if now >= condition_due and condition.start(now):
                condition_due = now + 60
            if now >= sensors_due and sensors.start(now):
                sensors_due = now + SENSOR_CHECK_SECONDS
            incidents.poll(now)
            archived = archive.poll(now)
            if archived is not None and archived.get('error'):
                emit(identity('boot_archive_error', result=archived))
        except (OSError, ValueError) as exc:
            print(json.dumps({'event': 'recording_error', 'error': str(exc)}), flush=True)
        stop.wait(0.25)
    state = Probe(lambda: command(['systemctl', 'is-system-running'], timeout=1), timeout=1.5)
    state.start(time.monotonic())
    state.done.wait(1.5)
    value = state.poll(time.monotonic()) or {}
    system_state = value.get('output')
    emit(identity('shutdown_requested' if system_state == 'stopping' else 'recorder_stopped',
                  signal=received[-1] if received else None, system_state=system_state), last_state=True)
    if writer:
        writer.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=Path('/var/log/pendulum-health'))
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--runtime-directory', type=Path, default=Path('/run/pendulum'),
                        help='Direct acquisition status and receiver directory')
    parser.add_argument('--live-directory', type=Path, default=Path('/run/pendulum-health-live'))
    parser.add_argument('--stream', action='store_true')
    parser.add_argument('--since-token', help='Per-source durable receiver checkpoint')
    args = parser.parse_args()
    if args.stream:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *unused: stop.set())
        signal.signal(signal.SIGINT, lambda *unused: stop.set())
        try:
            token = stream_checkpoint(args.since_token, os.environ.get('SSH_ORIGINAL_COMMAND'))
            for value in stream_records(args.directory, stop, token, args.live_directory):
                print(json.dumps(value, separators=(',', ':')), flush=True)
        except BrokenPipeError:
            pass
    else:
        run(args.directory, args.once, args.runtime_directory, args.live_directory)
