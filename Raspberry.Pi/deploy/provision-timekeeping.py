#!/usr/bin/env python3
"""Read-only by default; bounded Debian/Raspberry Pi OS timekeeping commissioning.

No package installation, application service control, boot changes or clock-step
commands. This is deliberately not a migration tool for customised hosts.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

GPS_DEFAULTS = Path('/etc/default/gpsd')
CHRONY_CONF = Path('/etc/chrony/chrony.conf')
CHRONY_TEMPLATE = Path('/usr/share/chrony/chrony.conf')
BASELINE = Path('/var/lib/pendulum-timekeeping')
BACKUP_DIRECTORY = Path('/var/backups/pendulum-timekeeping')
BEGIN = '# BEGIN pendulum timekeeping (provision-timekeeping.py)'
END = '# END pendulum timekeeping'
UNITS = ('gpsd.socket', 'gpsd.service', 'chrony.service')
CONFLICTS = ('systemd-timesyncd.service', 'ntp.service', 'ntpsec.service',
             'openntpd.service', 'ptp4l.service', 'phc2sys.service')
PACKAGES = ('gpsd', 'gpsd-clients', 'chrony', 'pps-tools')
ROOT_UID = 0
# The Nano owns GNSS configuration; gpsd must never write to the receiver.
GPS_BAUDS = (9600, 38400)
GPS_OPTIONS = {baud: f'-n -b -s {baud}' for baud in GPS_BAUDS}
GPS_VALUES = {'START_DAEMON': 'true', 'DEVICES': '/dev/serial0',
              'GPSD_OPTIONS': GPS_OPTIONS[9600], 'USBAUTO': 'false'}


class Refusal(RuntimeError):
    pass


def run(*args: str, check: bool = True) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=20)
    if check and result.returncode:
        raise Refusal(f'{" ".join(args)}: {result.stderr.strip() or result.stdout.strip()}')
    return result.stdout.strip()


def assignment_lines(text: str) -> dict[str, str]:
    """Parse only the shell-assignment subset shipped by the Debian package."""
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = re.fullmatch(r'([A-Z_]+)="([^"\n$`\\]*)"\s*', line)
        if not match or match[1] in found:
            raise Refusal('gpsd defaults contain unsupported or duplicate shell assignments')
        found[match[1]] = match[2]
    if set(found) - (set(GPS_VALUES) | {'GPSD_SOCKET'}):
        raise Refusal('gpsd defaults contain additional options; use a stock fresh OS')
    return found


def gps_defaults(text: str, baud: int = 9600) -> str:
    assignment_lines(text)
    lines = text.splitlines(keepends=True)
    for key, value in dict(GPS_VALUES, GPSD_OPTIONS=GPS_OPTIONS[baud]).items():
        replacement = f'{key}="{value}"\n'
        matches = [i for i, line in enumerate(lines) if line.startswith(key + '=')]
        if matches:
            lines[matches[0]] = replacement
        else:
            if lines and not lines[-1].endswith('\n'):
                lines[-1] += '\n'
            lines.append(replacement)
    return ''.join(lines)


def chrony_base(text: str) -> str:
    """Remove only the block this helper owns."""
    if BEGIN in text or END in text:
        pattern = re.escape(BEGIN) + r'\n# Measured NMEA offset: [^\n]+ seconds\n' + (
            r'refclock SHM 0 refid NMEA precision 1e-1 offset [^\n]+ noselect\n'
            r'refclock PPS /dev/pps0 refid GPS lock NMEA prefer\n') + re.escape(END) + '\n'
        matches = list(re.finditer(pattern, text))
        if len(matches) != 1 or text.count(BEGIN) != 1 or text.count(END) != 1:
            raise Refusal('unrecognised/edited pendulum chrony block')
        match = matches[0]
        text = text[:match.start()] + text[match.end():]
    return text


def chrony_config(text: str, offset: float) -> str:
    base = chrony_base(text)
    # No extra newline is inserted: restoring the original stock bytes must work.
    if not base.endswith('\n'):
        raise Refusal('stock chrony configuration must end in a newline')
    active = [line.split('#', 1)[0].strip() for line in base.splitlines()]
    if any(re.match(r'^(refclock|local|include)\b', line) for line in active):
        raise Refusal('existing chrony references/includes/local mode need manual review')
    if not any(re.match(r'^(pool|server|peer)\s', line) for line in active):
        raise Refusal('stock main chrony config must retain a network fallback source')
    steps = [line.split() for line in active if re.match(r'^makestep\b', line)]
    if len(steps) > 1 or any(len(fields) != 3 or not fields[2].isdigit() or int(fields[2]) < 1 for fields in steps):
        raise Refusal('unbounded/recurring automatic clock steps require manual review')
    # Keep the distribution finite startup correction window. This helper is
    # allowed only before capture is commissioned and never issues a step command.
    # Allow only distribution snippet locations; custom include trees are outside
    # this fresh-host helper's supported inputs.
    for line in active:
        if line.startswith('confdir ') and line != 'confdir /etc/chrony/conf.d':
            raise Refusal('unsupported chrony confdir')
        if line.startswith('sourcedir ') and line not in ('sourcedir /etc/chrony/sources.d', 'sourcedir /run/chrony-dhcp'):
            raise Refusal('unsupported chrony sourcedir')
    value = format(offset, '.9g')
    return (base + BEGIN + '\n' + f'# Measured NMEA offset: {value} seconds\n'
            + f'refclock SHM 0 refid NMEA precision 1e-1 offset {value} noselect\n'
            + 'refclock PPS /dev/pps0 refid GPS lock NMEA prefer\n' + END + '\n')


def conffile_hashes(package: str) -> dict[str, str]:
    output = run('dpkg-query', '-W', '-f=${Conffiles}', package)
    return {fields[0]: fields[1] for line in output.splitlines()
            if len(fields := line.split()) == 2}


def stock_hash(path: Path, text: str, package: str) -> bool:
    expected = conffile_hashes(package).get(str(path))
    if expected is None and path == CHRONY_CONF and package == 'chrony':
        # Debian Trixie installs the main config with ucf from this template.
        expected = packaged_file_hash(CHRONY_TEMPLATE, package)
    return expected is not None and hashlib.md5(text.encode()).hexdigest() == expected


def unit_properties(unit: str) -> dict[str, str]:
    output = run('systemctl', 'show', unit, '--no-pager',
                 '--property=LoadState,ActiveState,UnitFileState,FragmentPath,DropInPaths,User,ExecStart')
    return dict(line.split('=', 1) for line in output.splitlines() if '=' in line)


def packaged_file_hash(path: Path, package: str) -> str | None:
    """Look up package data files, including on merged-/usr distributions."""
    resolved = path.resolve()
    hashes = Path('/var/lib/dpkg/info') / (package + '.md5sums')
    for line in hashes.read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        if Path('/' + name).resolve() == resolved:
            return digest
    return None


def packaged_unit(fragment: str, package: str) -> bool:
    path = Path(fragment)
    digest = packaged_file_hash(path, package)
    return digest is not None and hashlib.md5(path.read_bytes()).hexdigest() == digest


def native_root_start(unit: str, props: dict, *, native_verified: bool) -> bool:
    """Account for Debian chrony's credential exception in the actual unit file.

    systemctl show normalises away the ExecStart ! prefix, so User=_chrony alone
    does not tell us which credentials are used for initial device/SHM access.
    """
    if props.get('User') in ('', 'root'):
        return True
    if unit != 'chrony.service' or props.get('User') not in ('_chrony', 'chrony') or not native_verified:
        return False
    section, starts = '', []
    for raw in Path(props['FragmentPath']).read_text().splitlines():
        line = raw.strip()
        if line.startswith('['):
            section = line
        elif section == '[Service]' and line.startswith('ExecStart='):
            starts.append(line.removeprefix('ExecStart=').strip())
    return starts == ['!/usr/sbin/chronyd $DAEMON_OPTS']


def application_blockers() -> list[str]:
    blockers = []
    # Include timers, services and sockets; enabled application units could start
    # during commissioning even if they happen to be inactive at the first check.
    listed = run('systemctl', 'list-units', '--all', '--no-legend', '--plain',
                 'pendulum-*', check=True)
    for line in listed.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[2] not in ('inactive', 'failed'):
            blockers.append(f'Pendulum unit is running/transitioning: {fields[0]}')
    # systemctl returns a failure status for an unmatched unit-file glob.
    enabled = run('systemctl', 'list-unit-files', '--no-legend', '--plain', '--no-pager')
    for line in enabled.splitlines():
        fields = line.split()
        if (len(fields) >= 2 and fields[0].startswith('pendulum-')
                and fields[1] in ('enabled', 'enabled-runtime', 'linked', 'linked-runtime')):
            blockers.append(f'Pendulum unit may start automatically: {fields[0]}')
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            argv = (entry / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
        except FileNotFoundError:
            continue
        except PermissionError:
            blockers.append('Cannot inspect all processes; rerun read-only preflight with sudo')
            break
        if re.search(r'(?:-m\s+pendulum_pi\b|/opt/pendulum/|pendulum_pi[/\s])', argv):
            blockers.append(f'Pendulum application process exists: PID {entry.name}')
    return blockers


def pps_device_tree_node() -> Path:
    device = Path('/sys/class/pps/pps0')
    node = device / 'device/of_node'
    if node.exists():
        return node
    # Newer kernels register this as a virtual PPS device. The pps-gpio
    # source name is the platform device's name and ID, including .-1 for no ID.
    name = (device / 'name').read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_@,.-]*\.(?:-1|[0-9]+)', name):
        raise Refusal('/dev/pps0 has no identifiable pps-gpio platform device')
    bound_device = Path('/sys/bus/platform/drivers/pps-gpio') / name.removesuffix('.-1')
    if not bound_device.is_symlink():
        raise Refusal('/dev/pps0 does not match a device bound to the pps-gpio driver')
    return bound_device / 'of_node'


def device_checks() -> tuple[list[str], list[str]]:
    facts, blockers = [], []
    uart = Path('/dev/serial0')
    pps = Path('/dev/pps0')
    for device in (uart, pps):
        try:
            info = device.stat()
            if not stat.S_ISCHR(info.st_mode):
                raise Refusal(f'{device} is not a character device')
            facts.append(f'{device} -> {device.resolve()} mode {stat.S_IMODE(info.st_mode):04o} '
                         f'uid={info.st_uid} gid={info.st_gid}; native daemons must start as root')
            if info.st_uid != 0 or not info.st_mode & stat.S_IRUSR or not info.st_mode & stat.S_IWUSR:
                raise Refusal(f'{device} requires root ownership and owner read/write permission')
        except (OSError, Refusal) as exc:
            blockers.append(str(exc))
    if uart.resolve().name not in ('ttyAMA0', 'ttyS0'):
        blockers.append('/dev/serial0 must resolve to the expected on-board ttyAMA0 or ttyS0')
    try:
        node = pps_device_tree_node()
        gpio = (node / 'gpios').read_bytes()
        compatible = (node / 'compatible').read_bytes().split(b'\0')
        if b'pps-gpio' not in compatible or len(gpio) < 12 or int.from_bytes(gpio[4:8], 'big') != 17:
            blockers.append('/dev/pps0 is not device-tree pps-gpio on GPIO17')
        else:
            facts.append('/dev/pps0 source: device-tree pps-gpio GPIO17')
        cmdline = Path('/proc/cmdline').read_text()
        for name in ('serial0', uart.resolve().name):
            if re.search(r'(?:^|\s)console=' + re.escape(name) + r'(?:,|\s|$)', cmdline):
                blockers.append(f'GPS UART is owned by the kernel console ({name})')
    except (OSError, Refusal) as exc:
        blockers.append(f'Cannot verify PPS source/kernel console: {exc}')
    targets = {str(device.resolve()): expected for device, expected in (
        (uart, 'gpsd.service'), (pps, 'chrony.service'))}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            descriptors = list((entry / 'fd').iterdir())
            for descriptor in descriptors:
                try:
                    target = os.readlink(descriptor)
                except FileNotFoundError:
                    continue
                if target in targets:
                    cgroup = (entry / 'cgroup').read_text()
                    expected = targets[target]
                    if not any(line.endswith('/' + expected) for line in cgroup.splitlines()):
                        blockers.append(f'{target} has unexpected owner PID {entry.name}; expected {expected}')
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            blockers.append('Cannot inspect all device owners; rerun preflight with sudo')
            break
    return facts, blockers


def preflight(offset: float | None, gps_baud: int | None = None) -> tuple[dict[Path, str], list[str], list[str], dict]:
    facts, blockers, desired, states = [], [], {}, {}
    if sys.platform != 'linux':
        return {}, [], ['Supported only on Debian/Raspberry Pi OS Linux'], {}
    os_release = Path('/etc/os-release').read_text()
    if not re.search(r'^ID=(?:"?)(?:debian|raspbian)(?:"?)$', os_release, re.M):
        blockers.append('Supported only on Debian or Raspberry Pi OS')
    for package in PACKAGES:
        try:
            facts.append(run('dpkg-query', '-W', '-f=${binary:Package} ${Version} ${Status}', package))
            if run('dpkg-query', '-W', '-f=${Status}', package) != 'install ok installed':
                blockers.append(f'Install prerequisite package separately: {package}')
        except Refusal:
            blockers.append(f'Install prerequisite package separately: {package}')
    try:
        blockers.extend(application_blockers())
        for unit in UNITS:
            props = unit_properties(unit)
            states[unit] = props
            facts.append(f'{unit}: {props.get("ActiveState")} / {props.get("UnitFileState")}')
            if props.get('LoadState') != 'loaded' or props.get('DropInPaths') or not props.get('FragmentPath', '').startswith(('/usr/lib/systemd/system/', '/lib/systemd/system/')):
                blockers.append(f'{unit}: requires native distribution unit without overrides')
            native_verified = (not props.get('DropInPaths') and packaged_unit(
                props.get('FragmentPath', ''), 'chrony' if unit == 'chrony.service' else 'gpsd'))
            if not native_verified:
                blockers.append(f'{unit}: native unit differs from package bytes or has overrides')
            if props.get('ExecStart'):
                facts.append(f'{unit} effective command: {props["ExecStart"]}')
            if not native_root_start(unit, props, native_verified=native_verified):
                blockers.append(f'{unit}: expected verified native root startup for SHM/device permissions')
            elif unit == 'chrony.service' and props.get('User') not in ('', 'root'):
                facts.append(f'{unit}: User={props["User"]}; packaged ExecStart=! starts chronyd as root before privilege drop')
            if props.get('UnitFileState') not in ('enabled', 'disabled'):
                blockers.append(f'{unit}: unsupported enablement state {props.get("UnitFileState")}')
        for unit in CONFLICTS:
            props = unit_properties(unit)
            if props.get('ActiveState') not in ('inactive', 'failed') or props.get('UnitFileState') in ('enabled', 'enabled-runtime'):
                blockers.append(f'Conflicting clock service: {unit}; resolve separately during commissioning')
        device_facts, device_blockers = device_checks()
        facts.extend(device_facts)
        blockers.extend(device_blockers)
    except (OSError, Refusal) as exc:
        blockers.append(str(exc))
    try:
        gps_text = GPS_DEFAULTS.read_text()
        gps_values = assignment_lines(gps_text)
        configured_baud = next((baud for baud, options in GPS_OPTIONS.items()
                                if options == gps_values.get('GPSD_OPTIONS')), 9600)
        for line in CHRONY_CONF.read_text().splitlines():
            if re.match(r'^\s*(refclock|makestep|local)\s', line):
                facts.append('Current chrony directive: ' + line.strip())
        # Require package stock or exactly our substitutions of the package stock.
        # For a managed rerun, compare preserved first-commissioning originals.
        baseline = BASELINE
        if baseline.exists() or baseline.is_symlink():
            secure_directory(baseline)
            if not os.access(baseline, os.R_OK | os.X_OK):
                raise Refusal('Cannot inspect root-only commissioning baseline; rerun read-only preflight with sudo')
        for path, package in ((GPS_DEFAULTS, 'gpsd'), (CHRONY_CONF, 'chrony')):
            if path.is_symlink() or not path.is_file():
                raise Refusal(f'{path}: expected regular distribution configuration')
            original = baseline / path.name
            if original.is_symlink():
                raise Refusal(f'{original}: baseline must not be a symlink')
            candidate = original.read_text() if original.exists() else path.read_text()
            if path == CHRONY_CONF and not stock_hash(path, candidate, package):
                raise Refusal(f'{path}: not stock package configuration; use a clean fresh host')
            if path == GPS_DEFAULTS:
                allowed = {'START_DAEMON': {'true', 'false'},
                           'DEVICES': {'', '/dev/serial0'},
                           'GPSD_OPTIONS': {'', '-n', '-n -s 9600', *GPS_OPTIONS.values()},
                           'USBAUTO': {'true', 'false'},
                           'GPSD_SOCKET': {'/run/gpsd.sock', '/var/run/gpsd.sock'}}
                if any(value not in allowed[key] for key, value in assignment_lines(candidate).items()):
                    raise Refusal("gpsd defaults require clean stock options or this tool's supported settings")
            if original.exists():
                if path == GPS_DEFAULTS and gps_defaults(candidate, configured_baud) != path.read_text():
                    raise Refusal(f'{path}: operator edits after commissioning require manual review')
                if path == CHRONY_CONF and chrony_base(path.read_text()) != candidate:
                    raise Refusal(f'{path}: operator edits after commissioning require manual review')
        # Native chrony must not have additional command-line settings.
        daemon_defaults = Path('/etc/default/chrony')
        if daemon_defaults.exists() and not stock_hash(daemon_defaults, daemon_defaults.read_text(), 'chrony'):
            raise Refusal('/etc/default/chrony: custom daemon options require manual review')
        for directory in (Path('/etc/chrony/conf.d'),):
            if list(directory.glob('*.conf')):
                raise Refusal(f'{directory}: additional chrony snippets need manual review')
        if gps_values.get('GPSD_SOCKET', '/run/gpsd.sock') not in ('/run/gpsd.sock', '/var/run/gpsd.sock'):
            raise Refusal('gpsd control socket is not the stock local path')
        desired[GPS_DEFAULTS] = gps_defaults(gps_text, gps_baud or configured_baud)
        if offset is None:
            blockers.append('Supply operator-measured --nmea-offset-seconds to render the chrony plan')
        else:
            desired[CHRONY_CONF] = chrony_config(CHRONY_CONF.read_text(), offset)
    except (OSError, Refusal) as exc:
        blockers.append(str(exc))
    return desired, facts, list(dict.fromkeys(blockers)), states


def atomic_write(path: Path, content: str, original: Path) -> None:
    """Replace config atomically while preserving the original mode/ownership."""
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        info = original.stat()
        os.chmod(name, stat.S_IMODE(info.st_mode))
        os.chown(name, info.st_uid, info.st_gid)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def apply(desired: dict[Path, str], states: dict) -> str:
    changed = {path: text for path, text in desired.items() if path.read_text() != text}
    # Idempotent rerun must not restart an already configured daemon.
    if not changed and all(p['ActiveState'] == 'active' and p['UnitFileState'] == 'enabled'
                           for p in states.values()):
        return 'Already configured; no files or services changed.'
    if blockers := application_blockers():
        raise Refusal('; '.join(blockers))
    if BASELINE.exists() or BASELINE.is_symlink():
        secure_directory(BASELINE)
    backup = Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%dT%H%M%SZ-', time.gmtime()),
                                   dir=backup_parent()))
    originals = {}
    for path in changed:
        target = backup / path.name
        copy_original(path, target)
        originals[path] = target
    baseline = BASELINE
    new_baseline = not baseline.exists()
    try:
        if new_baseline:
            baseline.mkdir(mode=0o700)
            for path in desired:
                copy_original(path, baseline / path.name)
        for path, text in changed.items():
            atomic_write(path, text, originals[path])
        # -p parses and prints configuration; it never starts a daemon or sets time.
        run('/usr/sbin/chronyd', '-p', '-f', str(CHRONY_CONF))
        run('systemctl', 'enable', *UNITS)
        # SHM is available independently of service ordering; explicit gpsd startup
        # with -n continues even when there is no application client.
        run('systemctl', 'restart', 'gpsd.socket', 'gpsd.service')
        run('systemctl', 'restart', 'chrony.service')
        for unit in UNITS:
            if unit_properties(unit).get('ActiveState') != 'active':
                raise Refusal(f'{unit} did not remain active')
    except Exception as failure:
        recovery_errors = []
        for path, source in originals.items():
            try:
                atomic_write(path, source.read_text(), source)
            except Exception as exc:
                recovery_errors.append(f'restore {path}: {exc}')
        # Only commissioning-owned OS units are touched, never Pendulum units.
        for unit in reversed(UNITS):
            try:
                run('systemctl', 'enable' if states[unit]['UnitFileState'] == 'enabled' else 'disable', unit)
                run('systemctl', 'restart' if states[unit]['ActiveState'] == 'active' else 'stop', unit)
            except Exception as exc:
                recovery_errors.append(f'restore {unit}: {exc}')
        if new_baseline:
            shutil.rmtree(baseline)
        suffix = '; rollback errors: ' + '; '.join(recovery_errors) if recovery_errors else '; files and OS unit states restored'
        raise Refusal(f'Commissioning failed: {failure}{suffix}; backup {backup}') from failure
    return f'Configured OS services; originals retained at {backup}. Hardware acceptance remains outstanding.'


def copy_original(source: Path, target: Path) -> None:
    shutil.copy2(source, target)
    info = source.stat()
    os.chown(target, info.st_uid, info.st_gid)


def secure_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or stat.S_IMODE(info.st_mode) & 0o077:
        raise Refusal(f'{path}: expected a root-owned private directory, without symlinks')


def backup_parent() -> Path:
    path = BACKUP_DIRECTORY
    if not path.exists() and not path.is_symlink():
        path.mkdir(mode=0o700, parents=True)
    secure_directory(path)
    return path


def measured_offset(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or abs(number) >= 0.5:
        raise argparse.ArgumentTypeError('measured offset must be finite and strictly between -0.5 and 0.5 seconds; larger values need manual second-association review')
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='read-only preflight and concrete file diffs (default)')
    mode.add_argument('--apply', action='store_true', help='apply only during fresh-host commissioning')
    parser.add_argument('--fresh-host-commissioning', action='store_true', help='explicitly acknowledge a non-recording fresh host')
    parser.add_argument('--gps-baud', type=int, choices=GPS_BAUDS,
                        help='GPS UART rate; defaults to 9600 on a fresh host and preserves a managed rate')
    parser.add_argument('--nmea-offset-seconds', type=measured_offset,
                        help='operator-measured signed NMEA latency compensation; no default calibration')
    args = parser.parse_args(argv)
    if args.apply and (not args.fresh_host_commissioning or args.nmea_offset_seconds is None):
        parser.error('--apply requires --fresh-host-commissioning and operator-measured --nmea-offset-seconds')
    if args.apply and os.geteuid() != 0:
        parser.error('--apply requires root during fresh-host commissioning')
    try:
        desired, facts, blockers, states = preflight(args.nmea_offset_seconds, args.gps_baud)
        print('READ-ONLY PREFLIGHT' if not args.apply else 'FRESH-HOST COMMISSIONING PREFLIGHT')
        for fact in facts:
            print('  ' + fact)
        for path, content in desired.items():
            before = path.read_text()
            print(''.join(difflib.unified_diff(before.splitlines(keepends=True), content.splitlines(keepends=True),
                                             fromfile=str(path), tofile=str(path) + ' (planned)')), end='')
        print('Planned OS service actions: enable gpsd.socket gpsd.service chrony.service; restart gpsd.socket gpsd.service then chrony.service (only when changes/startup are needed).')
        if blockers:
            print('APPLY BLOCKED:')
            for blocker in blockers:
                print('  ' + blocker)
            if not args.apply:
                print('No changes made. Preflight is not physical timekeeping qualification.')
            return 1
        if args.apply:
            print(apply(desired, states))
        else:
            print('No changes made. Preflight is not physical timekeeping qualification.')
        return 0
    except (OSError, Refusal, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
