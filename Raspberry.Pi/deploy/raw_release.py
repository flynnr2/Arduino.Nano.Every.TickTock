#!/usr/bin/env python3
"""Identify the release and runtime inputs of the independent serial writer."""
import argparse
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
from release_manifest import verify

RAW_UNIT = 'pendulum-raw.service'
ACQUIRE_UNIT = 'pendulum-acquire.service'
RAW_MODULES = frozenset(f'pendulum_pi/{name}.py' for name in (
    '__init__', 'raw_capture', 'transport', 'protocol', 'config', 'common',
    'commands', 'acquisition_diagnostics',
))


def raw_inputs(manifest):
    """Compare installed bytes and interpreter metadata, excluding build provenance."""
    if RAW_UNIT not in manifest['deployment']:
        return None
    environment = manifest['environment']
    runtime = {
        name: entry for name, entry in environment.items()
        if re.fullmatch(r'bin/python(?:\d+(?:\.\d+)?)?', name)
        or name.partition('/site-packages/')[2] in RAW_MODULES
        or name.partition('/site-packages/')[2].startswith('serial/')
    }
    return {
        'unit': manifest['deployment'][RAW_UNIT],
        'source': {name: entry for name, entry in manifest['source'].items()
                   if name.startswith('pi/') and name[3:] in RAW_MODULES},
        'runtime': runtime,
        'python': manifest['python'],
        'pyserial': [dependency for dependency in manifest['dependencies']
                     if dependency['name'].lower() == 'pyserial'],
    }


def raw_inputs_changed(baseline, candidate):
    return raw_inputs(baseline) != raw_inputs(candidate)


def verify_raw_inputs(manifest):
    inputs = raw_inputs(manifest)
    if inputs is None:
        raise ValueError('Release does not include the raw capture unit')
    modules = {name.partition('/site-packages/')[2] for name in inputs['runtime']}
    if (not RAW_MODULES <= modules or 'serial/__init__.py' not in modules or
            'bin/python' not in inputs['runtime'] or len(inputs['pyserial']) != 1):
        raise ValueError('Release is missing required raw capture runtime files')


def systemd_property(unit, name):
    return subprocess.check_output(
        ['systemctl', 'show', unit, '--property=' + name, '--value'], text=True).strip()


def capture_running(unit):
    state = systemd_property(unit, 'ActiveState')
    return state not in {'inactive', 'failed'}


def capture_change(root, units, candidate, *, verify=verify):
    """Plan the writer lifecycle against the pinned release and installed unit."""
    verify_raw_inputs(candidate)
    pointer = root / 'raw-venv'
    unit = units / RAW_UNIT
    if not (pointer.exists() or pointer.is_symlink() or unit.exists() or unit.is_symlink()):
        if capture_running(RAW_UNIT):
            raise ValueError('Unmanaged raw capture service is running')
        return 'handover' if capture_running(ACQUIRE_UNIT) else 'start'
    if not pointer.is_symlink() or unit.is_symlink() or not unit.is_file():
        raise ValueError('Incomplete installed raw capture provenance')
    venv = pointer.resolve(strict=True)
    releases = root / 'releases'
    if venv.name != 'venv' or venv.parent.parent != releases or releases.is_symlink():
        raise ValueError('Raw capture environment must identify a managed release')
    baseline = verify(venv.parent)
    verify_raw_inputs(baseline)
    if unit.read_bytes() != (venv.parent / 'deployment' / RAW_UNIT).read_bytes():
        raise ValueError('Installed raw capture unit differs from its verified release')
    if (systemd_property(RAW_UNIT, 'FragmentPath') != str(unit) or
            systemd_property(RAW_UNIT, 'DropInPaths') or
            systemd_property(RAW_UNIT, 'NeedDaemonReload') != 'no'):
        raise ValueError('Loaded raw capture unit differs from its verified release')
    return 'restart' if raw_inputs_changed(baseline, candidate) else 'preserve'


def capture_gap(mode):
    return mode in {'handover', 'restart'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('release', type=Path)
    parser.add_argument('--root', type=Path, default=Path('/opt/pendulum'))
    parser.add_argument('--units', type=Path, default=Path('/etc/systemd/system'))
    args = parser.parse_args()
    try:
        print(capture_change(args.root, args.units, verify(args.release)))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))


if __name__ == '__main__':
    main()
