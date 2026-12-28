#!/usr/bin/env python3
"""Activate reviewed service combinations with shared preflight, provenance and rollback."""
import argparse
import ast
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
import math
import os
from pathlib import Path
import pwd
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
from release_manifest import verify, verify_backup_status
from source_revision import source_revision
from capture_continuity import paths as recording_paths
import publisher_activation as publisher
import worker_contracts
import bus_guard
from component_deployment import (route_policy, OLED_SOURCE, SENSOR_SOURCE, dispatch_legacy,
                                  oled_module_contract, override_state, override_text, peripheral_changes,
                                  service_label, service_paths, service_release, worker_source)

_spec = importlib.util.spec_from_file_location('_logbook_web_helpers', Path(__file__).with_name('activate-web.py'))
web = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web)
ROOT, CONFIG, UNITS = web.ROOT, web.CONFIG, web.UNITS
WEB, STORAGE, DROPIN, ID = web.WEB, web.STORAGE, web.DROPIN, web.ID
ANALYSIS = 'pendulum-analyze.service'
ANALYSIS_DROPIN = '90-pendulum-analysis-release.conf'
TARGETS = (ANALYSIS, WEB)
PUBLISHER = publisher.SERVICE
ACQUIRE = 'pendulum-acquire.service'
SENSORS = 'pendulum-sensors.service'
OLED = 'pendulum-oled.service'
WORKER_IMPORTS = {ACQUIRE: ('pendulum_pi.service', 'pendulum_pi.gps_health'),
                  STORAGE: ('pendulum_pi.storage',),
                  SENSORS: ('pendulum_pi.peripherals', 'pendulum_pi.sensor_history'),
                  web.MOTION: ('pendulum_pi.motion_logger', 'pendulum_pi.motion_recording'),
                  OLED: ('pendulum_pi.peripherals', 'pendulum_pi.oled', 'pendulum_pi.font5x7')}
systemctl, digest, atomic_bytes = web.systemctl, web.digest, web.atomic_bytes
_activation_started = 0.0


def _shared():
    # Reuse audited web/storage helpers without sharing a mutable environment
    # pointer. Explicit bindings also make filesystem/systemd doubles testable.
    web.ROOT, web.CONFIG, web.UNITS = ROOT, CONFIG, UNITS
    web.systemctl, web.verify = systemctl, verify


def allowed_source(name):
    return web.web_source(name) or worker_source(name) or name in {
        publisher.SOURCE, 'pi/pendulum_pi/storage.py',
        'pi/pendulum_pi/gps_health.py', 'pi/pendulum_pi/service.py',
        'pi/pendulum_pi/analysis.py', 'pi/pendulum_pi/logbook.py',
        'runtime/pendulum_analysis/operator_context.py',
        'pi/pendulum_analysis/operator_context.py'}


def compatible(baseline, candidate):
    web.compatible(baseline, candidate, allowed_source=allowed_source,
                   build_prefixes=(('pi/build/lib/', 'pi/'), ('runtime/build/lib/', 'runtime/')))
    for name in baseline['environment'].keys() | candidate['environment'].keys():
        if web.re.fullmatch(r'bin/python(?:\d+(?:\.\d+)?)?', name):
            if baseline['environment'].get(name) != candidate['environment'].get(name):
                raise ValueError('Prepared Python interpreter differs from the producer baseline')


OBSERVER = '''if time.monotonic() >= next_logbook_observation:
    try:
        observe_runtime(app.settings.data_dir, saved_status(app.settings))
        app.health.pop('logbook_error', None)
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        app.health['logbook_error'] = str(error)
    next_logbook_observation = time.monotonic() + 5
'''


def analysis_contract(baseline_release, release, baseline, candidate):
    """Allow scheduling-only changes or the reviewed additive observer, always checking context."""
    def tree(root, manifest):
        paths = [name for name in manifest['environment']
                 if name.endswith('/site-packages/pendulum_pi/analysis.py')]
        if len(paths) != 1:
            raise ValueError('Exactly one installed analysis source is required')
        return ast.parse((root / 'venv' / paths[0]).read_text())
    old, new = tree(baseline_release, baseline), tree(release, candidate)
    dump = lambda node: ast.dump(node, include_attributes=False)
    if dump(old) != dump(new):
        try:
            observer_contract(old, new)
        except ValueError:
            source = 'pi/pendulum_pi/analysis.py'
            if baseline.get('source', {}).get(source) == candidate.get('source', {}).get(source):
                raise
            worker_contracts.analysis_contract(baseline_release, release, baseline, candidate)
    context_contract(baseline_release, release, baseline, candidate)


