#!/usr/bin/env python3
"""Activate an immutable web-only release without moving the producer environment."""
import argparse
from datetime import datetime, timezone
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
import urllib.error
import urllib.request

from release_manifest import verify
from source_revision import source_revision
from component_deployment import (service_release, dispatch_legacy, override_state, service_paths, worker_source,
                                  compatible_build_platform, generated_dependency_policy)

ROOT = Path('/opt/pendulum')
CONFIG = Path('/var/lib/pendulum/config.json')
UNITS = Path('/etc/systemd/system')
WEB = 'pendulum-web.service'
STORAGE = 'pendulum-storage.service'
MOTION = 'pendulum-motion.service'
RAW = 'pendulum-raw.service'
DROPIN = '90-pendulum-web-release.conf'
PRODUCERS = tuple('pendulum-' + name + '.service' for name in
                  ('i2c-recovery', 'acquire', 'analyze', 'sensors', 'oled', 'storage'))
ID = re.compile(r'[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z-[0-9]+')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def web_source(name):
    return (name in {'pi/pendulum_pi/history.py', 'pi/pendulum_pi/web.py', 'pi/pendulum_pi/service_health.py'}
            or name.startswith('pi/pendulum_pi/static/'))


def changed(left, right):
    return {name for name in left.keys() | right.keys() if left.get(name) != right.get(name)}


def regular_file_inventory(entry):
    return (isinstance(entry, dict) and set(entry) == {'sha256', 'size'} and
            isinstance(entry['sha256'], str) and
            re.fullmatch(r'[a-f0-9]{64}', entry['sha256']) is not None and
            type(entry['size']) is int and entry['size'] >= 0)


def web_release_source(name):
    return web_source(name) or worker_source(name)


def compatible(baseline, candidate, *, allowed_source=web_release_source,
               build_prefixes=(('pi/build/lib/', 'pi/'),)):
    """Default deny every packaged source/config/unit/dependency change outside web."""
    if (baseline['python'] != candidate['python'] or
            not compatible_build_platform(baseline['platform'], candidate['platform'])):
        raise ValueError('Python or platform differs from the producer baseline')
    if baseline['dependencies'] != candidate['dependencies']:
        raise ValueError('Installed dependency versions/requirements differ from the producer baseline')
    deployment_changes = changed(baseline['deployment'], candidate['deployment'])
    source_changes = changed(baseline['source'], candidate['source'])
    policy = 'dependency-policy.json'
    source_policy = 'deployment/' + policy
    if not all(generated_dependency_policy(manifest) for manifest in (baseline, candidate)):
        raise ValueError('Generated dependency policy must match the canonical build receipt and paired inventories')
    if policy in deployment_changes or source_policy in source_changes:
        deployment_changes.discard(policy)
        source_changes.discard(source_policy)
    constraint = 'baseline-constraints.txt'
    source_constraint = 'deployment/' + constraint
    if constraint in deployment_changes or source_constraint in source_changes:
        # Preparation records constraints from the environment it replaces.
        # Those build inputs can retain unrelated packages absent from the
        # prepared runtime. Only their paired regular-file records may differ;
        # actual dependencies and installed runtime bytes remain fixed below.
        for manifest in (baseline, candidate):
            entry = manifest['deployment'].get(constraint)
            if (not regular_file_inventory(entry) or
                    manifest['source'].get(source_constraint) != entry):
                raise ValueError('Generated constraints must have matching regular-file source/deployment inventories')
        deployment_changes.discard(constraint)
        source_changes.discard(source_constraint)
    if deployment_changes:
        raise ValueError('Deployment/configuration inputs differ from the producer baseline')
    for name in baseline['environment'].keys() | candidate['environment'].keys():
        if not re.fullmatch(r'bin/python(?:\d+(?:\.\d+)?)?', name):
            continue
        if baseline['environment'].get(name) != candidate['environment'].get(name):
            raise ValueError('Prepared Python interpreter differs from the producer baseline')
    # pip wheel leaves generated copies in the staging directory inventoried by
    # preparation. Permit web copies only when they match canonical source in
    # each release; producer copies and every other build path remain fixed.
    for name in tuple(source_changes):
        match = next(((prefix, canonical) for prefix, canonical in build_prefixes
                      if name.startswith(prefix)), None)
        if match is None:
            continue
        build_prefix, canonical_prefix = match
        canonical = canonical_prefix + name[len(build_prefix):]
        if not allowed_source(canonical):
            continue
        for manifest in (baseline, candidate):
            entry = manifest['source'].get(name)
            if entry is not None and (not regular_file_inventory(entry) or
                                      entry != manifest['source'].get(canonical)):
                raise ValueError('Generated web build copy differs from canonical source: ' + name)
        source_changes.discard(name)
    # SOURCES.txt is setuptools' build file list, not imported package metadata.
    # Its content can change with the allowed web files. Canonical source, other
    # package metadata and installed runtime bytes are independently checked.
    sources = 'pi/pendulum_pi.egg-info/SOURCES.txt'
    if sources in source_changes:
        if any(not regular_file_inventory(manifest['source'].get(sources))
               for manifest in (baseline, candidate)):
            raise ValueError('Generated source list must retain regular-file inventories')
        source_changes.discard(sources)
    forbidden = sorted(name for name in source_changes if not allowed_source(name))
    if forbidden:
        raise ValueError('Non-web packaged source changed: ' + ', '.join(forbidden))
    # Compare installed package bytes too. Venv paths legitimately differ in the
    # launcher scripts, pyvenv.cfg and build provenance (RECORD/direct_url.json).
    # Every runtime package, including all producer modules, is otherwise fixed.
    def runtime(manifest):
        result = {}
        for name, value in manifest['environment'].items():
            marker = '/site-packages/'
            if marker not in name:
                continue
            relative = name.split(marker, 1)[1]
            if '.dist-info/' in relative and relative.rsplit('/', 1)[1] in {'RECORD', 'direct_url.json'}:
                continue
            if allowed_source('pi/' + relative):
                continue
            result[name] = value
        if not result:
            raise ValueError('No installed runtime package inventory found')
        return result
    forbidden = sorted(changed(runtime(baseline), runtime(candidate)))
    if forbidden:
        raise ValueError('Non-web installed runtime bytes changed: ' + ', '.join(forbidden))


