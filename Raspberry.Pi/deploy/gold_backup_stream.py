#!/usr/bin/env python3
"""SSH transport for the indexed Pendulum gold backup."""

from contextlib import ExitStack, contextmanager
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import sys
import time

from pendulum_pi.common import boot_id
from pendulum_pi.config import load_settings
from pendulum_pi.exports import catalogue, secure_open
from pendulum_pi.storage import storage_lock


def load_inventory():
    try:
        import pendulum_pi.gold_inventory as inventory
    except ModuleNotFoundError as error:
        if error.name != 'pendulum_pi.gold_inventory':
            raise
        # The Git-installed helper and its companion are root-owned siblings.
        # With -I the interpreter does not search the helper's directory.
        path = Path(__file__).with_name('gold_inventory.py')
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != Path(__file__).stat().st_uid
                or info.st_mode & 0o022):
            raise ValueError('Unsafe gold inventory helper') from None
        spec = importlib.util.spec_from_file_location('_pendulum_gold_inventory', path)
        inventory = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inventory)
        return inventory, True
    return inventory, False


inventory, LEGACY_INVENTORY = load_inventory()

CONFIG = Path('/var/lib/pendulum/config.json')
REQUEST_LIMIT = 4096
METADATA_LIMIT = 512 * 1024
INVENTORY_LIMIT = 64 * 1024**2
STORAGE_LOCK_WAIT_SECONDS = 15
STORAGE_BUSY_EXIT = 75
ACTIVE_NAMES = inventory.GOLD_NAMES - {'archive.json', 'manifest.json'} - {name for name in inventory.GOLD_NAMES if name.endswith('.gz')}


class StorageBusy(Exception):
    """The backup request could not acquire its storage lock in time."""


def read_request(source):
    raw = source.read(REQUEST_LIMIT + 1)
    if len(raw) > REQUEST_LIMIT or not raw.endswith(b'\n') or raw.count(b'\n') != 1:
        raise ValueError('Expected one bounded gold backup request line')
    request = json.loads(raw)
    if not isinstance(request, dict):
        raise ValueError('Invalid gold backup request')
    operation = request.get('op')
    if operation in ('inventory', 'active') and request.keys() == {'op'}:
        return request
    if operation == 'package' and request.keys() == {'op', 'id', 'digest'}:
        inventory.validate_id(request['id'])
        digest = request['digest']
        if isinstance(digest, str) and re.fullmatch(r'[a-f0-9]{64}', digest):
            return request
    raise ValueError('Invalid gold backup request')


def write_header(output, document, maximum=METADATA_LIMIT):
    raw = json.dumps(document, separators=(',', ':')).encode() + b'\n'
    if len(raw) > maximum:
        raise ValueError('Gold backup metadata is too large')
    output.write(raw)


def archive_root(settings):
    if settings.archive_dir is None or not settings.archive_dir.is_dir():
        raise ValueError('Gold backup requires the configured Nano archive')
    return settings.archive_dir


@contextmanager
def backup_storage_lock(root, *, exclusive=False):
    # Let an in-progress storage publication finish before opening the files.
    deadline = time.monotonic() + STORAGE_LOCK_WAIT_SECONDS
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(storage_lock(root, exclusive=exclusive, blocking=False))
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise StorageBusy(f'storage lock remained busy after {STORAGE_LOCK_WAIT_SECONDS} seconds') from None
                time.sleep(min(.25, remaining))
        yield


def indexed_packages(settings):
    root = archive_root(settings)
    packages = inventory.list_packages(root)
    if not LEGACY_INVENTORY:
        return packages

    # An already-running older worker durably publishes this catalogue after
    # each pass. Never open a package directory just to compare its identity.
    known = {package['id'] for package in packages}
    missing = set()
    for entry in catalogue(settings.data_dir)['segments']:
        if not isinstance(entry, dict):
            raise ValueError('Invalid gold backup catalogue entry')
        acknowledgement = entry.get('archive')
        if not isinstance(acknowledgement, dict):
            raise ValueError('Invalid gold backup archive acknowledgement')
        if acknowledgement.get('verified') is True:
            identity = inventory.validate_id(entry.get('id'))
            if acknowledgement.get('path') != str(root / identity):
                raise ValueError(f'Verified catalogue archive path changed for {identity}')
            if identity not in known:
                missing.add(identity)

    if missing:
        with backup_storage_lock(root, exclusive=True):
            inventory.index_missing(root, sorted(missing))
        packages = inventory.list_packages(root)
    return packages


@contextmanager
def segment_directory(root, identity):
    session, segment = inventory.validate_id(identity).split('/')
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in (session, segment):
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        yield parent
    finally:
        os.close(parent)


def open_member(directory, name):
    if name not in inventory.GOLD_NAMES:
        raise ValueError('Unknown gold backup member')
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    stream = os.fdopen(fd, 'rb')
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        stream.close()
        raise ValueError('Gold backup member must be a regular file')
    return stream


def bounded_metadata(stream):
    raw = stream.read(METADATA_LIMIT + 1)
    if len(raw) > METADATA_LIMIT:
        raise ValueError('Gold recording metadata is too large')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Invalid gold recording metadata')
    return raw, value


def stream_prefix(source, output, length, digest=None):
    while length:
        chunk = source.read(min(length, 64 * 1024))
        if not chunk:
            raise OSError('Gold backup member ended before its committed length')
        if digest is not None:
            digest.update(chunk)
        output.write(chunk)
        length -= len(chunk)


