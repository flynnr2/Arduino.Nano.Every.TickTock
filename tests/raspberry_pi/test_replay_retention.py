from contextlib import closing
import sqlite3

from pendulum_pi import replay_retention
from pendulum_pi.config import Settings, update_settings
import pytest


FIRST = 'session/segment-000001'
SECOND = 'session/segment-000002'


@pytest.fixture
def checkpoint(tmp_path):
    path = tmp_path / 'observatory-history.sqlite3'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE analysis_state (id INTEGER PRIMARY KEY, payload TEXT)')
        db.execute('INSERT INTO analysis_state VALUES (1, ?) ', ('{}',))
        db.execute('CREATE TABLE analysis_offsets (path TEXT PRIMARY KEY, offset INTEGER)')
        db.executemany('INSERT INTO analysis_offsets VALUES (?,?)', [(FIRST, 40), (SECOND, 80)])
    return tmp_path, path


def batch(path):
    with closing(sqlite3.connect(path)) as db:
        return (db.execute('SELECT token FROM analysis_retirement_batch').fetchone()[0],
                dict(db.execute('SELECT path,offset FROM analysis_retirement_pending')))


def test_approval_requires_backup_of_frozen_batch(checkpoint, monkeypatch):
    root, db_path = checkpoint
    receipt = root / 'backup-status.json'
    token = None
    monkeypatch.setattr(replay_retention, '_backup_token', lambda _path: token)
    assert not replay_retention.approve_replay_expiry(root, {FIRST: 40}, receipt)
    first_token, first_pending = batch(db_path)
    assert first_pending == {FIRST: 40}

    assert not replay_retention.approve_replay_expiry(root, {FIRST: 40, SECOND: 80}, receipt)
    assert batch(db_path) == (first_token, first_pending)
    token = first_token
    assert replay_retention.approve_replay_expiry(root, {FIRST: 40, SECOND: 80}, receipt) == {FIRST}
    assert replay_retention.retired_replay_offset(root, FIRST) == 40
    assert replay_retention.retired_replay_offset(root, SECOND) is None
    assert replay_retention.approve_replay_expiry(root, {SECOND: 80}, receipt) == set()

    token, members = batch(db_path)
    assert token != first_token and members == {SECOND: 80}
    assert replay_retention.approve_replay_expiry(root, {SECOND: 80}, receipt) == {SECOND}
    assert replay_retention.approve_replay_expiry(root, {SECOND: 80}, receipt) == {SECOND}


def test_changed_eligibility_invalidates_backup_token(checkpoint, monkeypatch):
    root, db_path = checkpoint
    receipt = root / 'backup-status.json'
    assert not replay_retention.approve_replay_expiry(root, {FIRST: 40}, receipt)
    first_token, _ = batch(db_path)
    monkeypatch.setattr(replay_retention, '_backup_token', lambda _path: first_token)
    assert not replay_retention.approve_replay_expiry(root, {SECOND: 80, FIRST: 41}, receipt)
    assert batch(db_path)[1] == {SECOND: 80}
    assert replay_retention.retired_replay_offset(root, FIRST) is None


def test_default_retention_and_opt_in():
    assert Settings().replay_retention_days == 7
    assert not Settings().replay_expiry_enabled
    assert update_settings(Settings(), {'replay_retention_days': 90}).replay_retention_days == 90
    with pytest.raises(ValueError, match='replay_retention_days'):
        update_settings(Settings(), {'replay_retention_days': 6})
    with pytest.raises(ValueError, match='unsupported settings'):
        update_settings(Settings(), {'replay_expiry_enabled': True})


def test_wait_hint_requires_unchanged_consumed_offsets(checkpoint, monkeypatch):
    root, path = checkpoint
    receipt = root / 'backup-status.json'
    assert replay_retention.waiting_for_backup(root, receipt) == 0
    replay_retention.approve_replay_expiry(root, {FIRST: 40, SECOND: 80}, receipt)
    token, _ = batch(path)
    assert replay_retention.waiting_for_backup(root, receipt) == 2
    with monkeypatch.context() as patch:
        patch.setattr(replay_retention, '_backup_token', lambda path: token)
        assert replay_retention.waiting_for_backup(root, receipt) == 0
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('UPDATE analysis_offsets SET offset=41 WHERE path=?', (FIRST,))
    assert replay_retention.waiting_for_backup(root, receipt) == 0
