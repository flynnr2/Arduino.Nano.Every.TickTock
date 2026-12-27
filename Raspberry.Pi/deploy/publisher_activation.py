"""Selective activation of the optional ThingSpeak oneshot and its existing timer."""
import ast
import hashlib
from pathlib import Path
import re
import subprocess
import time


SERVICE = 'pendulum-thingspeak.service'
TIMER = 'pendulum-thingspeak.timer'
DROPIN = '90-pendulum-thingspeak-release.conf'
SOURCE = 'pi/pendulum_pi/thingspeak.py'

# Local overrides may customise the station's existing publication schedule.
SCHEDULE_KEYS = frozenset({
    'OnCalendar', 'OnActiveSec', 'OnBootSec', 'OnStartupSec', 'OnUnitActiveSec',
    'OnUnitInactiveSec', 'AccuracySec', 'RandomizedDelaySec', 'FixedRandomDelay',
    'Persistent', 'WakeSystem', 'RemainAfterElapse',
})


def _payload_tree(root, manifest):
    from component_deployment import verified_tree
    tree = verified_tree(root, manifest, SOURCE)
    bodies = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'build_payload']
    if len(bodies) != 1:
        raise ValueError('Expected exactly one ThingSpeak payload builder')
    fn = bodies[0]
    body, fn.body = fn.body, []
    # Precision in an existing numeric presentation can vary independently of
    # its source field, model, destination or eligibility checks.
    for statement in body:
        for node in ast.walk(statement):
            if (isinstance(node, ast.FormattedValue) and isinstance(node.format_spec, ast.JoinedStr)
                    and len(node.format_spec.values) == 1):
                spec = node.format_spec.values[0]
                if isinstance(spec, ast.Constant) and re.fullmatch(r'\.(?:[1-9]|1[0-5])[fg]', str(spec.value)):
                    spec.value = '.<precision>' + spec.value[-1]
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r'0\.0{1,15}', node.value):
                node.value = '0.<zeros>'
    return ast.dump(tree), body


def _extra_skip(statement, names):
    """An additional fail-closed filter may compare already calculated values."""
    if not (isinstance(statement, ast.If) and not statement.orelse and len(statement.body) == 1
            and isinstance(statement.body[0], ast.Return)):
        return False
    value = statement.body[0].value
    if not (isinstance(value, ast.Tuple) and len(value.elts) == 2
            and isinstance(value.elts[0], ast.Constant) and value.elts[0].value is None
            and isinstance(value.elts[1], ast.Constant) and isinstance(value.elts[1].value, str)):
        return False
    allowed = (ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Name, ast.Load, ast.Constant,
               ast.And, ast.Or, ast.Not, ast.USub, ast.UAdd, ast.Eq, ast.NotEq,
               ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot)
    return all(isinstance(node, allowed) and (not isinstance(node, ast.Name) or node.id in names)
               for node in ast.walk(statement.test))


def publisher_contract(old_release, release, old, candidate):
    """Permit numeric presentation and additional eligibility filters in the payload builder."""
    left, old_body = _payload_tree(old_release, old)
    right, new_body = _payload_tree(release, candidate)
    if left != right:
        raise ValueError('ThingSpeak module differs outside the payload builder')
    position = 0
    names = {'include_humidity'}
    for statement in new_body:
        if position < len(old_body) and ast.dump(statement) == ast.dump(old_body[position]):
            if isinstance(statement, ast.Assign):
                names.update(node.id for target in statement.targets for node in ast.walk(target)
                             if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store))
            position += 1
        elif not _extra_skip(statement, names):
            raise ValueError('ThingSpeak payload change requires coordinated review')
    if position != len(old_body):
        raise ValueError('ThingSpeak payload change removes an existing publication check or field')


def _command(python, config, isolated):
    return ' '.join([str(python), *(['-I'] if isolated else []), '-m', 'pendulum_pi', 'thingspeak',
                     '--config', str(config), '--publisher-config', str(config.with_name('thingspeak.json'))])


def override_text(release, config):
    command = _command(release / 'venv/bin/python', config, True)
    return ('# Managed by deploy-components.py; full activation removes this override.\n[Service]\n'
            f'ExecCondition=\nExecCondition={command} --check-ready\nExecStart=\nExecStart={command}\n')


def _properties(systemctl, unit, names):
    output = systemctl('show', unit, '--all', '--property=' + ','.join(names))
    values = dict(line.split('=', 1) for line in output.splitlines() if '=' in line)
    if set(values) != set(names):
        raise ValueError(f'Incomplete systemd properties for {unit}')
    return values


