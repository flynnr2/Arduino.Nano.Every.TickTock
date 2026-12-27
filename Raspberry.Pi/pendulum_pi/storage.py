"""Bounded, restart-safe housekeeping, run separately from serial acquisition.

Only manifest-closed segments are eligible. Compression and offload process one
segment per pass so a backlog cannot monopolise a worker indefinitely. Retention
checksum-verifies the immutable archive before deleting any local evidence.
The split replay journal can expire after its consumed cursor and corresponding
off-device backup have been verified. An unavailable or corrupt archive fails
closed. The source manifest and segment identity remain throughout
local retention; after the summary horizon, fully expired tombstones are removed
only after rechecking their permanent archive.

Age limits apply independently to diagnostics, measurements and minute summaries.
At 90% of the configured byte budget (or below the free-space reserve), cleanup
aims for 80% and the reserve, oldest diagnostics first, then measurements. Summaries
are deleted only after their own age limit. If safe cleanup is impossible,
storage.json reports blocked; acquisition enforces its own hard budget/reserve.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
from typing import NamedTuple

from .common import atomic_json, utc_now
from .config import load_settings
from .exports import catalogue
from .gold_inventory import note_package
from .replay_retention import approve_replay_expiry, retired_replay_offset, waiting_for_backup

MEASUREMENTS = frozenset({'PCSW.CSV', 'PCPS.CSV'})
SUMMARIES = frozenset({'SUMMARY.CSV'})
REPLAY_FILES = frozenset({'ANALYSIS.jsonl'})
DIAGNOSTICS = frozenset({'RAW.jsonl', 'PI.CSV', 'STS.CSV'})
DATA_FILES = MEASUREMENTS | SUMMARIES | DIAGNOSTICS | REPLAY_FILES
CHUNK = 1024 * 1024
REPLAY_AUDIT_SECONDS = 6 * 3600
RECONCILE_SECONDS = 30 * 60


class _StorageStopped(Exception):
    """Leave a maintenance pass at a recoverable boundary."""


def _check_stop(stop):
    if stop is not None and stop.is_set():
        raise _StorageStopped


def _chunks(stream, stop):
    while True:
        _check_stop(stop)
        data = stream.read(CHUNK)
        if not data:
            return
        yield data


def _safe(path: Path) -> Path:
    """Reject links in every path component, including configured roots."""
    path = Path(os.path.abspath(path))
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ValueError(f'symlinks are not permitted: {component}')
    return path


def _regular(path: Path) -> Path:
    path = _safe(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f'not a regular file: {path}')
    return path


def _read(path: Path, default=None):
    if not path.exists():
        _safe(path)
        return default
    with _regular(path).open(encoding='utf-8') as stream:
        return json.load(stream)


def _save(path: Path, value):
    _safe(path)
    atomic_json(path, value, durable=True)


def _sync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def storage_lock(data_dir: Path, exclusive: bool = True, *, blocking: bool = True, stop=None):
    """Exports hold a shared lock for their complete stream lifetime."""
    root = _safe(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(_safe(root / '.storage.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('storage lock must be a regular file')
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if blocking and stop is not None:
            # A blocking flock can be restarted after the Python signal handler.
            while True:
                _check_stop(stop)
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    stop.wait(.1)
        else:
            fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
        _check_stop(stop)
        yield
    finally:
        os.close(fd)


def _digest(path: Path, *, decompress=False, stop=None):
    digest = hashlib.sha256()
    size = 0
    _regular(path)
    with (gzip.open(path, 'rb') if decompress else path.open('rb')) as stream:
        for data in _chunks(stream, stop):
            digest.update(data)
            size += len(data)
    return digest.hexdigest(), size


def _fingerprint(path: Path):
    info = _regular(path).stat()
    return [info.st_size, info.st_mtime_ns, info.st_ino]


def _seconds(value):
    if not isinstance(value, str):
        raise ValueError('missing or invalid segment UTC timestamp')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('segment UTC timestamps must include a timezone')
    return stamp.timestamp()


def _closed_manifest(directory):
    session = directory.parent
    manifest = _read(directory / 'manifest.json', {})
    if not isinstance(manifest, dict) or not manifest.get('closed_utc'):
        return None
    if not isinstance(manifest.get('files', {}), dict):
        raise ValueError('manifest files must be an object')
    if manifest.get('closed_reason') in {'failed', 'error', 'write_error'} or manifest.get('error'):
        return None
    _seconds(manifest['closed_utc'])
    if manifest.get('started_utc'):
        _seconds(manifest['started_utc'])
    if manifest.get('session') != session.name or manifest.get('segment') != int(directory.name[8:]):
        raise ValueError(f'segment identity mismatch: {directory}')
    for member in directory.iterdir():
        _regular(member)
    return manifest


def _segments(root, errors, *, stop=None):
    for session in sorted(root.iterdir()):
        _check_stop(stop)
        if session.is_symlink():
            raise ValueError(f'symlink in data directory: {session}')
        if not session.is_dir() or session.name.startswith('.'):
            continue
        for directory in sorted(session.iterdir()):
            _check_stop(stop)
            if directory.is_symlink():
                raise ValueError(f'symlink in session directory: {directory}')
            if not directory.is_dir() or not re.fullmatch(r'segment-\d{6,}', directory.name):
                continue
            try:
                manifest = _closed_manifest(directory)
                if manifest is not None:
                    yield directory, manifest
            except (OSError, ValueError, KeyError) as error:
                errors.append(f'{directory}: {error}')


def _new_state(root, directory, manifest):
    identity = directory.relative_to(root).as_posix()
    return {'id': identity, 'path': identity, 'session': manifest['session'],
            'segment': manifest['segment'], 'started_utc': manifest.get('started_utc'),
            'first_record_utc': manifest.get('first_record_utc'),
            'min_record_utc': manifest.get('min_record_utc'),
            'max_record_utc': manifest.get('max_record_utc'),
            'host_clock_reversed': manifest.get('host_clock_reversed', False),
            'host_clock_discontinuities': manifest.get('host_clock_discontinuities', 0),
            'last_record_utc': manifest.get('last_record_utc'), 'closed_utc': manifest['closed_utc'],
            'manifest': manifest, 'files': {}, 'archive': {'verified': False}}


def _member(root, directory, logical, record):
    if logical not in DATA_FILES or not isinstance(record, dict):
        raise ValueError('invalid lifecycle file record')
    expected = directory / (logical + '.gz' if record.get('compressed') else logical)
    if record.get('path') != expected.relative_to(root).as_posix():
        raise ValueError('lifecycle path is outside its segment')
    return _safe(expected)


def _load_state(root, directory, manifest, *, stop=None):
    state = _read(directory / 'lifecycle.json')
    if state is None:
        return _new_state(root, directory, manifest)
    if not isinstance(state, dict) or state.get('id') != directory.relative_to(root).as_posix():
        raise ValueError(f'invalid lifecycle identity: {directory}')
    if not isinstance(state.get('files'), dict) or not isinstance(state.get('archive'), dict):
        raise ValueError(f'invalid lifecycle structure: {directory}')
    if state.get('path') != state['id']:
        raise ValueError(f'invalid lifecycle path: {directory}')
    if state.get('manifest') != manifest:
        raise ValueError(f'closed manifest changed: {directory}')
    for name, record in state['files'].items():
        member = _member(root, directory, name, record)
        if record.get('expired'):
            # Expiry is committed before unlink; finish an interrupted deletion.
            continue
        if member.exists() and record.get('fingerprint') != _fingerprint(member):
            if _digest(member, stop=stop) != (record['sha256'], record['bytes']):
                raise ValueError(f'local checksum mismatch: {member}')
            record['fingerprint'] = _fingerprint(member)
        elif not member.exists():
            raise ValueError(f'unexpected missing local file: {member}')
    return state


def _check_complete(directory, state):
    expected = set(state['manifest'].get('files', {})) or (MEASUREMENTS | DIAGNOSTICS)
    if not expected <= DATA_FILES:
        raise ValueError('closed segment contains unsupported data files')
    for name in expected:
        record = state['files'].get(name, {})
        if not record.get('expired') and not (directory / name).exists() and not (directory / (name + '.gz')).exists():
            raise ValueError(f'incomplete closed segment: missing {name}')


def _compress(root, directory, state, settings, *, stop=None):
    _check_complete(directory, state)
    if state['archive'].get('verified') or state['archive'].get('immutable'):
        # An acknowledged archive fixes file representation, including when
        # compression settings or the archive destination later change.
        return
    for temporary in directory.glob('.compress-*'):
        _check_stop(stop)
        _regular(temporary).unlink()
    for name in sorted(DATA_FILES):
        _check_stop(stop)
        original = directory / name
        compressed = directory / (name + '.gz')
        old = state['files'].get(name)
        if old and old.get('expired'):
            continue
        if old and old.get('compressed') and not original.exists():
            continue
        if not original.exists() and not compressed.exists():
            continue
        if original.exists():
            plain_digest, plain_size = _digest(original, stop=stop)
            if old and (plain_digest, plain_size) != (old['uncompressed_sha256'], old['uncompressed_bytes']):
                raise ValueError(f'original checksum changed: {original}')
        else:
            if old is None:
                raise ValueError(f'compressed file has no verified lifecycle record: {compressed}')
            plain_digest, plain_size = _digest(compressed, decompress=True, stop=stop)
        expected_size = state['manifest'].get('files', {}).get(name, {}).get('bytes')
        if expected_size is not None and expected_size != plain_size:
            raise ValueError(f'closed manifest byte count mismatch: {name}')
        compress_now = settings.compression_enabled
        deferred = None
        if compress_now and not compressed.exists():
            # Keep the original exportable/offloadable if scratch would consume
            # the reserve. A full device can therefore recover via its archive.
            scratch = plain_size + plain_size // 1000 + 65536
            if _usage(root, stop=stop) + scratch > settings.storage_budget_mb * 1024**2:
                compress_now = False
                deferred = 'insufficient storage budget for scratch space'
            elif shutil.disk_usage(root).free < settings.min_free_mb * 1024**2 + scratch:
                compress_now = False
                deferred = 'free-space reserve would be consumed'
        if compress_now or compressed.exists():
            if compressed.exists():
                if _digest(compressed, decompress=True, stop=stop) != (plain_digest, plain_size):
                    raise ValueError(f'compressed checksum mismatch: {compressed}')
            else:
                fd, temporary = tempfile.mkstemp(prefix='.compress-', dir=directory)
                try:
                    with os.fdopen(fd, 'wb') as target:
                        with gzip.GzipFile(fileobj=target, mode='wb', compresslevel=6, mtime=0) as zipped:
                            with _regular(original).open('rb') as source:
                                for data in _chunks(source, stop):
                                    zipped.write(data)
                        _check_stop(stop)
                        target.flush()
                        os.fsync(target.fileno())
                    if _digest(Path(temporary), decompress=True, stop=stop) != (plain_digest, plain_size):
                        raise ValueError(f'compression verification failed: {original}')
                    _check_stop(stop)
                    os.replace(temporary, compressed)
                    _sync_dir(directory)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            current = compressed
        else:
            current = original
        checksum, size = _digest(current, stop=stop)
        _check_stop(stop)
        state['files'][name] = {
            'path': current.relative_to(root).as_posix(), 'compressed': current == compressed,
            'bytes': size, 'sha256': checksum, 'uncompressed_bytes': plain_size,
            'uncompressed_sha256': plain_digest, 'expired': False,
            'fingerprint': _fingerprint(current),
            'rows': state['manifest'].get('files', {}).get(name, {}).get('rows'),
            'compression_deferred': deferred,
        }
        # Persist the verified replacement before removing the original.
        _save(directory / 'lifecycle.json', state)
        if current == compressed and original.exists():
            _regular(original).unlink()
            _sync_dir(directory)


def _archive_root(settings, root):
    if settings.archive_dir is None:
        return None
    target = _safe(settings.archive_dir)
    if target == root or target in root.parents or root in target.parents:
        raise ValueError('archive_dir must be separate from data_dir')
    if not target.is_dir():
        raise ValueError('archive_dir is unavailable; its root must already exist')
    return target


def _archive_expected(directory, state, *, stop=None):
    checksum, size = _digest(directory / 'manifest.json', stop=stop)
    result = {'manifest.json': {'sha256': checksum, 'bytes': size}}
    for name, record in state['files'].items():
        result[name + ('.gz' if record['compressed'] else '')] = {
            'sha256': record['sha256'], 'bytes': record['bytes']}
    return result


def _partition_archive(expected):
    replay = {name: info for name, info in expected.items() if name.removesuffix('.gz') in REPLAY_FILES}
    nano = {name: info for name, info in expected.items() if name not in replay}
    return nano, replay


def _verify_archive(destination, identity, expected, kind, *, retired=False, stop=None):
    _check_stop(stop)
    _safe(destination)
    metadata = _read(destination / 'archive.json', {})
    if (not isinstance(metadata, dict) or metadata.get('format_version') != 2
            or metadata.get('kind') != kind):
        raise ValueError(f'expected a version 2 {kind} archive: {destination}')
    if metadata.get('id') != identity or metadata.get('files') != expected:
        raise ValueError(f'archive identity/checksum manifest mismatch: {destination}')
    names = {p.name for p in destination.iterdir()}
    if not retired and names != set(expected) | {'archive.json'}:
        raise ValueError(f'unexpected archive members: {destination}')
    if retired and not names <= set(expected) | {'archive.json'}:
        raise ValueError(f'unexpected retired replay members: {destination}')
    for name, record in expected.items():
        if retired and name not in names:
            continue
        if _digest(destination / name, stop=stop) != (record['sha256'], record['bytes']):
            raise ValueError(f'archive checksum mismatch: {destination / name}')


def _replay_destination(archive_root, identity):
    return _safe(archive_root / '.replay' / identity)


def _replay_frontier(manifest):
    if not isinstance(manifest, dict):
        raise ValueError('invalid replay source manifest')
    if manifest.get('analysis_input_version') != 1 or not manifest.get('closed_utc'):
        return None
    committed, files = manifest.get('committed_bytes'), manifest.get('files')
    if isinstance(committed, dict) and isinstance(files, dict):
        limit = committed.get('ANALYSIS.jsonl')
        record = files.get('ANALYSIS.jsonl')
        if (type(limit) is int and limit > 0 and isinstance(record, dict)
                and type(record.get('bytes')) is int and limit == record['bytes']):
            return limit
    return None


def _replay_retired(root, identity, manifest):
    limit = _replay_frontier(manifest)
    return limit is not None and retired_replay_offset(root, identity) == limit


def _verify_archive_set(root, archive_root, identity, expected, *, stop=None):
    destination = _safe(archive_root / identity)
    nano, replay = _partition_archive(expected)
    _verify_archive(destination, identity, nano, 'nano', stop=stop)
    if replay:
        manifest = _read(destination / 'manifest.json')
        _verify_archive(_replay_destination(archive_root, identity), identity, replay, 'replay',
                        retired=_replay_retired(root, identity, manifest), stop=stop)


def _invalidate_archive(directory, state, error):
    acknowledgement = state['archive']
    immutable = bool(acknowledgement.get('verified') or acknowledgement.get('immutable'))
    acknowledgement.update(verified=False, immutable=immutable, error=str(error))
    _save(directory / 'lifecycle.json', state)


def _recheck_archive(root, archive_root, directory, state, expected, *, stop=None):
    try:
        _verify_archive_set(root, archive_root, state['id'], expected, stop=stop)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        _invalidate_archive(directory, state, error)
        raise


def _sync_archive_path(destination, archive_root):
    for directory in (destination, *destination.parents):
        _sync_dir(directory)
        if directory == archive_root:
            break


def _publish_archive(destination, identity, source, expected, kind, *, stop=None):
    _check_stop(stop)
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = '.' + destination.name + '.incoming-'
    allowed = set(expected) | {'archive.json'}
    for previous in destination.parent.glob(prefix + '*'):
        _check_stop(stop)
        _safe(previous)
        if not previous.is_dir():
            raise ValueError('archive staging path must be a directory')
        for member in previous.iterdir():
            _regular(member)
            if member.name not in allowed:
                raise ValueError('unrecognised archive staging member')
        shutil.rmtree(previous)
    temporary = Path(tempfile.mkdtemp(prefix=prefix, dir=destination.parent))
    try:
        for name in expected:
            with _regular(source / name).open('rb') as reader, (temporary / name).open('xb') as writer:
                for data in _chunks(reader, stop):
                    writer.write(data)
                _check_stop(stop)
                writer.flush()
                os.fsync(writer.fileno())
        _save(temporary / 'archive.json', {
            'format_version': 2, 'kind': kind, 'id': identity, 'files': expected})
        _verify_archive(temporary, identity, expected, kind, stop=stop)
        _check_stop(stop)
        os.rename(temporary, destination)
        _sync_dir(destination.parent)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def _offload(root, directory, state, archive_root, settings, *, stop=None):
    if archive_root is None:
        return
    _check_complete(directory, state)
    identity = state['id']
    destination = _safe(archive_root / identity)
    expected = _archive_expected(directory, state, stop=stop)
    try:
        with storage_lock(archive_root, blocking=False, stop=stop):
            nano, replay = _partition_archive(expected)
            packages = [(destination, nano, 'nano')]
            if replay:
                packages.append((_replay_destination(archive_root, identity), replay, 'replay'))
            missing = []
            for path, members, kind in packages:
                if path.exists():
                    _verify_archive(path, identity, members, kind,
                                    retired=(kind == 'replay' and
                                             _replay_retired(root, identity, state['manifest'])), stop=stop)
                else:
                    missing.append((path, members, kind))
            if missing:
                required = sum(65536 + sum(record['bytes'] for record in members.values())
                               for _, members, _ in missing)
                reserve = (settings.min_free_mb * 1024**2
                           if root.stat().st_dev == archive_root.stat().st_dev else 0)
                if shutil.disk_usage(archive_root).free < required + reserve:
                    raise OSError('archive deferred: insufficient destination space')
                for _, members, _ in missing:
                    if any(not (directory / name).exists() for name in members):
                        raise ValueError('cannot reconstruct archive package after local expiry')
                # The first publication fixes representation across retries,
                # including when the second package could not be written.
                _check_stop(stop)
                state['archive']['immutable'] = True
                _save(directory / 'lifecycle.json', state)
                for path, members, kind in missing:
                    _publish_archive(path, identity, directory, members, kind, stop=stop)
            _check_stop(stop)
            for path, _, _ in packages:
                _sync_archive_path(path, archive_root)
            note_package(archive_root, identity)
            state['archive'] = {'verified': True, 'immutable': True, 'path': str(destination),
                                'verified_utc': utc_now()}
            _save(directory / 'lifecycle.json', state)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        _invalidate_archive(directory, state, error)
        raise


def _usage(root, *, stop=None):
    total = 0
    for directory, directories, names in os.walk(root, followlinks=False):
        for name in directories:
            _check_stop(stop)
            _safe(Path(directory) / name)
        for name in names:
            _check_stop(stop)
            try:
                total += _regular(Path(directory) / name).stat().st_size
            except FileNotFoundError:
                # Acquisition can replace its active manifest while we scan.
                continue
    return total


def _archive_inventory(destination, allowed):
    envelope = _read(destination / 'archive.json', {})
    files = envelope.get('files') if isinstance(envelope, dict) else None
    if not isinstance(files, dict) or not files or not files.keys() <= allowed:
        raise ValueError(f'invalid archive inventory: {destination}')
    for record in files.values():
        if (not isinstance(record, dict) or not isinstance(record.get('sha256'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', record['sha256'])
                or type(record.get('bytes')) is not int or record['bytes'] < 0):
            raise ValueError(f'invalid archive inventory: {destination}')
    return files


def _replay_expiry_candidates(root, archive_root, entries, cutoff, errors, *, only_retired=False, stop=None):
    local = {state['id']: (directory, state) for directory, state in entries}
    due, approved = {}, {}
    replay_root = _safe(archive_root / '.replay')
    allowed_replay = REPLAY_FILES | {name + '.gz' for name in REPLAY_FILES}
    nano_names = DATA_FILES - REPLAY_FILES
    allowed_nano = {'manifest.json'} | nano_names | {name + '.gz' for name in nano_names}
    for package in sorted(replay_root.glob('*/segment-*')):
        _check_stop(stop)
        if not re.fullmatch(r'segment-\d{6,}', package.name):
            continue
        identity = package.relative_to(replay_root).as_posix()
        try:
            destination = _safe(archive_root / identity)
            manifest = _read(destination / 'manifest.json', {})
            limit = _replay_frontier(manifest)
            if limit is None or _seconds(manifest['closed_utc']) > cutoff:
                continue
            if (manifest.get('session') != package.parent.name
                    or manifest.get('segment') != int(package.name[8:])
                    or manifest.get('closed_reason') in {'failed', 'error', 'write_error'} or manifest.get('error')):
                raise ValueError('replay source manifest identity or closure is invalid')
            directory = _safe(root / identity)
            if directory.exists() and identity not in local:
                continue
            instance = local.get(identity)
            retired = _replay_retired(root, identity, manifest)
            if not retired and only_retired:
                continue
            replay = _archive_inventory(package, allowed_replay)
            if len(replay) != 1:
                raise ValueError('invalid replay package inventory')
            path = package / next(iter(replay))
            if retired and not _safe(path).exists() and not (
                    instance and _member(root, directory, 'ANALYSIS.jsonl',
                                         instance[1]['files']['ANALYSIS.jsonl']).exists()):
                continue
            if not retired and len(due) >= 32:
                continue
            if instance:
                nano, expected_replay = _partition_archive(_archive_expected(*instance, stop=stop))
                if replay != expected_replay:
                    raise ValueError('replay archive does not match recorded checksums')
            else:
                nano = _archive_inventory(destination, allowed_nano)
                declared = {'manifest.json'} | (set(manifest['files']) - REPLAY_FILES)
                logical = {name.removesuffix('.gz') for name in nano}
                if logical != declared or len(logical) != len(nano):
                    raise ValueError('Nano archive inventory does not match the source manifest')
            _verify_archive(destination, identity, nano, 'nano', stop=stop)
            _verify_archive(package, identity, replay, 'replay', retired=retired, stop=stop)
            if not retired and not analysis_consumed(root, directory, manifest):
                continue
            if not retired and _digest(path, decompress=path.name.endswith('.gz'), stop=stop)[1] != limit:
                raise ValueError('replay archive does not match the committed frontier')
            target = approved if retired else due
            target[identity] = (limit, path, instance)
        except (OSError, ValueError, KeyError, EOFError, sqlite3.Error) as error:
            errors.append(f'{identity}: {error}')
    return due, approved


def _expire_replay(settings, root, entries, archive_root, now, receipt_path, *, last_audit=None, stop=None):
    if archive_root is None or receipt_path is None or not settings.replay_expiry_enabled:
        return 0, 0, [], None
    errors = []
    expired = 0
    try:
        with storage_lock(archive_root, blocking=False, stop=stop):
            # The batch is frozen until a matching full backup arrives.
            # Continue interrupted unlinks, but never pass unverified pending
            # rows into approval. A cold start or clock step forces an audit.
            waiting = 0
            if type(last_audit) in (int, float) and 0 <= now - last_audit < REPLAY_AUDIT_SECONDS:
                waiting = waiting_for_backup(root, receipt_path)
            due, approved = _replay_expiry_candidates(
                root, archive_root, entries, now - settings.replay_retention_days * 86400, errors,
                only_retired=bool(waiting), stop=stop)
            _check_stop(stop)
            for identity in approve_replay_expiry(root, {key: item[0] for key, item in due.items()}, receipt_path):
                approved[identity] = due.pop(identity)
            for identity, (_, path, instance) in approved.items():
                _check_stop(stop)
                try:
                    if instance:
                        directory, state = instance
                        record = state['files']['ANALYSIS.jsonl']
                        local_path = _member(root, directory, 'ANALYSIS.jsonl', record)
                        if not record.get('expired'):
                            record.update(expired=True, expired_utc=utc_now(), expiry_reason='replay_retention')
                            _save(directory / 'lifecycle.json', state)
                        if local_path.exists():
                            _regular(local_path).unlink()
                        _sync_dir(directory)
                    if path.exists():
                        _regular(path).unlink()
                    _sync_dir(path.parent)
                    expired += 1
                except (OSError, ValueError, KeyError) as error:
                    errors.append(f'{identity}: {error}')
            return waiting or len(due), expired, errors, None if errors else (last_audit if waiting else now)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        errors.append(str(error))
        return 0, expired, errors, None


def _prune(settings, root, entries, archive_root, now, usage, free, *, stop=None):
    budget = settings.storage_budget_mb * 1024**2
    reserve = settings.min_free_mb * 1024**2
    pressure = usage >= budget * .9 or free < reserve
    blocked = []
    errors = []
    verified = set()
    deleted = False
    ordered = sorted(entries, key=lambda entry: _seconds(entry[1]['closed_utc']))
    groups = ((DIAGNOSTICS, settings.diagnostic_retention_days),
              (MEASUREMENTS | REPLAY_FILES, settings.measurement_retention_days),
              (SUMMARIES, settings.summary_retention_days))
    for group, days in groups:
        for directory, state in ordered:
            _check_stop(stop)
            age_expired = now - _seconds(state['closed_utc']) >= days * 86400
            for name in sorted(group & state['files'].keys()):
                record = state['files'][name]
                path = _member(root, directory, name, record)
                need_space = pressure and (usage > budget * .8 or free < reserve) and group != SUMMARIES
                if not record.get('expired') and not age_expired and not need_space:
                    continue
                if not path.exists() and record.get('expired'):
                    continue
                if archive_root is None or not state['archive'].get('verified'):
                    blocked.append(state['id'])
                    continue
                try:
                    expected_destination = archive_root / state['id']
                    if state['archive'].get('path') != str(expected_destination):
                        raise ValueError('archive destination changed; verification required')
                    if state['id'] not in verified:
                        expected = _archive_expected(directory, state, stop=stop)
                        _recheck_archive(root, archive_root, directory, state, expected, stop=stop)
                        verified.add(state['id'])
                    _check_stop(stop)
                    size = _regular(path).stat().st_size
                    record.update(expired=True, expired_utc=utc_now(), expiry_reason='age' if age_expired else 'storage_budget')
                    # Commit expiry first: a crash can leave an extra copy, never an unexplained missing one.
                    _save(directory / 'lifecycle.json', state)
                    path.unlink()
                    deleted = True
                    _sync_dir(directory)
                    usage -= size
                    free += size
                except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                    errors.append(str(error))
                    blocked.append(state['id'])
    return sorted(set(blocked)), errors, deleted


def _finish_retired(directory, archive_root, *, stop=None):
    """Finish an interrupted metadata retirement; never recurse into unknown files."""
    _check_stop(stop)
    _safe(directory)
    names = {member.name for member in directory.iterdir()}
    if not names:
        directory.rmdir()
        _sync_dir(directory.parent)
        return
    allowed = {'manifest.json', 'lifecycle.json', '.retirement.json'}
    if not names <= allowed:
        raise ValueError('retired segment contains unexpected files')
    for member in directory.iterdir():
        _regular(member)
    marker = _read(directory / '.retirement.json', {})
    identity = marker.get('id')
    expected_identity = directory.parent.name + '/' + directory.name.removeprefix('.expired-')
    if identity != expected_identity or archive_root is None:
        raise ValueError('retired segment requires its verified archive')
    expected = marker.get('files', {})
    allowed_archive = {'manifest.json'} | DATA_FILES | {name + '.gz' for name in DATA_FILES}
    if not expected or not expected.keys() <= allowed_archive:
        raise ValueError('invalid retirement archive metadata')
    _verify_archive_set(directory.parents[1], archive_root, identity, expected, stop=stop)
    _check_stop(stop)
    # The marker is removed last; a crash leaves either a recoverable marker or
    # an empty directory. Archive acknowledgement remains independently durable.
    for name in ('manifest.json', 'lifecycle.json'):
        (directory / name).unlink(missing_ok=True)
    _sync_dir(directory)
    (directory / '.retirement.json').unlink()
    _sync_dir(directory)
    directory.rmdir()
    _sync_dir(directory.parent)


def _retire_segments(settings, root, entries, archive_root, now, *, stop=None):
    removed, errors = set(), []
    cleanup_sessions = set()
    if archive_root is None:
        return removed, errors
    for session in root.iterdir():
        _check_stop(stop)
        if session.is_symlink() or not session.is_dir():
            continue
        for directory in session.glob('.expired-segment-*'):
            try:
                if not re.fullmatch(r'\.expired-segment-\d{6,}', directory.name):
                    continue
                _finish_retired(directory, archive_root, stop=stop)
                cleanup_sessions.add(directory.parent)
            except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                errors.append(f'{directory.name}: {error}')
    # The last consumed Nano position lives in this manifest. Its archived
    # recording members can expire normally while enrichment is offline.
    checkpoint = _read(root / 'nano-session.json', {})
    for directory, state in entries:
        _check_stop(stop)
        if (directory.parent.name == checkpoint.get('session')
                and directory.name == f"segment-{checkpoint['segment']:06d}"):
            continue
        if now - _seconds(state['closed_utc']) < settings.summary_retention_days * 86400:
            continue
        if not state['files'] or not all(record.get('expired') for record in state['files'].values()):
            continue
        try:
            if state['archive'].get('path') != str(archive_root / state['id']):
                raise ValueError('retirement requires the original verified archive')
            names = {member.name for member in directory.iterdir()}
            if not names <= {'manifest.json', 'lifecycle.json', '.retirement.json'}:
                raise ValueError('retirement deferred: unexpected local members')
            expected = _archive_expected(directory, state, stop=stop)
            _recheck_archive(root, archive_root, directory, state, expected, stop=stop)
            _check_stop(stop)
            _save(directory / '.retirement.json', {'id': state['id'], 'files': expected})
            retired = directory.with_name('.expired-' + directory.name)
            _safe(retired)
            if retired.exists():
                raise ValueError('retirement staging directory already exists')
            os.rename(directory, retired)
            _sync_dir(directory.parent)
            removed.add(state['id'])
            _finish_retired(retired, archive_root, stop=stop)
            cleanup_sessions.add(directory.parent)
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            errors.append(f'{directory.name}: {error}')
    # Empty session directories contain no identity or data worth retaining.
    for session in cleanup_sessions:
        _check_stop(stop)
        if session.is_dir() and not session.is_symlink():
            try:
                session.rmdir()
                _sync_dir(root)
            except OSError:
                pass
    return removed, errors


def analysis_consumed(root, directory, manifest):
    """Never compress, archive or prune replay input ahead of its saved cursor."""
    if manifest.get('analysis_input_version') != 1 or 'ANALYSIS.jsonl' not in manifest.get('files', {}):
        return True
    limit = manifest.get('committed_bytes', {}).get('ANALYSIS.jsonl')
    if limit == 0 and manifest['files']['ANALYSIS.jsonl'].get('bytes') == 0:
        return True
    if type(limit) is not int or limit < 0:
        return False
    path = root / 'observatory-history.sqlite3'
    try:
        connection = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=.05)
        try:
            row = connection.execute('SELECT offset FROM analysis_offsets WHERE path=?',
                                     (directory.relative_to(root).as_posix(),)).fetchone()
            return (row[0] if row else 0) >= limit
        finally:
            connection.close()
    except sqlite3.Error:
        return False


def maintain_storage(settings, *, now=None, backup_status_path=None, stop=None):
    """Perform one pass and publish catalogue/status; errors preserve source data."""
    _check_stop(stop)
    now = time.time() if now is None else now
    root = _safe(settings.data_dir)
    runtime = _safe(settings.runtime_dir)
    root.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    errors, entries, known_states, blocked = [], [], [], []
    archive_root = None
    with storage_lock(root, stop=stop):
        try:
            previous = _read(runtime / 'storage.json', {})
        except (OSError, ValueError):
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        last_attempted = previous.get('last_attempted_segment', '')
        try:
            archive_root = _archive_root(settings, root)
        except (OSError, ValueError) as error:
            errors.append(str(error))
        worked = False
        pending = 0
        analysis_pending = 0
        try:
            segments = sorted(_segments(root, errors, stop=stop), key=lambda item: (
                item[0].relative_to(root).as_posix() <= last_attempted,
                item[0].relative_to(root).as_posix()))
            for directory, manifest in segments:
                _check_stop(stop)
                if not analysis_consumed(root, directory, manifest):
                    analysis_pending += 1
                    continue
                state = None
                try:
                    state = _load_state(root, directory, manifest, stop=stop)
                    _check_complete(directory, state)
                    if settings.archive_dir is not None and archive_root is None and state['archive'].get('verified'):
                        _invalidate_archive(directory, state, 'configured archive is unavailable')
                    needs_work = not state['files'] or any(
                        name not in state['files'] and ((directory / name).exists() or (directory / (name + '.gz')).exists())
                        for name in DATA_FILES) or (not state['archive'].get('verified') and any(
                        (directory / name).exists() and settings.compression_enabled
                        for name in DATA_FILES if not state['files'].get(name, {}).get('expired')))
                    needs_archive = archive_root is not None and (
                        not state['archive'].get('verified') or state['archive'].get('path') != str(archive_root / state['id']))
                    if needs_work or needs_archive:
                        pending += 1
                        if not worked:
                            worked = True
                            last_attempted = state['id']
                            _compress(root, directory, state, settings, stop=stop)
                            _offload(root, directory, state, archive_root, settings, stop=stop)
                            pending -= 1
                except (OSError, ValueError, KeyError, EOFError, sqlite3.Error) as error:
                    errors.append(f'{directory.name}: {error}')
                finally:
                    if state:
                        known_states.append(state)
                        expected = set(state['manifest'].get('files', {})) or (MEASUREMENTS | DIAGNOSTICS)
                        if expected <= state['files'].keys():
                            entries.append((directory, state))
        except (OSError, ValueError, KeyError) as error:
            errors.append(str(error))
        replay_pending, replay_expired, replay_errors, replay_audit = _expire_replay(
            settings, root, entries, archive_root, now, backup_status_path,
            last_audit=previous.get('replay_audit_epoch'), stop=stop)
        errors.extend(replay_errors)
        usage = _usage(root, stop=stop)
        free = shutil.disk_usage(root).free
        blocked, prune_errors, deleted = _prune(settings, root, entries, archive_root, now, usage, free, stop=stop)
        errors.extend(prune_errors)
        retired, retire_errors = _retire_segments(settings, root, entries, archive_root, now, stop=stop)
        errors.extend(retire_errors)
        entries = [(directory, state) for directory, state in entries if state['id'] not in retired]
        known_states = [state for state in known_states if state['id'] not in retired]
        if deleted or retired or prune_errors or retire_errors:
            usage = _usage(root, stop=stop)
        free = shutil.disk_usage(root).free
        unarchived = [state for state in known_states if not state['archive'].get('verified')]
        total_duration = 0
        sampled_bytes = 0
        sampled_rows = 0
        for _, state in entries:
            _check_stop(stop)
            manifest = state['manifest']
            first, last = manifest.get('first_record_ts_ms'), manifest.get('last_record_ts_ms')
            if isinstance(first, (int, float)) and isinstance(last, (int, float)):
                duration = max(0, (last - first) / 1000)
            elif state.get('started_utc') and not manifest.get('host_clock_discontinuities'):
                duration = max(0, _seconds(state['closed_utc']) - _seconds(state['started_utc']))
            else:
                continue
            rows = sum((state['files'].get(name, {}).get('rows') or 0) for name in MEASUREMENTS)
            if rows and duration:
                total_duration += duration
                sampled_rows += rows
                sampled_bytes += sum(record['bytes'] for record in state['files'].values())
        # Startup headers, short tests and clock jumps cannot give useful growth
        # predictions. Include every stream's stored bytes once history is useful.
        byte_rate = sampled_bytes / total_duration if total_duration >= 3600 and sampled_rows >= 60 else None
        budget = settings.storage_budget_mb * 1024**2
        available = max(0, min(budget - usage, free - settings.min_free_mb * 1024**2))
        status = {
            'updated_utc': utc_now(), 'usage_bytes': usage, 'free_bytes': free,
            'budget_bytes': budget, 'reserve_bytes': settings.min_free_mb * 1024**2,
            'archive_configured': settings.archive_dir is not None,
            'archive_available': archive_root is not None, 'pending_segments': pending,
            'analysis_pending_segments': analysis_pending,
            'replay_expiry_pending_segments': replay_pending,
            'replay_audit_epoch': replay_audit,
            'replay_expired_segments': replay_expired,
            'unarchived_segments': len(unarchived), 'last_attempted_segment': last_attempted,
            'oldest_unarchived_utc': min((state['closed_utc'] for state in unarchived), default=None),
            'bytes_per_day_estimate': byte_rate * 86400 if byte_rate else None,
            'growth_sample_seconds': total_duration,
            'growth_estimate_basis': 'all recorded stream bytes in their stored representation; at least one hour and 60 measurement rows',
            'seconds_until_full_estimate': available / byte_rate if byte_rate else None,
            'cleanup_blocked_segments': blocked, 'errors': errors,
            'blocked': bool(blocked or errors or usage >= budget or free < settings.min_free_mb * 1024**2),
        }
        _check_stop(stop)
        status['reconciled_utc'] = status['updated_utc']
        # The work cursor rotates independently of the catalogue's stable order.
        states = sorted((state for _, state in entries), key=lambda item: item['id'])
        try:
            old = catalogue(root) if (root / 'catalogue.json').exists() else {}
        except ValueError:
            old = {}  # Rebuild corrupt catalogues from verified segment state.
        _check_stop(stop)
        if old.get('format_version') != 1 or old.get('segments') != states:
            _save(root / 'catalogue.json', {'format_version': 1, 'updated_utc': utc_now(), 'segments': states})
        _save(runtime / 'storage.json', status)
        return status


class _LiveInputs(NamedTuple):
    directory: Path
    usage: int
    free: int
    policy: tuple


def _live_inputs(settings, receipt):
    """Use acquisition's existing space observation as a scheduling hint only."""
    root = _safe(settings.data_dir)
    capture = _read(settings.runtime_dir / 'status.json')
    age = time.monotonic() - capture['updated_monotonic']
    log = capture['logging']
    usage = log['data_bytes']
    session, number = log['session'], log['segment']
    if (not 0 <= age < 10 or log['active'] is not True or log.get('space_check_error')
            or not 0 <= log['space_check_age_seconds'] < 60 - age
            or type(usage) is not int or not 0 <= usage < settings.storage_budget_mb * 1024**2 * .9
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', session)
            or type(number) is not int or number < 1):
        return None
    directory = _safe(root / session / f'segment-{number:06d}')
    if directory != Path(log['path']).absolute():
        return None
    manifest = _read(directory / 'manifest.json')
    if (manifest['session'] != session or manifest['segment'] != number
            or manifest.get('closed_utc') or manifest.get('error')):
        return None
    free = shutil.disk_usage(root).free
    if free < settings.min_free_mb * 1024**2:
        return None
    archive = _archive_root(settings, root)
    archive_id = None
    if archive:
        info = archive.stat()
        archive_id = (info.st_dev, info.st_ino)
    backup = None
    if settings.replay_expiry_enabled and receipt.exists():
        backup = _fingerprint(receipt)
    return _LiveInputs(directory, usage, free, (settings, archive_id, backup))


