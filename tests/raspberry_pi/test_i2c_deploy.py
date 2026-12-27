"""Recovery privileges are confined to the helper and its fixed runtime files."""
from configparser import ConfigParser
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'


def test_recovery_service_and_worker_coordination_permissions():
    unit = ConfigParser(interpolation=None, strict=False)
    unit.read(DEPLOY / 'pendulum-i2c-recovery.service')
    service = unit['Service']
    assert service['User'] == 'root' and service['Group'] == 'pendulum'
    assert service['ExecStart'] == '/opt/pendulum/venv/bin/python -I -m pendulum_pi.i2c_recovery'
    assert service['WorkingDirectory'] == '/opt/pendulum'
    assert service['WatchdogSec'] == '30' and service['NoNewPrivileges'] == 'true'
    assert set(service['ReadWritePaths'].split()) == {
        '/run/pendulum-i2c', '/sys/bus/platform/drivers/i2c-bcm2835', '/var/lib/pendulum-i2c/recovery',
        '-/sys/bus/platform/drivers/i2c-mux-pinctrl/bind',
        '-/sys/bus/platform/drivers/i2c-mux-pinctrl/unbind'}
    for name in ('sensors', 'oled', 'motion'):
        worker = ConfigParser(interpolation=None, strict=False)
        worker.read(DEPLOY / f'pendulum-{name}.service')
        assert worker['Service']['User'] == 'pendulum'
        assert 'pendulum-i2c-recovery.service' in worker['Unit']['After']
        assert '/run/pendulum-i2c' in worker['Service']['ReadWritePaths'].split()
        assert '/var/lib/pendulum-i2c/clients' in worker['Service']['ReadWritePaths'].split()
    tmpfiles = (DEPLOY / 'pendulum.conf').read_text()
    assert 'd /run/pendulum-i2c 0750 root pendulum -' in tmpfiles
    assert 'f /run/pendulum-i2c/bus-1.lock 0660 root pendulum -' in tmpfiles
    assert 'd /var/lib/pendulum-i2c/clients 0750 pendulum pendulum -' in tmpfiles
    assert 'd /var/lib/pendulum-i2c/recovery 2750 root pendulum -' in tmpfiles


def test_continuous_motion_unit_starts_at_boot_with_its_own_state_directory():
    unit = ConfigParser(interpolation=None, strict=False)
    unit.read(DEPLOY / 'pendulum-motion.service')
    service = unit['Service']
    assert unit['Install']['WantedBy'] == 'multi-user.target'
    assert 'systemd-tmpfiles-setup.service' in unit['Unit']['After'].split()
    assert service['SupplementaryGroups'] == 'i2c'
    assert service['StateDirectory'] == 'pendulum-motion/continuous'
    assert service['StateDirectoryMode'] == '0700'
    assert service['ProtectSystem'] == 'strict'
    assert set(service['ReadWritePaths'].split()) == {
        '/run/pendulum', '/run/pendulum-i2c', '/var/lib/pendulum-i2c/clients'}
    assert service['Restart'] == 'on-failure'
    assert service['WatchdogSec'] == '30' and service['NotifyAccess'] == 'main'