def _timer_guard(systemctl, units):
    names = ('LoadState', 'NeedDaemonReload', 'FragmentPath', 'DropInPaths', 'UnitFileState',
             'ActiveState', 'ActiveEnterTimestampMonotonic', 'Unit')
    props = _properties(systemctl, TIMER, names)
    if (props['LoadState'] != 'loaded' or props['NeedDaemonReload'] != 'no'
            or props['FragmentPath'] != str(units / TIMER) or props['Unit'] != SERVICE):
        raise ValueError('ThingSpeak timer is unprovisioned, redirected or awaiting reload')
    paths = [Path(p) for p in props['DropInPaths'].split()]
    directory = units / (TIMER + '.d')
    if directory.is_symlink() or set(paths) != set(directory.glob('*.conf')):
        raise ValueError('ThingSpeak timer overrides on disk differ from the loaded timer')
    hashes = {}
    for path in paths:
        if path.parent != directory or path.is_symlink() or not path.is_file():
            raise ValueError('Unexpected ThingSpeak timer override path')
        data = path.read_bytes()
        section = ''
        for line in data.decode().splitlines():
            line = line.strip()
            if not line or line[0] in '#;':
                continue
            if line == '[Timer]':
                section = line
            elif (section != '[Timer]' or line.partition('=')[0].strip() not in SCHEDULE_KEYS
                  or '=' not in line or line.endswith('\\')):
                raise ValueError('ThingSpeak timer override requires coordinated review')
        hashes[str(path)] = hashlib.sha256(data).hexdigest()
    props['schedule_files'] = hashes
    return props


def _check_commands(systemctl, units, python, config, pinned):
    names = ('LoadState', 'NeedDaemonReload', 'FragmentPath', 'DropInPaths', 'ExecStart', 'ExecCondition')
    props = _properties(systemctl, SERVICE, names)
    drop = units / (SERVICE + '.d') / DROPIN
    if (props['LoadState'] != 'loaded' or props['NeedDaemonReload'] != 'no'
            or props['FragmentPath'] != str(units / SERVICE)
            or props['DropInPaths'].split() != ([str(drop)] if pinned else [])):
        raise ValueError('ThingSpeak service has an unexpected command override or requires reload')
    command = _command(python, config, pinned)
    for name, argv in [('ExecStart', command), ('ExecCondition', command + ' --check-ready')]:
        value = props[name]
        if (value.count('argv[]=') != 1 or
                not value.startswith(f'{{ path={python} ; argv[]={argv} ; ignore_errors=no ;')):
            raise ValueError(f'Loaded ThingSpeak {name} differs from its verified release')


# The CLI may record an error in publication.json on invalid credentials.
# Exercise its read-only prerequisites directly and keep credentials in the
# service user's process. The check produces no credential or payload output.
_READINESS = """from pathlib import Path
import sys
from pendulum_pi.config import load_settings, validate
from pendulum_pi.thingspeak import load_config, read_write_key, _validated, build_payload
validate(load_settings(Path(sys.argv[1])))
path = Path(sys.argv[2])
if sys.argv[3] == 'armed':
    config = load_config(path)
    if not config.enabled or not _validated(path, config, read_write_key(config)):
        raise SystemExit(1)
"""


def preflight(systemctl, baseline_release, active_release, release, config, units):
    for name in (SERVICE, TIMER):
        installed = units / name
        baseline = (baseline_release / 'deployment' / name).read_bytes()
        if (installed.is_symlink() or installed.read_bytes() != baseline
                or (release / 'deployment' / name).read_bytes() != baseline):
            raise ValueError(f'ThingSpeak requires the verified installed unit: {name}')
    guard = _timer_guard(systemctl, units)
    drop = units / (SERVICE + '.d') / DROPIN
    pinned = drop.exists()
    if pinned and (active_release is None or drop.is_symlink() or
                   drop.read_text() != override_text(active_release, config)):
        raise ValueError('Previous ThingSpeak pin does not match its verified release')
    if not pinned and active_release not in (None, baseline_release):
        raise ValueError('Previous ThingSpeak pin is missing')
    python = (active_release if pinned else baseline_release.parent.parent) / 'venv/bin/python'
    _check_commands(systemctl, units, python, config, pinned)
    armed = guard['ActiveState'] == 'active' or guard['UnitFileState'] in ('enabled', 'enabled-runtime')
    subprocess.run(['runuser', '-u', 'pendulum', '--', str(release / 'venv/bin/python'),
                    '-I', '-B', '-c', _READINESS, str(config), str(config.with_name('thingspeak.json')),
                    'armed' if armed else 'inactive'], timeout=15, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return guard


def wait_idle(systemctl):
    """Let any current POST finish. Reloading the unit never launches or kills it."""
    deadline = time.monotonic() + 25
    while True:
        state = systemctl('show', SERVICE, '--property=ActiveState', '--value')
        if state in ('inactive', 'failed'):
            return
        if time.monotonic() >= deadline:
            raise ValueError('Timed out waiting for the current ThingSpeak invocation to finish')
        time.sleep(.25)


def verify(systemctl, release, config, units, guard):
    _check_commands(systemctl, units, release / 'venv/bin/python', config, True)
    if _timer_guard(systemctl, units) != guard:
        raise ValueError('ThingSpeak timer state, schedule or enablement changed during activation')
