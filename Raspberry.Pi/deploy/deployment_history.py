"""Record a bounded deployment ledger for the Health dashboard."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time


FILENAME = 'deployment-history.json'
MAX_EVENTS = 64
MAX_BYTES = 65536
TARGETS = {'raw', 'acquire', 'sensors', 'motion', 'analyze', 'web', 'oled', 'storage',
           'i2c-recovery', 'health', 'clock-save', 'thingspeak'}
RESULTS = ('activated', 'rolled_back', 'failed')


def _event(utc, revision, route, targets, result):
    if (not isinstance(utc, str) or len(utc) > 40 or datetime.fromisoformat(utc).tzinfo is None
            or not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{40}', revision)
            or not isinstance(route, str) or not re.fullmatch('[a-z][a-z0-9-]{0,127}', route)
            or not isinstance(targets, (list, tuple)) or len(targets) > len(TARGETS)
            or not all(isinstance(name, str) and name in TARGETS for name in targets)
            or result not in RESULTS):
        raise ValueError('unexpected deployment metadata')
    return dict(utc=utc, revision=revision, route=route, targets=list(targets), result=result)


def _owned(info):
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError('deployment history requires a trusted owner and permissions')


def _previous(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        _owned(info)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('unexpected deployment history file')
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('deployment history exceeds its size limit')
    ledger = json.loads(data)
    if (not isinstance(ledger, dict) or type(ledger.get('schema')) is not int or ledger['schema'] != 1
            or not isinstance(ledger.get('events'), list) or len(ledger['events']) > MAX_EVENTS):
        raise ValueError('unexpected deployment history schema')
    return [_event(**item) for item in ledger['events'][-(MAX_EVENTS - 1):]]


def record(root, revision, route, targets, result):
    """Append an attempt under the installer's UID. History errors only warn."""
    try:
        entry = _event(datetime.now(timezone.utc).isoformat(timespec='seconds'), revision,
                       route, targets, result)
        root = Path(root)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _owned(os.fstat(directory))
            # Serialize atomic replacements on the stable directory inode.
            deadline = time.monotonic() + 1
            while True:
                try:
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.02)
            path = root / FILENAME
            events = _previous(path)
            events.append(entry)
            fd, pending = tempfile.mkstemp(dir=root, prefix='.deployment-history-')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as out:
                    json.dump(dict(schema=1, events=events), out, separators=(',', ':'))
                    out.write('\n')
                    out.flush()
                    os.fchmod(out.fileno(), 0o644)
                    os.fsync(out.fileno())
                os.replace(pending, path)
                os.fsync(directory)
            finally:
                Path(pending).unlink(missing_ok=True)
        finally:
            os.close(directory)
    except (OSError, ValueError, TypeError, RecursionError):
        print('Warning: deployment history could not be updated.', file=sys.stderr)
        return False
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/opt/pendulum'))
    parser.add_argument('--revision', required=True)
    parser.add_argument('--route', required=True)
    parser.add_argument('--target', action='append', default=[])
    parser.add_argument('--result', choices=RESULTS, required=True)
    args = parser.parse_args()
    record(args.root, args.revision, args.route, args.target, args.result)
