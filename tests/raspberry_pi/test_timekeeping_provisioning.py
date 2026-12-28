"""Synthetic commissioning fixtures: never call systemctl or touch a live clock."""
import hashlib
import importlib.util
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/provision-timekeeping.py'
spec = importlib.util.spec_from_file_location('timekeeping_provisioning', SCRIPT)
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)

GPS = ('# Synthetic distro defaults\nSTART_DAEMON="true"\nGPSD_OPTIONS="-n"\n'
       'DEVICES=""\nUSBAUTO="true"\nGPSD_SOCKET="/run/gpsd.sock"\n')
CHRONY = ('# Synthetic distro defaults\npool example.invalid iburst\n'
          'sourcedir /run/chrony-dhcp\nconfdir /etc/chrony/conf.d\n'
          'driftfile /var/lib/chrony/chrony.drift\nmakestep 1 3\n')


@pytest.fixture
def host(tmp_path, monkeypatch):
    gps, chrony = tmp_path / 'gpsd', tmp_path / 'chrony.conf'
    gps.write_text(GPS)
    chrony.write_text(CHRONY)
    gps.chmod(0o640)
    chrony.chmod(0o644)
    monkeypatch.setattr(provision, 'ROOT_UID', os.geteuid())
    monkeypatch.setattr(provision, 'GPS_DEFAULTS', gps)
    monkeypatch.setattr(provision, 'CHRONY_CONF', chrony)
    monkeypatch.setattr(provision, 'BASELINE', tmp_path / 'baseline')
    monkeypatch.setattr(provision, 'BACKUP_DIRECTORY', tmp_path / 'backups')
    monkeypatch.setattr(provision, 'application_blockers', lambda: [])
    states = {unit: {'ActiveState': 'active', 'UnitFileState': 'disabled'}
              for unit in provision.UNITS}
    desired = {gps: provision.gps_defaults(GPS), chrony: provision.chrony_config(CHRONY, 0.123)}
    commands = []
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: commands.append(args) or '')
    monkeypatch.setattr(provision, 'unit_properties', lambda unit: {'ActiveState': 'active'})
    return gps, chrony, states, desired, commands


def test_default_is_read_only_and_renders_concrete_diff(host, monkeypatch, capsys):
    gps, chrony, states, desired, commands = host
    monkeypatch.setattr(provision, 'preflight', lambda offset, gps_baud=None: (desired, ['synthetic host'], [], states))
    monkeypatch.setattr(provision, 'apply', lambda *args: pytest.fail('default must never apply'))
    assert provision.main([]) == 0
    output = capsys.readouterr().out
    assert 'READ-ONLY PREFLIGHT' in output
    assert '+GPSD_OPTIONS="-n -b -s 9600"' in output
    assert '+refclock SHM 0 refid NMEA precision 1e-1 offset 0.123 noselect' in output
    assert 'No changes made' in output
    assert gps.read_text() == GPS and chrony.read_text() == CHRONY
    assert not commands and not provision.BASELINE.exists()
    assert not provision.BACKUP_DIRECTORY.exists()


@pytest.mark.parametrize('arguments', [
    ['--apply'], ['--apply', '--fresh-host-commissioning'],
    ['--apply', '--nmea-offset-seconds', '0.123'],
    ['--apply', '--fresh-host-commissioning', '--nmea-offset-seconds', 'nan'],
    ['--apply', '--fresh-host-commissioning', '--nmea-offset-seconds', '0.5'],
])
def test_apply_requires_explicit_commissioning_and_measured_finite_offset(arguments, monkeypatch):
    monkeypatch.setattr(provision, 'preflight', lambda *args: pytest.fail('reject before host inspection'))
    with pytest.raises(SystemExit) as exc:
        provision.main(arguments)
    assert exc.value.code == 2


def test_profile_five_rate_renders_receive_only_plan(host, monkeypatch, capsys):
    gps, chrony, states, _, commands = host

    def preflight(offset, gps_baud):
        assert gps_baud == 38400
        return {gps: provision.gps_defaults(GPS, gps_baud)}, [], [], states

    monkeypatch.setattr(provision, 'preflight', preflight)
    assert provision.main(['--check', '--gps-baud', '38400']) == 0
    assert '+GPSD_OPTIONS="-n -b -s 38400"' in capsys.readouterr().out
    assert gps.read_text() == GPS and chrony.read_text() == CHRONY
    assert not commands


