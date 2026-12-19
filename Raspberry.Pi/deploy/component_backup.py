#!/usr/bin/env python3
"""Fixed-scope, off-device component backup capture and verification.

The operator client supplies scope names, never privileged filesystem paths.
This module is stdlib-only and does not import application code.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import grp
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time

SCHEMA = 'pendulum-component-backup.v1'
CHECK = 'hashes+sqlite+component-scopes'
MANIFEST = 'COMPONENT-BACKUP.json'
CONFIG = Path('/var/lib/pendulum/config.json')
HERE = Path(__file__).resolve().parent


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _registry():
    path = HERE / 'components.py'
    if not path.exists():
        path = HERE.parents[1] / 'scripts/components.py'
    return _module('_backup_components', path).BACKUP_SCOPES


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _timestamp(now=None):
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError('Backup time must be timezone aware')
    return value.isoformat()


def _safe(path, *, absent=False):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Backup source must be an absolute fixed path')
    for parent in reversed((path, *path.parents)):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            if absent:
                continue
            raise
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('Backup path must not contain symbolic links')
        if parent != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError('Backup ancestor must be a directory')
    return path


def _read_regular(path):
    _safe(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('Backup source must be a regular file')
        raw = stream.read()
        after = os.fstat(stream.fileno())
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError('Backup source changed during reading')
    current = path.lstat()
    if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError('Backup source was replaced during reading')
    return raw


def _configuration(config_path):
    raw = _read_regular(Path(config_path))
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError('Configuration must be a JSON object')
    data = config.get('data_dir')
    if not isinstance(data, str):
        raise ValueError('Configuration requires data_dir')
    _safe(Path(data), absent=True)
    return config, _hash(raw)


def _selected(scopes, registry):
    if not isinstance(scopes, (list, tuple)) or not scopes or any(not isinstance(s, str) for s in scopes):
        raise ValueError('Supply a nonempty list of fixed backup scopes')
    if len(set(scopes)) != len(scopes) or set(scopes) - set(registry):
        raise ValueError('Unknown or duplicate component backup scope')
    return sorted(scopes)


def normalize_scopes(scopes):
    return _selected(scopes, _registry())


def _source(scope, config, config_path):
    root = scope['root']
    relative = Path(scope['path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Invalid registered backup path')
    if root == 'data':
        return _safe(Path(config['data_dir']) / relative, absent=True)
    if root == 'config' and str(relative) == 'config.json':
        return _safe(Path(config_path), absent=True)
    raise ValueError('Unknown registered backup root')


def _sqlite(path, definition):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('Component database integrity failure')
        tables = sorted(row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if 'analysis_offsets' in tables:
            raise ValueError('Component backup cannot omit analysis replay dependencies')
        required = set(definition.get('tables', ()))
        # Additional tables need an explicit registry allowance, not an inference.
        allowed = required | set(definition.get('optional_tables', ()))
        if version not in definition.get('versions', ()) or not required.issubset(tables) or set(tables) - allowed:
            raise ValueError('Unsupported component database schema')
        return {'sqlite_user_version': version, 'tables': tables}


def _revision(value=None):
    if value is None:
        value = (HERE / 'source-revision.txt').read_text().strip()
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{40}', value) is None:
        raise ValueError('Installed backup helper revision is required')
    return value


def capture(scopes, config_path=CONFIG, output=None, hostname=None, helper_revision=None, now=None):
    registry = _registry()
    scopes = _selected(scopes, registry)
    boundary = _timestamp(now)
    config, config_hash = _configuration(config_path)
    revision = _revision(helper_revision)
    pinned = _module('_component_backup_snapshot', HERE / 'backup_snapshot.py').pinned_sqlite_source
    inventory = []
    with tempfile.TemporaryDirectory(prefix='pendulum-component-') as temp:
        directory = Path(temp)
        artifacts = []
        for name in scopes:
            definition = registry[name]
            source = _source(definition, config, config_path)
            item = {'scope': name, 'source': str(source)}
            if not source.exists():
                if not definition.get('allow_absent', False):
                    raise ValueError('Required component source is absent: ' + name)
                item['state'] = 'absent'
                inventory.append(item)
                continue
            _safe(source)
            if not stat.S_ISREG(source.lstat().st_mode):
                raise ValueError('Component source is not a regular file')
            relative = 'artifacts/' + name + ('.sqlite3' if definition['kind'] == 'sqlite' else '.json')
            target = directory / Path(relative).name
            if definition['kind'] == 'sqlite':
                deadline = time.monotonic() + 60
                def progress(status, remaining, total):
                    if time.monotonic() > deadline:
                        raise TimeoutError('Component SQLite backup exceeded its time budget')
                with pinned(source) as src, closing(sqlite3.connect(target)) as dst:
                    src.backup(dst, pages=256, progress=progress, sleep=.02)
                item.update(_sqlite(target, definition))
            elif definition['kind'] == 'json':
                raw = _read_regular(source)
                if not isinstance(json.loads(raw), dict):
                    raise ValueError('Component JSON must be an object')
                if definition['root'] == 'config' and _hash(raw) != config_hash:
                    raise ValueError('Configuration artifact differs from its snapshot identity')
                target.write_bytes(raw)
            else:
                raise ValueError('Unsupported registered backup kind')
            raw = target.read_bytes()
            item.update(state='present', path=relative, sha256=_hash(raw), size=len(raw))
            inventory.append(item)
            artifacts.append((relative, raw))
        # Config identity cannot silently change while resolving component paths.
        if _configuration(config_path)[1] != config_hash:
            raise ValueError('Configuration changed during component snapshot')
        for item in inventory:
            if item['state'] == 'absent' and _safe(Path(item['source']), absent=True).exists():
                raise ValueError('Component source appeared during snapshot')
        metadata = dict(schema=SCHEMA, scopes=scopes, scope_inventory=inventory,
                        hostname=hostname or socket.gethostname(), source_config_sha256=config_hash,
                        helper_revision=revision, snapshot_boundary_utc=boundary,
                        registry_sha256=_hash(_canonical(registry)))
        output = output if output is not None else sys.stdout.buffer
        with tarfile.open(fileobj=output, mode='w|') as archive:
            for name, raw in [(MANIFEST, _canonical(metadata)), *artifacts]:
                info = tarfile.TarInfo(name)
                info.size = len(raw)
                info.mode = 0o600
                archive.addfile(info, io.BytesIO(raw))
        output.flush()
        return metadata


def _inventory(value, registry):
    if not isinstance(value, dict):
        raise ValueError('Component backup metadata must be a JSON object')
    scopes = _selected(value.get('scopes'), registry)
    if value.get('schema') != SCHEMA or value.get('registry_sha256') != _hash(_canonical(registry)):
        raise ValueError('Unsupported component backup schema or registry')
    rows = value.get('scope_inventory')
    if not isinstance(rows, list) or len(rows) != len(scopes):
        raise ValueError('Component inventory does not cover requested scopes')
    if [row.get('scope') for row in rows if isinstance(row, dict)] != scopes:
        raise ValueError('Component inventory scopes differ')
    for row in rows:
        definition = registry[row['scope']]
        if row.get('state') == 'absent':
            if not definition.get('allow_absent', False) or any(k in row for k in ('path', 'sha256', 'size')):
                raise ValueError('Invalid absent component source')
        elif row.get('state') == 'present':
            expected = 'artifacts/' + row['scope'] + ('.sqlite3' if definition['kind'] == 'sqlite' else '.json')
            if row.get('path') != expected or type(row.get('size')) is not int or row['size'] < 0:
                raise ValueError('Invalid component artifact inventory')
            if re.fullmatch('[0-9a-f]{64}', str(row.get('sha256', ''))) is None:
                raise ValueError('Invalid component artifact hash')
            if definition['root'] == 'config' and row['sha256'] != value.get('source_config_sha256'):
                raise ValueError('Configuration artifact differs from its snapshot identity')
            if definition['kind'] == 'sqlite':
                tables = row.get('tables')
                required = set(definition.get('tables', ()))
                allowed = required | set(definition.get('optional_tables', ()))
                if (type(row.get('sqlite_user_version')) is not int
                        or row['sqlite_user_version'] not in definition.get('versions', ())
                        or not isinstance(tables, list)
                        or any(not isinstance(table, str) for table in tables)
                        or len(set(tables)) != len(tables)
                        or not required.issubset(tables) or set(tables) - allowed
                        or 'analysis_offsets' in tables):
                    raise ValueError('Unsupported component inventory database schema')
        else:
            raise ValueError('Invalid component source state')
    return scopes, rows


def verify_restored(root, expected_scopes=None):
    root = Path(root).absolute()
    _safe(root)
    raw = _read_regular(root / MANIFEST)
    metadata = json.loads(raw)
    registry = _registry()
    scopes, rows = _inventory(metadata, registry)
    if expected_scopes is not None and scopes != _selected(expected_scopes, registry):
        raise ValueError('Restored component scopes differ from requested scopes')
    expected = {MANIFEST} | {row['path'] for row in rows if row['state'] == 'present'}
    files = set()
    for path in root.rglob('*'):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError('Unexpected restored component file type')
        if stat.S_ISREG(info.st_mode):
            files.add(path.relative_to(root).as_posix())
        elif path.relative_to(root).as_posix() != 'artifacts':
            raise ValueError('Unexpected restored component directory')
    if files != expected:
        raise ValueError('Restored component archive coverage differs')
    for row in rows:
        if row['state'] == 'absent':
            continue
        path = root / row['path']
        content = _read_regular(path)
        if len(content) != row['size'] or _hash(content) != row['sha256']:
            raise ValueError('Restored component bytes differ')
        definition = registry[row['scope']]
        if definition['kind'] == 'sqlite':
            observed = _sqlite(path, definition)
            if any(row.get(k) != v for k, v in observed.items()):
                raise ValueError('Restored component schema differs')
        elif not isinstance(json.loads(content), dict):
            raise ValueError('Restored component JSON is not an object')
    _revision(metadata.get('helper_revision'))
    if re.fullmatch('[0-9a-f]{64}', str(metadata.get('source_config_sha256', ''))) is None:
        raise ValueError('Missing component configuration identity')
    return dict(metadata, recovery_check=CHECK, manifest_sha256=_hash(raw))


def validate_receipt(value, config_path=CONFIG, now=None, hostname=None, max_age=3600):
    registry = _registry()
    scopes, rows = _inventory(value, registry)
    if value.get('state') != 'verified' or value.get('recovery_check') != CHECK or value.get('hostname') != (hostname or socket.gethostname()):
        raise ValueError('Verified same-host component receipt required')
    for field, pattern in (('snapshot_id', '[a-f0-9]{8,64}'), ('manifest_sha256', '[a-f0-9]{64}')):
        if re.fullmatch(pattern, str(value.get(field, ''))) is None:
            raise ValueError('Invalid component receipt identifier')
    current = now or datetime.now(timezone.utc)
    verified = datetime.fromisoformat(str(value.get('verified_utc', '')).replace('Z', '+00:00'))
    boundary = datetime.fromisoformat(str(value.get('snapshot_boundary_utc', '')).replace('Z', '+00:00'))
    if current.tzinfo is None or verified.tzinfo is None or boundary.tzinfo is None:
        raise ValueError('Component receipt times must include timezones')
    if not boundary <= verified <= current or (current - boundary).total_seconds() > max_age:
        raise ValueError('Component backup receipt is stale or has invalid times')
    _revision(value.get('helper_revision'))
    config, config_hash = _configuration(config_path)
    if value.get('source_config_sha256') != config_hash:
        raise ValueError('Component receipt configuration identity differs')
    for row in rows:
        source = _source(registry[row['scope']], config, config_path)
        if row.get('source') != str(source):
            raise ValueError('Component receipt source identity differs')
        if row['state'] == 'present':
            if not source.exists():
                raise ValueError('Previously present component source is absent')
            if not stat.S_ISREG(source.lstat().st_mode):
                raise ValueError('Current component source must be a regular file')
        if row['state'] == 'absent' and source.exists():
            raise ValueError('Previously absent component source now exists')
    return value


def publish_receipt(value, state_root=Path('/var/lib/pendulum'), config_path=CONFIG, **kwargs):
    validate_receipt(value, config_path=config_path, **kwargs)
    root = _safe(Path(state_root))
    root_info = root.stat()
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_mode & 0o022:
        raise ValueError('Unsafe component receipt state root')
    directory = root / 'component-backup-status'
    if not directory.exists():
        directory.mkdir(mode=0o750)
        os.chown(directory, 0, grp.getgrnam('pendulum').gr_gid)
    _safe(directory)
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('Unsafe component receipt directory')
    for scope in value['scopes']:
        fd, name = tempfile.mkstemp(prefix='.receipt-', dir=directory)
        try:
            with os.fdopen(fd, 'w') as stream:
                os.fchown(stream.fileno(), 0, grp.getgrnam('pendulum').gr_gid)
                os.fchmod(stream.fileno(), 0o640)
                stream.write(json.dumps(value, indent=2) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, directory / (scope + '.json'))
        finally:
            if os.path.exists(name):
                os.unlink(name)
    for path in (directory, root):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def coverage_from_full(root, manifest, baseline):
    """Derive only inventory-backed, schema-verified full snapshot coverage."""
    try:
        root = Path(root).absolute()
        registry = _registry()
        config_path = root / 'var/lib/pendulum/config.json'
        raw = _read_regular(config_path)
        config = json.loads(raw)
        if not isinstance(config, dict):
            return None
        revision = baseline.get('helper_revision')
        _revision(revision)
        entries = {item['path']: item for item in manifest['entries']}
        config_entry = entries.get('var/lib/pendulum/config.json', {})
        if config_entry.get('sha256') != _hash(raw) or config_entry.get('bytes') != len(raw):
            return None
        inventory = []
        for name in sorted(registry):
            definition = registry[name]
            source = (Path(config['data_dir']) / definition['path'] if definition['root'] == 'data'
                      else CONFIG)
            if not source.is_absolute() or '..' in source.parts:
                return None
            relative = source.as_posix().lstrip('/')
            entry = entries.get(relative)
            # A full inventory does not prove an absent file at its boundary.
            if entry is None:
                continue
            path = root / relative
            content = _read_regular(path)
            if entry.get('sha256') != _hash(content) or entry.get('bytes') != len(content):
                return None
            item = dict(scope=name, state='present', source=str(source),
                        path='artifacts/' + name + ('.sqlite3' if definition['kind'] == 'sqlite' else '.json'),
                        sha256=_hash(content), size=len(content))
            if definition['kind'] == 'sqlite':
                if entry.get('kind') != 'sqlite-online-snapshot':
                    return None
                item.update(_sqlite(path, definition))
            elif not isinstance(json.loads(content), dict):
                return None
            inventory.append(item)
        if not inventory:
            return None
        return dict(schema=SCHEMA, recovery_check=CHECK,
                    scopes=[item['scope'] for item in inventory], scope_inventory=inventory,
                    source_config_sha256=_hash(raw), helper_revision=revision,
                    registry_sha256=_hash(_canonical(registry)), hostname=baseline['hostname'],
                    snapshot_boundary_utc=baseline['snapshot_boundary_utc'])
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('stream', 'receipt'))
    args = parser.parse_args(argv)
    if os.geteuid() != 0 or sys.platform != 'linux':
        raise SystemExit('Run the installed fixed component helper as administrator on Linux')
    os.umask(0o077)
    raw = sys.stdin.buffer.read(65537)
    if len(raw) > 65536:
        raise ValueError('Component backup request too large')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Component backup request must be an object')
    if args.mode == 'stream':
        if set(value) != {'scopes'}:
            raise ValueError('Component stream accepts fixed scopes only')
        snapshot = _module('_component_backup_snapshot', HERE / 'backup_snapshot.py')
        with snapshot.snapshot_admission():
            capture(value['scopes'])
    else:
        publish_receipt(value)
        print('Verified off-device component receipt recorded.')


if __name__ == '__main__':
    main()
