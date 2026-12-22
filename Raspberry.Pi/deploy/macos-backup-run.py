#!/usr/bin/env python3
"""Run the maintained backup client inside a Keychain-unlocked encrypted disk image."""
from __future__ import annotations
import argparse
import fcntl
import getpass
import os
from pathlib import Path
import plistlib
import signal
import stat as statmod
import subprocess
import sys

HDIUTIL = '/usr/bin/hdiutil'
SECURITY = '/usr/bin/security'
DISKUTIL = '/usr/sbin/diskutil'


def absolute(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or '..' in path.parts:
        raise argparse.ArgumentTypeError('Use an absolute path without parent traversal')
    return path


def no_symlinks(path):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Symbolic links are not allowed in image or mount paths')


def native_plist(arguments, **kwargs):
    return plistlib.loads(subprocess.run([HDIUTIL, *arguments], check=True,
                                        capture_output=True, **kwargs).stdout)


def mounted_device(image, mountpoint):
    match = None
    for entry in native_plist(['info', '-plist']).get('images', []):
        same_image = entry.get('image-path') == str(image)
        for entity in entry.get('system-entities', []):
            mount = entity.get('mount-point')
            if mount and Path(mount) == mountpoint:
                if not same_image:
                    raise ValueError('Requested mountpoint belongs to another disk image')
                if entry.get('image-encrypted') is not True:
                    raise ValueError('Mounted backup disk image must be verified as encrypted')
                match = entity['dev-entry']
            elif mount and same_image:
                raise ValueError('Requested disk image is already mounted elsewhere')
    if mountpoint.is_mount() and match is None:
        raise ValueError('Requested mountpoint is occupied by another filesystem')
    return match


def protect_volume(mountpoint):
    info = plistlib.loads(subprocess.run([DISKUTIL, 'info', '-plist', str(mountpoint)],
                                         check=True, capture_output=True).stdout)
    if info.get('GlobalPermissionsEnabled') is not True:
        raise ValueError('Encrypted backup volume must have ownership enabled')
    marker = mountpoint / '.metadata_never_index'
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not statmod.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Spotlight exclusion marker must be a regular file')
    finally:
        os.close(fd)


def run_gold_client(command):
    # Let the client unwind its SSH transfer before detaching the volume.
    with subprocess.Popen(command, start_new_session=True) as client:
        try:
            return client.wait()
        except KeyboardInterrupt:
            if client.poll() is None:
                client.terminate()
                try:
                    client.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait()
            raise


def run(args):
    if sys.platform != 'darwin':
        raise ValueError('This backup runner requires macOS')
    os.umask(0o077)
    no_symlinks(args.image); no_symlinks(args.mountpoint)
    stat = args.image.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError('Disk image must be owner-only and owned by the current account')
    if args.mountpoint in (Path('/'), Path.home()) or not args.mountpoint.is_dir():
        raise ValueError('Use an existing dedicated mountpoint directory')
    if not args.client.is_file() or args.client.name != 'backup_client.py':
        raise ValueError('--client must name the maintained backup_client.py')
    gold = getattr(args, 'gold', False)
    if gold and (args.publish_receipt or args.password_file is not None):
        raise ValueError('--gold uses a direct encrypted destination and its own local receipts')
    if not gold and args.password_file is None:
        raise ValueError('--password-file is required for full backups')
    # Serialize mounts as well as backups: a second invocation must not lose its
    # volume when the invocation that originally attached it finishes.
    lock_path = args.image.with_name(args.image.name + '.runner.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        owned = None
        try:
            device = mounted_device(args.image, args.mountpoint)
            if device is None:
                # hdiutil isencrypted must open the image and can fail while it is attached.
                if native_plist(['isencrypted', str(args.image), '-plist']).get('encrypted') is not True:
                    raise ValueError('Backup disk image must be encrypted')
                if any(args.mountpoint.iterdir()):
                    raise ValueError('Unmounted backup mountpoint must be empty')
                secret = subprocess.run([SECURITY, 'find-generic-password', '-a', getpass.getuser(),
                                         '-s', args.keychain_service, '-w'], check=True,
                                        capture_output=True).stdout.rstrip(b'\n')
                try:
                    attached = native_plist(['attach', str(args.image), '-stdinpass', '-nobrowse', '-owners', 'on',
                                             '-mountpoint', str(args.mountpoint), '-plist'], input=secret + b'\0')
                finally:
                    del secret
                owned = next((e['dev-entry'] for e in attached.get('system-entities', [])
                              if e.get('mount-point') == str(args.mountpoint)), None)
                if owned is None or mounted_device(args.image, args.mountpoint) != owned:
                    raise ValueError('Attached disk image did not match the requested mountpoint')
            protect_volume(args.mountpoint)
            for path in (args.destination,) if gold else (args.destination, args.password_file):
                if not path.resolve().is_relative_to(args.mountpoint.resolve()) or path == args.mountpoint:
                    raise ValueError('Backup destination and password must be inside the encrypted mount')
            command = [sys.executable, '-I', str(args.client), '--host', args.host,
                       '--destination', str(args.destination)]
            if gold:
                command.append('--gold')
            else:
                command.extend(['--password-file', str(args.password_file)])
            if args.publish_receipt:
                command.append('--publish-receipt')
            if getattr(args, 'no_ssh_compression', False):
                command.append('--no-ssh-compression')
            return run_gold_client(command) if gold else subprocess.run(command, check=False).returncode
        finally:
            if owned is not None:
                # Never detach a pre-existing mount, or a volume whose identity changed.
                if mounted_device(args.image, args.mountpoint) != owned:
                    raise ValueError('Mount identity changed; refusing to detach')
                subprocess.run([HDIUTIL, 'detach', owned], check=True, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('image', 'mountpoint', 'client', 'destination'):
        parser.add_argument('--' + name, type=absolute, required=True)
    parser.add_argument('--password-file', type=absolute)
    parser.add_argument('--gold', action='store_true')
    parser.add_argument('--keychain-service', required=True)
    parser.add_argument('--host', required=True)
    parser.add_argument('--publish-receipt', action='store_true')
    parser.add_argument('--no-ssh-compression', action='store_true')
    args = parser.parse_args()

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt) if args.gold else None
    try:
        code = run(args)
    except KeyboardInterrupt:
        parser.exit(130, 'Backup interrupted.\n')
    except subprocess.CalledProcessError:
        # Native stderr can contain sensitive material; report only the failed stage.
        parser.exit(1, 'Native encrypted-volume operation failed; no credentials were logged.\n')
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    raise SystemExit(code)


if __name__ == '__main__':
    main()