def test_supported_config_retains_network_sources_finite_startup_policy_and_is_idempotent():
    desired = provision.chrony_config(CHRONY, 0.123)
    assert 'pool example.invalid iburst\n' in desired
    assert '\nmakestep 1 3\n' in desired
    assert 'refclock PPS /dev/pps0 refid GPS lock NMEA prefer\n' in desired
    assert provision.chrony_base(desired) == CHRONY
    assert provision.chrony_config(desired, 0.123) == desired
    assert 'offset -0.125' in provision.chrony_config(desired, -0.125)
    assert provision.gps_defaults(provision.gps_defaults(GPS)) == provision.gps_defaults(GPS)
    assert 'GPSD_SOCKET="/run/gpsd.sock"' in provision.gps_defaults(GPS)
    assert 'USBAUTO="false"' in provision.gps_defaults(GPS)
    assert 'DEVICES="/dev/serial0"' in provision.gps_defaults(GPS)
    assert provision.assignment_lines(provision.gps_defaults(GPS))['GPSD_OPTIONS'] == '-n -b -s 9600'


@pytest.mark.parametrize('text', [
    CHRONY + 'refclock SHM 0 refid OLD\n', CHRONY + 'local stratum 10\n',
    CHRONY + 'include /operator/custom.conf\n',
    CHRONY.replace('makestep 1 3', 'makestep 1 -1'),
    CHRONY + 'makestep 0.1 5\n',
    CHRONY.replace('confdir /etc/chrony/conf.d', 'confdir /operator/conf.d'),
    CHRONY.replace('pool example.invalid iburst\n', ''),
    CHRONY + provision.BEGIN + '\noperator changes\n' + provision.END + '\n',
])
def test_arbitrary_legacy_references_and_include_trees_are_refused(text):
    with pytest.raises(provision.Refusal):
        provision.chrony_config(text, 0.123)


@pytest.mark.parametrize('text', [GPS + 'OPTIONS="-G"\n', GPS + 'DEVICES="/dev/ttyACM0"\n',
                                 GPS + 'EXTRA=$(do_not_execute)\n'])
def test_gpsd_extra_options_duplicate_and_shell_expansion_are_refused(text):
    with pytest.raises(provision.Refusal):
        provision.gps_defaults(text)


def test_apply_rechecks_application_before_any_write_or_service_action(host, monkeypatch):
    gps, chrony, states, desired, commands = host
    monkeypatch.setattr(provision, 'application_blockers', lambda: ['capture is running'])
    with pytest.raises(provision.Refusal, match='capture is running'):
        provision.apply(desired, states)
    assert gps.read_text() == GPS and chrony.read_text() == CHRONY
    assert not commands and not provision.BACKUP_DIRECTORY.exists()


def test_apply_preserves_originals_and_never_controls_application_units(host):
    gps, chrony, states, desired, commands = host
    provision.apply(desired, states)
    assert gps.read_text() == desired[gps] and chrony.read_text() == desired[chrony]
    assert (provision.BASELINE / 'gpsd').read_text() == GPS
    assert (provision.BASELINE / 'chrony.conf').read_text() == CHRONY
    backups = list(provision.BACKUP_DIRECTORY.iterdir())
    assert len(backups) == 1
    assert (backups[0] / 'gpsd').read_text() == GPS
    assert (backups[0] / 'chrony.conf').read_text() == CHRONY
    assert gps.stat().st_mode & 0o777 == 0o640
    assert commands[0][:2] == ('/usr/sbin/chronyd', '-p')
    assert all('pendulum' not in str(command) for command in commands)
    assert not any(token in ('apt', 'reboot', 'makestep', 'set-time', 'stop')
                   for command in commands for token in command)


def test_unchanged_rerun_does_not_restart_services_or_replace_baselines(host):
    gps, chrony, states, desired, commands = host
    provision.apply(desired, states)
    baseline_before = {path.name: path.read_bytes() for path in provision.BASELINE.iterdir()}
    commands.clear()
    states = {unit: {'ActiveState': 'active', 'UnitFileState': 'enabled'} for unit in provision.UNITS}
    assert 'Already configured' in provision.apply(desired, states)
    assert not commands
    assert {path.name: path.read_bytes() for path in provision.BASELINE.iterdir()} == baseline_before
    assert len(list(provision.BACKUP_DIRECTORY.iterdir())) == 1


