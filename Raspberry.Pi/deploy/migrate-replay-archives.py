#!/usr/bin/env python3
"""Convert legacy combined archives in an isolated copy of restored backup data."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile

from pendulum_pi import storage


ALLOWED = {'manifest.json'} | storage.DATA_FILES | {
    name + '.gz' for name in storage.DATA_FILES
}
IDENTITY = re.compile(r'([A-Za-z0-9][A-Za-z0-9_.-]*)/segment-([0-9]{6,})')
ALIAS = re.compile(r'segment-[0-9]{6,}')
SHA256 = re.compile(r'[0-9a-f]{64}')


def validate_identity(identity):
    match = IDENTITY.fullmatch(identity)
    if match is None or match[2] != f'{int(match[2]):06d}':
        raise ValueError(f'invalid segment identity: {identity!r}')
    return match[1], int(match[2])


def valid_record(record):
    return (isinstance(record, dict) and set(record) == {'sha256', 'bytes'}
            and isinstance(record['sha256'], str) and SHA256.fullmatch(record['sha256'])
            and type(record['bytes']) is int and record['bytes'] >= 0)


def digest_record(path):
    digest, size = storage._digest(path)
    return {'sha256': digest, 'bytes': size}


def valid_members(files):
    return (isinstance(files, dict) and files.keys() <= ALLOWED
            and len({name.removesuffix('.gz') for name in files}) == len(files)
            and all(valid_record(record) for record in files.values()))


def verify_legacy(package, identity, envelope):
    session, number = validate_identity(identity)
    files = envelope.get('files')
    if not valid_members(files) or 'manifest.json' not in files:
        raise ValueError(f'invalid legacy archive members: {package}')
    if {path.name for path in package.iterdir()} != files.keys() | {'archive.json'}:
        raise ValueError(f'unexpected legacy archive members: {package}')
    for name, record in files.items():
        if digest_record(package / name) != record:
            raise ValueError(f'legacy archive checksum mismatch: {package / name}')
    manifest = storage._read(package / 'manifest.json')
    if (not isinstance(manifest, dict) or manifest.get('session') != session
            or type(manifest.get('segment')) is not int or manifest['segment'] != number
            or manifest.get('closed_reason') in ('failed', 'error', 'write_error')
            or manifest.get('error')):
        raise ValueError(f'invalid legacy source manifest: {package}')
    storage._seconds(manifest.get('closed_utc'))
    return files


def archive_ids(archive):
    for session in sorted(archive.iterdir()):
        if session.name.startswith('.') or not storage._safe(session).is_dir():
            continue
        for package in sorted(session.iterdir()):
            if ALIAS.fullmatch(package.name):
                identity = package.relative_to(archive).as_posix()
                validate_identity(identity)
                yield identity


def verify_split(package, identity, kind, expected):
    envelope = storage._read(package / 'archive.json')
    files = envelope.get('files') if isinstance(envelope, dict) else None
    if not valid_members(files) or type(envelope.get('format_version')) is not int:
        raise ValueError(f'invalid split archive members: {package}')
    storage._verify_archive(package, identity, expected, kind)


def verify_existing_split(archive, identity, package, envelope):
    files = envelope.get('files')
    if not valid_members(files) or 'manifest.json' not in files:
        raise ValueError(f'invalid Nano archive members: {package}')
    if storage._partition_archive(files)[1]:
        raise ValueError(f'unexpected replay members in Nano archive: {package}')
    verify_split(package, identity, 'nano', files)
    replay = storage._safe(archive / '.replay' / identity)
    if replay.exists():
        metadata = storage._read(replay / 'archive.json')
        members = metadata.get('files') if isinstance(metadata, dict) else None
        if not valid_members(members) or len(members) != 1 or storage._partition_archive(members)[0]:
            raise ValueError(f'invalid replay archive members: {replay}')
        # An archive-only export cannot attest that a payload was retired. A
        # complete restore can prove retirement against its analysis database.
        if not (replay / next(iter(members))).exists():
            raise ValueError(f'missing replay payload; use a full restored backup to verify expiry: {replay}')
        verify_split(replay, identity, 'replay', members)
    elif storage._replay_frontier(storage._read(package / 'manifest.json')) is not None:
        raise ValueError(f'missing replay archive package: {replay}')


def convert_packages(archive, *, full):
    records = []
    identities = list(archive_ids(archive))
    if not full:
        replay_root = storage._safe(archive / '.replay')
        if replay_root.exists() and set(archive_ids(replay_root)) - set(identities):
            raise ValueError(f'replay archive has no matching Nano package: {replay_root}')
    for identity in identities:
        package = storage._safe(archive / identity)
        envelope_path = package / 'archive.json'
        envelope = storage._read(envelope_path)
        if (not isinstance(envelope, dict) or envelope.get('id') != identity
                or type(envelope.get('format_version')) is not int):
            raise ValueError(f'invalid archive identity or format: {package}')
        version = envelope['format_version']
        if version == 2 and envelope.get('kind') == 'nano':
            if not full:
                verify_existing_split(archive, identity, package, envelope)
            continue
        if version != 1 or envelope.get('kind') is not None:
            raise ValueError(f'invalid archive format: {package}')
        files = verify_legacy(package, identity, envelope)
        original_envelope = digest_record(envelope_path)
        nano, replay = storage._partition_archive(files)
        replay_package = storage._safe(archive / '.replay' / identity)
        if replay_package.exists():
            if not replay:
                raise ValueError(f'unexpected replay package: {identity}')
            verify_split(replay_package, identity, 'replay', replay)
            for name in replay:
                (package / name).unlink()
        elif replay:
            replay_package.mkdir(parents=True)
            for name in replay:
                (package / name).rename(replay_package / name)
            save_envelope(replay_package, identity, 'replay', replay)
        if replay:
            storage._verify_archive(replay_package, identity, replay, 'replay')
        save_envelope(package, identity, 'nano', nano)
        storage._verify_archive(package, identity, nano, 'nano')
        records.append({'id': identity, 'archive_json': original_envelope, 'files': files})
    return records


def save_envelope(package, identity, kind, files):
    storage._save(package / 'archive.json', {
        'format_version': 2, 'kind': kind, 'id': identity, 'files': files,
    })


def update_full_inventory(tree, archive, manifest, records, source_sha256):
    """Update only derived package paths; all unchanged entries keep their evidence."""
    entries = {entry['path']: entry for entry in manifest['entries']}
    archive_rel = archive.relative_to(tree)
    for record in records:
        nano_rel = archive_rel / record['id']
        replay_rel = archive_rel / '.replay' / record['id']
        envelope = (nano_rel / 'archive.json').as_posix()
        metadata = entries[envelope]
        updated = digest_record(tree / envelope)
        entries[envelope] = {
            **metadata, **updated, 'source_bytes': updated['bytes'], 'kind': 'file',
        }
        _, replay = storage._partition_archive(record['files'])
        if replay:
            for name in replay:
                destination = (replay_rel / name).as_posix()
                original = entries.pop((nano_rel / name).as_posix())
                if destination not in entries:
                    entries[destination] = {**original, 'path': destination}
            envelope = (replay_rel / 'archive.json').as_posix()
            if envelope not in entries:
                entries[envelope] = {
                    **{field: metadata[field] for field in ('mode', 'uid', 'gid', 'mtime')
                       if field in metadata},
                    **digest_record(tree / envelope), 'path': envelope, 'kind': 'file',
                }
    provenance = 'BACKUP-REPLAY-CONVERSION.json'
    if provenance in entries:
        raise ValueError('backup already contains replay conversion provenance')
    storage._save(tree / provenance, {
        'version': 1,
        'original_backup_manifest_sha256': source_sha256,
        'converted_segments': records,
    })
    entries[provenance] = {
        'path': provenance, 'kind': 'backup-metadata', **digest_record(tree / provenance),
    }
    manifest['entries'] = sorted(entries.values(), key=lambda entry: entry['path'])
    storage._save(tree / 'BACKUP-MANIFEST.json', manifest)


def convert(source, output, *, full):
    for path in (source, output):
        if not path.is_absolute():
            raise ValueError('restored input and output paths must be absolute')
    source, output = storage._safe(source), storage._safe(output)
    if not source.is_dir():
        raise ValueError(f'restored input is not a directory: {source}')
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('output directory must be separate from restored input')
    if output.exists():
        raise ValueError(f'output directory already exists: {output}')
    if not output.parent.is_dir():
        raise ValueError(f'output parent must already exist: {output.parent}')

    with tempfile.TemporaryDirectory(prefix='.replay-conversion-', dir=output.parent) as work:
        tree = Path(work) / 'restore'
        shutil.copytree(source, tree, symlinks=True)
        tree.chmod(0o700)
        report = {'source': str(source), 'output': str(output)}
        if full:
            import backup_client

            manifest, manifest_bytes, _, _ = backup_client.verify_full_inventory(tree)
            baseline = storage._read(tree / 'BACKUP-BASELINE.json')
            archive = backup_client.source_root(tree, baseline['archive_root'])
            data = backup_client.source_root(tree, baseline['data_root'])
            if archive == data or archive in data.parents or data in archive.parents:
                raise ValueError('backup data and archive roots must be separate')
            report['original_backup_manifest_sha256'] = hashlib.sha256(manifest_bytes).hexdigest()
        else:
            archive = tree

        records = convert_packages(archive, full=full)
        report['converted_segments'] = records
        if full:
            if records:
                update_full_inventory(tree, archive, manifest, records,
                                      report['original_backup_manifest_sha256'])
            report['converted_backup_verification'] = backup_client.verify(tree, expected_scopes=[])
        if output.exists() or output.is_symlink():
            raise ValueError(f'output directory already exists: {output}')
        tree.rename(output)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--restored-tree', type=Path, help='absolute path to an extracted full backup')
    source.add_argument('--archive-root', type=Path, help='absolute path to an isolated restored archive root')
    parser.add_argument('--output-dir', type=Path, required=True, help='new isolated output directory')
    args = parser.parse_args(argv)
    try:
        result = convert(args.restored_tree or args.archive_root, args.output_dir,
                         full=args.restored_tree is not None)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, EOFError) as error:
        print(f'conversion failed: {error}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