def observer_contract(old, new):
    dump = lambda node: ast.dump(node, include_attributes=False)
    approved = [ast.parse(line).body[0] for line in (
        'from .logbook import observe_runtime', 'from .results import saved_status',
        'next_logbook_observation = 0.0', OBSERVER)]
    # Removing the right statements from a wrong function/loop is insufficient:
    # require their reviewed execution locations before comparing the remainder.
    imports = [node for node in new.body if dump(node) in {dump(n) for n in approved[:2]}]
    runs = [node for node in new.body if isinstance(node, ast.FunctionDef) and node.name == 'run_analysis']
    if len(imports) != 2 or len(runs) != 1:
        raise ValueError('Logbook observer imports/function placement differs from the reviewed contract')
    run = runs[0]
    placements = {}
    for parent in ast.walk(run):
        for _, value in ast.iter_fields(parent):
            if isinstance(value, list):
                for index, node in enumerate(value):
                    if isinstance(node, ast.AST):
                        placements[id(node)] = (parent, value, index)
    initializers = [node for node in ast.walk(run) if dump(node) == dump(approved[2])]
    observers = [node for node in ast.walk(run) if dump(node) == dump(approved[3])]
    if len(initializers) != 1 or len(observers) != 1:
        raise ValueError('Exactly one reviewed logbook observer/initializer is required')
    _, body, index = placements[id(initializers[0])]
    expected_app = dump(ast.parse('app = Analysis(settings)').body[0])
    if index == 0 or dump(body[index - 1]) != expected_app:
        raise ValueError('Logbook observer initializer must follow analysis construction')
    parent, body, index = placements[id(observers[0])]
    if (not isinstance(parent, ast.While)
            or dump(parent.test) != dump(ast.parse('not stop.is_set()', mode='eval').body)
            or index + 1 >= len(body) or dump(body[index + 1]) != dump(ast.parse('app.publish()').body[0])):
        raise ValueError('Logbook observer must run in the analysis loop immediately before publication')
    expected = {dump(node) for node in approved}
    counts = {key: 0 for key in expected}
    class StripObserver(ast.NodeTransformer):
        def visit(self, node):
            key = dump(node)
            if key in expected:
                counts[key] += 1
                return None
            return super().visit(node)
    stripped = StripObserver().visit(new)
    if any(count != 1 for count in counts.values()) or dump(old) != dump(stripped):
        raise ValueError('Analysis differs beyond the approved additive logbook observer')


def context_contract(baseline_release, release, baseline, candidate):
    dump = lambda node: ast.dump(node, include_attributes=False)
    # This shared helper also contains offline report formatting. Only those
    # three report functions may differ; its live context loader stays fixed.
    def context_tree(root, manifest):
        paths = [name for name in manifest['environment']
                 if name.endswith('/site-packages/pendulum_analysis/operator_context.py')]
        if len(paths) != 1:
            raise ValueError('Exactly one installed operator context source is required')
        result = ast.parse((root / 'venv' / paths[0]).read_text())
        reports = [node for node in result.body if isinstance(node, ast.FunctionDef)
                   and node.name in {'context_html', 'context_markdown', 'apply_operator_context'}]
        if len(reports) != 3 or len({node.name for node in reports}) != 3:
            raise ValueError('Expected exactly three offline operator context report helpers')
        for node in reports:
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            defaults = [*node.args.defaults, *(value for value in node.args.kw_defaults if value is not None)]
            if (node.decorator_list or node.returns is not None
                    or any(argument.annotation is not None for argument in arguments)
                    or any(not isinstance(value, ast.Constant) for value in defaults)):
                raise ValueError('Offline report definitions must have no import-time execution hooks')
        result.body = [node for node in result.body if not (isinstance(node, ast.FunctionDef)
                       and node.name in {'context_html', 'context_markdown', 'apply_operator_context'})]
        return result
    if dump(context_tree(baseline_release, baseline)) != dump(context_tree(release, candidate)):
        raise ValueError('Operator context differs outside the reviewed offline report helpers')


def dropin_text(release, service=WEB):
    return override_text(release, service_name(service), CONFIG)


def service_name(unit):
    return unit.removeprefix('pendulum-').removesuffix('.service')


def snapshot(baseline_release, targets=TARGETS):
    return {unit: web.stable_unit_properties(systemctl(
        'show', unit, '--property=MainPID,InvocationID,ActiveState,ExecMainStartTimestampMonotonic,ExecStart'))
        for unit in (*web.producer_units(baseline_release), WEB) if unit not in targets}


def storage_override_snapshot(baseline_release):
    _shared()
    return web.storage_override_snapshot(baseline_release, allow_pin=True)


def web_ready(release):
    _shared()
    web.web_ready(release)


