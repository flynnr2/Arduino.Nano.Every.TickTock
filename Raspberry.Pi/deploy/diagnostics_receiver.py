#!/usr/bin/env python3
"""Receive bounded diagnostic evidence over one read-only SSH stream.

The Pi helper must already be installed through the normal Git deployment path.
This process never uploads code or invokes sudo. Evidence belongs in an explicit,
private directory outside the checkout; wall time is descriptive, not ordering.
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid

REMOTE_HELPER = '/usr/local/lib/pendulum-diagnostics/reboot_health.py'
STREAMS = {'health', 'incident', 'kernel', 'journal'}
MAX_LINE_BYTES = 1024 * 1024
SEEN_LIMIT = 4096
MAX_STREAM_FILES = 128
CHECKPOINT_RECORDS = 64
CHECKPOINT_SECONDS = 1.0


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def absolute(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise argparse.ArgumentTypeError('Use an absolute path')
    return path


def validate_host(host):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_@.:-]*', host):
        raise ValueError('Invalid SSH host/account')
    return host


def validate_ssh_config(value):
    """Accept a trusted config path without reading or recording its contents."""
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError('SSH configuration must be an absolute regular file without a symbolic link')
    metadata = path.stat()
    if metadata.st_uid not in (0, os.getuid()) or metadata.st_mode & 0o022:
        raise ValueError('SSH configuration must belong to this user or root and not be group/world writable')
    if not os.access(path, os.R_OK):
        raise ValueError('SSH configuration must be readable')
    return path


def checkout_for(path):
    return next((p for p in path.resolve().parents if (p / '.git').exists()), None)


def validate_output(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError('Use an absolute, dedicated output directory without a symbolic link')
    resolved = path.resolve()
    if resolved in (Path('/'), Path.home().resolve()):
        raise ValueError('Use a dedicated output directory')
    repository = checkout_for(Path(__file__))
    if (repository and resolved.is_relative_to(repository)) or checkout_for(resolved / '_'):
        raise ValueError('Keep diagnostic evidence outside a source checkout')
    return resolved


def private_directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'Expected a private directory: {path}')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def host_boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        if sys.platform == 'darwin':
            try:
                value = subprocess.run(['/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid'],
                                       capture_output=True, text=True, timeout=2, check=True).stdout.strip()
                if value:
                    return value
            except (OSError, subprocess.SubprocessError):
                pass
    return None


def encode(record):
    return (json.dumps(record, separators=(',', ':'), sort_keys=True, allow_nan=False) + '\n').encode()


class EvidenceStore:
    """Private rotating JSONL plus bounded replay identities and incident context."""

    def __init__(self, output, *, max_file_bytes=4 * 1024 * 1024,
                 max_total_bytes=128 * 1024 * 1024, max_bundles=32):
        self.output = validate_output(output)
        if max_file_bytes < 2 * MAX_LINE_BYTES or max_total_bytes < 4 * max_file_bytes or max_bundles < 1:
            raise ValueError('Limits require files >=2 MiB, total >=4 files, and at least one bundle')
        self.max_file_bytes, self.max_total_bytes, self.max_bundles = max_file_bytes, max_total_bytes, max_bundles
        private_directory(self.output)
        self.lock = None
        self._ready = False
        try:
            fd = os.open(self.output / '.receiver.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            self.lock = os.fdopen(fd, 'a+')
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.close()
            raise ValueError('A diagnostics receiver already owns this output directory') from None
        for name in ('streams', 'bundles'):
            private_directory(self.output / name)
        self.state_path = self.output / 'receiver-state.json'
        state = {}
        if self.state_path.exists():
            if self.state_path.is_symlink() or self.state_path.stat().st_size > 2 * 1024 * 1024:
                raise ValueError('Invalid receiver state file')
            try:
                state = json.loads(self.state_path.read_text())
            except (ValueError, OSError):
                # Evidence remains usable when an interrupted checkpoint is unavailable.
                state = {}
        if not isinstance(state, dict):
            raise ValueError('Invalid receiver state structure')
        self.seen = deque((s for s in state.get('seen', []) if isinstance(s, str)), maxlen=SEEN_LIMIT)
        self.seen_set = set(self.seen)
        self.last_boot = state.get('last_boot')
        self.known_boots = deque(state.get('known_boots', []), maxlen=128)
        self.last_source_id = state.get('last_source_id')
        self.cursors = state.get('cursors', {}) if isinstance(state.get('cursors'), dict) else {}
        files = self.files()
        self.sequence = max([int(p.name.split('-', 1)[0]) for p in files] + [int(state.get('sequence', 0))])
        self.current = {}
        self.bundle = None
        self.recent_health = deque(maxlen=16)
        # Restore a bounded context window after receiver restarts as well.
        health_files = [p for p in files if p.name.endswith('-health.jsonl')][-2:]
        for path in health_files:
            with path.open('rb') as stream:
                for raw in stream:
                    if len(raw) > MAX_LINE_BYTES + 2048:
                        continue
                    try:
                        record = json.loads(raw)
                        if isinstance(record, dict) and record.get('remote', {}).get('stream') == 'health':
                            self.recent_health.append(record)
                    except (ValueError, TypeError, AttributeError):
                        continue
        self.receiver_session = str(uuid.uuid4())
        self.receiver_boot = host_boot_id()
        self._checkpoint_pending = 0
        self._checkpoint_last = time.monotonic()
        self.prune()
        self._ready = True

    def close(self):
        if self.lock is not None:
            try:
                if self._ready:
                    self.checkpoint(force=True, changed=False)
            finally:
                self.lock.close()
                self.lock = None

    def files(self):
        files = []
        for directory in ('streams', 'bundles'):
            root = self.output / directory
            if root.exists():
                for path in root.glob('*.jsonl'):
                    if path.is_symlink() or not path.is_file() or not re.fullmatch(r'\d{12}-[a-z]+\.jsonl', path.name):
                        raise ValueError('Unexpected diagnostic spool entry')
                    files.append(path)
        return sorted(files, key=lambda p: int(p.name.split('-', 1)[0]))

    def new_path(self, directory, kind):
        self.sequence += 1
        return self.output / directory / f'{self.sequence:012d}-{kind}.jsonl'

    def append(self, path, raw):
        created = not path.exists()
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'ab') as stream:
            os.fchmod(fd, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        if created:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def write_stream(self, kind, record):
        raw = encode(record)
        path = self.current.get(kind)
        if path is None or not path.exists() or path.stat().st_size + len(raw) > self.max_file_bytes:
            path = self.current[kind] = self.new_path('streams', kind)
        self.append(path, raw)

    def checkpoint(self, *, force=False, changed=True):
        """Batch replay state; evidence records themselves are already fsynced.

        A crash can replay up to 64 already stored records from remote backfill.
        Orderly shutdown always forces the final state before releasing the lock.
        """
        if changed:
            self._checkpoint_pending += 1
        now = time.monotonic()
        if not force and (not self._checkpoint_pending or
                          (self._checkpoint_pending < CHECKPOINT_RECORDS and
                           now - self._checkpoint_last < CHECKPOINT_SECONDS)):
            return False
        raw = encode({'version': 1, 'sequence': self.sequence, 'last_boot': self.last_boot,
                      'last_source_id': self.last_source_id, 'cursors': self.cursors, 'known_boots': list(self.known_boots), 'seen': list(self.seen)})
        temporary = self.output / '.receiver-state.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_TRUNC | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(fd, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        os.replace(temporary, self.state_path)
        directory = os.open(self.output, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        self._checkpoint_pending = 0
        self._checkpoint_last = now
        return True

    def receipt(self):
        return {'received_at_utc': utc_now(), 'received_monotonic_ns': time.monotonic_ns(),
                'receiver_boot_id': self.receiver_boot, 'receiver_session_id': self.receiver_session}

    def status(self, event, **details):
        self.write_stream('receiver', dict(self.receipt(), stream='receiver', data=dict(event=event, **details)))
        self.prune()
        self.checkpoint()

    def advance_cursor(self, event):
        """Called only after this identity has been stored durably."""
        if event.get('reset_cursor') == 'journal':
            self.cursors.pop('journal', None)
        resume = event.get('resume', {})
        if isinstance(resume, dict) and len(resume) == 1:
            channel, value = next(iter(resume.items()))
            if channel in ('ram_health', 'ram_kernel', 'disk_health', 'disk_kernel', 'journal'):
                if len(json.dumps(value)) <= 1200:
                    self.cursors[channel] = value

    def receive(self, event):
        if not isinstance(event, dict) or event.get('stream') not in STREAMS or not isinstance(event.get('data'), dict):
            raise ValueError('Invalid stream envelope')
        source_id = event.get('source_id')
        boot_id, monotonic = event.get('boot_id'), event.get('monotonic_ns')
        if not isinstance(source_id, str) or not source_id or len(source_id) > 1024:
            raise ValueError('Invalid source identity')
        if boot_id is not None and (not isinstance(boot_id, str) or len(boot_id) > 128):
            raise ValueError('Invalid boot identity')
        if monotonic is not None and (type(monotonic) is not int or monotonic < 0):
            raise ValueError('Invalid monotonic identity')
        identity = hashlib.sha256((event['stream'] + '\0' + source_id).encode()).hexdigest()
        if identity in self.seen_set:
            if event.get('resume'):
                self.advance_cursor(event)
                self.checkpoint()
            return False
        record = dict(self.receipt(), remote=event)
        if len(encode(record)) > MAX_LINE_BYTES + 2048:
            raise ValueError('Stream envelope exceeds record limit')
        self.write_stream(event['stream'], record)
        boot_changed = boot_id is not None and boot_id not in self.known_boots
        incident = event['stream'] == 'incident'
        reasons = (['boot'] if boot_changed else []) + (['incident'] if incident else [])
        for kind in reasons:
            self.bundle = self.new_path('bundles', kind)
            self.append(self.bundle, encode(dict(self.receipt(), stream='bundle', data={
                'reason': 'boot_change' if kind == 'boot' else 'incident', 'previous_boot_id': self.last_boot,
                'boot_id': boot_id, 'trigger_source_id': source_id})))
            # Context is bounded by both record count and file size.
            for context in self.recent_health:
                raw = encode(context)
                if (self.bundle.stat().st_size + len(raw) < self.max_file_bytes // 2
                        and self.bundle.stat().st_size + len(raw) + len(encode(record)) <= self.max_file_bytes):
                    self.append(self.bundle, raw)
            self.append(self.bundle, encode(record))
        if not reasons and self.bundle is not None and self.bundle.exists():
            raw = encode(record)
            if self.bundle.stat().st_size + len(raw) <= self.max_file_bytes:
                self.append(self.bundle, raw)
            else:
                self.bundle = None
        if event['stream'] == 'health':
            self.recent_health.append(record)
        if boot_id is not None:
            if boot_id not in self.known_boots:
                self.known_boots.append(boot_id)
            if event['stream'] == 'health' or self.last_boot is None:
                self.last_boot = boot_id
        self.advance_cursor(event)
        self.last_source_id = source_id
        if len(self.seen) == self.seen.maxlen:
            self.seen_set.discard(self.seen[0])
        self.seen.append(identity)
        self.seen_set.add(identity)
        self.prune()
        self.checkpoint()
        return True

    def prune(self):
        files = self.files()
        stream_files = [p for p in files if p.parent.name == 'streams']
        for path in stream_files[:-MAX_STREAM_FILES]:
            path.unlink()
        bundles = [p for p in files if p.parent.name == 'bundles']
        for path in bundles[:-self.max_bundles]:
            path.unlink()
        files = [p for p in files if p.exists()]
        total = sum(p.stat().st_size for p in files)
        for path in files:
            if total <= self.max_total_bytes:
                break
            size = path.stat().st_size
            path.unlink()
            total -= size


def ssh_command(host, since_token=None, *, ssh_config=None):
    validate_host(host)
    remote = ['/usr/bin/python3', '-I', REMOTE_HELPER, '--stream']
    if since_token:
        remote += ['--since-token', since_token]
    command = ['/usr/bin/ssh']
    if ssh_config is not None:
        command += ['-F', str(validate_ssh_config(ssh_config))]
    return command + ['-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
            host, shlex.join(remote)]


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
    for stream in (process.stdout, process.stderr):
        if stream:
            stream.close()


def error_category(stderr):
    """Classify SSH errors without persisting arbitrary remote stderr contents."""
    lower = stderr.lower()
    for needle, category in ((b'permission denied', 'authentication'), (b'host key verification', 'host_key'),
                             (b'could not resolve', 'name_resolution'), (b'connection refused', 'connection_refused'),
                             (b'no such file', 'helper_missing'), (b'unrecognized arguments', 'helper_incompatible')):
        if needle in lower:
            return category
    return 'transport_or_remote_exit'


def stream_once(store, host, stop, *, idle_timeout=180, ssh_config=None):
    token = json.dumps(store.cursors, separators=(',', ':')) if store.cursors else store.last_source_id
    command = ssh_command(host, token, ssh_config=ssh_config)
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    selector = selectors.DefaultSelector()
    buffer = bytearray()
    stderr = bytearray()
    reason = 'ssh_exit'
    accepted = 0
    last_data = time.monotonic()
    try:
        for stream, kind in ((process.stdout, 'stdout'), (process.stderr, 'stderr')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, kind)
        store.status('ssh_started', host=host, note='Process started; authenticated stream not yet confirmed')
        while selector.get_map() and not stop.is_set():
            store.checkpoint(changed=False)
            if time.monotonic() - last_data >= idle_timeout:
                reason = 'stream_idle_timeout'
                break
            for key, _ in selector.select(timeout=1):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                if key.data == 'stderr':
                    stderr.extend(chunk[:max(0, 8192 - len(stderr))])
                    continue
                last_data = time.monotonic()
                buffer.extend(chunk)
                while b'\n' in buffer:
                    raw, _, remaining = buffer.partition(b'\n')
                    buffer = bytearray(remaining)
                    if len(raw) > MAX_LINE_BYTES:
                        reason = 'oversized_stream_record'
                        raise ValueError(reason)
                    try:
                        accepted += int(store.receive(json.loads(raw)))
                    except (ValueError, TypeError, UnicodeError):
                        store.status('invalid_stream_record', bytes=len(raw))
                if len(buffer) > MAX_LINE_BYTES:
                    reason = 'oversized_stream_record'
                    raise ValueError(reason)
        if stop.is_set():
            reason = 'receiver_stopping'
    except ValueError:
        pass
    finally:
        selector.close()
        stop_process(process)
        store.status('ssh_disconnected', reason=reason, returncode=process.returncode,
                     error_category=error_category(stderr), stderr_bytes_retained=0,
                     partial_record_bytes=len(buffer), accepted_records=accepted)
        store.checkpoint(force=True, changed=False)
    return accepted


def run(store, host, stop, *, once=False, idle_timeout=180, ssh_config=None):
    delay = 1
    store.status('receiver_started', host=host)
    while not stop.is_set():
        try:
            accepted = stream_once(store, host, stop, idle_timeout=idle_timeout, ssh_config=ssh_config)
        except OSError as error:
            store.status('ssh_start_failed', error_type=type(error).__name__, errno=error.errno)
            accepted = 0
        if once or stop.is_set():
            break
        delay = 1 if accepted else min(60, delay * 2)
        store.status('reconnect_wait', seconds=delay)
        stop.wait(delay)
    store.status('receiver_stopped')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='SSH host or account@host for the receiver')
    parser.add_argument('--ssh-config', type=absolute, help='Dedicated SSH configuration; does not change global defaults')
    parser.add_argument('--output-dir', type=absolute, required=True)
    parser.add_argument('--max-file-mib', type=int, default=4)
    parser.add_argument('--max-total-mib', type=int, default=128)
    parser.add_argument('--max-bundles', type=int, default=32)
    parser.add_argument('--idle-timeout', type=int, default=180)
    parser.add_argument('--once', action='store_true', help='Exit after one SSH session; do not reconnect')
    args = parser.parse_args()
    store = None
    try:
        validate_host(args.host)
        if args.ssh_config is not None:
            validate_ssh_config(args.ssh_config)
        if args.idle_timeout < 10:
            raise ValueError('Idle timeout must be at least 10 seconds')
        store = EvidenceStore(args.output_dir, max_file_bytes=args.max_file_mib * 1024 * 1024,
                              max_total_bytes=args.max_total_mib * 1024 * 1024, max_bundles=args.max_bundles)
        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        run(store, args.host, stop, once=args.once, idle_timeout=args.idle_timeout, ssh_config=args.ssh_config)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None
    finally:
        if store:
            store.close()


if __name__ == '__main__':
    main()
