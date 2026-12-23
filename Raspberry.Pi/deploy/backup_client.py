#!/usr/bin/env python3
"""Mac/Linux off-device backup client. Protected evidence is never pruned.

Requires restic, SSH and the Git-installed pendulum-backup-stream helper.
All returned bytes are restored and verified before a successful receipt exists.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import errno
import fcntl
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

SNAPSHOT_BUSY_EXIT = 75
SNAPSHOT_BUSY_BACKOFF_SECONDS = 30
REUSE_INDEX_MAX_BYTES = 16 * 1024**2


def ssh_command(host, helper, *, compression=False, verbose=False):
    """Use the same bounded, non-interactive transport for every fixed helper."""
    return ['ssh', '-T', *(['-v'] if verbose else []), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
            '-o', 'ConnectionAttempts=1', '-o', 'ServerAliveInterval=15',
            '-o', 'ServerAliveCountMax=3', '-o', 'TCPKeepAlive=yes',
            '-o', 'ClearAllForwardings=yes', '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
            '-o', 'Compression=yes' if compression else 'Compression=no', host, 'sudo', '-n', helper]


def capture(host, scopes, incoming, log, *, attempts=3, reuse=None, ssh_compression=True):
    """Retry transport loss or remote snapshot contention with fresh partial files."""
    helper = ('/usr/local/sbin/pendulum-component-backup-stream' if scopes else
              '/usr/local/sbin/pendulum-backup-stream')
    command = ssh_command(host, helper, compression=ssh_compression and not scopes, verbose=True)
    for attempt in range(1, attempts + 1):
        partial = incoming.with_name(incoming.name + f'.attempt-{attempt}.partial')
        try:
            with partial.open('xb') as out:
                log.write(f'Capture attempt {attempt}/{attempts}\n')
                log.flush()
                subprocess.run(command,
                               input=json.dumps({'scopes': scopes}).encode() if scopes else
                                     json.dumps({'version': 1, 'reuse': reuse}).encode() if reuse else b'',
                               stdout=out, stderr=log, check=True)
            partial.replace(incoming)
            return
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 255:
                reason = 'SSH transport failed (255)'
                delay = 2 * attempt
            elif exc.returncode == SNAPSHOT_BUSY_EXIT:
                # A disconnected client's helper may still be unwinding on the Pi.
                reason = 'Pi snapshot already in progress (75)'
                delay = SNAPSHOT_BUSY_BACKOFF_SECONDS * min(attempt, 2)
            else:
                raise
            if attempt == attempts:
                log.write(f'{reason}; retry limit reached.\n')
                log.flush()
                raise
            log.write(f'{reason}; retrying in {delay} seconds.\n')
            log.flush()
        finally:
            partial.unlink(missing_ok=True)
        time.sleep(delay)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class HashReader:
    def __init__(self, stream):
        self.stream = stream
        self.sha256 = hashlib.sha256()
        self.count = 0

    def read(self, size=-1):
        block = self.stream.read(size)
        self.sha256.update(block); self.count += len(block)
        return block


class HashWriter:
    def __init__(self, stream):
        self.stream = stream
        self.sha256 = hashlib.sha256()

    def write(self, block):
        result = self.stream.write(block)
        self.sha256.update(block[:result])
        return result


def atomic_json(path, value, *, indent=2):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(value, indent=indent) + '\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class Progress:
    """Persist phase timings and bounded progress without logging credentials."""
    def __init__(self, destination, events):
        self.path = destination / 'progress.json'
        self.events = events
        self.durations = {}
        self.lock = threading.Lock()

    def record(self, **values):
        value = dict(utc=datetime.now(timezone.utc).isoformat(), **values)
        with self.lock:
            try:
                atomic_json(self.path, value)
                with self.events.open('a') as stream:
                    stream.write(json.dumps(value) + '\n')
            except OSError as error:
                print('Progress file unavailable: ' + type(error).__name__, file=sys.stderr, flush=True)
            print(json.dumps(value), file=sys.stderr, flush=True)

    @contextmanager
    def phase(self, name, byte_count=None):
        start = time.monotonic()
        stop = threading.Event()
        self.record(phase=name, state='running', elapsed_seconds=0)
        def monitor():
            while not stop.wait(15):
                elapsed = time.monotonic() - start
                details = {}
                if byte_count is not None:
                    count = byte_count()
                    details = dict(bytes=count, bytes_per_second=round(count / elapsed))
                self.record(phase=name, state='running', elapsed_seconds=round(elapsed, 3), **details)
        worker = threading.Thread(target=monitor, daemon=True)
        worker.start()
        state = 'complete'
        try:
            yield
        except BaseException:
            state = 'failed'
            raise
        finally:
            stop.set(); worker.join()
            elapsed = round(time.monotonic() - start, 3)
            self.durations[name] = elapsed
            self.record(phase=name, state=state, elapsed_seconds=elapsed)


def private_directory(path):
    if path.is_symlink():
        raise ValueError('Backup cache directory must not be a symbolic link')
    path.mkdir(mode=0o700, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError('Backup cache must be owner-only')


class ClosedCache:
    """Disposable, hash-checked evidence cache; stored snapshots never depend on it."""
    def __init__(self, destination, host):
        self.root = destination / 'closed-recording-cache'
        private_directory(self.root)
        self.root = self.root / hashlib.sha256(host.encode()).hexdigest()
        private_directory(self.root)
        self.objects = self.root / 'objects'
        private_directory(self.objects)
        self.index = self.root / 'index.json'
        self.capabilities = self.root / 'capabilities.json'

    def has_application_inventory(self):
        try:
            if (self.capabilities.is_symlink() or not stat.S_ISREG(self.capabilities.stat().st_mode)
                    or self.capabilities.stat().st_size > 1024):
                return False
            return json.loads(self.capabilities.read_text()) == {'application_files': 1}
        except (OSError, ValueError):
            return False

    def object(self, sha256):
        if not isinstance(sha256, str) or not re.fullmatch('[a-f0-9]{64}', sha256):
            raise ValueError('Invalid cached recording digest')
        path = self.objects / sha256
        if path.is_symlink() or (path.exists() and not stat.S_ISREG(path.stat().st_mode)):
            raise ValueError('Cached recording must be a regular file without symbolic links')
        return path

    def available(self):
        if not self.index.exists():
            return {}
        if (self.index.is_symlink() or not stat.S_ISREG(self.index.stat().st_mode)
                or self.index.stat().st_size > REUSE_INDEX_MAX_BYTES):
            raise ValueError('Invalid recording cache index')
        index = json.loads(self.index.read_text())
        if not isinstance(index, dict) or len(index) > 100000:
            raise ValueError('Invalid recording cache inventory')
        available = {}
        for name, item in index.items():
            # Every path is checked even though objects are addressed only by hash.
            validate_relative_name(name)
            if (not isinstance(item, dict) or type(item.get('bytes')) is not int or item['bytes'] < 0):
                raise ValueError('Invalid cached recording size')
            path = self.object(item.get('sha256'))
            if path.is_file() and path.stat().st_size == item['bytes'] and digest(path) == item['sha256']:
                available[name] = dict(bytes=item['bytes'], sha256=item['sha256'])
        return bounded_cache_index(available)

    def update(self, tree):
        manifest = json.loads((tree / 'BACKUP-MANIFEST.json').read_text())
        baseline = json.loads(member(tree, 'BACKUP-BASELINE.json').read_text())
        candidates = {entry['path']: dict(bytes=entry['bytes'], sha256=entry['sha256'])
                      for entry in manifest['entries'] if reusable_entry(entry, baseline)}
        index = bounded_cache_index(candidates)
        for entry in manifest['entries']:
            if entry['path'] not in index:
                continue
            source = member(tree, entry['path'])
            target = self.object(entry['sha256'])
            if not target.exists() or target.stat().st_size != entry['bytes'] or digest(target) != entry['sha256']:
                with tempfile.NamedTemporaryFile(dir=self.objects, delete=False) as temp:
                    temporary = Path(temp.name)
                    try:
                        with source.open('rb') as stream:
                            reader = HashReader(stream)
                            shutil.copyfileobj(reader, temp, 1024 * 1024)
                        temp.flush()
                        if reader.count != entry['bytes'] or reader.sha256.hexdigest() != entry['sha256']:
                            raise ValueError('Verified recording changed during cache update')
                        temporary.replace(target)
                    finally:
                        temporary.unlink(missing_ok=True)
        # Match the wire representation that bounded_cache_index budgets.
        atomic_json(self.index, index, indent=None)
        atomic_json(self.capabilities, {'application_files': 1})
        # This directory contains disposable derived copies only. Every saved
        # restic snapshot is already standalone and never references the cache.
        keep = {item['sha256'] for item in index.values()}
        for path in self.objects.iterdir():
            if re.fullmatch('[a-f0-9]{64}', path.name) and path.name not in keep:
                if path.is_symlink() or path.is_file():
                    path.unlink()


def bounded_cache_index(entries):
    result = {}; size = 1024  # Reserve the wire envelope and separators.
    for name, item in entries.items():
        cost = len(json.dumps({name: item}).encode()) + 2
        if len(result) == 100000 or size + cost > REUSE_INDEX_MAX_BYTES:
            break
        result[name] = item; size += cost
    return result


def validate_relative_name(name):
    if (not isinstance(name, str) or not name or '\0' in name or len(name) > 4096
            or Path(name).is_absolute() or '..' in Path(name).parts or Path(name).as_posix() != name
            or name == '.'):
        raise ValueError('Unsafe backup-relative path')


def application_entry(entry, baseline):
    """Only fixed managed application bytes; data roots and links remain separate."""
    if entry['kind'] == 'symlink':
        return False
    validate_relative_name(entry['path'])
    path = Path('/') / entry['path']
    root = Path(baseline.get('managed_application_root', '/opt/pendulum'))
    if not root.is_absolute() or '..' in root.parts or root == Path('/'):
        raise ValueError('Invalid managed application root')
    excluded = [Path(baseline[key]) for key in ('data_root', 'archive_root')]
    return (path != root / 'install.lock' and path.is_relative_to(root)
            and not any(path.is_relative_to(folder) for folder in excluded))


def reusable_entry(entry, baseline):
    # Old verified archives predate the application-file kind. The Pi always
    # re-hashes its current approved source before accepting any candidate hint.
    return entry['kind'] == 'early-immutable-recording' or application_entry(entry, baseline)


def link_or_copy_cached(source, target, expected, stats=None):
    """Create an isolated name for immutable cache bytes; semantic hashing follows."""
    try:
        os.link(source, target, follow_symlinks=False)
    except (NotImplementedError, OSError) as error:
        if isinstance(error, OSError) and error.errno not in {
                errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK,
                errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise
        with source.open('rb') as src, target.open('xb') as dst:
            reader = HashReader(src)
            shutil.copyfileobj(reader, dst, 1024 * 1024)
        if reader.count != expected['bytes'] or reader.sha256.hexdigest() != expected['sha256']:
            raise ValueError('Cached evidence differs from captured source')
        operation = 'copied_files'
    else:
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected['bytes']:
            raise ValueError('Cached evidence is not the captured regular file')
        operation = 'hardlinked_files'
    if stats is not None:
        stats[operation] = stats.get(operation, 0) + 1


def materialize_reuse(tree, cache, requested, stats=None):
    """Expand a transport delta into a full v1 restore before semantic verification."""
    marker = tree / 'COMPONENT-BACKUP.json'
    if marker.exists() or marker.is_symlink():
        return False  # Let verify enforce full/component intent.
    manifest_path = member(tree, 'BACKUP-MANIFEST.json')
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('version') != 2:
        return False
    reuse_path = member(tree, 'BACKUP-REUSE.json')
    reuse = json.loads(reuse_path.read_text())
    if (reuse.get('version') != 1 or not isinstance(reuse.get('entries'), list) or not reuse['entries']):
        raise ValueError('Invalid recording reuse inventory')
    entries = {entry['path']: entry for entry in manifest['entries']}
    baseline = json.loads(member(tree, 'BACKUP-BASELINE.json').read_text())
    if len(entries) != len(manifest['entries']) or 'BACKUP-REUSE.json' not in entries:
        raise ValueError('Invalid incremental backup manifest')
    seen = set()
    for item in reuse['entries']:
        name = item['path']
        expected = dict(bytes=item['bytes'], sha256=item['sha256'])
        entry = entries.get(name, {})
        if (name in seen or requested.get(name) != expected or
                not (entry.get('kind') == 'early-immutable-recording' or
                     (entry.get('kind') == 'application-file' and application_entry(entry, baseline))) or
                any(entry.get(key) != value for key, value in expected.items())):
            raise ValueError('Reused recording differs from requested or captured inventory')
        seen.add(name)
        target = member(tree, name)
        if target.exists() or target.is_symlink():
            raise ValueError('Reused recording already has a transport payload')
        source = cache.object(item['sha256'])
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        link_or_copy_cached(source, target, item, stats)
    manifest['version'] = 1
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    return True


def seed_cache(cache, restic, receipt_path, work):
    """Bootstrap from an existing verified encrypted snapshot, never source files."""
    if (receipt_path.is_symlink() or not stat.S_ISREG(receipt_path.stat().st_mode)
            or receipt_path.stat().st_size > 65536):
        raise ValueError('Invalid cache seed receipt')
    receipt = json.loads(receipt_path.read_text())
    snapshot = receipt.get('snapshot_id')
    if (receipt.get('state') != 'verified' or not isinstance(snapshot, str)
            or not re.fullmatch('[a-f0-9]{8,64}', snapshot)):
        raise ValueError('Invalid cache seed snapshot')
    with tempfile.TemporaryDirectory(prefix='cache-seed-', dir=work) as directory:
        directory = Path(directory)
        archive = directory / 'snapshot.tar'
        with archive.open('xb') as stream:
            subprocess.run(restic + ['dump', snapshot, 'snapshot.tar'], check=True, stdout=stream)
        tree = directory / 'restore'
        extract(archive, tree)
        result = verify(tree, expected_scopes=[])
        if result['manifest_sha256'] != receipt.get('manifest_sha256'):
            raise ValueError('Cache seed manifest differs from verified receipt')
        cache.update(tree)


def capture_metrics(log):
    """OpenSSH wire accounting for the successful connection, including framing."""
    text = log.read_text(errors='replace')
    final_attempt = text.rsplit('Capture attempt ', 1)[-1]
    counts = re.findall(r'Transferred: sent (\d+), received (\d+) bytes', final_attempt)
    result = dict(capture_attempts=len(re.findall(r'^Capture attempt \d+/\d+', text, re.MULTILINE)))
    negotiated = re.findall(r'kex: server->client .*compression: (\S+)', final_attempt)
    if negotiated:
        result['ssh_receive_compression'] = negotiated[-1]
    if counts:
        sent, received = counts[-1]
        result.update(ssh_wire_sent_bytes=int(sent), ssh_wire_received_bytes=int(received),
                      ssh_wire_metric_scope='successful_capture_connection')
    return result


def pack_full(tree, output, headers=None, expected_manifest_sha256=None):
    """Write a portable full archive, retaining source ownership and mode metadata."""
    manifest_bytes = member(tree, 'BACKUP-MANIFEST.json').read_bytes()
    if expected_manifest_sha256 is not None and hashlib.sha256(manifest_bytes).hexdigest() != expected_manifest_sha256:
        raise ValueError('Verified manifest changed before packing portable archive')
    manifest = json.loads(manifest_bytes)
    with output.open('xb') as raw:
        writer = HashWriter(raw)
        with tarfile.open(fileobj=writer, mode='w|', bufsize=1024 * 1024, copybufsize=1024 * 1024) as tar:
            for entry in manifest['entries']:
                metadata = (headers or {}).get(entry['path'], entry)
                info = tarfile.TarInfo(entry['path'])
                info.mode = metadata.get('mode', 0o600)
                info.uid = metadata.get('uid', 0); info.gid = metadata.get('gid', 0)
                info.mtime = metadata.get('mtime', 0)
                if entry['kind'] == 'symlink':
                    info.type = tarfile.SYMTYPE; info.linkname = entry['target']; tar.addfile(info)
                else:
                    info.size = entry['bytes']
                    with member(tree, entry['path']).open('rb') as source:
                        reader = HashReader(source)
                        tar.addfile(info, reader)
                        if reader.count != entry['bytes'] or reader.sha256.hexdigest() != entry['sha256']:
                            raise ValueError('Verified recording changed while packing portable archive')
            info = tarfile.TarInfo('BACKUP-MANIFEST.json'); info.size = len(manifest_bytes); info.mode = 0o600
            tar.addfile(info, io.BytesIO(manifest_bytes))
    return writer.sha256.hexdigest()


def readback_digest(command, counter):
    """Hash authenticated decrypted bytes without another plaintext tar or restore."""
    sha256 = hashlib.sha256()
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            for block in iter(lambda: process.stdout.read(1024 * 1024), b''):
                sha256.update(block); counter[0] += len(block)
            if process.wait():
                raise subprocess.CalledProcessError(process.returncode, command)
        except BaseException:
            process.terminate(); process.wait()
            raise
    return sha256.hexdigest()


def member(target, relative, *, allow_leaf_link=False):
    rel=Path(relative)
    if not rel.parts or rel.is_absolute() or '..' in rel.parts:
        raise ValueError('Unsafe backup-relative path')
    path=target/rel
    current=target
    for i,part in enumerate(rel.parts):
        current=current/part
        if current.is_symlink() and not (allow_leaf_link and i==len(rel.parts)-1):
            raise ValueError('Backup path traverses a symbolic link')
    return path


def source_root(target, name):
    path=Path(name)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Invalid source root in backup baseline')
    return member(target,str(path).lstrip('/'))


def extract(archive, target, headers=None):
    """Restore into a new isolated directory without following archive links."""
    target.mkdir(mode=0o700)
    links, seen = [], set()
    with archive.open('rb') as raw:
        reader = HashReader(raw)
        with tarfile.open(fileobj=reader, mode='r|', bufsize=1024 * 1024) as tar:
            for item in tar:
                rel = Path(item.name)
                if rel.is_absolute() or '..' in rel.parts or item.name in seen:
                    raise ValueError('Unsafe or duplicate archive member')
                seen.add(item.name)
                if headers is not None:
                    headers[item.name] = dict(mode=item.mode, uid=item.uid, gid=item.gid, mtime=item.mtime)
                path = target / rel
                if item.issym():
                    links.append((path, item.linkname))
                    continue
                if not item.isfile():
                    raise ValueError('Only regular files and symbolic links are allowed')
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with tar.extractfile(item) as source, path.open('xb') as dest:
                    shutil.copyfileobj(source, dest, 1024 * 1024)
                path.chmod(0o600)
        for block in iter(lambda: reader.read(1024 * 1024), b''):
            pass
        archive_digest = reader.sha256.hexdigest()
        for path, link in links:
            if any(p.is_symlink() for p in path.parents if p != target.parent):
                raise ValueError('Archive link would traverse another symbolic link')
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.exists() or path.is_symlink():
                raise ValueError('Symbolic link conflicts with restored content')
            path.symlink_to(link)
    return archive_digest


def component_engine():
    """Load a fixed sibling even when invoked with Python isolated mode (-I)."""
    name = '_pendulum_component_backup'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('component_backup.py'))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def verify_journal_cursor(path, offset, *, frontier=0):
    """Check durable line endings and read compressed journals through their trailer."""
    if type(offset) is not int or offset < 0:
        raise ValueError('Invalid analysis replay cursor')
    boundaries = dict.fromkeys({offset, frontier} - {0})
    if path.suffix == '.gz':
        length = 0
        with gzip.open(path, 'rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                end = length + len(block)
                for position in boundaries:
                    if length < position <= end:
                        boundaries[position] = block[position - length - 1:position - length]
                length = end
    else:
        length = path.stat().st_size
        with path.open('rb') as stream:
            for position in boundaries:
                if position <= length:
                    stream.seek(position - 1)
                    boundaries[position] = stream.read(1)
    if offset > length:
        raise ValueError('Replay cursor exceeds protected journal prefix')
    if frontier > length:
        raise ValueError('Recorded durable frontier exceeds protected journal prefix')
    if any(boundary != b'\n' for boundary in boundaries.values()):
        raise ValueError('Replay cursor or frontier is not a complete journal line boundary')
    return length


ANALYSIS_JOURNAL = 'ANALYSIS.jsonl'
NANO_FILES = {'RAW.jsonl', 'PCPS.CSV', 'PCSW.CSV', 'PI.CSV', 'SUMMARY.CSV', 'STS.CSV'}


def journal_family(recording):
    files = recording.get('files', {})
    committed = recording.get('committed_bytes', {})
    if (recording.get('analysis_input_version') is not None or
            ANALYSIS_JOURNAL in files or ANALYSIS_JOURNAL in committed):
        return ANALYSIS_JOURNAL
    # Historical model cursors explicitly name RAW in the recording inventory.
    if recording.get('format_version') == 2 and 'RAW.jsonl' in files:
        return 'RAW.jsonl'
    return None


def archive_package_files(target, directory, listed, rel, kind):
    proof_path = directory / 'archive.json'
    relative = proof_path.relative_to(target)
    if relative.as_posix() not in listed:
        raise ValueError(kind.capitalize() + ' archive has no preserved package manifest: ' + rel)
    proof = json.loads(member(target, relative).read_text())
    files = proof.get('files') if isinstance(proof, dict) else None
    if (not isinstance(files, dict) or proof.get('format_version') != 2
            or proof.get('kind') != kind or proof.get('id') != rel):
        raise ValueError('Invalid ' + kind + ' archive package manifest: ' + rel)
    return files


def verify_archive_member(target, directory, listed, rel, name, record, *, optional=False):
    if (not isinstance(record, dict) or type(record.get('bytes')) is not int or record['bytes'] < 0
            or not isinstance(record.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', record['sha256'])):
        raise ValueError('Invalid archive member declaration: ' + rel)
    path = directory / name
    item = listed.get(path.relative_to(target).as_posix())
    if item is None and optional and not (path.exists() or path.is_symlink()):
        return
    if item is None or item['bytes'] != record['bytes'] or item['sha256'] != record['sha256']:
        raise ValueError('Archive member differs from its package manifest: ' + rel)


def verify_nano_package(target, directory, listed, rel):
    files = archive_package_files(target, directory, listed, rel, 'nano')
    allowed = NANO_FILES | {name + '.gz' for name in NANO_FILES} | {'manifest.json'}
    logical = {name.removesuffix('.gz') for name in files}
    if ('manifest.json' not in files or not files.keys() <= allowed or len(logical) != len(files)
            or {path.name for path in directory.iterdir()} != set(files) | {'archive.json'}):
        raise ValueError('Invalid Nano archive package members: ' + rel)
    for name, record in files.items():
        verify_archive_member(target, directory, listed, rel, name, record)


def verify_replay_package(target, directory, listed, rel, payload):
    files = archive_package_files(target, directory, listed, rel, 'replay')
    if len(files) != 1:
        raise ValueError('Invalid replay archive package manifest: ' + rel)
    name, record = next(iter(files.items()))
    if name not in (ANALYSIS_JOURNAL, ANALYSIS_JOURNAL + '.gz'):
        raise ValueError('Invalid replay archive member declaration: ' + rel)
    actual = {path.name for path in directory.iterdir()} - {'archive.json'}
    if actual != ({payload.name} if payload is not None else set()) or (payload is not None and payload.name != name):
        raise ValueError('Replay archive member differs from its package manifest: ' + rel)
    verify_archive_member(target, directory, listed, rel, name, record, optional=payload is None)


def verify_replay_cursor(target, roots, listed, recordings, rel, offset, retired_offset=None, *, pending=False):
    if not isinstance(rel, str) or type(offset) is not int or offset < 0:
        raise ValueError('Invalid analysis replay cursor')
    part = Path(rel)
    if not part.parts or part.is_absolute() or '..' in part.parts or part.as_posix() != rel:
        raise ValueError('Invalid analysis replay cursor')
    families = [journal_family(recording) for recording in recordings]
    if len(set(families) - {None}) > 1:
        raise ValueError('Conflicting preserved journal declarations')
    legacy = bool(families) and all(family == 'RAW.jsonl' for family in families)
    family = 'RAW.jsonl' if legacy else ANALYSIS_JOURNAL
    split_archive = roots[1] / '.replay' / part
    if legacy:
        directories = [] if pending else [root / part for root in roots]
    else:
        directories = [split_archive] if pending else [split_archive, roots[0] / part]
    candidates = [directory / name for directory in directories for name in (family, family + '.gz')]
    available = next((member(target, path.relative_to(target)) for path in candidates
                      if path.relative_to(target).as_posix() in listed), None)
    frontier = 0
    fully_consumed = bool(recordings) and offset > 0
    for recording in recordings:
        committed = recording.get('committed_bytes', {}).get(family)
        declared = recording.get('files', {}).get(family, {}).get('bytes')
        for length, label in ((committed, 'recorded durable frontier'),
                              (declared, 'declared journal length')):
            if length is not None:
                if type(length) is not int or length < 0:
                    raise ValueError('Invalid ' + label)
                if offset > length:
                    raise ValueError('Replay cursor exceeds ' + label)
        if not legacy and committed is not None:
            frontier = max(frontier, committed)
        fully_consumed = (fully_consumed and recording.get('analysis_input_version') == 1
                          and bool(recording.get('closed_utc')) and offset == committed == declared)

    archived_manifest = (roots[1] / part / 'manifest.json').relative_to(target).as_posix()
    if pending:
        if available is None or not fully_consumed or archived_manifest not in listed:
            raise ValueError('Retirement candidate has no complete split archive: ' + rel)
    if available is not None:
        split = available.parent == split_archive
        if split:
            verify_replay_package(target, split_archive, listed, rel, available)
        length = verify_journal_cursor(available, offset, frontier=frontier)
        if pending and length != offset:
            raise ValueError('Retirement candidate journal length differs from its frontier: ' + rel)
        return legacy, False, split
    if (type(retired_offset) is int and retired_offset == offset and fully_consumed
            and archived_manifest in listed):
        verify_replay_package(target, split_archive, listed, rel, None)
        return False, True, False
    raise ValueError('Replay cursor has no preserved journal: ' + rel)


def verify_full_inventory(target):
    """Verify an extracted full backup's inventory and file bytes."""
    manifest_path = member(target, 'BACKUP-MANIFEST.json')
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get('version') != 1:
        raise ValueError('Unsupported backup manifest')
    files = size = 0
    listed_paths = set()
    for item in manifest['entries']:
        rel = Path(item['path'])
        if (not rel.parts or rel.is_absolute() or '..' in rel.parts or
                rel.as_posix() != item['path'] or item['path'] in listed_paths or
                item['path'] == 'BACKUP-MANIFEST.json'):
            raise ValueError('Unsafe or duplicate manifest path')
        listed_paths.add(item['path'])
        path = member(target, rel, allow_leaf_link=item['kind']=='symlink')
        if item['kind'] == 'symlink':
            if not path.is_symlink() or os.readlink(path) != item['target']:
                raise ValueError('Restored symbolic link differs')
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size != item['bytes'] or digest(path) != item['sha256']:
            raise ValueError('Restored bytes differ: ' + item['path'])
        files += 1
        size += item['bytes']
    actual_paths = {path.relative_to(target).as_posix() for path in target.rglob('*')
                    if path.is_file() or path.is_symlink()}
    if actual_paths != listed_paths | {'BACKUP-MANIFEST.json'}:
        raise ValueError('Restored file inventory differs from manifest')
    return manifest, manifest_bytes, files, size