def analysis_ready(release):
    command = systemctl('show', ANALYSIS, '--property=ExecStart', '--value')
    if (f'path={release}/venv/bin/python ;' not in command or
            f'argv[]={release}/venv/bin/python -I -m pendulum_pi analyze --config {CONFIG} ;' not in command):
        raise ValueError('Loaded analysis ExecStart does not match the selected release')
    runtime, _ = recording_paths(CONFIG)
    started = float(systemctl('show', ANALYSIS, '--property=ExecMainStartTimestampMonotonic', '--value')) / 1000000
    if not math.isfinite(started) or started <= 0:
        raise ValueError('Analysis has no valid service start timestamp')
    for attempt in range(15):
        try:
            saved = json.loads((runtime / 'analysis.json').read_text())
            age = time.monotonic() - saved['published_monotonic']
            health = saved.get('health') or {}
            result = saved.get('result') or {}
            capture = capture_snapshot()
            result_age = time.monotonic() - result['updated_monotonic']
            if (0 <= age <= 10 and saved['published_monotonic'] >= max(started, _activation_started)
                    and health.get('state') in {'caught_up', 'catching_up'}
                    and not health.get('error') and not health.get('logbook_error')
                    and 0 <= result_age <= 10 and result.get('source') == 'serial'
                    and result.get('boot_id') == capture['boot_id']
                    and result.get('logging', {}).get('session') == capture['recording_session']):
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if attempt < 14:
            time.sleep(1)
    raise ValueError('Analysis did not publish fresh healthy status after its targeted restart')


def capture_snapshot():
    """Read acquisition's published state; never open its device or recordings."""
    runtime, _ = recording_paths(CONFIG)
    path = runtime / 'status.json'
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError('Acquisition status must be a bounded regular file')
    value = json.loads(path.read_text())
    age = time.monotonic() - value['updated_monotonic']
    seq = value.get('latest', {}).get('CPS', {}).get('seq')
    logging = value.get('logging') or {}
    if (not 0 <= age <= 5 or value.get('source') != 'serial'
            or not value.get('connected') or not value.get('ready')
            or value.get('capture_stale') is not False or type(seq) is not int
            or not 0 <= seq <= 0xffffffff or logging.get('error')
            or logging.get('enabled') is True and logging.get('active') is not True):
        raise ValueError('Fresh healthy serial acquisition is required for targeted activation')
    return {'boot_id': value.get('boot_id'), 'pps_seq': seq,
            'updated_monotonic': value['updated_monotonic'],
            'accepted_CPS': value.get('counters', {}).get('accepted_CPS'),
            'recording_session': logging.get('session')}


def capture_progress(before):
    for attempt in range(6):
        current = capture_snapshot()
        delta = (current['pps_seq'] - before['pps_seq']) & 0xffffffff
        if current['boot_id'] != before['boot_id']:
            raise ValueError('Acquisition boot identity changed during activation')
        if 0 < delta < 0x80000000:
            return current
        if attempt < 5:
            time.sleep(1)
    raise ValueError('Acquisition PPS sequence did not advance across targeted activation')


def backup_receipt():
    """Retain receipt validity/future checks, without the full-cutover age gate."""
    return verify_backup_status(CONFIG.parent / 'backup-status.json', max_age=math.inf)


def logbook_path():
    data = json.loads(CONFIG.read_text()).get('data_dir')
    if not isinstance(data, str) or not Path(data).is_absolute():
        raise ValueError('Configured data_dir must be an absolute path')
    return Path(data) / 'logbook.sqlite3'


CHECKPOINT_SCRIPT = '''import os,sqlite3,sys,time
from contextlib import closing
from pathlib import Path
source,target=map(Path,sys.argv[1:3])
if os.geteuid()!=int(sys.argv[3]): raise SystemExit('Checkpoint must run as the application account')
os.umask(0o077)
deadline=time.monotonic()+30
def progress(status,remaining,total):
    if time.monotonic()>deadline: raise TimeoutError('Logbook checkpoint exceeded its time budget')
with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=2)) as src, closing(sqlite3.connect(target)) as dst:
    src.execute('BEGIN')
    src.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
    src.backup(dst,pages=256,progress=progress,sleep=.02)
    dst.execute('PRAGMA journal_mode=DELETE')
    if dst.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise ValueError('Logbook checkpoint integrity failure')
'''


def checkpoint_worker(source, target, uid):
    # Even read-only WAL connections can create shared-memory sidecars. Open
    # the live source only as its normal writer account, never as root.
    try:
        subprocess.run(['runuser', '-u', 'pendulum', '--', sys.executable, '-I', '-c',
                        CHECKPOINT_SCRIPT, str(source), str(target), str(uid)],
                       check=True, capture_output=True, text=True, timeout=35)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or '').strip().splitlines()
        raise ValueError('Application-account logbook checkpoint failed: ' +
                         (detail[-1] if detail else 'worker failed')) from error
    except subprocess.TimeoutExpired as error:
        raise ValueError('Application-account logbook checkpoint exceeded its time budget') from error