@pytest.mark.parametrize('failure_stage', ['parse', 'enable', 'gpsd', 'chrony'])
def test_failure_restores_configs_and_original_unit_states(host, monkeypatch, failure_stage):
    gps, chrony, states, desired, commands = host
    states['gpsd.socket'] = {'ActiveState': 'inactive', 'UnitFileState': 'disabled'}
    states['gpsd.service'] = {'ActiveState': 'inactive', 'UnitFileState': 'disabled'}
    states['chrony.service'] = {'ActiveState': 'active', 'UnitFileState': 'enabled'}
    failed = False

    def fail_once(*args, **kwargs):
        nonlocal failed
        commands.append(args)
        trigger = {'parse': args[:2] == ('/usr/sbin/chronyd', '-p'),
                   'enable': args[:2] == ('systemctl', 'enable'),
                   'gpsd': args == ('systemctl', 'restart', 'gpsd.socket', 'gpsd.service'),
                   'chrony': args == ('systemctl', 'restart', 'chrony.service')}[failure_stage]
        if trigger and not failed:
            failed = True
            raise provision.Refusal('synthetic commissioning failure')
        return ''

    monkeypatch.setattr(provision, 'run', fail_once)
    with pytest.raises(provision.Refusal, match='files and OS unit states restored'):
        provision.apply(desired, states)
    assert failed
    assert gps.read_text() == GPS and chrony.read_text() == CHRONY
    assert not provision.BASELINE.exists()
    assert ('systemctl', 'restart', 'chrony.service') in commands
    assert ('systemctl', 'stop', 'gpsd.service') in commands
    assert ('systemctl', 'stop', 'gpsd.socket') in commands
    assert ('systemctl', 'enable', 'chrony.service') in commands
    assert ('systemctl', 'disable', 'gpsd.service') in commands
    assert not any('pendulum-' in str(command) for command in commands)


def test_failed_update_preserves_existing_baseline(host, monkeypatch):
    gps, chrony, states, desired, commands = host
    provision.apply(desired, states)
    before = chrony.read_text()
    updated = {gps: desired[gps], chrony: provision.chrony_config(before, 0.124)}
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: (_ for _ in ()).throw(provision.Refusal('fail')))
    with pytest.raises(provision.Refusal, match='rollback errors'):
        provision.apply(updated, states)
    assert chrony.read_text() == before
    assert (provision.BASELINE / 'chrony.conf').read_text() == CHRONY


@pytest.mark.parametrize('directory_name', ['BASELINE', 'BACKUP_DIRECTORY'])
@pytest.mark.parametrize('kind', ['symlink', 'public'])
def test_apply_rejects_untrusted_state_and_backup_directories(host, monkeypatch, directory_name, kind):
    gps, chrony, states, desired, commands = host
    directory = getattr(provision, directory_name)
    if kind == 'symlink':
        other = directory.parent / 'other'
        other.mkdir(mode=0o700)
        directory.symlink_to(other, target_is_directory=True)
    else:
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)  # Explicitly override an inherited restrictive umask.
    with pytest.raises(provision.Refusal, match='private directory'):
        provision.apply(desired, states)
    assert gps.read_text() == GPS and chrony.read_text() == CHRONY
    assert not commands


def test_backup_preserves_original_uid_and_gid(host, monkeypatch):
    gps, chrony, states, desired, commands = host
    owners = []
    monkeypatch.setattr(provision.os, 'chown', lambda path, uid, gid: owners.append((Path(path).name, uid, gid)))
    provision.apply(desired, states)
    info = gps.stat()
    assert ('gpsd', info.st_uid, info.st_gid) in owners
    assert ('chrony.conf', chrony.stat().st_uid, chrony.stat().st_gid) in owners