def stream_sealed(settings, request, output):
    root = archive_root(settings)
    identity = request['id']
    with ExitStack() as members:
        # Pin the selected descriptors while the archive is stable. The slow
        # transport never holds a lock needed by storage publication.
        with backup_storage_lock(root):
            package = inventory.load_package(root, identity)
            if package['digest'] != request['digest']:
                raise ValueError('Gold package changed after inventory selection')
            files = package['files']
            with segment_directory(root, identity) as directory:
                inputs = {}
                for name, record in sorted(files.items()):
                    source = members.enter_context(open_member(directory, name))
                    if os.fstat(source.fileno()).st_size != record['bytes']:
                        raise ValueError('Gold backup member changed after verification')
                    inputs[name] = source
        write_header(output, {'version': 1, 'kind': 'sealed', 'id': identity, **package})
        for name, source in inputs.items():
            stream_prefix(source, output, files[name]['bytes'])


def active_identity(settings):
    try:
        with secure_open(settings.runtime_dir, 'status.json') as stream:
            _, status = bounded_metadata(stream)
    except FileNotFoundError:
        return None
    if status.get('boot_id') != boot_id() or status.get('stopped'):
        return None
    logging = status.get('logging')
    if not isinstance(logging, dict):
        raise ValueError('Recording status lacks its active segment')
    if logging.get('active') is False:
        return None
    updated = status.get('updated_monotonic')
    if (logging.get('active') is not True or type(updated) not in (int, float)
            or not math.isfinite(updated) or not 0 <= time.monotonic() - updated <= 30):
        raise ValueError('Recording status is stale or invalid')
    session, segment = logging.get('session'), logging.get('segment')
    if not isinstance(session, str) or type(segment) is not int:
        raise ValueError('Invalid active recording identity')
    return inventory.validate_id(f'{session}/segment-{segment:06d}')


def active_members(root, identity, opened):
    with segment_directory(root, identity) as directory:
        with open_member(directory, 'manifest.json') as source:
            raw, manifest = bounded_metadata(source)
        session, segment = identity.split('/')
        if (manifest.get('session') != session or type(manifest.get('segment')) is not int
                or manifest['segment'] != int(segment[8:])):
            raise ValueError('Active manifest identity changed')
        declared, committed = manifest.get('files'), manifest.get('committed_bytes')
        if not isinstance(declared, dict) or not isinstance(committed, dict):
            raise ValueError('Active manifest lacks committed member lengths')
        inputs = {'manifest.json': opened.enter_context(io.BytesIO(raw))}
        sizes = {'manifest.json': len(raw)}
        for name in sorted(ACTIVE_NAMES & declared.keys()):
            size = committed.get(name)
            if type(size) is not int or size < 0:
                raise ValueError('Active manifest has an invalid committed length')
            source = opened.enter_context(open_member(directory, name))
            if os.fstat(source.fileno()).st_size < size:
                raise ValueError('Active gold member is shorter than its committed length')
            inputs[name] = source
            sizes[name] = size
    if sum(sizes.values()) > inventory.MAX_PACKAGE_BYTES:
        raise ValueError('Active gold backup is too large')
    return hashlib.sha256(raw).hexdigest(), inputs, sizes


def stream_active(settings, output):
    for attempt in range(3):
        with ExitStack() as opened:
            try:
                with backup_storage_lock(settings.data_dir):
                    identity = active_identity(settings)
                    if identity is None:
                        write_header(output, {'version': 1, 'kind': 'inactive'})
                        return
                    digest, inputs, sizes = active_members(settings.data_dir, identity, opened)
            except FileNotFoundError:
                # Rotation can close or move the segment while status is still
                # pointing at it. Try the next published status before streaming.
                if attempt == 2:
                    raise
                time.sleep(.25)
                continue
            write_header(output, {'version': 1, 'kind': 'active', 'id': identity, 'digest': digest,
                                  'files': {name: {'bytes': length} for name, length in sizes.items()}})
            hashes = {}
            for name, source in sorted(inputs.items()):
                digest = hashlib.sha256()
                stream_prefix(source, output, sizes[name], digest)
                hashes[name] = digest.hexdigest()
            write_header(output, {'sha256': hashes})
            return


def serve(settings, request, output):
    operation = request['op']
    if operation == 'inventory':
        write_header(output, {'version': 1, 'packages': indexed_packages(settings)},
                     maximum=INVENTORY_LIMIT)
    elif operation == 'package':
        stream_sealed(settings, request, output)
    else:
        stream_active(settings, output)


def request_timeout(signum, frame):
    raise TimeoutError('Gold backup request timed out')


def main():
    action = sys.argv[1:]
    if action not in ([], ['--initialize'], ['--reconcile']):
        raise SystemExit('Usage: pendulum-gold-backup [--initialize | --reconcile]')
    try:
        settings = load_settings(CONFIG)
        if action:
            root = archive_root(settings)
            with storage_lock(root, blocking=False):
                if action == ['--initialize']:
                    count = inventory.seed_index(root)
                    print(f'Gold backup inventory contains {count} sealed Nano packages.')
                else:
                    count = inventory.reconcile_archive(root)
                    print(f'Gold backup inventory added {count} missing sealed Nano packages.')
            if LEGACY_INVENTORY:
                print("Gold backup uses the installed storage worker's published catalogue for new packages.")
            return
        signal.signal(signal.SIGALRM, request_timeout)
        signal.alarm(15)
        try:
            request = read_request(sys.stdin.buffer)
        finally:
            signal.alarm(0)
        serve(settings, request, sys.stdout.buffer)
        sys.stdout.buffer.flush()
    except StorageBusy as error:
        print(f'Gold backup: {error}', file=sys.stderr, flush=True)
        raise SystemExit(STORAGE_BUSY_EXIT) from None
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        raise SystemExit(f'Gold backup: {error}') from None


if __name__ == '__main__':
    main()
