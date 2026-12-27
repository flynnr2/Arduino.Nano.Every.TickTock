"""Update an existing, verified host diagnostics installation under the installer lock."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


HEALTH = 'pendulum-health.service'
CLOCK = 'pendulum-clock-save.service'
TIMER = 'pendulum-clock-save.timer'
JOURNAL = '90-pendulum-diagnostics.conf'
RECEIPT = '/var/lib/pendulum-diagnostics/installed.json'
LAST_STATE = '/var/log/pendulum-health/last-state.json'
COMPONENTS = {
    'health': ('reboot_health.py', HEALTH),
    'clock': ('diagnostics_clock.py', CLOCK, TIMER),
    'stress': ('diagnostics_stress.py', 'diagnostics_network.py'),
    'journald': (JOURNAL,),
}
FILES = {name: ('/usr/local/lib/pendulum-diagnostics/' if name.endswith('.py')
                else '/etc/systemd/journald.conf.d/' if name == JOURNAL
                else '/etc/systemd/system/') + name
         for group in COMPONENTS.values() for name in group}
ROOT_UID = 0
SHA = re.compile('[0-9a-f]{40}')


def _managed(root, absolute):
    """Never follow a redirect, including in an ancestor of a managed file."""
    path = root / absolute.lstrip('/')
    for directory in reversed(path.relative_to(root).parents):
        parent = root / directory
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o022:
            raise ValueError(f'Untrusted diagnostics directory: {parent}')
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != ROOT_UID or info.st_nlink != 1
            or info.st_mode & 0o7022 or info.st_size > 2 * 1024**2):
        raise ValueError(f'Untrusted diagnostics file: {path}')
    return path


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _system(*args):
    return subprocess.check_output(['systemctl', *args], text=True, timeout=45)


def _state(root, unit):
    fields = ['LoadState', 'FragmentPath', 'DropInPaths', 'NeedDaemonReload', 'ActiveState',
              'UnitFileState', 'InvocationID']
    if unit == TIMER:
        fields.append('Unit')
    raw = _system('show', unit, '--all', '--property=' + ','.join(fields))
    state = dict(line.split('=', 1) for line in raw.splitlines() if '=' in line)
    if (set(state) != set(fields) or state['LoadState'] != 'loaded' or state['DropInPaths']
            or state['FragmentPath'] != str(root / FILES[unit].lstrip('/'))
            or state['NeedDaemonReload'] != 'no' or state.get('Unit', CLOCK) != CLOCK
            or state['ActiveState'] not in ('active', 'inactive')):
        raise ValueError(f'Unexpected or unsettled diagnostics unit: {unit}')
    return state


def _unit_contract(data):
    """Keep execution, dependencies, privileges and timer target unchanged."""
    fixed = []
    for line in data.decode().splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line.endswith('\\'):
            raise ValueError('Multiline unit directives require --setup-host review')
        if line.partition('=')[0] not in {
                'Description', 'OnBootSec', 'OnUnitActiveSec', 'AccuracySec',
                'Nice', 'IOSchedulingClass', 'RestartSec', 'TimeoutStopSec', 'TimeoutStartSec'}:
            fixed.append(line)
    return fixed


def _inspect(source, revision, root):
    try:
        path = _managed(root, RECEIPT)
        previous = path.read_bytes()
        record = json.loads(previous)
        installed = {name: _managed(root, target).read_bytes() for name, target in FILES.items()}
    except FileNotFoundError as exc:
        raise ValueError('Diagnostics are not provisioned. Review --setup-host first.') from exc
    if not isinstance(record, dict) or record.get('files') != {
            FILES[name]: _digest(data) for name, data in installed.items()}:
        raise ValueError('Diagnostics inventory is unmanaged or has drifted from installed.json')
    versions = record.get('component_revisions', dict.fromkeys(COMPONENTS, record.get('revision')))
    if (not isinstance(versions, dict) or versions.keys() != COMPONENTS.keys() or
            not all(isinstance(v, str) and SHA.fullmatch(v)
                    for v in (revision, record.get('revision'), *versions.values()))):
        raise ValueError('Invalid diagnostics revision evidence')

    candidate = {}
    for name in FILES:
        src = source / name
        if not stat.S_ISREG(src.lstat().st_mode):
            raise ValueError(f'Expected regular diagnostics source: {name}')
        candidate[name] = src.read_bytes()
        if name.endswith('.py'):
            compile(candidate[name], name, 'exec')
    changed = sorted(name for name in FILES if installed[name] != candidate[name])
    if JOURNAL in changed:
        raise ValueError('A journald change requires separate host review and --setup-host')
    for name in set(changed).intersection((HEALTH, CLOCK, TIMER)):
        if _unit_contract(installed[name]) != _unit_contract(candidate[name]):
            raise ValueError(f'Change to {name} requires separate --setup-host review')
    affected = sorted(key for key, names in COMPONENTS.items() if set(names).intersection(changed))
    units = {unit: _state(root, unit) for unit in (HEALTH, CLOCK, TIMER)}
    if 'clock' in affected and units[CLOCK]['ActiveState'] != 'inactive':
        raise ValueError('Wait for the scheduled clock save to finish')
    # A scheduled invocation between review and activation is expected.
    units[CLOCK].pop('InvocationID')
    restart = 'health' in affected and units[HEALTH]['ActiveState'] == 'active'
    result = dict(revision=revision, installed_revision=record['revision'], changed=changed,
                  components=affected, component_revisions=versions,
                  restart=[HEALTH] if restart else [], daemon_reload=bool(set(units).intersection(changed)),
                  timer_state=units[TIMER]['ActiveState'], timer_enablement=units[TIMER]['UnitFileState'])
    evidence = dict(result, receipt=_digest(previous), units=units,
                    files={FILES[name]: _digest(data) for name, data in candidate.items()})
    result['plan_id'] = _digest(json.dumps(evidence, sort_keys=True).encode())
    return result, units, installed, candidate, previous


def plan(source, revision, *, root=Path('/')):
    """No writes, service lifecycle changes or clock-floor updates."""
    return _inspect(Path(source), revision, Path(root))[0]


def _replace(path, data):
    original = path.lstat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.pendulum-diagnostics-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fchown(stream.fileno(), original.st_uid, original.st_gid)
            os.fchmod(stream.fileno(), stat.S_IMODE(original.st_mode))
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _verify_files(root, expected):
    for name, data in expected.items():
        if _managed(root, FILES[name]).read_bytes() != data:
            raise ValueError(f'Diagnostics verification failed: {name}')


def _restart_health(root):
    # systemctl formats the launch time to whole seconds. Leave a clear
    # boundary so Health can verify a freshly replaced script after restart.
    changed = (root / FILES['reboot_health.py'].lstrip('/')).stat().st_ctime
    delay = int(changed) + 1 - time.time()
    if 0 < delay <= 1:
        time.sleep(delay)
    started = time.monotonic()
    _system('restart', HEALTH)
    for _ in range(20):
        try:
            state = json.loads(_managed(root, LAST_STATE).read_bytes())
            stamp = state.get('monotonic')
            if (state.get('event') in ('recorder_started', 'health') and type(stamp) in (int, float)
                    and started <= stamp <= time.monotonic()):
                return
        except FileNotFoundError:
            pass
        time.sleep(.5)
    raise ValueError('No fresh diagnostic heartbeat after restart')


def _verify_units(root, units, restarted):
    for unit, before in units.items():
        after = _state(root, unit)
        if unit == CLOCK:
            # The timer may have fired while verification was in progress.
            after.pop('InvocationID')
            after['ActiveState'] = before['ActiveState']
        if unit == HEALTH and restarted:
            if not after['InvocationID'] or after['InvocationID'] == before['InvocationID']:
                raise ValueError('Health did not acquire a new invocation')
            after['InvocationID'] = before['InvocationID']
        if before != after:
            raise ValueError(f'Diagnostics unit state changed unexpectedly: {unit}')


def activate(source, revision, *, guard, root=Path('/'), expected_plan=None, on_rollback=None):
    """The caller holds the installer lock and supplies the recorder continuity check."""
    root = Path(root)
    result, units, installed, candidate, prior = _inspect(Path(source), revision, root)
    if expected_plan is not None and expected_plan != result['plan_id']:
        raise ValueError('Diagnostics plan changed since review')
    if not result['changed']:
        guard()
        return result

    touched = {}
    restart = False
    try:
        for name in result['changed']:
            target = _managed(root, FILES[name])
            touched[name] = target.stat().st_mtime_ns
            _replace(target, candidate[name])
        _verify_files(root, candidate)
        if result['daemon_reload']:
            subprocess.run(['systemd-analyze', 'verify', *(_managed(root, FILES[u]) for u in units)],
                           check=True, timeout=30)
            _system('daemon-reload')
        if result['restart']:
            restart = True
            _restart_health(root)
        guard()
        _verify_files(root, candidate)
        _verify_units(root, units, restart)
        versions = result['component_revisions'] | dict.fromkeys(result['components'], revision)
        receipt = dict(revision=revision, component_revisions=versions,
                       installed_utc=datetime.now(timezone.utc).isoformat(),
                       files={FILES[name]: _digest(data) for name, data in candidate.items()})
        payload = (json.dumps(receipt, indent=2, sort_keys=True) + '\n').encode()
        _replace(_managed(root, RECEIPT), payload)
        if _managed(root, RECEIPT).read_bytes() != payload:
            raise ValueError('Diagnostics receipt verification failed')
        return dict(result, installed_revision=revision, component_revisions=versions)
    except BaseException as error:
        failures = []
        for name in reversed(touched):
            try:
                path = _managed(root, FILES[name])
                if path.read_bytes() != installed[name]:
                    _replace(path, installed[name])
                    # Health uses the script timestamp to distinguish installed
                    # bytes from code loaded before the last file replacement.
                    os.utime(path, ns=(path.stat().st_atime_ns, touched[name]))
            except Exception as exc:
                failures.append(str(exc))
        try:
            path = _managed(root, RECEIPT)
            if path.read_bytes() != prior:
                _replace(path, prior)
            if path.read_bytes() != prior:
                raise ValueError('Could not restore diagnostics receipt')
            _verify_files(root, installed)
            if set(touched).intersection(units):
                _system('daemon-reload')
            if restart:
                _restart_health(root)
            _verify_units(root, units, restart)
        except Exception as exc:
            failures.append(str(exc))
        try:
            guard()
        except Exception as exc:
            failures.append(str(exc))
        if failures:
            raise RuntimeError('Diagnostics rollback verification failed: ' + ', '.join(failures)) from error
        if on_rollback is not None:
            on_rollback()
        raise


def main(argv=None):
    import deployment_history
    import recording_guard
    from source_revision import source_revision

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--activate', action='store_true')
    parser.add_argument('--expect-plan')
    args = parser.parse_args(argv)
    if args.activate != bool(args.expect_plan):
        parser.error('Activation requires --activate --expect-plan PLAN_ID')
    source = Path(__file__).resolve().parent
    repository = source.parents[1]
    args.revision = source_revision(repository, args.revision)
    subprocess.run(['git', '-C', repository, 'merge-base', '--is-ancestor', args.revision,
                    'refs/remotes/origin/main'], check=True)
    if not args.activate:
        print(json.dumps(plan(source, args.revision), indent=2))
        return
    root = Path('/opt/pendulum')
    with (root / 'install.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = plan(source, args.revision)
        if args.expect_plan != current['plan_id']:
            raise ValueError('Diagnostics plan changed since review')
        before = recording_guard.snapshot()
        targets = [name for component, name in (('health', 'health'), ('clock', 'clock-save'))
                   if component in current['components']]
        outcome = 'failed'

        def rolled_back():
            nonlocal outcome
            outcome = 'rolled_back'

        def guard():
            recording_guard.progress(before)
        try:
            result = activate(source, args.revision, guard=guard, expected_plan=args.expect_plan,
                              on_rollback=rolled_back)
            outcome = 'activated'
        finally:
            if targets:
                deployment_history.record(root, args.revision, 'diagnostics', targets, outcome)
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, OSError, RuntimeError, SyntaxError, subprocess.SubprocessError) as error:
        sys.exit(f'Diagnostics deployment failed: {error}')