@pytest.mark.parametrize('gpio,compatible,expected', [
    (17, b'pps-gpio\0', True), (18, b'pps-gpio\0', False),
    (17, b'pps-ktimer\0', False),
])
@pytest.mark.parametrize('virtual_device', [False, True])
def test_device_preflight_checks_gpio_source_not_just_pps_device_name(
        tmp_path, monkeypatch, gpio, compatible, expected, virtual_device):
    device = tmp_path / 'sys/class/pps/pps0'
    if virtual_device:
        device.mkdir(parents=True)
        (device / 'name').write_text('pps@11.-1\n')
        platform_device = tmp_path / 'sys/devices/platform/pps@11'
        driver = tmp_path / 'sys/bus/platform/drivers/pps-gpio'
        driver.mkdir(parents=True)
        (driver / 'pps@11').symlink_to(platform_device)
        node = platform_device / 'of_node'
    else:
        node = device / 'device/of_node'
    node.mkdir(parents=True)
    (node / 'compatible').write_bytes(compatible)
    (node / 'gpios').write_bytes((9).to_bytes(4, 'big') + gpio.to_bytes(4, 'big') + bytes(4))
    (tmp_path / 'proc').mkdir()
    (tmp_path / 'proc/cmdline').write_text('root=synthetic quiet')
    (tmp_path / 'dev').mkdir()
    (tmp_path / 'dev/ttyAMA0').touch()
    (tmp_path / 'dev/serial0').symlink_to(tmp_path / 'dev/ttyAMA0')
    (tmp_path / 'dev/pps0').touch()
    real_path = Path
    monkeypatch.setattr(provision, 'Path', lambda value: real_path(str(tmp_path) + value))
    facts, blockers = provision.device_checks()
    assert any('source: device-tree pps-gpio GPIO17' in fact for fact in facts) == expected
    assert any('not device-tree pps-gpio' in blocker for blocker in blockers) != expected


def test_virtual_pps_source_requires_a_matching_bound_platform_device(tmp_path, monkeypatch):
    device = tmp_path / 'sys/class/pps/pps0'
    device.mkdir(parents=True)
    (device / 'name').write_text('other@11.-1\n')
    driver = tmp_path / 'sys/bus/platform/drivers/pps-gpio'
    driver.mkdir(parents=True)
    (driver / 'pps@11').symlink_to(tmp_path / 'sys/devices/platform/pps@11')
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path / value.lstrip('/'))

    with pytest.raises(provision.Refusal, match='does not match a device bound'):
        provision.pps_device_tree_node()


def test_process_preflight_rejects_running_capture_even_outside_systemd(tmp_path, monkeypatch):
    process = tmp_path / '1234'
    process.mkdir()
    (process / 'cmdline').write_bytes(b'python\0-m\0pendulum_pi\0acquire\0')
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path)
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: '')
    assert provision.application_blockers() == ['Pendulum application process exists: PID 1234']


@pytest.mark.parametrize('response', [
    'pendulum-acquire.service loaded active running synthetic capture',
    'pendulum-acquire.service loaded activating start synthetic capture',
])
def test_process_preflight_rejects_active_or_starting_capture_unit(tmp_path, monkeypatch, response):
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path)
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: response if 'list-units' in args else '')
    assert provision.application_blockers() == ['Pendulum unit is running/transitioning: pendulum-acquire.service']


def test_process_preflight_rejects_enabled_capture_timer(tmp_path, monkeypatch):
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path)
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: 'pendulum-health.timer enabled enabled' if 'list-unit-files' in args else '')
    assert provision.application_blockers() == ['Pendulum unit may start automatically: pendulum-health.timer']


def test_process_preflight_accepts_a_fresh_system_without_pendulum_unit_files(tmp_path, monkeypatch):
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path)

    def systemctl(*args, **kwargs):
        if 'list-unit-files' in args:
            assert 'pendulum-*' not in args
            return 'chrony.service enabled enabled\ngpsd.socket enabled enabled'
        return ''

    monkeypatch.setattr(provision, 'run', systemctl)
    assert provision.application_blockers() == []


def test_stock_chrony_can_match_the_package_template_installed_with_ucf(tmp_path, monkeypatch):
    digest = hashlib.md5(CHRONY.encode()).hexdigest()
    (tmp_path / 'chrony.md5sums').write_text(f'{digest}  usr/share/chrony/chrony.conf\n')
    monkeypatch.setattr(provision, 'Path', lambda value: tmp_path if value == '/var/lib/dpkg/info' else Path(value))
    monkeypatch.setattr(provision, 'conffile_hashes', lambda package: {})

    assert provision.stock_hash(provision.CHRONY_CONF, CHRONY, 'chrony')
    assert not provision.stock_hash(provision.CHRONY_CONF, CHRONY + '# changed\n', 'chrony')
    assert not provision.stock_hash(Path('/etc/default/chrony'), CHRONY, 'chrony')


