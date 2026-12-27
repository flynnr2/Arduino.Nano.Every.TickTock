"""Read-only preflight for cutovers affecting the shared I²C bus."""
import os
from pathlib import Path
import re
import subprocess
import time

from capture_continuity import document

UNIT = 'pendulum-i2c-recovery.service'
UNIT_PATH = Path('/etc/systemd/system') / UNIT
INSTALLED = Path('/opt/pendulum/installed-manifest.json')
STATUS = Path('/run/pendulum-i2c/status.json')
WATCHDOG_SECONDS = 30  # WatchdogSec in the installed recovery unit.


def service_state():
    fields = ('LoadState', 'ActiveState', 'SubState', 'MainPID',
              'ExecMainStartTimestampMonotonic', 'WatchdogTimestampMonotonic')
    try:
        result = subprocess.run(['systemctl', 'show', UNIT, '--all', '--property=' + ','.join(fields)],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('Cannot check I²C recovery service state') from error
    properties = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if result.returncode and not (result.returncode == 4 and properties.get('LoadState') == 'not-found'):
        raise ValueError('Cannot check I²C recovery service state')
    return properties


def check_motion():
    # Older stations run the dedicated logger with driver retries only.
    path = STATUS.parent / 'motion/status.json'
    if not os.path.lexists(path):
        if os.path.lexists('/etc/pendulum-i2c0-dedicated'):
            raise ValueError('Dedicated I²C recovery evidence is missing')
        return
    status = document(path)
    if (status.get('state') != 'idle' or status.get('blocked') is not False
            or status.get('pending_restore', False) is not False
            or status.get('attempts') != 0 or status.get('error') is not None):
        raise ValueError('Dedicated I²C recovery must be idle before changing motion')


def check():
    """Accept first provisioning or an idle report from the healthy, current helper."""
    service = service_state()
    if service.get('LoadState') == 'not-found' and not any(
            os.path.lexists(path) for path in (UNIT_PATH, INSTALLED, INSTALLED.with_name("venv"), STATUS)):
        return
    if (service.get('LoadState') != 'loaded' or service.get('ActiveState') != 'active'
            or service.get('SubState') != 'running'):
        raise ValueError('I²C recovery service must be running before a bus-affecting cutover')
    try:
        started = int(service['ExecMainStartTimestampMonotonic']) / 1_000_000
        heartbeat = int(service['WatchdogTimestampMonotonic']) / 1_000_000
        pid = int(service['MainPID'])
        status = document(STATUS)
    except (OSError, ValueError, KeyError, RecursionError, OverflowError) as error:
        raise ValueError('Cannot verify I²C recovery service identity, heartbeat or status') from error
    now = time.monotonic()
    if not (pid > 0 and 0 < started <= heartbeat <= now and now - heartbeat <= WATCHDOG_SECONDS):
        raise ValueError('I²C recovery service has no current watchdog heartbeat')
    # The helper republishes on startup or transitions. An idle report may be
    # days old, yet is valid if it belongs to this still-running invocation.
    updated = status.get('updated_monotonic')
    if not (type(updated) in (int, float) and started <= updated <= now):
        raise ValueError('I²C recovery status does not belong to the current running helper')
    if (status.get('state') != 'idle' or status.get('blocked') is not False
            or status.get('pending_restore', False) is not False or status.get('error') is not None
            or type(status.get('attempts')) is not int or status['attempts'] != 0
            or not isinstance(status.get('generation'), str) or not re.fullmatch('[a-f0-9]{32}', status['generation'])):
        raise ValueError('I²C recovery must be idle, unblocked, and clear of outstanding attempts or errors')


if __name__ == '__main__':
    try:
        check()
        check_motion()
    except ValueError as error:
        raise SystemExit(str(error)) from None