def checkpoint_logbook():
    """Copy only the additive logbook database, never an existing recording DB."""
    source = logbook_path()
    at = datetime.now(timezone.utc).isoformat()
    if not source.exists() and not source.is_symlink():
        return {'state': 'absent', 'source': str(source), 'observed_utc': at}
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Existing logbook must be a regular database, not a symlink')
    directory = ROOT / 'logbook-checkpoints'
    if directory.exists() or directory.is_symlink():
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError('Logbook checkpoint directory must be private and root-owned')
    else:
        directory.mkdir(mode=0o700)
    descriptor, name = tempfile.mkstemp(prefix='logbook-', suffix='.sqlite3', dir=directory)
    os.close(descriptor)
    target = Path(name)
    deadline = time.monotonic() + 30
    try:
        owner = pwd.getpwnam('pendulum')
        with tempfile.TemporaryDirectory(prefix='pendulum-logbook-', dir='/var/tmp') as staging:
            staging = Path(staging)
            # Retain the directory inode while the unprivileged worker owns it;
            # openat/O_NOFOLLOW prevents adopting a substituted path or symlink.
            stage_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.chown(staging, owner.pw_uid, owner.pw_gid)
                checkpoint_worker(source, staging / 'snapshot.sqlite3', owner.pw_uid)
                snapshot_fd = os.open('snapshot.sqlite3', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=stage_fd)
                with os.fdopen(snapshot_fd, 'rb') as original, target.open('wb') as saved:
                    info = os.fstat(original.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner.pw_uid
                            or info.st_nlink != 1 or info.st_mode & 0o077):
                        raise ValueError('Worker checkpoint must be a private application-owned regular file')
                    shutil.copyfileobj(original, saved, length=1024 * 1024)
                    saved.flush()
                    os.fsync(saved.fileno())
            finally:
                os.close(stage_fd)
        with closing(sqlite3.connect(target.as_uri() + '?mode=ro&immutable=1', uri=True)) as verified:
            verified.set_progress_handler(lambda: int(time.monotonic() > deadline + 35), 10000)
            if verified.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('Logbook checkpoint failed SQLite integrity verification')
        with target.open('rb') as stream:
            os.fsync(stream.fileno())
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return {'state': 'verified', 'source': str(source), 'path': str(target),
                'sha256': digest(target), 'quick_check': 'ok', 'observed_utc': at}
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def paths_for(service):
    return service_paths(service_name(service), root=ROOT, units=UNITS)


def validate_paths(release):
    _shared()
    config_hash = web.validate_paths(release)
    if (UNITS / (ANALYSIS + '.d')).is_symlink():
        raise ValueError('Refusing analysis override directory symlink')
    return config_hash


def persist_rollback(prior, checkpoint, release, baseline_release, config_hash):
    directory = ROOT / ('logbook-rollbacks' if tuple(prior) == TARGETS else 'component-rollbacks')
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError('Targeted rollback directory must be private and root-owned')
    target = Path(tempfile.mkdtemp(prefix='activation-', dir=directory))
    saved = {}
    for service, state in prior.items():
        name = service_label(service_name(service))
        saved[service] = {'manifest_pointer': state[2]}
        for index, kind in enumerate(('override', 'receipt')):
            filename = name + '-' + kind
            saved[service][kind] = filename if state[index] is not None else None
            if state[index] is not None:
                atomic_bytes(target / filename, state[index], mode=0o600)
    record = {'schema': 1, 'candidate_release': str(release), 'producer_release': str(baseline_release),
              'config_sha256': config_hash, 'prior': saved, 'logbook_checkpoint': checkpoint}
    atomic_bytes(target / 'rollback.json', (json.dumps(record, indent=2, sort_keys=True) + '\n').encode(), mode=0o600)
    for path in (target, directory):
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return target


