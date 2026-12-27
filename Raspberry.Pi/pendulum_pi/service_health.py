"""Read-only, cached inventory of the Pi's station services."""

from contextlib import closing
from datetime import datetime, timezone
from itertools import islice
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import threading
import time

from .config import load_settings


STATION_ROOT = Path('/opt/pendulum')
PROC_ROOT = Path('/proc')
MOTION_ROOT = Path('/var/lib/pendulum-motion/continuous')
HEALTH_STATUS = Path('/var/log/pendulum-health/last-state.json')
CLOCK_FLOOR = Path('/var/lib/systemd/timesync/clock')
RECOVERY_STATUS = Path('/run/pendulum-i2c/status.json')
RECOVERY_STATES = {'idle', 'waiting', 'verifying', 'recovering', 'quiescing',
                   'exhausted', 'restore_failed', 'unavailable'}
MONITOR_STATES = RECOVERY_STATES | {'unknown', 'retrying', 'persistent'}
MONITOR_EVENTS = ('fault', 'persistent', 'attempt', 'released', 'failed', 'resumed')
MONITOR_COUNTERS = ('faults', 'persistent', 'attempts', 'releases', 'failures', 'resumed')
DIAGNOSTICS_RECEIPT = '/var/lib/pendulum-diagnostics/installed.json'
DIAGNOSTICS_FILES = {
    'pendulum-health.service': ('health', '/usr/local/lib/pendulum-diagnostics/reboot_health.py',
                                '/etc/systemd/system/pendulum-health.service'),
    'pendulum-clock-save.service': ('clock', '/usr/local/lib/pendulum-diagnostics/diagnostics_clock.py',
                                     '/etc/systemd/system/pendulum-clock-save.service',
                                     '/etc/systemd/system/pendulum-clock-save.timer'),
}

SERVICES = {
    'pendulum-raw.service': ('Raw Nano capture', 'Newest journal receipt'),
    'pendulum-acquire.service': ('Enrichment and recording', 'Latest committed measurement'),
    'pendulum-sensors.service': ('Environmental sensors', 'Both sensors sampled through'),
    'pendulum-motion.service': ('Case motion recorder', 'Last motion chunk written'),
    'pendulum-analyze.service': ('Analysis', 'Latest analyzed measurement'),
    'pendulum-web.service': ('LAN dashboard', 'Health response'),
    'pendulum-oled.service': ('OLED display', 'Last frame updated'),
    'pendulum-storage.service': ('Storage maintenance', 'Last successful storage pass'),
    'pendulum-i2c-recovery.service': ('I²C recovery', 'Last watchdog heartbeat'),
    'pendulum-health.service': ('Host diagnostics', 'Last diagnostic heartbeat'),
    'pendulum-clock-save.service': ('Boot clock save', 'Saved boot clock floor'),
    'pendulum-thingspeak.service': ('ThingSpeak upload', 'Last confirmed upload'),
    'gpsd.service': ('GPS receiver', 'Latest GPS report'),
    'chrony.service': ('Time synchronisation', 'Latest clock reference'),
}
TIMERS = {
    'pendulum-clock-save.service': 'pendulum-clock-save.timer',
    'pendulum-thingspeak.service': 'pendulum-thingspeak.timer',
}
SYSTEMD_PROPERTIES = (
    'FragmentPath', 'DropInPaths', 'NeedDaemonReload',
    'Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'NRestarts',
    'ExecMainStartTimestamp', 'ExecMainStartTimestampMonotonic', 'ExecStart',
    'NextElapseUSecRealtime', 'NextElapseUSecMonotonic', 'WatchdogTimestampMonotonic',
)
STATE = re.compile(r'[a-z][a-z0-9-]{0,31}')
REVISION = re.compile(r'[0-9a-f]{40}')
RELEASE_ID = re.compile(r'([a-f0-9]{12})-[0-9]{8}T[0-9]{6}Z-[0-9]+')
SYSTEMD_TIME = re.compile(r'[A-Za-z]{3} (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC')
SYSTEMD_DURATION = re.compile(r'(\d+(?:\.\d+)?)([a-z]+|µs)')
DURATION_UNIT = dict(w=604800, d=86400, h=3600, min=60, s=1, ms=.001, us=.000001, µs=.000001)
MAX_DOCUMENT = 1024 * 1024
DEPLOYMENT_TARGETS = {unit.removeprefix('pendulum-').removesuffix('.service')
                      for unit in SERVICES if unit.startswith('pendulum-')}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    return (value if type(value) in (float, int) and 0 <= value <= 2**63 - 1
            and math.isfinite(value) else None)