def systemctl(*args):
    return subprocess.check_output(['systemctl', *args], text=True).strip()


def stable_unit_properties(properties):
    """Keep command definitions, excluding bookkeeping cleared by daemon-reload."""
    execution = {'ExecStart', 'ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost', 'ExecReload'}
    history = re.compile(
        r'(;\s*ignore_errors=(?:yes|no)\s*);\s*start_time=\[[^\]\r\n]*\]\s*'
        r';\s*stop_time=\[[^\]\r\n]*\]\s*;\s*pid=\d+\s*'
        r';\s*code=[^;{}\r\n]*;\s*status=[^;{}\r\n]*(?=\}\s*(?:\{|$))')
    lines = []
    for line in properties.splitlines():
        name, separator, value = line.partition('=')
        if name in execution:
            value = history.sub(r'\1 ', value)
        lines.append(name + separator + value)
    return '\n'.join(lines)


def producer_units(baseline_release):
    """Include independent capture and motion when provisioned."""
    return (*PRODUCERS, *(unit for unit in (RAW, MOTION)
                         if (baseline_release / 'deployment' / unit).is_file()))


def protected_override(service, baseline_release, baseline):
    release, _, drop = service_release(service, baseline_release, baseline,
                                       root=ROOT, config=CONFIG, units=UNITS, verify=verify)
    if drop is not None:
        loaded_release_command(release, service)
    return drop


def loaded_release_command(release, service):
    unit = f'pendulum-{service}.service'
    command = systemctl('show', unit, '--property=ExecStart', '--value')
    interpreter = str(release / 'venv/bin/python')
    if (f'path={interpreter} ;' not in command or
            f'argv[]={interpreter} -I -m pendulum_pi {service} --config {CONFIG} ;' not in command or
            systemctl('show', unit, '--property=NeedDaemonReload', '--value') != 'no'):
        label = 'analysis' if service == 'analyze' else service
        raise ValueError(f'Loaded {label} command differs from its verified release override')


def snapshot(baseline_release):
    return {unit: stable_unit_properties(systemctl(
                'show', unit, '--property=MainPID,InvocationID,ActiveState,ExecMainStartTimestampMonotonic,ExecStart'))
            for unit in producer_units(baseline_release)}


def trusted_storage_path(path, *, directory=False):
    info = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError(f'Storage override requires root-owned non-writable regular paths: {path}')
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


