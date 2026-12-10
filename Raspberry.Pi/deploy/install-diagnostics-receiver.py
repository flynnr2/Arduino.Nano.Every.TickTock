#!/usr/bin/env python3
"""Prepare an off-device diagnostics user service; never load or start it."""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile

LABEL = 'com.flynnr2.pendulum-diagnostics-receiver'


def absolute(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise argparse.ArgumentTypeError('Use an absolute path')
    return path


def receiver_module(path):
    spec = importlib.util.spec_from_file_location('diagnostics_receiver_install', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(args):
    if not args.receiver.is_file() or args.receiver.name != 'diagnostics_receiver.py':
        raise ValueError('--receiver must name the maintained diagnostics_receiver.py')
    if not args.python.is_file() or not os.access(args.python, os.X_OK):
        raise ValueError('--python must name an executable Python 3.11+ interpreter')
    subprocess.run([str(args.python), '-I', '-c',
                    'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ required")'],
                   check=True, capture_output=True, text=True)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', args.label):
        raise ValueError('Invalid service label')
    module = receiver_module(args.receiver)
    module.validate_host(args.host)
    destination = module.validate_output(args.output_dir)
    command = [str(args.python), '-I', str(args.receiver.resolve()), '--host', args.host,
               '--output-dir', str(destination)]
    ssh_config = getattr(args, 'ssh_config', None)
    if ssh_config is not None:
        command += ['--ssh-config', str(module.validate_ssh_config(ssh_config))]
    if args.kind == 'launchd':
        document = {'Label': args.label, 'ProgramArguments': command,
                    'WorkingDirectory': str(destination), 'RunAtLoad': True,
                    'KeepAlive': True, 'ThrottleInterval': 30, 'ProcessType': 'Background',
                    'LowPriorityIO': True, 'Nice': 10, 'Umask': 0o077,
                    # All meaningful progress/errors go to the receiver's bounded spool.
                    # launchd's own stdout files would grow without the spool's retention.
                    'StandardOutPath': '/dev/null', 'StandardErrorPath': '/dev/null'}
        return plistlib.dumps(document, sort_keys=False)
    # Quote systemd's own argument syntax, including its % specifiers and $ expansion.
    def quote(value):
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'
    text = ('[Unit]\nDescription=Pendulum off-device diagnostics receiver\n\n[Service]\n'
            'Type=simple\nExecStart=' + ' '.join(quote(s) for s in command) + '\n'
            'Restart=always\nRestartSec=30\nTimeoutStopSec=10\nUMask=0077\nNice=10\n'
            'StandardOutput=null\nStandardError=null\n\n[Install]\nWantedBy=default.target\n')
    return text.encode()


def install(raw, output, output_dir):
    module = receiver_module(Path(__file__).with_name('diagnostics_receiver.py'))
    module.private_directory(output_dir)
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError('Refusing a symbolic link or non-file service destination')
    fd, temporary = tempfile.mkstemp(prefix='.pendulum-diagnostics-', dir=output.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(fd, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receiver', type=absolute, default=Path(__file__).absolute().with_name('diagnostics_receiver.py'))
    parser.add_argument('--python', type=absolute, default=Path(sys.executable).absolute())
    parser.add_argument('--host', required=True, help='SSH host or account@host for the receiver')
    parser.add_argument('--ssh-config', type=absolute, help='Dedicated SSH configuration; does not change global defaults')
    parser.add_argument('--output-dir', type=absolute, required=True)
    parser.add_argument('--kind', choices=('launchd', 'systemd'), default='launchd' if sys.platform == 'darwin' else 'systemd')
    parser.add_argument('--label', default=LABEL)
    parser.add_argument('--output', type=absolute)
    parser.add_argument('--dry-run', action='store_true', help='Validate only; create no files and contact no device')
    args = parser.parse_args()
    default = (Path.home() / 'Library/LaunchAgents' / (args.label + '.plist') if args.kind == 'launchd'
               else Path.home() / '.config/systemd/user' / (args.label + '.service'))
    output = args.output or default
    try:
        raw = prepare(args)
        if args.dry_run:
            print('Validated service only; no files created and no device contacted.')
            return
        install(raw, output, args.output_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None
    print(f'Prepared inactive service: {output}')
    print('No service loaded or started. Enable explicitly when ready:')
    if args.kind == 'launchd':
        print('launchctl bootstrap gui/$(id -u) ' + shlex.quote(str(output)))
        print('Replace an already loaded service by first running:')
        print('launchctl bootout gui/$(id -u)/' + args.label)
    else:
        print('systemctl --user daemon-reload')
        print('systemctl --user enable --now ' + shlex.quote(output.name))
        print('An unattended user service also needs a persistent user session or separately configured lingering.')


if __name__ == '__main__':
    main()
