"""Receive and retain verified recording packages on an off-device encrypted volume."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import stat
import subprocess
import sys
import tempfile
from time import sleep

MAX_INVENTORY = 64 * 1024**2
MAX_HEADER = 64 * 1024
MAX_PACKAGE = 1024**4
ID_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}/segment-[0-9]{6,12}')
SHA_PATTERN = re.compile(r'[0-9a-f]{64}')
DATA_FILES = {'RAW.jsonl', 'PCPS.CSV', 'PCSW.CSV', 'STS.CSV', 'PI.CSV', 'SUMMARY.CSV'}
STORAGE_BUSY_EXIT = 75  # Matches the full backup helper's transient status.
STORAGE_BUSY_BACKOFF_SECONDS = (5, 10, 20, 30, 30)


class AlreadyReceived(Exception):
    """Stop an active-package stream after recognizing its committed receipt."""


class StorageBusy(ValueError):
    """The Pi could not select files before starting its response."""


def sha(value):
    return isinstance(value, str) and SHA_PATTERN.fullmatch(value) is not None


def identity(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def byte_count(value):
    return type(value) is int and 0 <= value <= MAX_PACKAGE


def unpack_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('Duplicate gold backup JSON key')
    return result


def read_line(stream, limit):
    raw = stream.readline(limit + 1)
    if len(raw) > limit or not raw.endswith(b'\n'):
        raise ValueError('Missing or oversized gold backup JSON line')
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=unpack_object)
    if not isinstance(value, dict):
        raise ValueError('Expected gold backup JSON object')
    return value


def envelope(value, keys):
    if set(value) != set(keys) or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('Invalid gold backup response envelope')


def inventory(stream):
    value = read_line(stream, MAX_INVENTORY)
    envelope(value, {'version', 'packages'})
    packages = value['packages']
    if not isinstance(packages, list):
        raise ValueError('Invalid gold backup inventory')
    seen = set()
    for row in packages:
        if (not isinstance(row, dict) or set(row) != {'id', 'digest', 'bytes'}
                or not identity(row['id']) or not sha(row['digest'])
                or not byte_count(row['bytes']) or row['id'] in seen):
            raise ValueError('Invalid gold backup inventory entry')
        seen.add(row['id'])
    return packages


def package_header(stream, request):
    return validate_header(read_line(stream, MAX_HEADER), request)


def validate_header(value, request):
    if request['op'] == 'active' and value.get('kind') == 'inactive':
        envelope(value, {'version', 'kind'})
        return None
    envelope(value, {'version', 'kind', 'id', 'digest', 'files'})
    kind = 'active' if request['op'] == 'active' else 'sealed'
    if value['kind'] != kind or not identity(value['id']) or not sha(value['digest']):
        raise ValueError('Invalid gold backup package identity')
    files = value['files']
    if not isinstance(files, dict):
        raise ValueError('Invalid gold backup package files')
    logical = {name.removesuffix('.gz') for name in files if name not in {'manifest.json', 'archive.json'}}
    if (not logical or not logical <= DATA_FILES or 'manifest.json' not in files
            or len(logical) != len(set(files) - {'manifest.json', 'archive.json'})
            or (kind == 'sealed') != ('archive.json' in files)):
        raise ValueError('Invalid gold backup package members')
    for name, entry in files.items():
        keys = {'bytes', 'sha256'} if kind == 'sealed' else {'bytes'}
        if (not isinstance(entry, dict) or set(entry) != keys or not byte_count(entry['bytes'])
                or (kind == 'sealed' and not sha(entry['sha256'])) or (kind == 'active' and name.endswith('.gz'))):
            raise ValueError('Invalid gold backup package member metadata')
    total = sum(entry['bytes'] for entry in files.values())
    if not byte_count(total):
        raise ValueError('Oversized gold backup package')
    if kind == 'sealed':
        expected = package_digest(files)
        if (expected != value['digest'] or any(value[key] != request[key] for key in ('id', 'digest'))
                or total != request['bytes']):
            raise ValueError('Gold backup package differs from inventory')
    return value


@contextmanager
def ssh_response(command, request):
    selection = request.get('id', request['op'])
    delays = (*STORAGE_BUSY_BACKOFF_SECONDS, None)
    for attempt, backoff in enumerate(delays, 1):
        try:
            with ssh_attempt(command, request) as response:
                yield response
            return
        except StorageBusy as error:
            if backoff is None:
                raise StorageBusy(f'Pi storage still busy for {selection} after {attempt} attempts') from error
            delay = backoff + random.uniform(0, 2)
            stamp = datetime.now(timezone.utc).isoformat()
            print(f'{stamp} Gold storage busy for {selection} (attempt {attempt}/{len(delays)}). '
                  f'Retrying the request in {delay:.1f}s.', file=sys.stderr, flush=True)
            sleep(delay)


@contextmanager
def ssh_attempt(command, request):
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        with child.stdin as request_stream:
            request_stream.write(json.dumps(request, separators=(',', ':')).encode() + b'\n')
        with child.stdout as response_stream:
            # A busy helper exits before emitting any bytes. Once it starts a
            # response, keep the normal protocol and verification failure paths.
            if not response_stream.peek(1):
                code = child.wait(timeout=15)
                if code == STORAGE_BUSY_EXIT:
                    raise StorageBusy('Pi storage lock wait expired')
                if code:
                    raise subprocess.CalledProcessError(code, command)
            yield response_stream
            if response_stream.read(1):
                raise ValueError('Unexpected bytes after gold backup response')
        code = child.wait(timeout=15)
        if code:
            raise subprocess.CalledProcessError(code, command)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def private_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError(f'Expected an owner-only gold backup directory: {path}')
    return path


def package_path(root, kind, package_id, digest):
    session, segment = package_id.split('/')
    current = root
    for part in (kind, session, segment):
        current = private_directory(current / part)
    return current / digest


def receipt_matches(path, kind, package_id, digest):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError('Unsafe gold backup package destination')
    receipt = path / 'receipt.json'
    fd = os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Unsafe gold backup receipt')
        observed = read_line(stream, MAX_HEADER)
        if stream.read(1):
            raise ValueError('Unexpected extra bytes after gold backup receipt')
    if (observed.get('version'), observed.get('kind'), observed.get('id'), observed.get('digest')) != (
            1, kind, package_id, digest):
        raise ValueError('Existing gold backup receipt does not match its destination')
    # Fast metadata checks detect missing/truncated local files without re-reading them.
    files, hashes = observed.get('files'), observed.get('sha256')
    if (not isinstance(files, dict) or not isinstance(hashes, dict) or files.keys() != hashes.keys()
            or 'manifest.json' not in files or (kind == 'sealed') != ('archive.json' in files)):
        raise ValueError('Invalid gold backup receipt files')
    allowed = {'manifest.json', 'archive.json'} | DATA_FILES | {name + '.gz' for name in DATA_FILES}
    for name, size in files.items():
        if name not in allowed or not byte_count(size) or not sha(hashes[name]):
            raise ValueError('Invalid gold backup receipt member')
        member = (path / name).lstat()
        if not stat.S_ISREG(member.st_mode) or member.st_size != size:
            raise ValueError('Existing gold backup file differs from its receipt')
    if kind == 'sealed':
        indexed = {name: {'bytes': size, 'sha256': hashes[name]} for name, size in files.items()}
        received_digest = package_digest(indexed)
    else:
        received_digest = hashes['manifest.json']
    if received_digest != digest:
        raise ValueError('Gold backup receipt inventory differs from its digest')
    return True


def package_digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receive_file(stream, path, limit):
    digest = hashlib.sha256()
    with path.open('xb') as output:
        while limit:
            part = stream.read(min(1024**2, limit))
            if not part:
                raise ValueError('Truncated gold backup package')
            output.write(part)
            digest.update(part)
            limit -= len(part)
        output.flush()
        os.fsync(output.fileno())
    return digest.hexdigest()


def receive_package(command, root, request):
    # The caller adds an expected byte count only for local inventory validation.
    wire = {key: value for key, value in request.items() if key != 'bytes'}
    with tempfile.TemporaryDirectory(prefix='.incoming-', dir=root) as staging:
        stage = Path(staging)
        try:
            with ssh_response(command, wire) as stream:
                header = package_header(stream, request)
                if header is None:
                    return 'inactive'
                kind, package_id, digest = (header[key] for key in ('kind', 'id', 'digest'))
                target = package_path(root, kind, package_id, digest)
                if receipt_matches(target, kind, package_id, digest):
                    raise AlreadyReceived
                files = header['files']
                received = {}
                for name in sorted(files):
                    received[name] = receive_file(stream, stage / name, files[name]['bytes'])
                    if kind == 'sealed' and received[name] != files[name]['sha256']:
                        raise ValueError(f'Gold backup checksum mismatch: {name}')
                if kind == 'active':
                    trailer = read_line(stream, MAX_HEADER)
                    if trailer != {'sha256': received} or received['manifest.json'] != digest:
                        raise ValueError('Active gold backup checksum mismatch')
        except AlreadyReceived:
            return 'skipped'
        publish_package(root, stage, target, header, received)
        return 'received'


def publish_package(root, stage, target, header, received):
    kind, package_id, digest, files = (header[key] for key in ('kind', 'id', 'digest', 'files'))
    receipt = dict(version=1, kind=kind, id=package_id, digest=digest,
                   received_utc=datetime.now(timezone.utc).isoformat(),
                   files={name: entry['bytes'] for name, entry in files.items()}, sha256=received)
    with (stage / 'receipt.json').open('x', encoding='utf-8') as output:
        output.write(json.dumps(receipt, sort_keys=True, separators=(',', ':')) + '\n')
        output.flush()
        os.fsync(output.fileno())
    sync_directory(stage)
    stage.rename(target)
    sync_directory(target.parent)
    for parent in (target.parent.parent, target.parent.parent.parent, root, root.parent):
        sync_directory(parent)


@contextmanager
def backup_lock(destination):
    root = private_directory(destination / 'gold-data')
    fd = os.open(root / 'client.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'w') as lock:
        meta = os.fstat(lock.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError('Unsafe gold backup lock')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root


def backup(command, destination):
    with backup_lock(destination) as root:
        with ssh_response(command, {'op': 'inventory'}) as stream:
            packages = inventory(stream)
        received = skipped = transferred = 0
        for item in packages:
            target = package_path(root, 'sealed', item['id'], item['digest'])
            if receipt_matches(target, 'sealed', item['id'], item['digest']):
                skipped += 1
                continue
            if receive_package(command, root, dict(op='package', **item)) == 'received':
                received += 1
                transferred += item['bytes']
        active = receive_package(command, root, {'op': 'active'})
        return dict(state='verified', sealed_received=received, sealed_skipped=skipped,
                    sealed_bytes=transferred, active=active)


@contextmanager
def seed_directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def seed_member(directory, name, size=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, 'rb') as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or (size is not None and metadata.st_size != size):
            raise ValueError(f'Invalid restored Nano archive member: {name}')
        yield source


def seed_json(stream, label, limit=MAX_HEADER):
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f'Oversized restored Nano {label}')
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=unpack_object)
    if not isinstance(value, dict):
        raise ValueError(f'Invalid restored Nano {label}')
    return raw, value


def seed_package(root, directory, package_id):
    with seed_member(directory, 'archive.json') as archive:
        raw, acknowledgement = seed_json(archive, 'archive inventory')
    if (acknowledgement.get('format_version') != 2 or acknowledgement.get('kind') != 'nano'
            or acknowledgement.get('id') != package_id or not isinstance(acknowledgement.get('files'), dict)
            or 'archive.json' in acknowledgement['files']):
        raise ValueError(f'Invalid restored version 2 Nano archive inventory: {package_id}')
    files = dict(acknowledgement['files'])
    files['archive.json'] = {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    # Validate the complete metadata before opening any declared member.
    if any(not isinstance(entry, dict) or not byte_count(entry.get('bytes')) for entry in files.values()):
        raise ValueError('Invalid restored Nano archive member size')
    size = sum(entry['bytes'] for entry in files.values())
    digest = package_digest(files)
    header = validate_header(dict(version=1, kind='sealed', id=package_id, digest=digest, files=files),
                             dict(op='package', id=package_id, digest=digest, bytes=size))
    if set(os.listdir(directory)) != set(files):
        raise ValueError(f'Unexpected restored Nano archive members: {package_id}')
    target = package_path(root, 'sealed', package_id, digest)
    for name, entry in files.items():
        metadata = os.stat(name, follow_symlinks=False, dir_fd=directory)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != entry['bytes']:
            raise ValueError(f'Invalid restored Nano archive member: {name}')
    if receipt_matches(target, 'sealed', package_id, digest):
        return 0
    with tempfile.TemporaryDirectory(prefix='.incoming-', dir=root) as staging:
        stage = Path(staging)
        received = {'archive.json': receive_file(io.BytesIO(raw), stage / 'archive.json', len(raw))}
        for name in sorted(set(files) - {'archive.json'}):
            entry = files[name]
            with seed_member(directory, name, entry['bytes']) as source:
                received[name] = receive_file(source, stage / name, entry['bytes'])
                if source.read(1) or received[name] != entry['sha256']:
                    raise ValueError(f'Restored Nano archive checksum mismatch: {name}')
        with (stage / 'manifest.json').open('rb') as source:
            _, manifest = seed_json(source, 'manifest', limit=512 * 1024)
        session, segment = package_id.split('/')
        closed = manifest.get('closed_utc')
        if (manifest.get('session') != session or type(manifest.get('segment')) is not int
                or manifest['segment'] != int(segment[8:]) or not isinstance(closed, str)
                or datetime.fromisoformat(closed).utcoffset() is None):
            raise ValueError(f'Invalid restored Nano manifest: {package_id}')
        publish_package(root, stage, target, header, received)
    return size


def seed_archive(source, destination):
    source = Path(source).expanduser()
    destination = Path(destination).expanduser().resolve()
    with seed_directory(source) as archive:
        if destination.is_relative_to(source.resolve()) or source.resolve().is_relative_to(destination / 'gold-data'):
            raise ValueError('Gold backup source archive and destination must be separate')
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        with backup_lock(destination) as root:
            seeded = skipped = copied = 0
            for session in sorted(os.listdir(archive)):
                if session.startswith('.'):
                    continue
                if not identity(session + '/segment-000001'):
                    raise ValueError(f'Invalid restored Nano archive session: {session}')
                with seed_directory(session, archive) as session_dir:
                    for segment in sorted(os.listdir(session_dir)):
                        package_id = session + '/' + segment
                        if not identity(package_id):
                            raise ValueError(f'Invalid restored Nano archive segment: {package_id}')
                        with seed_directory(segment, session_dir) as package:
                            size = seed_package(root, package, package_id)
                        if size:
                            seeded += 1
                            copied += size
                        else:
                            skipped += 1
        return dict(state='verified', sealed_seeded=seeded, sealed_skipped=skipped, sealed_bytes=copied)


def main():
    parser = argparse.ArgumentParser(description=(
        'Seed a gold-data backup from an isolated, verified v2 Nano restore on local encrypted storage.'))
    parser.add_argument('--seed-archive', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path, help='Caller-mounted encrypted destination')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(seed_archive(args.seed_archive, args.destination), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f'Gold backup seed failed: {error}\n')


if __name__ == '__main__':
    main()
