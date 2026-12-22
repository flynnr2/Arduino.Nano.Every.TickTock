"""Durable inventory of verified, sealed Nano recording packages."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile


INDEX_NAME = '.gold-inventory.sqlite3'
MAX_PACKAGE_BYTES = 1024**4
MAX_PACKAGES = 100_000
_PAYLOAD_NAMES = frozenset({'RAW.jsonl', 'PCPS.CSV', 'PCSW.CSV', 'PI.CSV', 'STS.CSV', 'SUMMARY.CSV'})
GOLD_NAMES = _PAYLOAD_NAMES | frozenset(name + '.gz' for name in _PAYLOAD_NAMES) | {
    'manifest.json', 'archive.json',
}
_METADATA_LIMIT = 65536
_SEGMENT = re.compile(r'segment-[0-9]{6,12}')
_SESSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')


def validate_id(identity):
    if not isinstance(identity, str):
        raise ValueError('Invalid Nano package identity')
    parts = identity.split('/')
    if len(parts) != 2 or not _SESSION.fullmatch(parts[0]) or not _SEGMENT.fullmatch(parts[1]):
        raise ValueError('Invalid Nano package identity')
    return identity


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def package_digest(files):
    return hashlib.sha256(_encode(files)).hexdigest()


def _archive_root(archive_root):
    root = Path(os.path.abspath(archive_root))
    if any(path.is_symlink() for path in (root, *root.parents)) or not root.is_dir():
        raise ValueError('Gold inventory requires an existing, non-symlink archive directory')
    return root


def _index_path(root, *, required=True):
    path = root / INDEX_NAME
    try:
        info = path.lstat()
    except FileNotFoundError:
        if required:
            raise FileNotFoundError('Gold inventory has not been initialized') from None
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Gold inventory must be a regular file')
    return path


def _connect(path, mode):
    db = sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True)
    try:
        db.execute('PRAGMA trusted_schema=OFF')
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Unsupported gold inventory format')
    except BaseException:
        db.close()
        raise
    return db


def _validate_files(files):
    if not isinstance(files, dict) or not {'manifest.json', 'archive.json'} <= files.keys() <= GOLD_NAMES:
        raise ValueError('Invalid Nano package members')
    if not files.keys() & (GOLD_NAMES - {'manifest.json', 'archive.json'}):
        raise ValueError('Nano package contains no recording data')
    logical = {name.removesuffix('.gz') for name in files}
    if len(logical) != len(files):
        raise ValueError('Duplicate Nano package member representation')
    for record in files.values():
        if (not isinstance(record, dict) or record.keys() != {'bytes', 'sha256'}
                or type(record['bytes']) is not int or not 0 <= record['bytes'] <= MAX_PACKAGE_BYTES
                or not isinstance(record['sha256'], str)
                or not re.fullmatch(r'[a-f0-9]{64}', record['sha256'])):
            raise ValueError('Invalid Nano package member digest')
    if sum(record['bytes'] for record in files.values()) > MAX_PACKAGE_BYTES:
        raise ValueError('Nano package exceeds the gold backup size limit')
    return files


def _read_package(root, identity):
    session, segment = validate_id(identity).split('/')
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in (session, segment):
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open('archive.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('Nano package inventory must be a regular file')
            raw = stream.read(_METADATA_LIMIT + 1)
    finally:
        os.close(directory)
    if len(raw) > _METADATA_LIMIT:
        raise ValueError('Nano package inventory is too large')
    metadata = json.loads(raw)
    if (not isinstance(metadata, dict) or metadata.get('format_version') != 2
            or metadata.get('kind') != 'nano' or metadata.get('id') != identity
            or not isinstance(metadata.get('files'), dict) or 'archive.json' in metadata['files']):
        raise ValueError(f'Invalid version 2 Nano archive inventory: {identity}')
    files = dict(metadata['files'])
    files['archive.json'] = {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    return _validate_files(files)


def _record(digest, raw):
    files = _validate_files(json.loads(raw))
    if package_digest(files) != digest:
        raise ValueError('Gold inventory row does not match its digest')
    return {'digest': digest, 'files': files}


def list_packages(archive_root):
    """List retained identities and byte counts without loading payload inventories."""
    path = _index_path(_archive_root(archive_root))
    with closing(_connect(path, 'ro')) as db:
        rows = db.execute('SELECT identity, digest, size FROM packages ORDER BY identity LIMIT ?',
                          (MAX_PACKAGES + 1,))
        packages = []
        for identity, digest, size in rows:
            validate_id(identity)
            if (not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
                    or type(size) is not int or not 0 <= size <= MAX_PACKAGE_BYTES):
                raise ValueError('Invalid gold inventory summary')
            packages.append({'id': identity, 'digest': digest, 'bytes': size})
        if len(packages) > MAX_PACKAGES:
            raise ValueError('Gold backup inventory exceeds the supported package count')
        return packages


def load_package(archive_root, identity):
    """Read one package by its exact identity without scanning the index."""
    validate_id(identity)
    path = _index_path(_archive_root(archive_root))
    with closing(_connect(path, 'ro')) as db:
        row = db.execute('SELECT digest, files FROM packages WHERE identity = ?', (identity,)).fetchone()
        if row is None:
            raise KeyError(identity)
        return _record(*row)


def _insert(db, root, identity):
    files = _read_package(root, identity)
    db.execute(
        'INSERT INTO packages VALUES (?, ?, ?, ?) '
        'ON CONFLICT(identity) DO UPDATE SET digest=excluded.digest, files=excluded.files, size=excluded.size '
        'WHERE packages.digest != excluded.digest',
        (identity, package_digest(files), _encode(files), sum(record['bytes'] for record in files.values())),
    )


def _archive_identities(root):
    for session in root.iterdir():
        if session.name.startswith('.'):
            continue
        if session.is_symlink():
            raise ValueError(f'Unexpected symlink in archive: {session.name}')
        if not session.is_dir():
            continue
        for segment in session.iterdir():
            if not _SEGMENT.fullmatch(segment.name):
                continue
            if segment.is_symlink() or not segment.is_dir():
                raise ValueError(f'Invalid Nano archive package: {segment}')
            yield f'{session.name}/{segment.name}'


def index_missing(archive_root, identities):
    """Add missing verified acknowledgements under the caller's exclusive archive lock."""
    root = _archive_root(archive_root)
    path = _index_path(root)
    count = 0
    with closing(_connect(path, 'rw')) as db, db:
        for identity in identities:
            validate_id(identity)
            if db.execute('SELECT 1 FROM packages WHERE identity = ?', (identity,)).fetchone() is None:
                _insert(db, root, identity)
                count += 1
    return count