def storage_override_snapshot(baseline_release, *, allow_pin=False):
    """Accept only the existing archive write grant and preserve its loaded state."""
    directory = UNITS / (STORAGE + '.d')
    override = directory / 'override.conf'
    files = None
    drops = []
    if directory.exists() or directory.is_symlink():
        parent = trusted_storage_path(UNITS, directory=True)
        folder = trusted_storage_path(directory, directory=True)
        entries = sorted(directory.iterdir())
        pin = directory / '90-pendulum-storage-release.conf'
        if allow_pin and pin in entries:
            trusted_storage_path(pin)
            entries.remove(pin)
            drops.append(str(pin))
        if entries:
            if entries != [override]:
                raise ValueError('Storage service has unexpected override files')
            signature = trusted_storage_path(override)
            archive = json.loads(CONFIG.read_text()).get('archive_dir')
            if (not isinstance(archive, str) or not re.fullmatch(r'/[A-Za-z0-9_./-]+', archive) or
                    str(Path(archive)) != archive or '..' in Path(archive).parts):
                raise ValueError('Storage override requires a plain absolute configured archive_dir')
            content = override.read_bytes()
            lines = [line.strip() for line in content.decode('utf-8').splitlines()
                     if line.strip() and not line.lstrip().startswith(('#', ';'))]
            if lines != ['[Service]', 'ReadWritePaths=' + archive]:
                raise ValueError('Storage override may only grant ReadWritePaths for configured archive_dir')
            baseline_paths = [line.split('=', 1)[1].split() for line in
                              (baseline_release / 'deployment' / STORAGE).read_text().splitlines()
                              if line.startswith('ReadWritePaths=')]
            loaded_paths = systemctl('show', STORAGE, '--property=ReadWritePaths', '--value').split()
            if len(baseline_paths) != 1 or sorted(loaded_paths) != sorted([*baseline_paths[0], archive]):
                raise ValueError('Loaded storage write paths differ from baseline plus configured archive_dir')
            if systemctl('show', STORAGE, '--property=NeedDaemonReload', '--value') != 'no':
                raise ValueError('Storage service has pending configuration changes')
            files = (parent, folder, signature, hashlib.sha256(content).hexdigest())
            drops.append(str(override))
        else:
            files = (parent, folder)
    effective = systemctl('show', STORAGE, '--property='
                          'FragmentPath,DropInPaths,ExecStart,ExecStartPre,ExecStartPost,ExecStop,ExecReload,'
                          'Environment,EnvironmentFiles,User,Group,SupplementaryGroups,WorkingDirectory,'
                          'RootDirectory,RootImage,ReadWritePaths,ReadOnlyPaths,InaccessiblePaths,'
                          'BindPaths,BindReadOnlyPaths,ProtectSystem,ProtectHome,NoNewPrivileges')
    return {'dropins': drops, 'files': files, 'effective': stable_unit_properties(effective)}


def dropin_text(release):
    return ('# Managed by activate-web.py; full activation removes this override.\n'
            '[Service]\nExecStart=\n'
            f'ExecStart={release}/venv/bin/python -I -m pendulum_pi web --config {CONFIG}\n')


def web_ready(release):
    command = systemctl('show', WEB, '--property=ExecStart', '--value')
    if (f'path={release}/venv/bin/python ;' not in command or
            f'argv[]={release}/venv/bin/python -I -m pendulum_pi web --config {CONFIG} ;' not in command):
        raise ValueError('Loaded web ExecStart does not match the selected release')
    config = json.loads(CONFIG.read_text())
    host = config.get('web_host', '127.0.0.1')
    host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
    if ':' in host:
        host = '[' + host + ']'
    url = f'http://{host}:{config.get("web_port", 8080)}/api/status'
    # Ignore proxy environment settings for this same-host readiness request.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(10):
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200 and isinstance(json.load(response), dict):
                    return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        if attempt < 9:
            time.sleep(0.5)
    raise ValueError('Web status endpoint did not become ready; restoring the previous web command')