def component_contract(route, state, release, candidate):
    compatible(state['producer'], candidate)
    targets = route_policy(route)['targets']
    if 'thingspeak' in targets:
        for unit in (PUBLISHER, publisher.TIMER):
            if not (state['producer_release'] / 'deployment' / unit).is_file():
                raise ValueError('ThingSpeak must first be provisioned by a full installation')
        publisher.publisher_contract(state['releases']['thingspeak'], release,
                                     state['active']['thingspeak'], candidate)
    if 'acquire' in targets:
        if {'sensors', 'motion'}.intersection(targets):
            raise ValueError('Separate enrichment changes from recorder changes')
        if not (state['producer_release'] / 'deployment' / web.RAW).is_file():
            raise ValueError('Enrichment requires an independent raw recorder')
        worker_contracts.acquire_contract(state['releases']['acquire'], release, state['active']['acquire'], candidate)
    if 'storage' in targets:
        worker_contracts.storage_contract(state['releases']['storage'], release, state['active']['storage'], candidate)
    for unit in WORKER_IMPORTS:
        if service_name(unit) in targets and not (state['producer_release'] / 'deployment' / unit).is_file():
            raise ValueError(f'Target must be provisioned by a full installation: {unit}')
    if 'analyze' in targets:
        analysis_contract(state['releases']['analyze'], release, state['active']['analyze'], candidate)
    for name in ('sensors', 'oled'):
        current = state['active'][name]
        prior = state['releases'][name]
        if current['source'].get(SENSOR_SOURCE) != candidate['source'].get(SENSOR_SOURCE):
            changes = peripheral_changes(prior, release, current, candidate)
            if name in changes and name not in targets:
                raise ValueError(f'Peripherals change would affect protected service: {name}')
        if current['source'].get(OLED_SOURCE) != candidate['source'].get(OLED_SOURCE):
            oled_module_contract(prior, release, current, candidate)


def storage_permissions(snapshot):
    # The command and pin are verified separately. Preserve every other loaded
    # property and the identity, permissions and bytes of any archive grant.
    files = snapshot['files']
    return (files if files and len(files) > 2 else None,
            [line for line in snapshot['effective'].splitlines()
             if not line.startswith(('ExecStart=', 'DropInPaths='))])


def drain_storage(release):
    subprocess.run([str(release / 'venv/bin/python'), '-I', str(Path(__file__).with_name('drain-storage.py')),
                    str(CONFIG)], check=True)
    if systemctl('show', STORAGE, '--property=ActiveState', '--value') != 'inactive':
        raise ValueError('Storage must be inactive after a clean drain')


def storage_ready():
    runtime, _ = recording_paths(CONFIG)
    status = runtime / 'storage.json'
    started = int(systemctl('show', STORAGE, '--property=ExecMainStartTimestampMonotonic', '--value')) / 1e6
    for _ in range(180):
        try:
            with status.open() as handle:
                age = time.time() - os.fstat(handle.fileno()).st_mtime
                saved = json.load(handle)
            if 0 <= age and 0 < started <= time.monotonic() - age and started >= _activation_started:
                if (saved.get('blocked') is False and saved.get('errors') == [] and
                        type(saved.get('pending_segments')) is int and saved['pending_segments'] >= 0):
                    return
                raise RuntimeError('Storage reported a blocked or incomplete first pass')
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        time.sleep(1)
    raise ValueError('Storage did not publish a fresh maintenance result')


def worker_ready(service, release):
    web.loaded_release_command(release, service_name(service))
    if service == STORAGE:
        return storage_ready()
    if service not in {SENSORS, OLED}:
        return
    from capture_continuity import document, paths
    runtime, _ = paths(CONFIG)
    started = float(systemctl('show', service, '--property=ExecMainStartTimestampMonotonic', '--value')) / 1e6
    for attempt in range(10):
        try:
            status = document(runtime / f'{service_name(service)}.json')
            updated = status['updated_monotonic']
            if 0 < started <= updated and 0 <= time.monotonic() - updated <= 5:
                if service == OLED:
                    last_good = status.get('last_good_monotonic')
                    if (status.get('ok') is True and not status.get('error')
                            and type(last_good) in (int, float) and started <= last_good <= updated):
                        return
                else:
                    fields = ('temperature_C', 'pressure_hPa', 'humidity_pct')
                    devices = (status['sht4x'], status['bmp280'])
                    if (all(status[key] is None or type(status[key]) in (int, float)
                            and math.isfinite(status[key]) for key in fields)
                            and all(isinstance(device, dict) and type(device.get('ok')) is bool
                                    and 'last_good_monotonic' in device for device in devices)
                            and not status.get('history_error')):
                        return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if attempt < 9:
            time.sleep(.5)
    label = 'OLED' if service == OLED else 'Sensors'
    raise ValueError(f'{label} did not publish fresh compatible status after activation')


