"""Bind replay retirement to the exact batch verified in an off-device backup."""
from contextlib import closing
import json
import os
import re
import socket
import sqlite3
import stat
from uuid import uuid4


def _backup_token(path):
    """Only the station's privileged full-backup receipt can approve a batch."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return None
            value = json.loads(stream.read(65537)) if info.st_size <= 65536 else None
    except (OSError, UnicodeError, ValueError):
        return None
    if (isinstance(value, dict) and value.get('state') == 'verified'
            and value.get('hostname') == socket.gethostname()
            and value.get('recovery_check') == 'hashes+sqlite+enriched-records+analysis-offsets'
            and value.get('schema') != 'pendulum-component-backup.v1' and 'scopes' not in value):
        token = value.get('replay_retirement_token')
        if isinstance(token, str) and re.fullmatch(r'[a-f0-9]{32}', token):
            return token
    return None


def _database(root, mode):
    path = root / 'observatory-history.sqlite3'
    if path.is_symlink():
        raise ValueError('Analysis database cannot be a symlink')
    return sqlite3.connect(path.absolute().as_uri() + f'?mode={mode}', uri=True, timeout=.05)


def retired_replay_offset(root, identity):
    """Keep the original consumed cursor so live analysis never replays retired input."""
    if not (root / 'observatory-history.sqlite3').exists():
        return None
    with closing(_database(root, 'ro')) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_retired'").fetchone():
            row = db.execute('SELECT r.offset FROM analysis_retired r JOIN analysis_offsets a '
                             'ON a.path=r.path AND a.offset=r.offset WHERE r.path=?', (identity,)).fetchone()
            return row[0] if row else None
    return None


def waiting_for_backup(root, receipt_path):
    """Count an intact frozen batch that cannot yet be approved.

    A scheduling hint only. Never use it to authorise a deletion. Missing
    evidence or changed offsets require normal discovery and verification.
    """
    if not (root / 'observatory-history.sqlite3').exists():
        return 0
    with closing(_database(root, 'ro')) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='analysis_retirement_batch'").fetchone():
            return 0
        row = db.execute(
            'SELECT b.token, count(*), count(a.path), count(r.path) '
            'FROM analysis_retirement_batch b CROSS JOIN analysis_retirement_pending p '
            'LEFT JOIN analysis_offsets a ON a.path=p.path AND a.offset=p.offset '
            'LEFT JOIN analysis_retired r ON r.path=p.path '
            'WHERE b.id=1 AND EXISTS (SELECT 1 FROM analysis_state WHERE id=1) '
            'GROUP BY b.token').fetchone()
    if not row:
        return 0
    token, pending, consumed, retired = row
    if not (0 < pending <= 32 and pending == consumed and not retired):
        return 0
    return pending if token != _backup_token(receipt_path) else 0


def approve_replay_expiry(root, candidates, receipt_path):
    """Stage verified archive candidates and commit approvals before removing payloads.

    Each batch is frozen under a unique token. The backup client issues the token
    only after validating those exact offsets and archive packages from its restore.
    A change in eligibility invalidates the old batch. Approved rows survive a
    crash during deletion and are never reused for a different segment or offset.
    """
    if not candidates or receipt_path is None:
        return set()
    token = _backup_token(receipt_path)
    with closing(_database(root, 'rw')) as db, db:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS analysis_retired (path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS analysis_retirement_pending '
                   '(path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS analysis_retirement_batch '
                   '(id INTEGER PRIMARY KEY CHECK(id=1), token TEXT NOT NULL)')
        approved, eligible = set(), {}
        if db.execute('SELECT 1 FROM analysis_state WHERE id=1').fetchone():
            for identity, offset in candidates.items():
                cursor = db.execute('SELECT offset FROM analysis_offsets WHERE path=?', (identity,)).fetchone()
                if cursor != (offset,):
                    continue
                retired = db.execute('SELECT offset FROM analysis_retired WHERE path=?', (identity,)).fetchone()
                if retired == (offset,):
                    approved.add(identity)
                elif retired is None:
                    eligible[identity] = offset

        pending = dict(db.execute('SELECT path,offset FROM analysis_retirement_pending'))
        batch = db.execute('SELECT token FROM analysis_retirement_batch WHERE id=1').fetchone()
        if batch and pending and all(eligible.get(path) == offset for path, offset in pending.items()):
            if batch[0] != token:
                return approved
            db.executemany('INSERT INTO analysis_retired VALUES (?,?)', pending.items())
            approved.update(pending)
            eligible = {path: offset for path, offset in eligible.items() if path not in pending}

        db.execute('DELETE FROM analysis_retirement_pending')
        db.execute('DELETE FROM analysis_retirement_batch')
        if eligible:
            db.execute('INSERT INTO analysis_retirement_batch VALUES (1,?)', (uuid4().hex,))
            db.executemany('INSERT INTO analysis_retirement_pending VALUES (?,?)', eligible.items())
        return approved
