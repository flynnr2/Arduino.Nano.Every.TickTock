"""Measure long bus holds and sample Linux flock owners without taking the bus."""
import fcntl
import json
import os
from pathlib import Path
from time import monotonic_ns, time

from .common import boot_id

HOLD_LOG_DIR = Path('/var/lib/pendulum-i2c')
LONG_HOLD_NS = 50_000_000
MAX_LOG_BYTES = 256 * 1024
CLIENTS = frozenset(('motion', 'oled', 'sht4x', 'bmp280'))


def record_lock_hold(owner, started_ns, ended_ns):
    """Append after releasing the bus. Only the latest two logs per owner are kept."""
    duration = ended_ns - started_ns
    if duration < LONG_HOLD_NS:
        return
    if owner == 'recovery':
        directory = HOLD_LOG_DIR / 'recovery'
    elif owner in CLIENTS:
        directory = HOLD_LOG_DIR / 'clients'
    else:
        return

    path = directory / f'{owner}.jsonl'
    record = {
        'owner': owner, 'pid': os.getpid(), 'boot_id': boot_id(), 'host_epoch': time(),
        'acquired_monotonic_ns': started_ns, 'released_monotonic_ns': ended_ns,
        'hold_ms': duration / 1_000_000,
    }
    line = (json.dumps(record, separators=(',', ':')) + '\n').encode('utf-8')
    try:
        # Trials and services can share a label. Serialize append and rotation
        # separately from the hardware lock, with no waits on the bus worker.
        descriptor = os.open(directory / f'{owner}.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if path.exists() and path.stat().st_size + len(line) > MAX_LOG_BYTES:
                path.replace(path.with_suffix('.jsonl.1'))
            output = os.open(path, os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o640)
            try:
                os.write(output, line)
            finally:
                os.close(output)
        finally:
            os.close(descriptor)
    except OSError:
        # Telemetry is best effort, including on manual installs without the
        # diagnostics directory. The bus clients retain their normal behavior.
        pass


def observe_lock_owner(lock_path, proc_dir=Path('/proc')):
    """Identify the holder at observation time, which can differ from a failed poll."""
    try:
        identity = lock_path.stat()
        device = (os.major(identity.st_dev), os.minor(identity.st_dev), identity.st_ino)
        with (proc_dir / 'locks').open(encoding='ascii', errors='replace') as stream:
            for line in stream:
                words = line.split()
                if len(words) < 6 or words[1:4] != ['FLOCK', 'ADVISORY', 'WRITE']:
                    continue
                try:
                    major, minor, inode = words[5].split(':')
                    pid = int(words[4])
                    match = (int(major, 16), int(minor, 16), int(inode))
                except ValueError:
                    continue
                if pid > 0 and match == device:
                    observed = monotonic_ns()
                    break
            else:
                return None
    except OSError:
        return None

    result = {'pid': pid, 'observed_monotonic_ns': observed}
    try:
        for line in (proc_dir / str(pid) / 'cgroup').read_text(errors='replace').splitlines():
            unit = line.rsplit('/', 1)[-1]
            if unit.endswith('.service'):
                result['unit'] = unit
                return result
    except OSError:
        pass
    try:
        result['comm'] = (proc_dir / str(pid) / 'comm').read_text(errors='replace').strip()
    except OSError:
        pass
    return result