def activate(release, revision, *, check_only=False, recovery_check=None,
             route='analysis-web', capture_guard=False, on_rollback=None, verify_recorders=None):
    global _activation_started
    if route in {'none', 'full'}:
        raise ValueError('Invalid multi-service activation scope')
    targets = tuple(f'pendulum-{service}.service' for service in route_policy(route)['targets'])
    config_hash = validate_paths(release)
    baseline_path = (ROOT / 'installed-manifest.json').resolve(strict=True)
    baseline_release = baseline_path.parent
    if baseline_path.name != 'manifest.json' or baseline_release.parent != ROOT / 'releases':
        raise ValueError('A versioned installed producer baseline is required')
    if (ROOT / 'venv').resolve(strict=True) != baseline_release / 'venv':
        raise ValueError('Shared producer environment differs from installed manifest')
    baseline, candidate = verify(baseline_release), verify(release, revision)
    units = (*web.producer_units(baseline_release), WEB)
    if (baseline_release / 'deployment' / PUBLISHER).is_file():
        units += (PUBLISHER,)
    if set(targets) - set(units):
        raise ValueError('Target services must be provisioned by a full installation')
    managed = tuple(unit for unit in units if unit in (*TARGETS, *WORKER_IMPORTS, PUBLISHER))
    active = {service_name(unit): service_release(service_name(unit), baseline_release, baseline,
                                                 root=ROOT, config=CONFIG, units=UNITS, verify=verify)
              for unit in managed}
    component_contract(route, dict(producer=baseline, producer_release=baseline_release,
                                   active={name: state[1] for name, state in active.items()},
                                   releases={name: state[0] for name, state in active.items()}),
                       release, candidate)
    receipt = backup_receipt() if recovery_check is None else None
    recovery = recovery_check() if recovery_check is not None else None
    if ACQUIRE in targets and not capture_guard:
        raise ValueError('Enrichment activation requires the raw journal guard')
    guard_args = {'acquire_restart': True} if ACQUIRE in targets else {}
    if capture_guard:
        from capture_continuity import capture_progress as durable_progress, capture_snapshot as durable_snapshot
        capture_before = durable_snapshot(CONFIG, **guard_args)
    else:
        capture_before = capture_snapshot()
    before = snapshot(baseline_release, targets)
    storage_before = storage_override_snapshot(baseline_release)
    def metadata(services):
        return {unit: override_state(service_name(unit), root=ROOT, units=UNITS) for unit in services}
    protected = tuple(unit for unit in managed if unit not in targets)
    protected_before = metadata(protected)
    prior = metadata(targets)
    pointers_before = {name: (ROOT / name).read_bytes() for name in ('source-revision.txt', 'requirements-installed.txt')}
    raw_pointer = ROOT / 'raw-venv'
    raw_before = os.readlink(raw_pointer) if web.RAW in units else None
    def storage_unchanged():
        now = storage_override_snapshot(baseline_release)
        if STORAGE not in targets:
            return now == storage_before
        if systemctl('show', STORAGE, '--property=DropInPaths', '--value').split() != now['dropins']:
            return False
        return storage_permissions(now) == storage_permissions(storage_before)
    def unchanged():
        return (digest(CONFIG) == config_hash and snapshot(baseline_release, targets) == before and
                metadata(protected) == protected_before and
                storage_unchanged() and
                (ROOT / 'venv').resolve(strict=True) == baseline_release / 'venv' and
                (ROOT / 'installed-manifest.json').resolve(strict=True) == baseline_path and
                (raw_before is None or os.readlink(raw_pointer) == raw_before) and
                all((ROOT / name).read_bytes() == value for name, value in pointers_before.items()))
    settings = json.loads(CONFIG.read_text())
    disabled = {unit for unit, key in ((SENSORS, 'sensors_enabled'), (web.MOTION, 'motion_enabled'),
                                        (OLED, 'oled_enabled'))
                if settings.get(key) is False}
    if {SENSORS, web.MOTION, OLED} <= disabled:
        disabled.add(bus_guard.UNIT)
    workers = tuple(unit for unit in targets if unit != PUBLISHER)
    running = tuple(unit for unit in workers if unit not in disabled)
    # Only check the controllers used by the selected workers.
    bus_affected = any(unit in running and settings.get(key, 1) == 1
                       for unit, key in ((web.MOTION, 'motion_bus'), (SENSORS, 'sensor_bus'),
                                         (OLED, 'oled_bus')))
    def check_buses():
        if bus_affected:
            bus_guard.check()
        if web.MOTION in running and settings.get('motion_bus', 1) == 0:
            bus_guard.check_motion()
    check_buses()
    timer_guard = None
    if PUBLISHER in targets:
        timer_guard = publisher.preflight(systemctl, baseline_release, active['thingspeak'][0],
                                          release, CONFIG, UNITS)
    for unit in units:
        installed = UNITS / unit
        if installed.is_symlink() or installed.read_bytes() != (baseline_release / 'deployment' / unit).read_bytes():
            raise ValueError('Installed unit differs from producer baseline: ' + unit)
        drops = systemctl('show', unit, '--property=DropInPaths', '--value').split()
        active_release = active.get(service_name(unit))
        expected = [active_release[2]] if active_release and active_release[2] else []
        if unit == PUBLISHER:
            if drops != expected:
                raise ValueError('Unexpected publisher override')
            continue
        if expected and (capture_guard or unit not in targets):
            web.loaded_release_command(active_release[0], service_name(unit))
        if unit == STORAGE:
            expected = storage_before['dropins']
        if drops != expected or systemctl('show', unit, '--property=NeedDaemonReload', '--value') != 'no':
            raise ValueError('Loaded service has unexpected drop-ins or pending changes: ' + unit)
        if unit in disabled:
            if unit in targets and systemctl('show', unit, '--property=ActiveState', '--value') != 'inactive':
                raise ValueError(f'Disabled target must be inactive before activation: {unit}')
        elif unit != web.MOTION or unit in running:
            systemctl('is-active', '--quiet', unit)
    subprocess.run([str(release / 'venv/bin/python'), '-I', '-m', 'pip', 'check'], check=True)
    imports = {PUBLISHER: ('pendulum_pi.thingspeak',), ANALYSIS: ('pendulum_pi.analysis', 'pendulum_pi.logbook'),
               WEB: ('pendulum_pi.web', 'pendulum_pi.history'), **WORKER_IMPORTS}
    modules = ', '.join(name for unit in targets for name in imports[unit])
    subprocess.run(['runuser', '-u', 'pendulum', '--', str(release / 'venv/bin/python'), '-I', '-c',
                    f'import {modules}; '
                    'from pendulum_pi.config import load_settings, validate; '
                    f'validate(load_settings({str(CONFIG)!r}))'], check=True)
    if not unchanged() or metadata(targets) != prior:
        raise ValueError('Configuration or protected producer identity changed during preflight')
    if check_only:
        print(f'Targeted {route} preflight passed.')
        if receipt is not None:
            print(f'Existing recovery snapshot boundary: {receipt["snapshot_boundary_utc"]}\n'
                  f'Existing recovery verified: {receipt["verified_utc"]} (no full-cutover age gate)')
        else:
            print('Component recovery evidence: ' + json.dumps(recovery, sort_keys=True))
        return
    if recovery_check is not None:
        recovery = recovery_check()
    checkpoint = (checkpoint_logbook() if ANALYSIS in targets and
                  (receipt is not None or recovery['policy'] == 'full' or 'logbook' in recovery['required_scopes'])
                  else {'state': 'not_required'})
    if not unchanged() or metadata(targets) != prior:
        raise ValueError('Configuration or protected producer identity changed during logbook checkpoint')
    rollback = persist_rollback(prior, checkpoint, release, baseline_release, config_hash)
    activated = datetime.now(timezone.utc).isoformat()
    states = {}
    for service in targets:
        name = service_label(service_name(service))
        states[service] = {'schema': 1, 'release_id': release.name, name + '_revision': revision,
            'producer_revision': baseline['source_revision'], 'config_sha256': config_hash,
            'manifest_sha256': digest(release / 'manifest.json'), 'activated_utc': activated}
        if service == ANALYSIS:
            states[service]['logbook_checkpoint'] = checkpoint
            if receipt is not None:
                states[service]['recovery_receipt'] = {
                    'snapshot_id': receipt['snapshot_id'], 'verified_utc': receipt['verified_utc'],
                    'snapshot_boundary_utc': receipt['snapshot_boundary_utc']}
        if recovery is not None:
            states[service]['recovery'] = recovery
    cutover = False
    restarted = []
    drained = False
    try:
        if STORAGE in targets:
            try:
                drain_storage(release)
                drained = True
            except BaseException:
                # A timeout while waiting for the lock leaves the original worker alone.
                if systemctl('show', STORAGE, '--property=ActiveState', '--value') in {'inactive', 'failed'}:
                    systemctl('start', STORAGE)
                raise
        if PUBLISHER in targets:
            publisher.wait_idle(systemctl)
        if recovery_check is not None:
            recovery = recovery_check()
            for state in states.values():
                state['recovery'] = recovery
        if not unchanged() or metadata(targets) != prior:
            raise ValueError('Protected producer or target metadata changed before cutover')
        check_buses()
        cutover = True
        _activation_started = time.monotonic()
        for service in targets:
            override = paths_for(service)[0]
            override.parent.mkdir(mode=0o755, exist_ok=True)
            atomic_bytes(override, dropin_text(release, service).encode())
        systemctl('daemon-reload')
        if not unchanged():
            raise ValueError('Protected producer or storage settings changed during daemon-reload')
        if PUBLISHER in targets:
            publisher.verify(systemctl, release, CONFIG, UNITS, timer_guard)
        for service in running:
            restarted.append(service)
            systemctl('start' if service == STORAGE else 'restart', service)
            systemctl('is-active', '--quiet', service)
        identities = {service: systemctl('show', service, '--property=MainPID,InvocationID,ActiveState') for service in workers}
        time.sleep(3)
        for service in running:
            systemctl('is-active', '--quiet', service)
        for service in workers:
            if systemctl('show', service, '--property=MainPID,InvocationID,ActiveState') != identities[service]:
                raise ValueError('Target service restarted during its activation check')
        readiness = {ANALYSIS: analysis_ready, WEB: web_ready}
        for service in running:
            if service in readiness:
                readiness[service](release)
            else:
                worker_ready(service, release)
        for service in disabled.intersection(targets):
            web.loaded_release_command(release, service_name(service))
        if not unchanged():
            raise ValueError('Protected service identity or configuration changed during activation')
        verify(baseline_release)
        verify(release, revision)
        capture_after = (durable_progress(CONFIG, capture_before, **guard_args) if capture_guard else capture_progress(capture_before))
        if verify_recorders is not None:
            verify_recorders()
        check_buses()
        if not unchanged():
            raise ValueError('Protected producer changed during final release verification')
        for service in running:
            systemctl('is-active', '--quiet', service)
        for service in workers:
            if systemctl('show', service, '--property=MainPID,InvocationID,ActiveState') != identities[service]:
                raise ValueError('Target service identity changed before provenance publication')
        if PUBLISHER in targets:
            publisher.verify(systemctl, release, CONFIG, UNITS, timer_guard)
        for service in targets:
            states[service]['capture_progress'] = {'before': capture_before, 'after': capture_after}
            _, target_receipt, pointer = paths_for(service)
            atomic_bytes(target_receipt, (json.dumps(states[service], indent=2, sort_keys=True) + '\n').encode())
            temporary = pointer.with_suffix('.next')
            temporary.symlink_to(release / 'manifest.json')
            os.replace(temporary, pointer)
    except BaseException:
        if drained and not cutover:
            systemctl('start', STORAGE)
            systemctl('is-active', '--quiet', STORAGE)
        if cutover:
            failures = []
            if STORAGE in restarted:
                try:
                    drain_storage(release)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    failures.append(f'Storage rollback drain: {error}')
            if PUBLISHER in targets:
                try:
                    publisher.wait_idle(systemctl)
                except (ValueError, OSError, subprocess.CalledProcessError) as error:
                    failures.append(str(error))
            for service in targets:
                override, target_receipt, pointer = paths_for(service)
                operations = [(pointer.with_suffix('.next'), None),
                              (override, prior[service][0]), (target_receipt, prior[service][1])]
                for path, content in operations:
                    try:
                        if content is None:
                            path.unlink(missing_ok=True)
                        else:
                            atomic_bytes(path, content)
                    except (OSError, ValueError) as error:
                        failures.append(f'{path}: {error}')
                try:
                    pointer.unlink(missing_ok=True)
                    if prior[service][2] is not None:
                        pointer.symlink_to(prior[service][2])
                except (OSError, ValueError) as error:
                    failures.append(f'{pointer}: {error}')
            try:
                systemctl('daemon-reload')
            except (OSError, subprocess.CalledProcessError) as error:
                failures.append(str(error))
            if drained and STORAGE not in restarted:
                restarted.append(STORAGE)
            for service in restarted:
                try:
                    systemctl('start' if service == STORAGE else 'restart', service)
                    systemctl('is-active', '--quiet', service)
                except (OSError, subprocess.CalledProcessError) as error:
                    failures.append(str(error))
            if failures:
                raise RuntimeError(f'Targeted rollback incomplete; preserved recovery files: {rollback}. ' + '; '.join(failures))
            print('Targeted activation failed; prior commands and provenance restored. '
                  f'Preserved recovery files: {rollback}. Shared environment and other services were not changed.', file=sys.stderr)
            if on_rollback is not None:
                on_rollback()
        raise
    print(f'{route} installed revision: {revision}\nProducer baseline revision: {baseline["source_revision"]}\n'
          f'Logbook checkpoint: {json.dumps(checkpoint, sort_keys=True)}\n' +
          ('Existing recovery verification: ' + receipt['verified_utc'] + ' (no full-cutover age gate)\n'
           if receipt is not None else 'Component recovery evidence: ' + json.dumps(recovery, sort_keys=True) + '\n') +
          f'Preserved target rollback: {rollback}\n'
          'Shared environment and protected service identities unchanged.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--activate', required=True, metavar='RELEASE_ID')
    parser.add_argument('--revision', required=True, metavar='COMMIT')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'linux' or os.geteuid() != 0:
        parser.error('Run with sudo on the Raspberry Pi')
    if not ID.fullmatch(args.activate):
        parser.error('Invalid prepared release ID')
    dispatch_legacy('analysis-web', args.activate, args.revision, check_only=args.check)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
