"""Bounded passive observations. Nothing read here authorizes GPIO operations."""
from datetime import datetime, timezone
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
import time

from .common import atomic_json, read_json
from .i2c_bus import RECOVERY_DIR

MOTION_GROUP = Path('/sys/fs/cgroup/system.slice/pendulum-motion.service/cgroup.procs')
EVENTS = Path('/var/lib/pendulum-i2c/recovery/bus-events.jsonl')
COUNTERS = {'fault': 'faults', 'persistent': 'persistent', 'attempt': 'attempts',
            'released': 'releases', 'failed': 'failures', 'resumed': 'resumed'}


def motion_stream():
    """Read only the open writer, including at midnight. No archive searches."""
    with MOTION_GROUP.open() as members:
        pid = members.readline(20).strip()
    if not pid.isdecimal():
        return None
    locked = False
    stream = None
    for fd in islice((Path('/proc') / pid / 'fd').iterdir(), 128):
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if re.fullmatch('/run/pendulum/motion-i2c-0-1[89].lock', target):
            locked = True
        if (target.startswith('/var/lib/pendulum-motion/continuous/')
                and target.endswith('/events.jsonl') and f'-{pid}-' in target):
            stream = fd
    return stream if locked else None


def append_event(path, data):
    # One rotation, independent of acquisition logs. Only fixed fields are copied.
    if path.exists() and path.stat().st_size >= 128 * 1024:
        path.replace(path.with_suffix('.jsonl.1'))
    with path.open('a') as out:
        out.write(json.dumps(data, separators=(',', ':')) + '\n')


def clients_healthy(since, now, runtime=Path('/run/pendulum')):
    # Confirm fresh measurements, separately from an electrical release.
    for name in ('sensors', 'oled'):
        try:
            fd = os.open(runtime / (name + '.json'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return False
                data = json.loads(stream.read(16384))
            rows = [data['sht4x'], data['bmp280']] if name == 'sensors' else [data]
            if any(row['ok'] is not True or not since < row['last_good_monotonic'] <= now
                   or now - row['last_good_monotonic'] > 65 for row in rows):
                return False
        except (TypeError, ValueError, KeyError, OSError, RecursionError):
            return False
    return True


class Monitor:
    def __init__(self, directory=RECOVERY_DIR, events=EVENTS):
        self.path = directory / 'monitor.json'
        self.events = events
        saved = read_json(self.path, {}) or {}
        self.buses = {}
        for key, mode in [('0', 'monitor'), ('1', 'automatic')]:
            old = saved.get('buses', {}).get(key, {})
            row = dict.fromkeys(COUNTERS.values(), 0)
            row.update(last_event=None, last_event_utc=None)
            row.update({k: old[k] for k in row if k in old})
            self.buses[key] = dict(row, mode=mode, state='unknown')
        self.cursor = saved.get('motion_cursor')
        if self.cursor:
            self.buses['0']['state'] = saved['buses']['0']['state']
        self.next_read = 0
        self.dirty = True
        self.awaiting = saved.get('awaiting', {})
        self.next_clients = 0
        self.last_logged = {}

    def state(self, key, value):
        if self.buses[key]['state'] != value:
            self.buses[key]['state'] = value
            self.dirty = True

    def event(self, key, kind, result=None):
        now = time.monotonic()
        row = self.buses[key]
        row[COUNTERS[kind]] += 1
        stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
        row.update(last_event=kind, last_event_utc=stamp)
        self.dirty = True
        if kind == 'fault':
            self.awaiting.setdefault(key, now)
        # Avoid disk writes for every retry of a disconnected sensor.
        if kind == 'fault' and now - self.last_logged.get(key, -60) < 60:
            return
        if kind == 'fault':
            self.last_logged[key] = now
        entry = dict(utc=stamp, bus=int(key), event=kind, total=row[COUNTERS[kind]])
        if result:
            entry['result'] = result
        try:
            append_event(self.events, entry)
        except OSError:
            pass  # Recording and electrical recovery do not depend on telemetry.

    def fault(self, key):
        pending = key in self.awaiting
        self.event(key, 'fault')
        if not pending:
            self.state(key, 'retrying')
        elif self.buses[key]['state'] == 'retrying':
            self.event(key, 'persistent')
            self.state(key, 'persistent')

    def resumed(self, key):
        if self.awaiting.pop(key, None) is not None:
            self.event(key, 'resumed')
        self.state(key, 'idle')

    def observe_motion(self, stream):
        if stream is None:
            self.state('0', 'unknown')
            return
        with os.fdopen(os.open(stream, os.O_RDONLY | os.O_NONBLOCK), 'rb') as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise ValueError('Expected motion event log')
            identity = [st.st_dev, st.st_ino]
            if not self.cursor or self.cursor[:2] != identity:
                # Establish a baseline without counting historical faults.
                offset = max(0, st.st_size - 16384)
                baseline = True
            else:
                offset = self.cursor[2]
                baseline = False
            if st.st_size < offset or st.st_size - offset > 65536:
                self.state('0', 'unknown')
                self.cursor = None
                return
            handle.seek(offset)
            data = handle.read(65536)
        if time.time() - st.st_mtime > 135:
            self.state('0', 'unknown')
        for line in data.splitlines(keepends=True):
            if not line.endswith(b'\n'):
                break
            offset += len(line)
            try:
                event = json.loads(line)
                kind = event.get('kind')
                if not -2 <= time.time() - event['host_epoch'] <= 135:
                    continue
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                continue
            if kind == 'i2c_error':
                if baseline and self.cursor is None:
                    self.state('0', 'retrying')
                else:
                    self.fault('0')
            elif kind == 'generation' or (kind == 'raw_trial_chunk' and '0' not in self.awaiting):
                self.resumed('0')
        self.cursor = [*identity, offset]

    def tick(self, shared):
        now = time.monotonic()
        if now >= self.next_read:
            self.next_read = now + 5
            try:
                self.observe_motion(motion_stream())
            except (OSError, ValueError, OverflowError):
                self.state('0', 'unknown')
        if '1' in self.awaiting and shared['state'] == 'idle' and now >= self.next_clients:
            self.next_clients = now + 5
            if clients_healthy(self.awaiting['1'], now):
                self.resumed('1')
        if (shared['state'] in ('quiescing', 'recovering', 'waiting', 'exhausted')
                and self.buses['1']['state'] == 'retrying'):
            self.event('1', 'persistent')
        if shared['state'] != 'idle' or '1' not in self.awaiting:
            self.state('1', shared['state'])
        elif self.buses['1']['state'] not in ('retrying', 'persistent'):
            self.state('1', 'persistent')
        if self.dirty:
            try:
                atomic_json(self.path, dict(updated_monotonic=now, buses=self.buses,
                                            motion_cursor=self.cursor, awaiting=self.awaiting))
                self.path.chmod(0o640)
                self.dirty = False
            except OSError:
                pass
