"""Pinned backup reads create WAL sidecars under each SQLite source's owner."""
import ast
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/backup_snapshot.py'


def helper(os_api=os, sqlite_api=sqlite3):
    # The fixed stream command deliberately runs at top level. Extract the
    # exact maintained helper without executing systemd/disk/backup operations.
    source = ast.parse(SCRIPT.read_text())
    function = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'pinned_sqlite_source')
    namespace = dict(contextmanager=contextmanager, os=os_api, sqlite3=sqlite_api, stat=stat)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SCRIPT), 'exec'), namespace)
    return namespace['pinned_sqlite_source']


@pytest.fixture
def modeled():
    state = {'uid': 0, 'gid': 42}
    calls = []
    def set_uid(value):
        calls.append(('uid', value)); state['uid'] = value
    def set_gid(value):
        calls.append(('gid', value)); state['gid'] = value
    os_api = SimpleNamespace(geteuid=lambda: state['uid'], getegid=lambda: state['gid'],
                             seteuid=set_uid, setegid=set_gid)
    info = SimpleNamespace(st_mode=stat.S_IFREG | 0o640, st_uid=1001, st_gid=1002)
    path = SimpleNamespace(stat=lambda **kwargs: info, as_uri=lambda: 'file:///synthetic/source.sqlite3')
    return state, calls, os_api, info, path


def test_source_owner_is_effective_through_connect_and_pinning_then_root_resumes(modeled):
    state, calls, os_api, _, path = modeled
    class Connection:
        def execute(self, sql):
            assert state == {'uid': 1001, 'gid': 1002}
            calls.append(('sql', sql))
            return self
        def fetchone(self):
            assert state == {'uid': 1001, 'gid': 1002}
            return None
        def close(self):
            calls.append(('close', dict(state)))
    connection = Connection()
    def connect(database, **kwargs):
        assert state == {'uid': 1001, 'gid': 1002}
        assert database.endswith('?mode=ro') and kwargs == {'uri': True, 'timeout': 5}
        return connection
    with helper(os_api, SimpleNamespace(connect=connect))(path) as observed:
        assert observed is connection
        assert state == {'uid': 0, 'gid': 42}
    assert calls[:2] == [('gid', 1002), ('uid', 1001)]
    assert calls[-3:] == [('uid', 0), ('gid', 42), ('close', {'uid': 0, 'gid': 42})]


@pytest.mark.parametrize('failure', ['connect', 'begin', 'pin', 'consumer', 'change_uid', 'change_gid'])
def test_exception_restores_both_effective_credentials_and_closes_source(modeled, failure):
    state, calls, os_api, _, path = modeled
    closed = []
    class Connection:
        def execute(self, sql):
            if (failure == 'begin' and sql == 'BEGIN') or (failure == 'pin' and sql.startswith('SELECT')):
                raise RuntimeError('Synthetic failure')
            return self
        def fetchone(self): return None
        def close(self): closed.append(True)
    def connect(*args, **kwargs):
        if failure == 'connect': raise RuntimeError('Synthetic failure')
        return Connection()
    if failure in {'change_uid', 'change_gid'}:
        name = 'seteuid' if failure == 'change_uid' else 'setegid'
        original = getattr(os_api, name)
        target = 1001 if failure == 'change_uid' else 1002
        def fail_once(value):
            if value == target: raise RuntimeError('Synthetic failure')
            original(value)
        setattr(os_api, name, fail_once)
    with pytest.raises(RuntimeError, match='Synthetic failure'):
        with helper(os_api, SimpleNamespace(connect=connect))(path):
            assert state == {'uid': 0, 'gid': 42}
            if failure == 'consumer': raise RuntimeError('Synthetic failure')
    assert state == {'uid': 0, 'gid': 42}
    assert closed == ([True] if failure in {'begin', 'pin', 'consumer'} else [])


def test_legacy_root_owned_source_keeps_root_effective_identity(modeled):
    state, calls, os_api, info, path = modeled
    info.st_uid = 0; info.st_gid = 0
    class Connection:
        def execute(self, sql):
            assert state == {'uid': 0, 'gid': 0}
            return self
        def fetchone(self): return None
        def close(self): pass
    with helper(os_api, SimpleNamespace(connect=lambda *args, **kwargs: Connection()))(path):
        assert state == {'uid': 0, 'gid': 42}
    assert all(value == 0 for kind, value in calls if kind == 'uid')


def test_pinned_wal_snapshot_contains_committed_boundary_and_connection_closes(tmp_path):
    source = tmp_path / 'source.sqlite3'; target = tmp_path / 'snapshot.sqlite3'
    with closing(sqlite3.connect(source)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE events (value TEXT)')
        writer.execute("INSERT INTO events VALUES ('before boundary')"); writer.commit()
        original_main = source.read_bytes()
        with helper()(source) as pinned, closing(sqlite3.connect(target)) as destination:
            writer.execute("INSERT INTO events VALUES ('after boundary')"); writer.commit()
            pinned.backup(destination)
            destination.execute('PRAGMA journal_mode=DELETE')
            assert destination.execute('SELECT value FROM events').fetchall() == [('before boundary',)]
        with pytest.raises(sqlite3.ProgrammingError): pinned.execute('SELECT 1')
        assert source.read_bytes() == original_main
        assert writer.execute('SELECT COUNT(*) FROM events').fetchone() == (2,)
    with closing(sqlite3.connect(target.as_uri() + '?immutable=1', uri=True)) as restored:
        assert restored.execute('PRAGMA quick_check').fetchone() == ('ok',)
        assert restored.execute('SELECT value FROM events').fetchall() == [('before boundary',)]


def test_cold_wal_sidecars_have_source_owner_and_source_remains_writable(tmp_path):
    source = tmp_path / 'logbook.sqlite3'
    with closing(sqlite3.connect(source)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('CREATE TABLE events (value TEXT)'); writer.commit()
    assert not Path(str(source) + '-wal').exists()
    with helper()(source):
        for suffix in ('-wal', '-shm'):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists(): assert sidecar.stat().st_uid == source.stat().st_uid
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("INSERT INTO events VALUES ('writable after backup')"); writer.commit()
        assert writer.execute('SELECT COUNT(*) FROM events').fetchone() == (1,)


def test_backup_loop_opens_source_only_through_pinning_helper():
    tree = ast.parse(SCRIPT.read_text())
    outside_helper = ast.Module(body=[node for node in tree.body if not
        (isinstance(node, ast.FunctionDef) and node.name == 'pinned_sqlite_source')], type_ignores=[])
    sqlite_calls = [node for node in ast.walk(outside_helper) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'sqlite3' and node.func.attr == 'connect']
    assert len(sqlite_calls) == 1
    assert isinstance(sqlite_calls[0].args[0], ast.Name) and sqlite_calls[0].args[0].id == 'target'