def _follow_rotation(settings, directory, status, stop):
    """Follow one observed closure. No retention uses cached catalogue entries."""
    root = _safe(settings.data_dir)
    with storage_lock(root, stop=stop):
        manifest = _closed_manifest(directory)
        if not manifest or (directory / 'lifecycle.json').exists():
            return False
        if not analysis_consumed(root, directory, manifest):
            status['analysis_pending_segments'] = 1
            return True
        state = _new_state(root, directory, manifest)
        previous = catalogue(root)
        if previous.get('format_version') != 1 or any(
                item['id'] == state['id'] for item in previous['segments']):
            return False
        _compress(root, directory, state, settings, stop=stop)
        _offload(root, directory, state, _archive_root(settings, root), settings, stop=stop)
        _check_stop(stop)
        previous['segments'].append(state)
        previous['segments'].sort(key=lambda item: item['id'])
        previous['updated_utc'] = utc_now()
        _save(root / 'catalogue.json', previous)
        status.update(analysis_pending_segments=0, last_attempted_segment=state['id'])
        if not state['archive']['verified']:
            status['unarchived_segments'] += 1
            status['oldest_unarchived_utc'] = min(status['oldest_unarchived_utc'] or state['closed_utc'],
                                                  state['closed_utc'])
        return True


class _Maintenance:
    """Only a successful, unblocked reconciliation permits lightweight polls."""

    def __init__(self):
        self.status = None

    def step(self, settings, receipt, stop):
        _check_stop(stop)
        try:
            inputs = _live_inputs(settings, receipt)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            inputs = None
        status, self.status = self.status, None  # Retry failures with a complete scan.
        if (inputs and status and time.monotonic() < self.deadline
                and inputs.policy == self.policy and self._poll(settings, inputs, status, stop)):
            if not status['blocked']:
                self.status = status
            return status
        status = maintain_storage(settings, backup_status_path=receipt, stop=stop)
        if (inputs and status and not status['blocked'] and not status['pending_segments']
                and not status['analysis_pending_segments'] and not status['replay_expired_segments']):
            self.active, self.policy = inputs.directory, inputs.policy
            self.deadline = time.monotonic() + RECONCILE_SECONDS
            self.index = _fingerprint(settings.data_dir / 'catalogue.json')
            self.status = status
        return status

    def _poll(self, settings, inputs, status, stop):
        audit = status.get('replay_audit_epoch')
        if audit is not None and not 0 <= time.time() - audit < REPLAY_AUDIT_SECONDS:
            return False
        directory, usage, free, _ = inputs
        index = settings.data_dir / 'catalogue.json'
        if not index.exists() or _fingerprint(index) != self.index:
            return False
        if directory != self.active:
            if (directory.parent != self.active.parent
                    or int(directory.name[8:]) != int(self.active.name[8:]) + 1
                    or not _follow_rotation(settings, self.active, status, stop)):
                return False
            if not status['analysis_pending_segments']:
                self.active = directory
                self.index = _fingerprint(index)
            free = shutil.disk_usage(settings.data_dir).free
        available = max(0, min(status['budget_bytes'] - usage, free - status['reserve_bytes']))
        rate = status['bytes_per_day_estimate']
        status.update(updated_utc=utc_now(), usage_bytes=usage, free_bytes=free,
                      seconds_until_full_estimate=available * 86400 / rate if rate else None,
                      blocked=free < status['reserve_bytes'])
        _check_stop(stop)
        _save(settings.runtime_dir / 'storage.json', status)
        return True


def _worker_loop(settings, config_path, stop):
    maintenance = _Maintenance()
    while not stop.is_set():
        try:
            settings = load_settings(config_path)
            maintenance.step(settings, config_path.parent / 'backup-status.json', stop)
        except _StorageStopped:
            return
        except Exception as error:
            maintenance = _Maintenance()
            # Keep the worker alive after an I/O failure, and expose a useful error.
            try:
                _save(_safe(settings.runtime_dir) / 'storage.json', {
                    'updated_utc': utc_now(), 'blocked': True, 'errors': [str(error)],
                    'archive_configured': settings.archive_dir is not None})
            except (OSError, ValueError):
                pass
        stop.wait(settings.storage_interval_seconds)


def run_storage(settings, config_path, stop=None):
    """Separate singleton worker; reload settings and respond promptly to stop."""
    stop = stop or threading.Event()
    runtime = _safe(settings.runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    fd = os.open(_safe(runtime / 'storage-worker.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('another storage worker is already running') from None
        _worker_loop(settings, config_path, stop)
    finally:
        os.close(fd)