def atomic_bytes(path, content, mode=0o644):
    """Replace one file atomically; neither the shared venv nor config is touched."""
    descriptor, temporary = tempfile.mkstemp(prefix='.web-release-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate_paths(release):
    if not ID.fullmatch(release.name) or release.parent != ROOT / 'releases' or release.is_symlink():
        raise ValueError('Invalid prepared release path')
    for path in (ROOT, ROOT / 'releases', UNITS, UNITS / (WEB + '.d')):
        if path.is_symlink():
            raise ValueError(f'Refusing symlink at managed directory: {path}')
    for path in (CONFIG, release / 'config.json', release / 'config-input.sha256'):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Required regular configuration file missing: {path}')
    config_hash = digest(CONFIG)
    if config_hash != (release / 'config-input.sha256').read_text().strip() or config_hash != digest(release / 'config.json'):
        raise ValueError('Configuration differs from preparation; no setting changes are allowed')
    return config_hash


def activate(release, revision, *, check_only=False, recovery_check=None, capture_guard=False, on_rollback=None, verify_recorders=None):
    config_hash = validate_paths(release)
    baseline_path = (ROOT / 'installed-manifest.json').resolve(strict=True)
    baseline_release = baseline_path.parent
    if baseline_path.name != 'manifest.json' or baseline_release.parent != ROOT / 'releases':
        raise ValueError('A versioned installed producer baseline is required')
    if (ROOT / 'venv').resolve(strict=True) != baseline_release / 'venv':
        raise ValueError('Shared producer environment differs from the installed manifest')
    baseline = verify(baseline_release)
    candidate = verify(release, revision)
    override, receipt, pointer = service_paths('web', root=ROOT, units=UNITS)
    temporary = pointer.with_suffix('.next')
    previous = override_state('web', root=ROOT, units=UNITS)
    previous_override, previous_receipt, previous_pointer = previous
    web_release, web_baseline, web_drop = service_release('web', baseline_release, baseline, root=ROOT,
                                                         config=CONFIG, units=UNITS, verify=verify)
    if capture_guard and web_drop:
        loaded_release_command(web_release, 'web')
    protected = {'pendulum-' + service + '.service': protected_override(service, baseline_release, baseline)
                 for service in ('analyze', 'sensors', 'motion', 'oled')}
    def protected_metadata():
        return {service: override_state(service, root=ROOT, units=UNITS)
                for service in ('analyze', 'sensors', 'motion', 'oled')}
    metadata_before = protected_metadata()
    compatible(web_baseline, candidate)
    recovery = recovery_check() if recovery_check is not None else None
    storage_before = storage_override_snapshot(baseline_release)
    if capture_guard:
        from capture_continuity import capture_progress, capture_snapshot
        capture_before = capture_snapshot(CONFIG)
    # Require known unit bytes. The only producer override allowed is the
    # established archive write grant; no command/environment changes are allowed.
    producers = producer_units(baseline_release)
    for unit in (*producers, WEB):
        if (UNITS / unit).is_symlink() or (UNITS / unit).read_bytes() != (baseline_release / 'deployment' / unit).read_bytes():
            raise ValueError(f'Installed unit differs from producer baseline: {unit}')
        drops = systemctl('show', unit, '--property=DropInPaths', '--value').split()
        expected = [str(override)] if unit == WEB and previous_override is not None else []
        if protected.get(unit):
            expected = [protected[unit]]
        if unit == STORAGE:
            expected = storage_before['dropins']
        if drops != expected or capture_guard and systemctl('show', unit, '--property=NeedDaemonReload', '--value') != 'no':
            raise ValueError(f'Loaded service has unexpected drop-ins: {unit}')
    before = snapshot(baseline_release)
    raw_pointer = ROOT / 'raw-venv'
    raw_before = os.readlink(raw_pointer) if RAW in producers else None
    def unchanged():
        return (digest(CONFIG) == config_hash and snapshot(baseline_release) == before and
                protected_metadata() == metadata_before and storage_override_snapshot(baseline_release) == storage_before and
                (ROOT / 'venv').resolve(strict=True) == baseline_release / 'venv' and
                (ROOT / 'installed-manifest.json').resolve(strict=True) == baseline_path and
                (raw_before is None or os.readlink(raw_pointer) == raw_before))
    settings = json.loads(CONFIG.read_text())
    for unit in ('pendulum-acquire.service', 'pendulum-analyze.service', 'pendulum-sensors.service', 'pendulum-storage.service'):
        if unit == 'pendulum-sensors.service' and settings.get('sensors_enabled') is False:
            continue
        systemctl('is-active', '--quiet', unit)
    if RAW in producers:
        systemctl('is-active', '--quiet', RAW)
    systemctl('is-active', '--quiet', WEB)
    subprocess.run([str(release / 'venv/bin/python'), '-I', '-m', 'pip', 'check'], check=True)
    # Imports only; do not construct the app or invoke any recording command.
    subprocess.run(['runuser', '-u', 'pendulum', '--', str(release / 'venv/bin/python'), '-I', '-c',
                    'import pendulum_pi.web, pendulum_pi.history; from pendulum_pi.config import load_settings, validate; '
                    f'validate(load_settings({str(CONFIG)!r}))'], check=True)
    if not unchanged() or override_state('web', root=ROOT, units=UNITS) != previous:
        raise ValueError('Configuration or producer service identity changed during preflight')
    if check_only:
        print('Web-only preflight passed. No files or services changed.')
        return
    if recovery_check is not None:
        recovery = recovery_check()
    if not unchanged() or override_state('web', root=ROOT, units=UNITS) != previous:
        raise ValueError('Configuration or service metadata changed before web cutover')
    override.parent.mkdir(mode=0o755, exist_ok=True)
    new_receipt = {'schema': 1, 'release_id': release.name, 'web_revision': revision,
                   'producer_revision': baseline['source_revision'], 'config_sha256': config_hash,
                   'manifest_sha256': digest(release / 'manifest.json'),
                   'activated_utc': datetime.now(timezone.utc).isoformat()}
    if recovery is not None:
        new_receipt['recovery'] = recovery
    cutover = False
    restarted = False
    try:
        cutover = True
        atomic_bytes(override, dropin_text(release).encode())
        systemctl('daemon-reload')
        if storage_override_snapshot(baseline_release) != storage_before:
            raise ValueError('Storage override or effective settings changed during daemon-reload')
        if not unchanged():
            raise ValueError('Protected service identity changed during daemon-reload')
        # This is the only service lifecycle operation in the successful path.
        restarted = True
        systemctl('restart', WEB)
        systemctl('is-active', '--quiet', WEB)
        web_identity = systemctl('show', WEB, '--property=MainPID,InvocationID')
        time.sleep(3)
        systemctl('is-active', '--quiet', WEB)
        if systemctl('show', WEB, '--property=MainPID,InvocationID') != web_identity:
            raise ValueError('Web service restarted during its activation check')
        web_ready(release)
        verify(baseline_release)
        verify(release, revision)
        if capture_guard:
            new_receipt['capture_progress'] = {'before': capture_before, 'after': capture_progress(CONFIG, capture_before)}
        if verify_recorders is not None:
            verify_recorders()
        if not unchanged():
            raise ValueError('Producer service identity or configuration changed during web activation')
        systemctl('is-active', '--quiet', WEB)
        if systemctl('show', WEB, '--property=MainPID,InvocationID') != web_identity:
            raise ValueError('Web service identity changed before provenance publication')
        atomic_bytes(receipt, (json.dumps(new_receipt, indent=2, sort_keys=True) + '\n').encode())
        temporary.symlink_to(release / 'manifest.json')
        os.replace(temporary, pointer)
    except BaseException:
        if cutover:
            temporary.unlink(missing_ok=True)
            if previous_override is None:
                override.unlink(missing_ok=True)
            else:
                atomic_bytes(override, previous_override)
            if previous_receipt is None:
                receipt.unlink(missing_ok=True)
            else:
                atomic_bytes(receipt, previous_receipt)
            pointer.unlink(missing_ok=True)
            if previous_pointer is not None:
                pointer.symlink_to(previous_pointer)
            systemctl('daemon-reload')
            if restarted:
                systemctl('restart', WEB)
            print('Web activation failed; restored the prior web command. Producer services were not restarted.', file=sys.stderr)
            if on_rollback is not None:
                on_rollback()
        raise
    print(f'Web installed revision: {revision}\nProducer baseline revision: {baseline["source_revision"]}\n'
          f'Web provenance: {receipt}\nShared environment and acquisition service identities unchanged.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--activate', required=True, metavar='RELEASE_ID')
    parser.add_argument('--revision', required=True, metavar='COMMIT')
    parser.add_argument('--check', action='store_true', help='verify all gates without changing files/services')
    args = parser.parse_args()
    if sys.platform != 'linux' or os.geteuid() != 0:
        parser.error('Run with sudo on the Raspberry Pi')
    if not ID.fullmatch(args.activate):
        parser.error('Invalid prepared release ID')
    dispatch_legacy('web', args.activate, args.revision, check_only=args.check)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
