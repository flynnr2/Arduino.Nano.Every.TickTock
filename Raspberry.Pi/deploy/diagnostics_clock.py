#!/usr/bin/env python3
"""Save a chrony-validated boot clock floor; never adjust the running clock.

Without --save this is a read-only readiness check. The marker is deliberately
compatible with PID 1's early-boot clock floor; timesyncd need not be enabled.
"""
import argparse
import csv
import fcntl
import json
import math
import os
from pathlib import Path
import pwd
import stat
import subprocess
import time

CLOCK_FILE = Path('/var/lib/systemd/timesync/clock')
MIN_EPOCH = 1704067200  # 2024-01-01 UTC; reject unset/obviously implausible clocks.
MAX_EPOCH = 4102444800  # 2100-01-01 UTC; fail closed outside the supported range.


def validate_tracking(output, now):
    rows = list(csv.reader(output.strip().splitlines()))
    if len(rows) != 1 or len(rows[0]) != 14:
        raise ValueError('unexpected chrony tracking response')
    row = rows[0]
    if not math.isfinite(now) or not MIN_EPOCH <= now < MAX_EPOCH:
        raise ValueError('implausible current UTC')
    if len(row[0]) != 8:
        raise ValueError('invalid reference ID')
    refid = int(row[0], 16)
    stratum = int(row[2])
    values = [float(value) for value in row[3:13]]
    if not all(math.isfinite(value) for value in values):
        raise ValueError('non-finite chrony value')
    reference, correction, offset, rms, frequency, residual, skew, delay, dispersion, interval = values
    if (row[13] != 'Normal' or not 1 <= stratum <= 15
            or refid in (0, 0x7F7F0101)):
        raise ValueError('chrony is not externally synchronized with Normal leap status')
    if not 0 <= now - reference <= 180:
        raise ValueError('chrony reference UTC is stale or in the future')
    if abs(correction) >= 1 or min(rms, skew, delay, dispersion, interval) < 0:
        raise ValueError('chrony correction or uncertainty is implausible')
    return {'reference_age_seconds': now - reference,
            'system_time_correction_seconds': correction}


def open_parent(path):
    """Walk every component without following directory symlinks."""
    path = Path(os.path.abspath(path))
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:-1]:
            following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=fd)
            os.close(fd)
            fd = following
        info = os.fstat(fd)
        trusted_owners = {0, os.geteuid()}
        try:
            trusted_owners.add(pwd.getpwnam('systemd-timesync').pw_uid)
        except KeyError:
            pass
        if info.st_uid not in trusted_owners or info.st_mode & 0o022:
            raise ValueError('clock directory has unsafe ownership or write permissions')
        return fd, path.name
    except BaseException:
        os.close(fd)
        raise


def update_floor(path, now, save=False):
    parent, name = open_parent(path)
    fd = None
    created = False
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            if not save:
                return {'action': 'would_create', 'previous_epoch': None}
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o644, dir_fd=parent)
            created = True
        info = os.fstat(fd)
        directory = os.fstat(parent)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid not in (0, directory.st_uid) or info.st_mode & 0o022):
            raise ValueError('clock marker is not a safe singly-linked regular file')
        # Nonblocking lock avoids overlapping timer/manual saves without waiting.
        if save:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(fd)
        target_ns = int(now * 1_000_000_000)
        previous = None if created else info.st_mtime
        if not created and target_ns <= info.st_mtime_ns:
            return {'action': 'unchanged', 'previous_epoch': previous}
        if save:
            # Updating the existing inode preserves its owner, group and contents.
            os.utime(fd, ns=(info.st_atime_ns, target_ns))
            os.fsync(fd)
            os.fsync(parent)
        return {'action': ('created' if created else 'advanced') if save else 'would_advance',
                'previous_epoch': previous}
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def run(path=CLOCK_FILE, save=False, query=None, now=None):
    try:
        if query is None:
            result = subprocess.run(['/usr/bin/chronyc', '-c', 'tracking'],
                                    capture_output=True, text=True, timeout=2, check=True)
            output = result.stdout
        else:
            output = query()
        epoch = time.time() if now is None else now
        tracking = validate_tracking(output, epoch)
        result = update_floor(path, epoch, save=save)
        return dict(status='ok', mode='save' if save else 'check', epoch=epoch,
                    **tracking, **result)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Do not echo chronyc output, command stderr or source names.
        return {'status': 'skipped', 'mode': 'save' if save else 'check',
                'reason': type(exc).__name__ + ': ' + str(exc) if isinstance(exc, ValueError)
                else type(exc).__name__}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--save', action='store_true', help='advance the marker after synchronization checks')
    modes.add_argument('--check', action='store_true', help='read-only readiness check (default)')
    parser.add_argument('--clock-file', type=Path, default=CLOCK_FILE)
    args = parser.parse_args()
    print(json.dumps(run(args.clock_file, save=args.save), sort_keys=True, allow_nan=False))


if __name__ == '__main__':
    main()
