"""Keep unchanged I²C recorders alive through a full install and its rollback."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
import component_deployment as deployment
from raw_release import systemd_property
from release_manifest import verify

RECORDERS = ('sensors', 'motion')
SHARED = {'__init__', '__main__', 'config', 'common', 'i2c_bus', 'i2c_diagnostics'}
MODULES = {'sensors': SHARED | {'peripherals', 'sensor_history', 'oled', 'rating'},
           'motion': SHARED | {'motion_logger', 'motion_recording'}}
SETTINGS = {
    'sensors': ('data_dir', 'runtime_dir', 'sensors_enabled', 'sensor_bus',
                'sensor_interval_seconds', 'sht4x_address', 'bmp280_address'),
    'motion': ('data_dir', 'runtime_dir', 'archive_dir', 'min_free_mb',
               'motion_enabled', 'motion_bus', 'motion_address'),
}
# The extended-bus stack is shared. A BMP/SHT driver change affects only sensors.
DRIVERS = ('adafruit_extended_bus', 'adafruit_blinka', 'adafruit_platformdetect',
           'adafruit_bus_device', 'adafruit_register', 'Adafruit_PureIO',
           'board.py', 'busio.py', 'digitalio.py', 'microcontroller', 'gpiod',
           'pyftdi', 'usb', 'sysv_ipc', 'binhoHostAdapter')


def runtime_inputs(service, manifest):
    """Compare installed runtime bytes, excluding wheel build paths/provenance."""
    modules = {f'pendulum_pi/{name}.py' for name in MODULES[service]}
    drivers = DRIVERS + (('adafruit_bmp280', 'adafruit_sht4x') if service == 'sensors' else ())
    runtime = {}
    for path, value in manifest['environment'].items():
        name = path.partition('/site-packages/')[2]
        if re.fullmatch(r'bin/python(?:\d+(?:\.\d+)?)?', path):
            runtime[path] = value
        elif name in modules or (name.startswith(drivers) and '.dist-info/' not in name):
            runtime[name] = value
    if not modules <= runtime.keys() or 'bin/python' not in runtime:
        raise ValueError(f'Incomplete {service} runtime inventory')
    for name in modules:
        if not deployment.regular(runtime[name]) or manifest['source'].get('pi/' + name) != runtime[name]:
            raise ValueError('Recorder source and runtime differ: ' + name)
    runtime['python'] = manifest['python']
    runtime['unit'] = manifest['deployment'][f'pendulum-{service}.service']
    return runtime


def equivalent(service, previous, release, old, candidate):
    left, right = runtime_inputs(service, old), runtime_inputs(service, candidate)
    # The first monitoring release supplied the coordinator before any
    # recorder imported it. Earlier pinned loggers can still be equivalent.
    if service == 'motion':
        helper = 'pi/pendulum_pi/i2c_motion.py'
        if helper in old['source'] and old['source'][helper] != candidate['source'].get(helper):
            return False
    shared = 'pendulum_pi/peripherals.py'
    if service == 'sensors' and left[shared] != right[shared]:
        try:
            if 'sensors' in deployment.peripheral_changes(previous, release, old, candidate):
                return False
        except (SyntaxError, ValueError):
            return False
        del left[shared], right[shared]
    display = 'pendulum_pi/oled.py'
    if service == 'sensors' and left[display] != right[display]:
        try:
            deployment.oled_module_contract(previous, release, old, candidate)
        except (SyntaxError, ValueError):
            return False
        del left[display], right[display]
    return left == right


def compare_active(state):
    """Don't count unrelated historical changes in a pinned recorder as new changes.

    Only substitute a verified equivalent producer inventory for impact calculation.
    The release ID and plan fingerprints must still identify the actual pin.
    """
    active = dict(state['active'])
    for service in RECORDERS:
        previous = state['releases'].get(service)
        if previous and previous != state['producer_release'] and equivalent(
                service, previous, state['producer_release'], active[service], state['producer']):
            active[service] = state['producer']
    return active


def actions(state, release, candidate, *, root, units, config, show=systemd_property):
    """Classify each installed service independently before any service is stopped."""
    result = {}
    settings = json.loads((release / 'config.json').read_text())
    for service in RECORDERS:
        unit = f'pendulum-{service}.service'
        installed = units / unit
        status = show(unit, 'ActiveState')
        if status in ('inactive', 'failed'):
            result[service] = 'start' if settings.get(service + '_enabled', True) else 'disabled'
            continue
        if status != 'active':
            raise ValueError(f'Wait for {unit} to settle before installation')
        if state is None or unit not in state['producer']['deployment']:
            result[service] = 'restart'
            continue
        old = state['active'][service]
        previous = state['releases'][service]
        override = deployment.service_paths(service, root=root, units=units)[0]
        expected = str(override) if override.exists() else ''
        interpreter = (previous if expected else root) / 'venv/bin/python'
        isolated = '-I ' if expected else ''
        command = f'argv[]={interpreter} {isolated}-m pendulum_pi {service} --config {config} ;'
        if (installed.is_symlink() or installed.read_bytes() !=
                (state['producer_release'] / 'deployment' / unit).read_bytes()
                or command not in show(unit, 'ExecStart')
                or show(unit, 'FragmentPath') != str(installed)
                or show(unit, 'DropInPaths') != expected or show(unit, 'NeedDaemonReload') != 'no'):
            raise ValueError(f'Unverified installed unit or pending changes for {unit}')
        old_settings = json.loads((previous / 'config.json').read_text())
        unchanged = all(old_settings.get(key) == settings.get(key) for key in SETTINGS[service])
        preserve = settings.get(service + '_enabled', True) and unchanged and equivalent(
            service, previous, release, old, candidate)
        result[service] = 'preserve' if preserve else 'restart'
    return result


def stage_pins(directory, modes, state, candidate, config):
    """Stage the normal per-service provenance files on the rollback volume."""
    for service, mode in modes.items():
        if mode != 'preserve':
            continue
        previous = state['releases'][service]
        manifest = previous / 'manifest.json'
        receipt = dict(schema=1, release_id=previous.name,
                       producer_revision=candidate['source_revision'],
                       manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                       preserved=True)
        receipt[service + '_revision'] = state['active'][service]['source_revision']
        (directory / f'{service}.conf').write_text(deployment.override_text(previous, service, config))
        (directory / f'{service}.json').write_text(json.dumps(receipt, indent=2) + '\n')
        (directory / f'{service}.manifest').symlink_to(manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('release', type=Path)
    parser.add_argument('--stage', type=Path, required=True)
    args = parser.parse_args()
    root = args.release.parent.parent
    units = Path('/etc/systemd/system')
    config = Path('/var/lib/pendulum/config.json')
    state = None
    pointer = root / 'installed-manifest.json'
    if pointer.is_symlink() or pointer.exists():
        state = deployment.installed_state(root=root, units=units, config=config, verify=verify)
    candidate = verify(args.release)
    modes = actions(state, args.release, candidate, root=root, units=units, config=config)
    stage_pins(args.stage, modes, state, candidate, config)
    for service in RECORDERS:
        print(service, modes[service])


if __name__ == '__main__':
    main()