def reconcile_archive(archive_root):
    """Index missing archive acknowledgements after manual repair or migration."""
    return index_missing(archive_root, _archive_identities(_archive_root(archive_root)))


def seed_index(archive_root):
    """Initialize from archive acknowledgements once, under the caller's exclusive archive lock."""
    root = _archive_root(archive_root)
    old = _index_path(root, required=False)
    if old is not None:
        with closing(_connect(old, 'ro')) as db:
            return db.execute('SELECT count(*) FROM packages').fetchone()[0]
    fd, name = tempfile.mkstemp(prefix=INDEX_NAME + '-', dir=root)
    os.close(fd)
    stage = Path(name)
    try:
        with closing(sqlite3.connect(stage)) as db, db:
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE packages (identity TEXT PRIMARY KEY, digest TEXT NOT NULL, '
                       'files BLOB NOT NULL, size INTEGER NOT NULL)')
            count = 0
            for identity in _archive_identities(root):
                _insert(db, root, identity)
                count += 1
        os.replace(stage, root / INDEX_NAME)
        parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        return count
    finally:
        stage.unlink(missing_ok=True)


def note_package(archive_root, identity):
    """Index a verified Nano package while storage still holds its archive lock."""
    root = _archive_root(archive_root)
    path = _index_path(root, required=False)
    if path is not None:
        with closing(_connect(path, 'rw')) as db, db:
            _insert(db, root, identity)
