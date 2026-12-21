"""Finish the installed storage worker's current pass before full activation."""
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

from pendulum_pi.config import load_settings

UNIT = 'pendulum-storage.service'
WAIT_SECONDS = 15 * 60


def properties(*names):
    fields = [f'--property={name}' for name in names]
    result = subprocess.run(['systemctl', 'show', UNIT, *fields], check=True,
                            capture_output=True, text=True, timeout=10)
    return dict(line.split('=', 1) for line in result.stdout.splitlines())


def recent_pass(status, started, interval):
    try:
        age = (time.time_ns() - status.stat().st_mtime_ns) / 1e9
    except FileNotFoundError:
        return False
    # Leave enough of the idle interval for the stop request, including when
    # upgrading a worker that cannot cancel a blocking flock.
    return 0 <= age < interval * .75 and time.monotonic() - age >= started


def worker_has_lock_open(pid, lock_stat):
    for descriptor in Path(f'/proc/{pid}/fd').iterdir():
        try:
            info = descriptor.stat()
        except FileNotFoundError:
            continue  # A worker can close a descriptor while we inspect it.
        if (info.st_dev, info.st_ino) == (lock_stat.st_dev, lock_stat.st_ino):
            return True
    return False


def stop_when_idle(lock, status, pid, started, interval):
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Expected a regular storage lock file: {lock}')
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return False

        # The exclusive maintenance lock has been released. A recent pass and
        # a closed lock descriptor distinguish an idle legacy worker from one
        # already waiting for the lock behind a shared export.
        current = properties('ActiveState', 'MainPID')
        if current != {'ActiveState': 'active', 'MainPID': str(pid)}:
            raise RuntimeError('Storage service changed while waiting for its pass')
        if not recent_pass(status, started, interval) or worker_has_lock_open(pid, info):
            return False

        before_stop = time.monotonic()
        subprocess.run(['systemctl', 'stop', UNIT], check=True, timeout=75)
        result = properties('ActiveState', 'Result', 'ExecMainPID', 'ExecMainCode', 'ExecMainStatus')
        expected = {'ActiveState': 'inactive', 'Result': 'success', 'ExecMainPID': str(pid),
                    'ExecMainCode': '1', 'ExecMainStatus': '0'}  # CLD_EXITED, exit status 0
        if result != expected:
            raise RuntimeError(f'Storage worker did not exit cleanly (systemd: {result})')
        print(f'Storage pass finished and the worker exited cleanly in {time.monotonic() - before_stop:.2f}s.',
              flush=True)
        return True
    finally:
        os.close(fd)


def drain_storage(config, wait_seconds=WAIT_SECONDS):
    unit = properties('LoadState', 'ActiveState', 'MainPID', 'ExecMainStartTimestampMonotonic')
    if unit['LoadState'] == 'not-found':
        return
    pid = int(unit['MainPID'])
    if pid == 0 and unit['ActiveState'] in {'inactive', 'failed'}:
        return
    if pid <= 0 or unit['ActiveState'] != 'active':
        raise RuntimeError('Storage service is changing state; try activation again once it settles')

    settings = load_settings(config)
    started = int(unit['ExecMainStartTimestampMonotonic']) / 1e6
    lock = settings.data_dir / '.storage.lock'
    status = settings.runtime_dir / 'storage.json'
    interval = settings.storage_interval_seconds
    print('Waiting for the storage pass to finish before stopping recording services.', flush=True)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if recent_pass(status, started, interval) and stop_when_idle(lock, status, pid, started, interval):
            return
        time.sleep(.25)
    raise RuntimeError(f'No completed idle storage pass observed within {wait_seconds:g}s')


if __name__ == '__main__':
    try:
        drain_storage(Path(sys.argv[1]))
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f'Storage shutdown check failed; activation stopped before recording cutover. {error}') from None
