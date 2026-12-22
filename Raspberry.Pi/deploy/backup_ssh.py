#!/usr/bin/env python3
"""Forced SSH command for a key restricted to fixed backup helpers.

Run this Git-managed dispatcher with /usr/bin/python3 -I from an authorized_keys
entry using restrict,command="...". It never accepts a shell or helper arguments.
"""
import os
import sys


HELPERS = (
    '/usr/local/sbin/pendulum-backup-stream',
    '/usr/local/sbin/pendulum-backup-receipt',
    '/usr/local/sbin/pendulum-component-backup-stream',
    '/usr/local/sbin/pendulum-component-backup-receipt',
)
GOLD_HELPER = '/usr/local/sbin/pendulum-gold-backup'
COMMANDS = {'sudo -n ' + helper: ['-n', helper] for helper in HELPERS}
COMMANDS['sudo -n -u pendulum ' + GOLD_HELPER] = ['-n', '-u', 'pendulum', GOLD_HELPER]


def main():
    if len(sys.argv) != 1:
        raise SystemExit('Backup SSH dispatcher does not accept arguments')
    arguments = COMMANDS.get(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    if arguments is None:
        raise SystemExit('Only fixed backup stream and receipt commands are allowed')
    # Preserve the SSH file descriptors, never invoking a shell or trusting PATH.
    # sudo sets SUDO_USER itself; inherited SSH/client environment is unnecessary.
    os.execve('/usr/bin/sudo', ['/usr/bin/sudo', *arguments],
              {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C'})


if __name__ == '__main__':
    main()