def verify(target, expected_scopes=None):
    """Verify either explicit format; [] means the caller requires a full backup."""
    marker = target / 'COMPONENT-BACKUP.json'
    if marker.exists() or marker.is_symlink():
        if expected_scopes == []:
            raise ValueError('Component archive cannot satisfy a full backup request')
        return component_engine().verify_restored(target, expected_scopes=expected_scopes)
    if expected_scopes:
        raise ValueError('Component backup request requires a component archive')
    manifest, manifest_bytes, files, size = verify_full_inventory(target)
    baseline = json.loads(member(target, 'BACKUP-BASELINE.json').read_text())
    data = source_root(target,baseline['data_root'])
    archive = source_root(target,baseline['archive_root'])
    listed={e['path']:e for e in manifest['entries'] if e['kind']!='symlink'}
    roots = (data, archive)
    for directory in archive.glob('*/segment-*'):
        rel = directory.relative_to(archive).as_posix()
        verify_nano_package(target, directory, listed, rel)
    recordings_by_path = {}
    for root in dict.fromkeys(roots):
        for path in root.glob('*/segment-*/manifest.json'):
            relative = path.relative_to(target)
            if relative.as_posix() in listed:
                rel = path.parent.relative_to(root).as_posix()
                recording = json.loads(member(target, relative).read_text())
                recordings_by_path.setdefault(rel, []).append(recording)
    databases = []
    checked_paths = set()
    replay_retirement_token = None
    offsets = legacy_offsets = retired_offsets = split_packages = 0
    for path in data.rglob('*.sqlite3'):
        if path.is_symlink():
            raise ValueError('Restored database must not be a symbolic link')
        with sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True) as db:
            if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('Restored database failed integrity check')
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            retired = {}
            pending = {}
            if path == data / 'observatory-history.sqlite3':
                if 'analysis_retired' in tables:
                    retired = dict(db.execute('SELECT path,offset FROM analysis_retired'))
                if 'analysis_retirement_pending' in tables:
                    pending = dict(db.execute('SELECT path,offset FROM analysis_retirement_pending'))
                if pending:
                    if 'analysis_retirement_batch' not in tables:
                        raise ValueError('Retirement batch token is missing')
                    batch = db.execute('SELECT id,token FROM analysis_retirement_batch').fetchall()
                    if (len(batch) != 1 or batch[0][0] != 1 or not isinstance(batch[0][1], str)
                            or not re.fullmatch(r'[0-9a-f]{32}', batch[0][1])):
                        raise ValueError('Invalid retirement batch token')
                    replay_retirement_token = batch[0][1]
            if (retired or pending) and ('analysis_state' not in tables or not db.execute(
                    'SELECT 1 FROM analysis_state WHERE id=1').fetchone()):
                raise ValueError('Saved analysis state is missing for replay retirement')
            if 'analysis_offsets' in tables:
                for rel, offset in db.execute('SELECT path,offset FROM analysis_offsets'):
                    is_pending = rel in pending
                    if is_pending:
                        pending_offset = pending.pop(rel)
                        if type(pending_offset) is not int or pending_offset != offset or rel in retired:
                            raise ValueError('Retirement candidate differs from saved analysis progress')
                    legacy, expired, split = verify_replay_cursor(
                        target, roots, listed, recordings_by_path.get(rel, ()), rel, offset,
                        retired.get(rel), pending=is_pending)
                    checked_paths.add(rel)
                    offsets += 1
                    legacy_offsets += int(legacy)
                    retired_offsets += int(expired)
                    split_packages += int(split)
            if pending:
                raise ValueError('Retirement candidate has no saved analysis progress')
            databases.append(path.relative_to(target).as_posix())
    # A journal with no saved cursor still needs its committed input for replay.
    for rel in recordings_by_path.keys() - checked_paths:
        recordings = recordings_by_path[rel]
        if any(recording.get('committed_bytes', {}).get(ANALYSIS_JOURNAL, 0) != 0
               for recording in recordings):
            _, _, split = verify_replay_cursor(target, roots, listed, recordings, rel, 0)
            split_packages += int(split)
    # Decode representative original enriched rows; no joins or enrichment rerun.
    samples = []
    for family in ('PCSW.CSV', 'PCPS.CSV'):
        paths = sorted({member(target,e) for e in listed if Path(e).name in (family,family+'.gz')
                        and any((target/e).is_relative_to(root) for root in (data,archive))})
        if not paths:
            raise ValueError('Backup lacks ' + family)
        selected = {0, len(paths)//2, len(paths)-1}
        for i in sorted(selected):
            path = paths[i]
            opener = gzip.open if path.suffix == '.gz' else open
            with opener(path, 'rt', newline='') as stream:
                reader = csv.DictReader(stream)
                if not {'temperature_C','humidity_pct','pressure_hPa'}.issubset(reader.fieldnames or []):
                    raise ValueError('Missing original enrichment columns: ' + str(path))
                rows = 0
                for row in reader:
                    if None in row or any(v is None for v in row.values()):
                        raise ValueError('Malformed enriched CSV row')
                    rows += 1
                    if rows >= 1000:
                        break
            samples.append({'path':str(path.relative_to(target)), 'rows_decoded':rows})
    if not any(s['rows_decoded'] for s in samples):
        raise ValueError('No enriched measurements could be decoded')
    result = dict(verified_files=files, verified_bytes=size, manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                databases=databases, analysis_offsets_verified=offsets,
                legacy_raw_offsets_verified=legacy_offsets, analysis_retired_offsets_verified=retired_offsets,
                split_replay_packages_verified=split_packages,
                enriched_samples=samples, hostname=baseline.get('hostname') or baseline.get('uname',{}).get('stdout','').split()[1],
                snapshot_boundary_utc=baseline.get('snapshot_boundary_utc',manifest['started_utc']),
                recovery_check='hashes+sqlite+enriched-records+analysis-offsets')
    if replay_retirement_token is not None:
        result['replay_retirement_token'] = replay_retirement_token
    result['pi_phase_seconds'] = baseline.get('phase_seconds', {})
    result['reused_closed_bytes'] = baseline.get('reused_closed_bytes', 0)
    result['reused_closed_files'] = baseline.get('reused_closed_files', 0)
    for field in ('reused_application_files', 'reused_application_bytes', 'reused_files', 'reused_bytes'):
        result[field] = baseline.get(field, 0)
    coverage = component_engine().coverage_from_full(target, manifest, baseline)
    if coverage:
        result['component_coverage'] = coverage
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='SSH host/account; uses existing SSH authentication')
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--password-file', type=Path)
    parser.add_argument('--gold', action='store_true', help='Incremental gold recording backup to an encrypted destination')
    parser.add_argument('--scopes', help='Opt in to comma-separated registered component scopes')
    parser.add_argument('--archive', type=Path, help='Adopt and verify an already captured snapshot tar')
    parser.add_argument('--no-reuse', action='store_true', help='Capture all bytes; rebuild the disposable closed-recording cache')
    parser.add_argument('--no-ssh-compression', action='store_true', help='Disable full-capture SSH compression for comparison or CPU-limited links')
    parser.add_argument('--verify-restored', type=Path, help='Only verify an isolated restored tree')
    parser.add_argument('--publish-receipt', action='store_true', help='Record verified result on the Pi through the fixed installed helper')
    args = parser.parse_args()
    if args.gold:
        if args.password_file or args.scopes or args.archive or args.no_reuse or args.verify_restored or args.publish_receipt:
            parser.error('--gold uses a direct encrypted destination and its own local receipts')
    elif args.password_file is None:
        parser.error('--password-file is required for full and component backups')
    scopes = None
    if args.scopes is not None:
        try:
            scopes = component_engine().normalize_scopes(args.scopes.split(','))
        except (ValueError, TypeError) as exc:
            parser.error(str(exc))
    expected_scopes = scopes if scopes is not None else []
    os.umask(0o077)
    if args.verify_restored:
        print(json.dumps(verify(args.verify_restored.resolve(), expected_scopes=expected_scopes), indent=2))
        return
    if args.host.startswith('-') or any(c.isspace() for c in args.host):
        parser.error('Invalid SSH host')
    dest = args.destination.expanduser().resolve()
    if args.gold:
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = Path(__file__).with_name('gold_backup_client.py')
        spec = importlib.util.spec_from_file_location('pendulum_gold_backup_client', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        command = ssh_command(args.host, '/usr/local/sbin/pendulum-gold-backup')
        command[-1:-1] = ['-u', 'pendulum']
        def interrupt(signum, frame):
            raise KeyboardInterrupt

        previous = signal.signal(signal.SIGTERM, interrupt)
        try:
            print(json.dumps(module.backup(command, dest), indent=2))
        except KeyboardInterrupt:
            parser.exit(130, 'Gold backup interrupted.\n')
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.exit(1, f'Gold backup failed: {error}\n')
        finally:
            signal.signal(signal.SIGTERM, previous)
        return
    password = args.password_file.expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest.chmod(0o700)
    with (dest/'client.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not password.exists():
            password.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            fd = os.open(password,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as f: f.write(secrets.token_urlsafe(48)+'\n')
        if password.is_symlink() or password.stat().st_mode & 0o077:
            raise ValueError('Repository password must be an owner-only regular file')
        restic = ['restic','--repo',str(dest/'repository'),'--password-file',str(password)]
        if not (dest/'repository'/'config').exists():
            subprocess.run(restic+['init'],check=True,capture_output=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        label = 'component-' + '-'.join(sorted(scopes)) if scopes else ''
        report_stamp = stamp + ('-' + label if label else '')
        archive_name = 'component-snapshot.tar' if scopes else 'snapshot.tar'
        reports = dest/'reports'; reports.mkdir(exist_ok=True,mode=0o700)
        progress = Progress(dest, reports / (report_stamp + '.events.jsonl'))
        with tempfile.TemporaryDirectory(prefix='verification-',dir=dest) as work:
            work=Path(work)
            warnings = []
            cache = None
            if not scopes:
                try:
                    cache = ClosedCache(dest, args.host)
                except (OSError, ValueError) as error:
                    warnings.append('cache_unavailable:' + type(error).__name__)
                    progress.record(phase='cache_inventory', state='fallback_full', reason=type(error).__name__)
            reuse = {}
            if cache is not None and not args.no_reuse:
                if (not cache.index.exists() or not cache.has_application_inventory()) and (dest/'last-verification.json').exists():
                    try:
                        with progress.phase('cache_seed'):
                            seed_cache(cache, restic, dest/'last-verification.json', work)
                    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
                        progress.record(phase='cache_seed', state='fallback_full', reason=type(error).__name__)
                with progress.phase('cache_inventory'):
                    try:
                        reuse = cache.available()
                    except (OSError, ValueError) as error:
                        # A derived cache is optional. Corruption forces a full transfer.
                        progress.record(phase='cache_inventory', state='fallback_full', reason=type(error).__name__)
            incoming = args.archive.resolve() if args.archive else work/archive_name
            metrics = {}
            if not args.archive:
                capture_log = reports/(report_stamp+'.capture.log')
                with capture_log.open('x') as err:
                    def received_bytes():
                        try:
                            return sum(path.stat().st_size for path in work.glob(archive_name + '.attempt-*.partial'))
                        except FileNotFoundError:
                            return 0
                    with progress.phase('capture', received_bytes):
                        capture(args.host, scopes, incoming, err, reuse=reuse,
                                ssh_compression=not args.no_ssh_compression)
                metrics = capture_metrics(capture_log)
            transport_bytes = incoming.stat().st_size
            tree = work / 'first-restore'
            materialization = {}
            with progress.phase('restore_and_materialize'):
                headers = {}
                captured_digest = extract(incoming, tree, headers=headers)
                expanded = materialize_reuse(tree, cache, reuse, stats=materialization) if cache else False
            with progress.phase('semantic_verification'):
                result=verify(tree, expected_scopes=expected_scopes)
            if expanded:
                with progress.phase('portable_archive'):
                    portable = work / 'portable-snapshot.tar'
                    captured_digest = pack_full(tree, portable, headers=headers,
                                                expected_manifest_sha256=result['manifest_sha256'])
                    if not args.archive:
                        incoming.unlink()
                    incoming = portable
            # A stable tar name lets restic deduplicate successive recording prefixes.
            with progress.phase('repository_backup'):
                proc=subprocess.run(restic+['backup','--json','--host',args.host,'--tag', 'pendulum-component' if scopes else 'pendulum-golden',
                                       *(['--tag', 'scopes:' + ','.join(sorted(scopes))] if scopes else []),
                                       '--stdin-from-command','--stdin-filename',archive_name,'cat',str(incoming)],
                                check=True,capture_output=True,text=True)
            summaries=[json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            snapshot=next(row['snapshot_id'] for row in summaries if row.get('message_type')=='summary')
            if not isinstance(snapshot, str) or not re.fullmatch(r'[0-9a-f]{8,64}', snapshot):
                raise ValueError('Invalid encrypted-repository snapshot ID')
            # Exact authenticated readback proves that the semantic verification
            # above covers the bytes restored from the encrypted repository.
            readback_bytes = [0]
            with progress.phase('encrypted_readback', lambda: readback_bytes[0]):
                recovered_digest = readback_digest(restic+['dump',snapshot,archive_name], readback_bytes)
            if captured_digest != recovered_digest:
                progress.record(phase='encrypted_readback', state='failed', reason='archive_hash_mismatch')
                raise ValueError('Encrypted-repository restoration differs from captured stream')
            result.update(state='verified',snapshot_id=snapshot,
                          verified_utc=datetime.now(timezone.utc).isoformat(),physical_restore='deferred',
                          repository=str(dest/'repository'),encryption='restic authenticated encryption',
                          original_evidence_modified=False,
                          repository_readback='sha256-exact-archive-match',
                          archive_sha256=captured_digest, archive_bytes=incoming.stat().st_size,
                          transport_bytes=transport_bytes,
                          transport_tar_bytes=transport_bytes,
                          ssh_compression_requested=not args.no_ssh_compression and not bool(scopes) and not bool(args.archive),
                          ssh_compression=metrics.get('ssh_receive_compression') not in (None, 'none'),
                          cache_materialization=materialization, **metrics,
                          phase_seconds=dict(progress.durations))
            if result.get('snapshot_boundary_utc'):
                boundary = datetime.fromisoformat(result['snapshot_boundary_utc'].replace('Z', '+00:00'))
                verified = datetime.fromisoformat(result['verified_utc'])
                boundary_age = (verified - boundary).total_seconds()
                result['boundary_to_verified_seconds'] = round(boundary_age, 3)
                result['recovery_gate_margin_at_verification_seconds'] = round(
                    3600 - boundary_age, 3)
                result['recovery_gate_ready_at_verification'] = 0 <= boundary_age <= 3600
            atomic_json(reports/(report_stamp+'.json'), result)
            last_name = 'last-' + label + '-verification' if scopes else 'last-verification'
            atomic_json(dest/(last_name+'.json'), result)
            if args.publish_receipt:
                with progress.phase('publish_receipt'):
                    subprocess.run(ssh_command(args.host,
                                '/usr/local/sbin/pendulum-component-backup-receipt' if scopes else
                                '/usr/local/sbin/pendulum-backup-receipt'),
                               input=json.dumps(result).encode(),check=True)
            # Cache maintenance is outside the recovery gate and cannot revoke a
            # successfully verified or published backup.
            if cache is not None:
                try:
                    with progress.phase('cache_update'):
                        cache.update(tree)
                except (OSError, ValueError) as error:
                    warnings.append('cache_update_failed:' + type(error).__name__)
                    progress.record(phase='cache_update', state='warning', reason=type(error).__name__)
            result['phase_seconds'] = dict(progress.durations)
            result['warnings'] = warnings
            atomic_json(reports/(report_stamp+'.json'), result)
            atomic_json(dest/(last_name+'.json'), result)
            progress.record(phase='finished', state='verified', snapshot_id=snapshot,
                            phase_seconds=progress.durations, warnings=warnings)
            print(json.dumps(result,indent=2))
    # No forget/prune: no backup generation or source evidence is expired.


if __name__=='__main__':
    main()
