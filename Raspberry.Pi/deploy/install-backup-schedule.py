#!/usr/bin/env python3
"""Prepare a private macOS launchd backup schedule; never load or run the job."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

LABEL = 'com.flynnr2.pendulum-backup'
PLUTIL = Path('/usr/bin/plutil')
CAFFEINATE = Path('/usr/bin/caffeinate')


def absolute(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise argparse.ArgumentTypeError('Use an absolute path')
    return path


def executable(path, name):
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f'{name} must name an executable file: {path}')


def repository_for(path):
    return next((parent for parent in path.resolve().parents if (parent / '.git').exists()), None)


def prepare(args):
    if sys.platform != 'darwin':
        raise ValueError('This scheduler installer runs on macOS')
    executable(CAFFEINATE, 'caffeinate')
    executable(args.python, 'Python')
    gold = getattr(args, 'gold', False)
    if not gold:
        executable(args.restic, 'restic')
        if args.restic.name != 'restic':
            raise ValueError('--restic must name the restic executable so its directory can be used in PATH')
    subprocess.run([str(args.python), '-I', '-c',
                    'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ required")'],
                   check=True, capture_output=True, text=True)
    if not args.client.is_file() or args.client.name != 'backup_client.py':
        raise ValueError('--client must name the maintained backup_client.py file')
    if not args.host or args.host.startswith('-') or any(c.isspace() or ord(c) < 32 for c in args.host):
        raise ValueError('Invalid SSH host/account')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', args.label):
        raise ValueError('Invalid launchd label')
    destination = args.destination.resolve()
    if destination in (Path('/'), Path.home().resolve()):
        raise ValueError('Use a dedicated backup destination directory')
    encrypted = any((args.image, args.mountpoint, args.keychain_service))
    command = [str(args.client.resolve()), '--host', args.host, '--destination', str(destination)]
    if gold:
        if not encrypted or args.password_file is not None:
            raise ValueError('--gold requires an encrypted image and uses its own local receipts without --password-file')
        command.append('--gold')
    else:
        if args.password_file is None:
            raise ValueError('--password-file is required for full backups')
        password = args.password_file.resolve()
        repo = repository_for(args.client)
        if repo and password.is_relative_to(repo):
            raise ValueError('Keep the repository password outside the source checkout')
        if password.is_relative_to(destination):
            raise ValueError('Keep the repository password outside its backup destination')
        if args.password_file.is_symlink() or (password.exists() and
                (not password.is_file() or password.stat().st_mode & 0o077)):
            raise ValueError('An existing password must be an owner-only regular file')
        command.extend(['--password-file', str(password), '--publish-receipt'])
    state = args.state_directory or destination
    if encrypted:
        if not all((args.image, args.mountpoint, args.keychain_service)):
            raise ValueError('--image, --mountpoint and --keychain-service must be supplied together')
        mount = args.mountpoint.resolve()
        if not destination.is_relative_to(mount) or (not gold and not password.is_relative_to(mount)):
            raise ValueError('Encrypted backup destination and password must be inside the mountpoint')
        runner = Path(__file__).with_name('macos-backup-run.py')
        if not runner.is_file():
            raise ValueError('Encrypted backup runner is missing')
        state = args.state_directory or args.image.parent / 'scheduler-state'
        if state.resolve().is_relative_to(mount):
            raise ValueError('Scheduler state directory must be outside the encrypted mount')
        command = [str(runner.resolve()), '--image', str(args.image), '--mountpoint', str(args.mountpoint),
                   '--keychain-service', args.keychain_service, '--client', *command]
    state = state.resolve()
    if state in (Path('/'), Path.home().resolve()):
        raise ValueError('Use a dedicated scheduler state directory')
    logs = state / 'scheduler-logs'
    calendar = {'Minute': args.minute}
    if args.schedule != 'hourly':
        calendar['Hour'] = args.hour
    weekday, day = getattr(args, 'weekday', None), getattr(args, 'day', None)
    if (weekday is not None) != (args.schedule == 'weekly'):
        raise ValueError('--weekday is required for weekly schedules and valid only there')
    if (day is not None) != (args.schedule == 'monthly'):
        raise ValueError('--day is required for monthly schedules and valid only there')
    if weekday is not None:
        calendar['Weekday'] = weekday
    if day is not None:
        calendar['Day'] = day
    # Preserve stable absolute executable paths such as /opt/homebrew/bin/restic;
    # resolving their symlinks would pin a Homebrew version that upgrades remove.
    return {
        'Label': args.label,
        # Hold an idle-sleep assertion only for this backup process and its children.
        # No display wake or persistent power-setting changes are needed.
        'ProgramArguments': [str(CAFFEINATE), '-i', str(args.python), '-I', *command],
        'EnvironmentVariables': {'PATH': ('' if gold else str(args.restic.parent) + ':')
                                 + '/usr/bin:/bin:/usr/sbin:/sbin'},
        'WorkingDirectory': str(state),
        'StartCalendarInterval': calendar,
        'RunAtLoad': False,
        'ProcessType': 'Background',
        'LowPriorityIO': True,
        'Nice': 10,
        'Umask': 0o077,
        'StandardOutPath': str(logs / 'backup.stdout.log'),
        'StandardErrorPath': str(logs / 'backup.stderr.log'),
    }


def validate_plist(document):
    with tempfile.TemporaryDirectory(prefix='pendulum-launchd-check-') as temporary:
        path = Path(temporary) / 'schedule.plist'
        path.write_bytes(plistlib.dumps(document, sort_keys=False))
        subprocess.run([str(PLUTIL), '-lint', '--', str(path)], check=True, capture_output=True, text=True)
        if plistlib.loads(path.read_bytes()) != document:
            raise ValueError('Schedule plist did not round-trip')


def private_directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'Expected a regular private directory: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def install(document, output):
    destination = Path(document['WorkingDirectory'])
    private_directory(destination)
    private_directory(destination / 'scheduler-logs')
    for key in ('StandardOutPath', 'StandardErrorPath'):
        path = Path(document[key])
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as stream:
            os.fchmod(stream.fileno(), 0o600)
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError('Refusing a symbolic link or non-file plist destination')
    data = plistlib.dumps(document, sort_keys=False)
    if output.exists() and output.read_bytes() == data:
        output.chmod(0o600)
        return
    fd, temporary = tempfile.mkstemp(prefix='.pendulum-backup-', suffix='.plist', dir=output.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        subprocess.run([str(PLUTIL), '-lint', '--', temporary], check=True, capture_output=True, text=True)
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--destination', type=absolute, required=True)
    parser.add_argument('--password-file', type=absolute)
    parser.add_argument('--gold', action='store_true', help='Prepare an incremental gold recording backup')
    parser.add_argument('--client', type=absolute, required=True)
    parser.add_argument('--python', type=absolute, default=Path(sys.executable).absolute())
    parser.add_argument('--restic', type=absolute, default=Path(shutil.which('restic')).absolute() if shutil.which('restic') else None)
    parser.add_argument('--image', type=absolute, help='Encrypted disk image used by the native runner')
    parser.add_argument('--mountpoint', type=absolute)
    parser.add_argument('--keychain-service')
    parser.add_argument('--state-directory', type=absolute, help='Scheduler working directory and logs')
    parser.add_argument('--schedule', choices=('daily', 'hourly', 'weekly', 'monthly'), default='daily')
    parser.add_argument('--weekday', type=int, choices=range(7), metavar='0–6',
                        help='Weekly run day (Sunday=0, Monday=1, … Saturday=6)')
    parser.add_argument('--day', type=int, choices=range(1, 29), metavar='1–28',
                        help='Monthly run day, restricted to dates present in every month')
    parser.add_argument('--hour', type=int, choices=range(24), default=10, metavar='0–23')
    parser.add_argument('--minute', type=int, choices=range(60), default=0, metavar='0–59')
    parser.add_argument('--label', default=LABEL)
    parser.add_argument('--output', type=absolute, help='Default: ~/Library/LaunchAgents/LABEL.plist')
    parser.add_argument('--dry-run', action='store_true', help='Validate only; create no schedule, logs or destination')
    args = parser.parse_args()
    if args.restic is None and not args.gold:
        parser.error('restic was not found; supply its absolute path with --restic')
    output = args.output or Path.home() / 'Library/LaunchAgents' / (args.label + '.plist')
    try:
        document = prepare(args)
        validate_plist(document)
        if args.dry_run:
            print('Validated schedule only; no job, destination or logs installed, and no backup run.')
            return
        install(document, output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
    print(f'Prepared schedule: {output}')
    print('No job loaded and no backup started. Enable explicitly when ready:')
    print('launchctl bootstrap gui/$(id -u) ' + shlex.quote(str(output)))
    print('For an already loaded schedule, unload it before bootstrapping the replacement:')
    print('launchctl bootout gui/$(id -u)/' + args.label)


if __name__ == '__main__':
    main()
