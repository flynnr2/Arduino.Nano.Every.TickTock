"""Exercise a real macOS plist dry-run and private preparation without loading it."""
from pathlib import Path
import plistlib
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/install-backup-schedule.py'
pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='macOS launchd/plutil installer')


@pytest.fixture
def schedule(tmp_path):
    # Paths with spaces ensure launchd receives argv values, never shell fragments.
    checkout = tmp_path / 'stable checkout'
    checkout.mkdir(); (checkout / '.git').mkdir()
    client = checkout / 'backup_client.py'
    marker = tmp_path / 'client-was-run'
    client.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n')
    binary = tmp_path / 'tools with spaces' / 'restic'
    binary.parent.mkdir(); binary.write_text('#!/bin/sh\nexit 99\n'); binary.chmod(0o700)
    destination = tmp_path / 'private backup'
    output = tmp_path / 'LaunchAgents' / 'com.flynnr2.pendulum-backup.plist'
    password = tmp_path / 'keys' / 'backup.key'
    args = [sys.executable, str(SCRIPT), '--host', 'operator@synthetic-pi',
            '--destination', str(destination), '--password-file', str(password),
            '--client', str(client), '--restic', str(binary), '--output', str(output)]
    return args, output, destination, password, marker, checkout


def test_dry_run_validates_with_plutil_without_installing_or_running(schedule):
    args, output, destination, password, marker, _ = schedule
    result = subprocess.run(args + ['--dry-run'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'Validated schedule only' in result.stdout
    assert not any(path.exists() for path in (output, destination, password, marker))


def test_prepare_is_repeatable_private_and_preserves_argv_without_running(schedule):
    args, output, destination, password, marker, _ = schedule
    result = subprocess.run(args, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    before = output.read_bytes(); before_mtime = output.stat().st_mtime_ns
    subprocess.run(['/usr/bin/plutil', '-lint', '--', str(output)], check=True, capture_output=True)
    job = plistlib.loads(before)
    assert job['RunAtLoad'] is False
    assert job['StartCalendarInterval'] == {'Minute': 0, 'Hour': 10}
    assert job['ProgramArguments'] == [
        '/usr/bin/caffeinate', '-i', sys.executable, '-I',
        str(Path(args[args.index('--client') + 1]).resolve()),
        '--host', 'operator@synthetic-pi', '--destination', str(destination),
        '--password-file', str(password), '--publish-receipt',
    ]
    assert job['EnvironmentVariables']['PATH'].startswith(str(Path(args[args.index('--restic') + 1]).parent) + ':')
    for path, mode in ((destination, 0o700), (destination / 'scheduler-logs', 0o700),
                       (output, 0o600), (Path(job['StandardOutPath']), 0o600),
                       (Path(job['StandardErrorPath']), 0o600)):
        assert path.stat().st_mode & 0o777 == mode
    subprocess.run(args, check=True, capture_output=True)
    assert output.read_bytes() == before and output.stat().st_mtime_ns == before_mtime
    assert not marker.exists() and not password.exists()


def test_hourly_schedule_and_password_outside_checkout_rule(schedule):
    args, output, _, _, _, checkout = schedule
    result = subprocess.run(args + ['--schedule', 'hourly', '--minute', '15'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert plistlib.loads(output.read_bytes())['StartCalendarInterval'] == {'Minute': 15}
    args[args.index('--password-file') + 1] = str(checkout / 'secret.key')
    result = subprocess.run(args + ['--dry-run'], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'outside the source checkout' in result.stderr


def test_scheduled_command_runs_client_under_temporary_sleep_guard(schedule):
    args, output, _, _, marker, _ = schedule
    subprocess.run(args, check=True, capture_output=True)
    job = plistlib.loads(output.read_bytes())
    # Exercise macOS's real utility, including argv paths containing spaces.
    # A utility-scoped assertion ends when this short-lived synthetic client exits.
    result = subprocess.run(job['ProgramArguments'], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert marker.is_file()


def test_encrypted_schedule_runs_runner_with_state_outside_unmounted_image(schedule):
    args, output, destination, password, _, _ = schedule
    mount = destination.parent / 'encrypted mount'
    image = destination.parent / 'backup.sparsebundle'
    args[args.index('--destination') + 1] = str(mount / 'backup')
    args[args.index('--password-file') + 1] = str(mount / '.credentials/repository.key')
    result = subprocess.run(args + ['--image', str(image), '--mountpoint', str(mount),
                                   '--keychain-service', 'synthetic-backup'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    job = plistlib.loads(output.read_bytes())
    command = job['ProgramArguments']
    assert command[:4] == ['/usr/bin/caffeinate', '-i', sys.executable, '-I']
    assert Path(command[4]).name == 'macos-backup-run.py'
    assert command[5:13] == ['--image', str(image), '--mountpoint', str(mount),
                              '--keychain-service', 'synthetic-backup', '--client', args[args.index('--client') + 1]]
    assert Path(job['WorkingDirectory']) == image.parent / 'scheduler-state'
    assert not mount.exists() and not destination.exists() and not password.exists()


def test_encrypted_schedule_requires_complete_image_options(schedule):
    args, output, *_ = schedule
    result = subprocess.run(args + ['--image', str(output.parent / 'backup.sparsebundle'), '--dry-run'],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert 'must be supplied together' in result.stderr


@pytest.mark.parametrize('schedule_spec, expected', [
    (['weekly', '--weekday', '4'], {'Weekday': 4}),
    (['monthly', '--day', '1'], {'Day': 1}),
])
def test_gold_schedule_uses_encrypted_runner_for_sparse_cadence(schedule, schedule_spec, expected):
    args, output, destination, _, _, _ = schedule
    mount = destination.parent / 'encrypted mount'
    args[args.index('--destination') + 1] = str(mount / 'backup')
    for option in ('--password-file', '--restic'):
        position = args.index(option)
        del args[position:position + 2]
    result = subprocess.run(args + ['--gold', '--schedule', *schedule_spec,
                                   '--image', str(destination.parent / 'backup.sparsebundle'),
                                   '--mountpoint', str(mount), '--keychain-service', 'synthetic-backup'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    job = plistlib.loads(output.read_bytes())
    assert job['StartCalendarInterval'] == {'Minute': 0, 'Hour': 10, **expected}
    assert job['ProgramArguments'][-1] == '--gold'
    assert '--password-file' not in job['ProgramArguments'] and '--publish-receipt' not in job['ProgramArguments']