def _integer(value):
    return _number(value) if type(value) is int else None


def _uint(value):
    return int(value) if isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}', value) else None


def _state(value):
    return value if isinstance(value, str) and STATE.fullmatch(value) else None


def _epoch_iso(value):
    value = _number(value)
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='milliseconds')
    except (ValueError, OverflowError, OSError):
        return None


def _utc_epoch(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return _number(stamp.timestamp()) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _systemd_epoch(value):
    match = SYSTEMD_TIME.fullmatch(value or '')
    if match:
        return _utc_epoch(match[1] + '+00:00')
    return None


def _systemd_seconds(value):
    """Manager monotonic times are either microseconds or formatted durations."""
    number = _uint(value)
    if number is not None:
        return number / 1_000_000
    if not value or len(value) > 80:
        return None
    parts = value.split()
    total = 0
    for part in parts:
        match = SYSTEMD_DURATION.fullmatch(part)
        if match is None or match[2] not in DURATION_UNIT:
            return None
        total += float(match[1]) * DURATION_UNIT[match[2]]
    return _number(total)


def _small_file(path, limit=MAX_DOCUMENT):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            value = stream.read(limit + 1)
            return value if len(value) <= limit else None
    except OSError:
        return None


def _document(path, limit=MAX_DOCUMENT):
    try:
        return _mapping(json.loads(_small_file(path, limit) or b'null'))
    except (ValueError, RecursionError):
        return {}


def _recent_deployments(root):
    """Project a bounded tail of the local deployment ledger into the public inventory."""
    history = _document(root / 'deployment-history.json', limit=65536)
    events = history.get('events')
    if type(history.get('schema')) is not int or history['schema'] != 1 or not isinstance(events, list):
        return []
    recent = []
    for event in reversed(events[-12:]):
        event = _mapping(event)
        utc = _epoch_iso(_utc_epoch(event.get('utc')))
        revision, targets, result = (event.get(key) for key in ('revision', 'targets', 'result'))
        if (utc is None or not isinstance(revision, str) or not REVISION.fullmatch(revision)
                or not isinstance(targets, list) or len(targets) > len(DEPLOYMENT_TARGETS)
                or not all(isinstance(name, str) and name in DEPLOYMENT_TARGETS for name in targets)
                or result not in ('activated', 'rolled_back', 'failed')):
            continue
        recent.append(dict(utc=utc, revision=revision, targets=targets, result=result,
                           full=event.get('route') == 'full'))
    return recent


def _mtime(path):
    try:
        info = path.lstat()
        return info.st_mtime if stat.S_ISREG(info.st_mode) else None
    except OSError:
        return None


def _read_units():
    """One read-only query for a fixed list of units. No journal or sudo access."""
    try:
        result = subprocess.run(
            ['/usr/bin/systemctl', 'show', '--no-pager', '--all',
             '--property=' + ','.join(SYSTEMD_PROPERTIES), *SERVICES, *TIMERS.values()],
            capture_output=True, timeout=2,
            env={**os.environ, 'LC_ALL': 'C', 'TZ': 'UTC', 'SYSTEMD_COLORS': '0'},
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    # systemctl can exit nonzero yet return information for installed units.
    if len(result.stdout) > 65536:
        return {}
    units = {}
    for block in result.stdout.decode('utf-8', errors='replace').split('\n\n'):
        properties = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        unit = properties.get('Id')
        if unit in SERVICES or unit in TIMERS.values():
            units[unit] = properties
    return units


def _managed_venv(path, root):
    if not path or len(path) > 512:
        return None
    executable = Path(path)
    if not re.fullmatch(r'python(?:\d+(?:\.\d+)?)?', executable.name) or executable.parent.name != 'bin':
        return None
    venv = executable.parent.parent
    if venv in (root / 'venv', root / 'raw-venv'):
        return venv
    if venv.name == 'venv' and venv.parent.parent == root / 'releases' and RELEASE_ID.fullmatch(venv.parent.name):
        return venv
    return None


def _revision(properties, root, proc):
    # Inspect only the executable path. Commands can contain private arguments.
    command = properties.get('ExecStart', '')
    match = re.match(r'\{\s+path=([^\s;]+)\s+;', command)
    loaded = _managed_venv(match[1] if match else None, root)
    pid = _uint(properties.get('MainPID'))
    running = None
    if pid:
        cmdline = _small_file(proc / str(pid) / 'cmdline', limit=16384) or b''
        running = _managed_venv(os.fsdecode(cmdline.split(b'\0', 1)[0]), root)
    # An explicit release path remains meaningful even if a general installer
    # repointed /opt/pendulum/venv or reloaded systemd's next launch command.
    if running is not None and running.name == 'venv' and running.parent.parent == root / 'releases':
        venv = running
    else:
        venv = loaded
    if venv is None:
        return None
    try:
        installed = venv.resolve(strict=True)
        if pid and installed != venv and venv == running == loaded:
            started = _systemd_epoch(properties.get('ExecMainStartTimestamp'))
            if started is None or venv.lstat().st_mtime >= started + 1:
                # The process was started through a symlink since moved to
                # another release. The present target cannot tell us its SHA.
                return None
    except (OSError, RuntimeError, ValueError):
        return None
    release = installed.parent
    identity = RELEASE_ID.fullmatch(release.name)
    if installed.name == 'venv' and release.parent == root / 'releases' and identity:
        raw = _small_file(release / 'source-revision.txt', 100)
    elif installed == venv == root / 'venv':
        raw = _small_file(root / 'source-revision.txt', 100)
    else:
        return None
    revision = (raw or b'').decode('ascii', errors='replace').strip()
    if REVISION.fullmatch(revision) and (identity is None or revision.startswith(identity[1])):
        return revision
    return None


def _next_run(timer, epoch, monotonic):
    if timer.get('ActiveState') != 'active':
        return None
    calendar = _systemd_epoch(timer.get('NextElapseUSecRealtime'))
    deadline = _systemd_seconds(timer.get('NextElapseUSecMonotonic'))
    return _epoch_iso(min((value for value in (
        calendar, epoch + deadline - monotonic if deadline and deadline >= monotonic else None)
        if value is not None and value >= epoch), default=None))


def _backlog(count, unit):
    count = _number(count)
    return {'count': count, 'unit': unit} if count is not None else None


def _motion_written(pid, now, root):
    """Look only in the live process's directories for recent minute chunks."""
    if not pid:
        return None
    minute = int(now) // 60 * 60
    candidates = (minute, minute - 60, minute - 120)
    for day in dict.fromkeys(datetime.fromtimestamp(when, timezone.utc).date().isoformat() for when in candidates):
        try:
            with os.scandir(root / day) as entries:
                for entry in islice(entries, 256):
                    session = re.fullmatch(r'session-(\d{1,12}-' + str(pid) + r')-[a-z0-9_]+', entry.name)
                    if session and entry.is_dir(follow_symlinks=False):
                        latest = max((stamp for when in candidates
                                      if (stamp := _mtime(Path(entry.path) / f'raw-{session[1]}-{when}.csv.gz')) is not None),
                                     default=None)
                        if latest is not None:
                            return latest
        except OSError:
            continue
    return None


def _journal_receipt(data_dir, last_id):
    if last_id is None:
        return None
    # One indexed read. A write-lock conflict returns promptly and the
    # cached row retains the previous observed receipt.
    try:
        with closing(sqlite3.connect((data_dir / 'nano-inbox.sqlite3').absolute().as_uri() + '?mode=ro',
                                     uri=True, timeout=.05)) as db:
            row = db.execute('SELECT epoch FROM events WHERE id=?', (last_id,)).fetchone()
            return row[0] if row else None
    except sqlite3.Error:
        return None


def _nano_backlog(raw, ack):
    if raw.get('logging_enabled') is not True:
        return None
    first, last = _integer(raw.get('first_id')), _integer(raw.get('last_id'))
    ack_id = _integer(ack.get('id'))
    if first is None or last is None:
        return _backlog(0, 'receipts') if ('first_id' in raw and raw['first_id'] is None
                                           and 'last_id' in raw and raw['last_id'] is None) else None
    if (ack_id is None or not raw.get('identity') or ack.get('identity') != raw['identity']
            or ack_id < first - 1 or last < first):
        # Early after boot, the runtime acknowledgement may be missing while
        # the durable segment manifest already contains the replay cursor.
        return None
    return _backlog(max(0, last - ack_id), 'receipts')


def _evidence(settings, config_dir, properties, epoch, monotonic):
    def wall(value, sample=None, stamp=None):
        value = _number(value)
        if value is None or value > monotonic:
            return None
        sample, stamp = _number(sample), _utc_epoch(stamp)
        if sample is not None and stamp is not None and value <= sample:
            return stamp - (sample - value)
        return epoch - (monotonic - value)

    def watchdog(unit):
        state = properties.get(unit, {})
        heartbeat = _systemd_seconds(state.get('WatchdogTimestampMonotonic'))
        started = _systemd_seconds(state.get('ExecMainStartTimestampMonotonic'))
        # systemd initializes the timestamp when starting the watchdog.
        if heartbeat and started and heartbeat - started > 1:
            return wall(heartbeat)
        return None

    runtime = settings.runtime_dir
    raw = _document(runtime / 'nano-receiver.json')
    transport = _mapping(raw.get('transport'))
    raw_age = _number(raw.get('updated_monotonic'))
    raw_fresh = raw_age is not None and 0 <= monotonic - raw_age <= 5
    ack = _document(runtime / 'nano-consumed.json')

    acquire = _document(runtime / 'status.json')
    logging = _mapping(acquire.get('logging'))
    analysis = _document(runtime / 'analysis.json')
    analysis_health = _mapping(analysis.get('health'))
    analysis_result = _mapping(analysis.get('result'))
    sensors = _document(runtime / 'sensors.json')
    sensor_samples = [_number(_mapping(sensors.get(name)).get('last_good_monotonic'))
                      for name in ('sht4x', 'bmp280')]
    oled = _document(runtime / 'oled.json')
    storage = _document(runtime / 'storage.json')
    host = _document(HEALTH_STATUS)
    cloud = _document(config_dir / 'thingspeak' / 'publication.json')
    gps = _mapping(acquire.get('gps_health'))
    clock = _mapping(acquire.get('time_health'))
    observed = _utc_epoch(acquire.get('updated_utc'))
    gps_age = _number(gps.get('report_age_seconds'))
    clock_age = _number(clock.get('reference_age_seconds'))
    unit_pid = _uint(properties.get('pendulum-motion.service', {}).get('MainPID'))
    analysis_sample = _number(analysis.get('published_monotonic'))
    analysis_fresh = analysis_sample is not None and 0 <= monotonic - analysis_sample <= 10
    storage_sample = _utc_epoch(storage.get('updated_utc'))
    storage_fresh = storage_sample is not None and 0 <= epoch - storage_sample <= max(15, 3 * settings.storage_interval_seconds)
    successful = {
        'pendulum-raw.service': _journal_receipt(settings.data_dir, _integer(raw.get('last_id'))) if raw_fresh else None,
        'pendulum-acquire.service': _mapping(logging.get('committed_capture')).get('epoch'),
        'pendulum-analyze.service': analysis_result.get('observed_epoch'),
        'pendulum-motion.service': _motion_written(unit_pid, epoch, MOTION_ROOT),
        'pendulum-oled.service': wall(oled.get('last_good_monotonic')),
        'pendulum-sensors.service': wall(min(sensor_samples), sensors.get('updated_monotonic'), sensors.get('updated_utc'))
                                    if all(v is not None for v in sensor_samples) else None,
        'pendulum-storage.service': storage_sample if storage.get('errors') == [] else None,
        'pendulum-i2c-recovery.service': watchdog('pendulum-i2c-recovery.service'),
        'pendulum-health.service': _utc_epoch(host.get('utc')) or watchdog('pendulum-health.service'),
        'pendulum-clock-save.service': _mtime(CLOCK_FLOOR),
        'pendulum-thingspeak.service': _utc_epoch(_mapping(cloud.get('last_success')).get('updated_utc')),
        'gpsd.service': observed - gps_age if observed is not None and gps_age is not None and gps.get('fresh') is True else None,
        'chrony.service': observed - clock_age if observed is not None and clock_age is not None
                          and clock.get('status') == 'synchronized' and clock.get('fresh') is True else None,
    }
    backlog = {
        'pendulum-raw.service': _backlog(_integer(transport.get('queued')), 'queued events') if raw_fresh else None,
        'pendulum-acquire.service': _nano_backlog(raw, ack) if raw_fresh else None,
        'pendulum-analyze.service': _backlog(analysis_health.get('processing_lag_seconds'), 'seconds of lag') if analysis_fresh else None,
        'pendulum-storage.service': _backlog(_integer(storage.get('pending_segments')), 'segments') if storage_fresh else None,
    }
    return successful, backlog


def _trusted_file(path, limit, *, contents=False, cache=None, owner=0):
    """Read a fixed local file. Reuse hashes while its trusted metadata matches."""
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != owner or parent.st_mode & 0o022:
        raise ValueError('Untrusted diagnostics directory')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022
                or info.st_size > limit):
            raise ValueError('Untrusted diagnostics file')
        signature = (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns)
        if cache is not None and path in cache and cache[path][0] == signature:
            return cache[path][1], max(info.st_mtime, info.st_ctime)
        data = stream.read(limit + 1)
        if len(data) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise ValueError('Diagnostics file changed')
        value = data if contents else hashlib.sha256(data).hexdigest()
        if cache is not None:
            cache[path] = signature, value
        return value, max(info.st_mtime, info.st_ctime)


def _diagnostic_revisions(properties, proc, cache, *, filesystem=Path('/'), owner=0):
    """Verify known installed bytes against the independently installed host receipt."""
    def installed(path, limit, **options):
        return _trusted_file(filesystem / path.lstrip('/'), limit, owner=owner, **options)

    verified = {}
    try:
        raw, _ = installed(DIAGNOSTICS_RECEIPT, 8192, contents=True)
        receipt = _mapping(json.loads(raw))
    except (OSError, ValueError, RecursionError):
        return verified
    hashes = _mapping(receipt.get('files'))
    for unit, (component, script, *units) in DIAGNOSTICS_FILES.items():
        revision = (_mapping(receipt.get('component_revisions')).get(component)
                    if 'component_revisions' in receipt else receipt.get('revision'))
        if not isinstance(revision, str) or not REVISION.fullmatch(revision):
            continue
        state = properties.get(unit, {})
        loaded = [properties.get(Path(path).name, {}) for path in units]
        if any(info.get('FragmentPath') != path or info.get('DropInPaths') != ''
               or info.get('LoadState') != 'loaded' or info.get('NeedDaemonReload') != 'no'
               for path, info in zip(units, loaded)):
            continue
        try:
            files = {path: installed(path, 262144, cache=cache) for path in (script, *units)}
        except (OSError, ValueError):
            continue
        if any(digest != hashes.get(path) for path, (digest, _) in files.items()):
            continue
        argv = ['/usr/bin/python3', '-I', script] + (['--save'] if component == 'clock' else [])
        launch = re.match(r'^\{\s+path=([^\s;]+)\s+;\s+argv\[\]=([^;]+?)\s+;',
                          state.get('ExecStart', ''))
        if not launch or launch[1] != argv[0] or launch[2] != ' '.join(argv):
            continue
        if state.get('ActiveState') == 'inactive' and component == 'clock':
            verified[unit] = revision, 'next_run'
        elif state.get('ActiveState') == 'active':
            pid = _uint(state.get('MainPID'))
            cmdline = _small_file(proc / str(pid) / 'cmdline', 1024) if pid else None
            started = _systemd_epoch(state.get('ExecMainStartTimestamp'))
            if (cmdline == b'\0'.join(os.fsencode(arg) for arg in argv) + b'\0'
                    and started is not None and files[script][1] <= started):
                verified[unit] = revision, 'running'
    return verified


def _recovery_status(active, start, epoch, monotonic):
    if active != 'active' or not start:
        return None
    saved = _document(RECOVERY_STATUS, 8192)
    updated = _number(saved.get('updated_monotonic'))
    state, attempts, blocked = (saved.get(k) for k in ('state', 'attempts', 'blocked'))
    pending = saved.get('pending_restore', False)
    if (updated is None or not start <= updated <= monotonic
            or not isinstance(state, str) or state not in RECOVERY_STATES
            or type(attempts) is not int or not 0 <= attempts <= 2
            or type(blocked) is not bool or type(pending) is not bool):
        return None
    return dict(state=state, attempts=attempts, blocked=blocked, pending_restore=pending,
                updated_utc=_epoch_iso(epoch - (monotonic - updated)))


def _recovery_buses(active, start, epoch, monotonic):
    if active != 'active' or not start:
        return None
    # The helper writes on transitions. An idle snapshot stays current for its invocation.
    saved = _document(RECOVERY_STATUS.with_name('monitor.json'), 8192)
    updated = _number(saved.get('updated_monotonic'))
    if updated is None or not start <= updated <= monotonic:
        return None
    buses = {}
    for number in ('0', '1'):
        bus = _mapping(_mapping(saved.get('buses')).get(number))
        mode, state = bus.get('mode'), bus.get('state')
        counters = {key: _integer(bus.get(key)) for key in MONITOR_COUNTERS}
        if (mode not in ('monitor', 'automatic', 'unavailable') or not isinstance(state, str)
                or state not in MONITOR_STATES or None in counters.values()):
            continue
        event, stamp = bus.get('last_event'), _utc_epoch(bus.get('last_event_utc'))
        valid_event = event in MONITOR_EVENTS and stamp is not None and stamp <= epoch
        buses[number] = dict(mode=mode, state=state, **counters,
                             last_event=event if valid_event else None,
                             last_event_utc=_epoch_iso(stamp) if valid_event else None)
    return buses or None


def _service_row(unit, properties, timer, epoch, monotonic, *, root, proc):
    start = _systemd_seconds(properties.get('ExecMainStartTimestampMonotonic'))
    state = _state(properties.get('ActiveState'))
    if properties.get('LoadState') == 'not-found':
        state = 'not-found'
    row = dict(
        unit=unit, label=SERVICES[unit][0], active_state=state,
        sub_state=_state(properties.get('SubState')),
        revision=None if unit in DIAGNOSTICS_FILES else _revision(properties, root, proc),
        uptime_seconds=round(monotonic - start) if state == 'active' and start and start <= monotonic else None,
        restart_count=_uint(properties.get('NRestarts')) if state != 'not-found' else None,
        last_success_utc=None, last_success_label=SERVICES[unit][1],
        backlog=None, next_run_utc=_next_run(timer, epoch, monotonic),
    )
    if unit == 'pendulum-i2c-recovery.service':
        row['recovery'] = _recovery_status(state, start, epoch, monotonic)
        row['recovery_buses'] = _recovery_buses(state, start, epoch, monotonic)
    return row


class ServiceHealth:
    """At most one test of service state per interval, only while viewed."""

    def __init__(self, config_path, *, interval=10, root=STATION_ROOT, proc=PROC_ROOT):
        self.config_path = Path(config_path)
        self.interval, self.root, self.proc = interval, root, proc
        self.lock = threading.Lock()
        self.next_probe = 0
        self.diagnostic_hashes = {}
        self.probing = False
        self.cached = dict(sampled_utc=None, deployments=[], services=[
            _service_row(unit, {}, {}, 0, 0, root=root, proc=proc) for unit in SERVICES
        ])

    def _probe(self):
        try:
            properties = _read_units()
            epoch, monotonic = time.time(), time.monotonic()
            try:
                settings = load_settings(self.config_path)
                successful, backlog = _evidence(settings, self.config_path.parent, properties, epoch, monotonic)
            except (OSError, TypeError, ValueError, OverflowError):
                successful, backlog = {}, {}
            prior = {row['unit']: row['last_success_utc'] for row in self.cached['services']}
            diagnostics = _diagnostic_revisions(properties, self.proc, self.diagnostic_hashes)
            services = []
            for unit in SERVICES:
                row = _service_row(unit, properties.get(unit, {}), properties.get(TIMERS.get(unit), {}),
                                   epoch, monotonic, root=self.root, proc=self.proc)
                if unit in DIAGNOSTICS_FILES:
                    row['revision'], row['revision_scope'] = diagnostics.get(unit, (None, None))
                row.update(last_success_utc=_epoch_iso(successful.get(unit)) or prior[unit],
                           backlog=backlog.get(unit))
                services.append(row)
            deployments = _recent_deployments(self.root)
            with self.lock:
                self.cached = dict(sampled_utc=_epoch_iso(epoch), services=services, deployments=deployments)
        finally:
            with self.lock:
                self.next_probe = time.monotonic() + self.interval
                self.probing = False

    def snapshot(self):
        with self.lock:
            if not self.probing and time.monotonic() >= self.next_probe:
                self.probing = True
                threading.Thread(name='service-health', target=self._probe, daemon=True).start()
            # Copies let the endpoint attach the time of its own response.
            current = dict(self.cached, refreshing=self.probing,
                           services=[dict(row) for row in self.cached['services']])
        for row in current['services']:
            if row['unit'] == 'pendulum-web.service':
                row['last_success_utc'] = _epoch_iso(time.time())
        return current