@pytest.mark.parametrize('start,verified,user,allowed', [
    ('!/usr/sbin/chronyd $DAEMON_OPTS', True, '_chrony', True),
    ('!/usr/sbin/chronyd $DAEMON_OPTS', True, 'chrony', True),
    ('/usr/sbin/chronyd $DAEMON_OPTS', True, '_chrony', False),
    ('!/usr/sbin/chronyd $DAEMON_OPTS', False, '_chrony', False),
    ('!/operator/chronyd $DAEMON_OPTS', True, '_chrony', False),
    ('!/usr/sbin/chronyd $DAEMON_OPTS', True, 'operator', False),
])
def test_native_chrony_user_needs_verified_root_credential_exception(tmp_path, start, verified, user, allowed):
    fragment = tmp_path / 'chrony.service'
    fragment.write_text('[Service]\nUser=' + user + '\nExecStart=' + start + '\n')
    assert provision.native_root_start('chrony.service', {
        'User': user, 'FragmentPath': str(fragment)}, native_verified=verified) == allowed


@pytest.mark.parametrize('gps_options', ['-n', '-n -s 9600', '-n -b -s 9600'])
@pytest.mark.parametrize('prefix,allowed', [('!', True), ('', False)])
def test_read_only_preflight_accepts_native_chrony_user_only_with_root_start(host, tmp_path, monkeypatch, prefix, allowed, gps_options):
    gps, chrony, _, _, commands = host
    initial_gps = GPS.replace('GPSD_OPTIONS="-n"', f'GPSD_OPTIONS="{gps_options}"')
    gps.write_text(initial_gps)
    os_release = tmp_path / 'os-release'
    os_release.write_text('ID=debian\n')
    defaults = tmp_path / 'chrony-defaults'
    defaults.write_text('DAEMON_OPTS="-F 1"\n')
    conf_d = tmp_path / 'conf.d'
    conf_d.mkdir()
    fragment = tmp_path / 'chrony.service'
    fragment.write_text('[Service]\nUser=_chrony\nExecStart=' + prefix + '/usr/sbin/chronyd $DAEMON_OPTS\nDeviceAllow=char-pps rw\nDevicePolicy=closed\n')
    mappings = {'/etc/os-release': os_release, '/etc/default/chrony': defaults,
                '/etc/chrony/conf.d': conf_d,
                '/usr/lib/systemd/system/chrony.service': fragment}
    monkeypatch.setattr(provision, 'Path', lambda value: mappings.get(value, Path(value)))
    monkeypatch.setattr(provision.sys, 'platform', 'linux')
    monkeypatch.setattr(provision, 'stock_hash', lambda *args: True)
    monkeypatch.setattr(provision, 'packaged_unit', lambda *args: True)
    monkeypatch.setattr(provision, 'device_checks', lambda: (['synthetic root-owned devices'], []))
    monkeypatch.setattr(provision, 'run', lambda *args, **kwargs: 'install ok installed')

    def properties(unit):
        return {'LoadState': 'loaded', 'ActiveState': 'inactive', 'UnitFileState': 'disabled',
                'FragmentPath': '/usr/lib/systemd/system/' + unit, 'DropInPaths': '',
                'User': '_chrony' if unit == 'chrony.service' else '',
                # systemctl output deliberately has no !, matching its normalisation.
                'ExecStart': '/usr/sbin/chronyd $DAEMON_OPTS' if unit == 'chrony.service' else ''}

    monkeypatch.setattr(provision, 'unit_properties', properties)
    desired, facts, blockers, _ = provision.preflight(0.123)
    assert any('expected verified native root startup' in blocker for blocker in blockers) != allowed
    if allowed:
        assert not blockers
        assert any('packaged ExecStart=! starts chronyd as root' in fact for fact in facts)
    assert chrony in desired
    assert provision.assignment_lines(desired[gps])['GPSD_OPTIONS'] == '-n -b -s 9600'
    assert gps.read_text() == initial_gps and chrony.read_text() == CHRONY
    assert not commands and not provision.BASELINE.exists()
