#!/usr/bin/env python3
"""Stage and publish split archives while preserving each original package."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile

from pendulum_pi.config import load_settings
from pendulum_pi import storage


ALLOWED = {'manifest.json'} | storage.DATA_FILES | {
    name + '.gz' for name in storage.DATA_FILES
}
IDENTITY = re.compile(r'([A-Za-z0-9][A-Za-z0-9_.-]*)/segment-([0-9]{6,})')
ALIAS = re.compile(r'segment-[0-9]{6,}')
SHA256 = re.compile(r'[0-9a-f]{64}')


def validate_identity(identity):
    match = IDENTITY.fullmatch(identity) if isinstance(identity, str) else None
    if match is None or match[2] != f'{int(match[2]):06d}':
        raise ValueError(f'invalid segment identity: {identity!r}')
    return match[1], int(match[2])


def check_record(record):
    if (not isinstance(record, dict) or set(record) != {'sha256', 'bytes'}
            or not isinstance(record['sha256'], str)
            or not SHA256.fullmatch(record['sha256'])
            or type(record['bytes']) is not int or record['bytes'] < 0):
        raise ValueError(f'invalid archive checksum record: {record!r}')


def check_files(files):
    if (not isinstance(files, dict) or 'manifest.json' not in files
            or not files.keys() <= ALLOWED
            or len({name.removesuffix('.gz') for name in files}) != len(files)):
        raise ValueError('invalid legacy archive members')
    for record in files.values():
        check_record(record)


def digest_record(path):
    digest, size = storage._digest(path)
    return {'sha256': digest, 'bytes': size}


def record_for_package(package, identity):
    envelope = storage._read(package / 'archive.json')
    if (not isinstance(envelope, dict) or envelope.get('id') != identity
            or type(envelope.get('format_version')) is not int):
        raise ValueError(f'invalid archive identity or format: {package}')
    version = envelope['format_version']
    if version == 2 and envelope.get('kind') == 'nano':
        return None
    if version != 1 or envelope.get('kind') is not None:
        raise ValueError(f'invalid archive identity or format: {package}')
    files = envelope.get('files')
    check_files(files)
    nano, replay = storage._partition_archive(files)
    return {'id': identity, 'archive_json': digest_record(package / 'archive.json'),
            'files': files, 'nano': nano, 'replay': replay}


def verify_original(path, record):
    identity = record['id']
    session, number = validate_identity(identity)
    storage._verify_archive(path, identity, record['files'])
    if digest_record(path / 'archive.json') != record['archive_json']:
        raise ValueError(f'legacy archive envelope changed: {path}')
    manifest = storage._read(path / 'manifest.json')
    if (not isinstance(manifest, dict) or manifest.get('session') != session
            or type(manifest.get('segment')) is not int or manifest['segment'] != number
            or manifest.get('closed_reason') in ('failed', 'error', 'write_error')
            or manifest.get('error')):
        raise ValueError(f'invalid legacy source manifest: {path}')
    storage._seconds(manifest.get('closed_utc'))
    return manifest


def verify_split(path, identity, files, kind, *, retired=False):
    envelope = storage._read(path / 'archive.json')
    if (not isinstance(envelope, dict) or type(envelope.get('format_version')) is not int
            or not isinstance(envelope.get('files'), dict)):
        raise ValueError(f'invalid split archive envelope: {path}')
    for record in envelope['files'].values():
        check_record(record)
    storage._verify_archive(path, identity, files, kind, retired=retired)


def archive_ids(archive):
    for session in sorted(archive.iterdir()):
        if session.name.startswith('.'):
            continue
        if not storage._safe(session).is_dir():
            continue
        for package in sorted(session.iterdir()):
            if ALIAS.fullmatch(package.name):
                identity = package.relative_to(archive).as_posix()
                validate_identity(identity)
                yield identity


def inventory(archive, identities):
    records = []
    for identity in sorted(identities) if identities else archive_ids(archive):
        path = storage._safe(archive / identity)
        record = record_for_package(path, identity)
        if record is not None:
            records.append(record)
        elif identities:
            raise ValueError(f'not a legacy archive: {identity}')
    return {'format_version': 1, 'archive_dir': str(archive), 'segments': records}


def load_inventory(work, archive):
    plan = storage._read(work / 'inventory.json')
    if (not isinstance(plan, dict) or type(plan.get('format_version')) is not int
            or plan['format_version'] != 1 or plan.get('archive_dir') != str(archive)
            or not isinstance(plan.get('segments'), list)):
        raise ValueError(f'invalid migration inventory: {work}')
    last = ''
    for record in plan['segments']:
        if not isinstance(record, dict) or set(record) != {
                'id', 'files', 'nano', 'replay', 'archive_json'}:
            raise ValueError(f'invalid migration record: {work}')
        identity = record['id']
        validate_identity(identity)
        if identity <= last:
            raise ValueError('inventory identities must be unique and sorted')
        check_record(record['archive_json'])
        check_files(record['files'])
        if storage._partition_archive(record['files']) != (record['nano'], record['replay']):
            raise ValueError(f'invalid migration partition: {identity}')
        # Exact types matter even if Python considers boolean and integer values equal.
        for items in (record['nano'], record['replay']):
            for info in items.values():
                check_record(info)
        last = identity
    return plan


def set_file_metadata(fd, source):
    current = os.fstat(fd)
    if (current.st_uid, current.st_gid) != (source.st_uid, source.st_gid):
        os.fchown(fd, source.st_uid, source.st_gid)
    os.fchmod(fd, stat.S_IMODE(source.st_mode))


def set_directory_metadata(path, source):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        set_file_metadata(fd, source)
        os.fsync(fd)
    finally:
        os.close(fd)


def mkdir_durable(path, *, mode=0o750, source=None):
    path = storage._safe(path)
    if path.is_dir():
        return
    mkdir_durable(path.parent)
    try:
        path.mkdir(mode=mode)
    except FileExistsError:
        if not path.is_dir():
            raise
    else:
        if source is not None:
            set_directory_metadata(path, source)
        storage._sync_dir(path.parent)


def ensure_stage_package(source, destination, identity, files, kind, reserve):
    if destination.exists():
        verify_split(destination, identity, files, kind)
        return
    required = sum(info['bytes'] for info in files.values()) + 65536
    if shutil.disk_usage(destination.parent).free < required + reserve:
        raise OSError(f'insufficient staging space for {identity} ({kind})')
    with tempfile.TemporaryDirectory(prefix='.incoming-', dir=destination.parent) as scratch:
        package = Path(scratch) / 'package'
        package.mkdir()
        for name in files:
            with storage._regular(source / name).open('rb') as reader, (package / name).open('xb') as writer:
                shutil.copyfileobj(reader, writer, storage.CHUNK)
                writer.flush()
                set_file_metadata(writer.fileno(), os.fstat(reader.fileno()))
                os.fsync(writer.fileno())
        envelope = {'format_version': 2, 'kind': kind, 'id': identity, 'files': files}
        storage._save(package / 'archive.json', envelope)
        with (package / 'archive.json').open('rb') as stream:
            set_file_metadata(stream.fileno(), (source / 'archive.json').stat())
            os.fsync(stream.fileno())
        verify_split(package, identity, files, kind)
        set_directory_metadata(package, source.stat())
        os.rename(package, destination)
        storage._sync_dir(destination.parent)


def stage(archive, work, identities, reserve):
    inventory_path = work / 'inventory.json'
    if inventory_path.exists():
        plan = load_inventory(work, archive)
        if identities and set(identities) != {record['id'] for record in plan['segments']}:
            raise ValueError('work directory already contains a different selection')
    else:
        plan = inventory(archive, identities)
        storage._save(inventory_path, plan)
    # Storage treats legacy packages as immutable. Hash both copies and
    # reverify under the production locks at apply time.
    for record in plan['segments']:
        identity = record['id']
        source = storage._safe(archive / identity)
        verify_original(source, record)
        pending = storage._safe(archive / '.replay' / identity)
        if pending.exists():
            if not record['replay']:
                raise ValueError(f'unexpected live replay package: {identity}')
            verify_split(pending, identity, record['replay'], 'replay')
        for kind in ('nano', 'replay'):
            if record[kind]:
                target = storage._safe(work / kind / identity)
                mkdir_durable(target.parent)
                ensure_stage_package(source, target, identity, record[kind], kind, reserve)
    storage._save(work / 'staged.json', digest_record(inventory_path))
    return plan


def exchange_directories():
    if not sys.platform.startswith('linux'):
        raise OSError('apply requires Linux renameat2(RENAME_EXCHANGE)')
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        renameat2 = libc.renameat2
    except AttributeError as error:
        raise OSError('apply requires Linux renameat2(RENAME_EXCHANGE)') from error
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_uint]
    renameat2.restype = ctypes.c_int

    def exchange(left, right):
        at_fdcwd, rename_exchange = -100, 2
        if renameat2(at_fdcwd, os.fsencode(left), at_fdcwd, os.fsencode(right), rename_exchange):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(left), None, str(right))

    return exchange


def sync_exchange(left, right):
    storage._sync_dir(left.parent)
    storage._sync_dir(right.parent)


def ensure_live_replay(root, archive, active, work, record, *, swapped, manifest):
    identity = record['id']
    files = record['replay']
    live = storage._safe(archive / '.replay' / identity)
    staged = storage._safe(work / 'replay' / identity)
    if not files:
        if live.exists() or staged.exists():
            raise ValueError(f'unexpected replay package: {identity}')
        return
    if staged.exists():
        verify_split(staged, identity, files, 'replay')
    if live.exists():
        retired = swapped and storage._replay_retired(root, identity, manifest)
        verify_split(live, identity, files, 'replay', retired=retired)
        storage._sync_archive_path(live, archive)
        return
    if swapped:
        raise ValueError(f'missing live replay package: {identity}')
    # Check staged replay before creating a directory under the live archive.
    if not staged.exists():
        raise ValueError(f'missing staged replay package: {identity}')
    source = active.parent.stat()
    mkdir_durable(live.parent.parent, source=source)
    mkdir_durable(live.parent, source=source)
    os.rename(staged, live)
    sync_exchange(live, staged)
    verify_split(live, identity, files, 'replay')
    storage._sync_archive_path(live, archive)


def apply(root, archive, work):
    plan = load_inventory(work, archive)
    if storage._read(work / 'staged.json') != digest_record(work / 'inventory.json'):
        raise ValueError('complete and verify staging before applying this inventory')
    exchange = exchange_directories() if plan['segments'] else None
    for record in plan['segments']:
        identity = record['id']
        with storage.storage_lock(root), storage.storage_lock(archive):
            active = storage._safe(archive / identity)
            staged = storage._safe(work / 'nano' / identity)
            if active.parent.stat().st_dev != staged.parent.stat().st_dev:
                raise ValueError(f'staged package is on a different filesystem: {identity}')
            envelope = storage._read(active / 'archive.json')
            swapped = isinstance(envelope, dict) and envelope.get('format_version') == 2
            original, nano = (staged, active) if swapped else (active, staged)
            manifest = verify_original(original, record)
            verify_split(nano, identity, record['nano'], 'nano')
            ensure_live_replay(root, archive, active, work, record, swapped=swapped, manifest=manifest)
            if not swapped:
                exchange(active, staged)
            sync_exchange(active, staged)
    return plan


def require_restore_verification(work, archive):
    plan = load_inventory(work, archive)
    if not plan['segments']:
        return
    receipt = storage._read(work / 'restore-verification.json', {})
    verified = receipt.get('verified_segments') if isinstance(receipt, dict) else None
    identities = {record['id'] for record in plan['segments']}
    if (not isinstance(verified, list) or not verified
            or any(not isinstance(identity, str) for identity in verified)
            or len(set(verified)) != len(verified) or not set(verified) <= identities
            or receipt.get('state') != 'verified'
            or receipt.get('repository_readback') != 'sha256-exact-archive-match'
            or receipt.get('inventory_sha256') != storage._digest(work / 'inventory.json')[0]):
        raise ValueError('apply requires restore-verification.json for this staged inventory')


def report(plan, command):
    segments = plan['segments']
    counts = {
        'segments': len(segments),
        'replay_segments': sum(bool(record['replay']) for record in segments),
        'files': sum(len(record['files']) for record in segments),
        'bytes': sum(info['bytes'] for record in segments for info in record['files'].values()),
    }
    return {**plan, 'command': command, 'counts': counts,
            'verified_segments': len(segments) if command != 'inventory' else 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=('inventory', 'stage', 'apply'), default='inventory')
    parser.add_argument('--config', type=Path, default=Path('/var/lib/pendulum/config.json'))
    parser.add_argument('--work-dir', type=Path, help='private staging directory on the archive filesystem')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--id', action='append', default=[], help='legacy segment identity (repeatable)')
    selection.add_argument('--all', action='store_true', help='select all legacy segments')
    args = parser.parse_args(argv)
    if args.command == 'stage' and not (args.id or args.all):
        parser.error('stage requires --id or --all')
    if args.command == 'apply' and (args.id or args.all):
        parser.error('apply uses the inventory saved in --work-dir')
    if (args.command in ('stage', 'apply')) != (args.work_dir is not None):
        parser.error('--work-dir is required for stage and apply only')
    try:
        for identity in args.id:
            validate_identity(identity)
        if len(args.id) != len(set(args.id)):
            raise ValueError('each identity may be selected once')
        settings = load_settings(args.config)
        root = storage._safe(settings.data_dir)
        archive = storage._archive_root(settings, root)
        if archive is None:
            raise ValueError('archive_dir is not configured')
        if args.command == 'inventory':
            result = inventory(archive, args.id)
        else:
            work = storage._safe(args.work_dir)
            for managed in (root, archive, storage._safe(settings.runtime_dir)):
                if work == managed or work in managed.parents or managed in work.parents:
                    raise ValueError('work directory must be separate from data, archive and runtime')
            if args.command == 'stage':
                mkdir_durable(work, mode=0o700)
            if work.stat().st_dev != archive.stat().st_dev:
                raise ValueError('work directory must be on the same filesystem as the archive')
            with storage.storage_lock(work):
                if args.command == 'stage':
                    reserve = (settings.min_free_mb * 1024**2 if root.exists()
                               and root.stat().st_dev == archive.stat().st_dev else 0)
                    result = stage(archive, work, args.id, reserve)
                else:
                    require_restore_verification(work, archive)
                    result = apply(root, archive, work)
        print(json.dumps(report(result, args.command), sort_keys=True, indent=2))
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f'migration failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
