"""Optical calibration for the analysis-input journal.

Only enrichment and the dashboard access this database. A save holds an
exclusive transaction while it reads the raw journal's committed frontier.
Enrichment cannot resolve a newer receipt until that calibration is visible.
The raw writer never takes a lock on this database.
"""
from contextlib import closing
import sqlite3

from .config import OPTICAL_GEOMETRY_FIELDS, optical_geometry
from .raw_capture import DATABASE as RAW_DATABASE
from .storage import storage_lock


DATABASE = 'analysis-optical-calibration.sqlite3'
SCHEMA = """
    CREATE TABLE revisions (
        id INTEGER PRIMARY KEY,
        journal TEXT NOT NULL,
        after_receipt INTEGER NOT NULL,
        optical_path_mm REAL,
        pivot_to_beam_mm REAL
    )
"""
LATEST = 'SELECT optical_path_mm, pivot_to_beam_mm FROM revisions ORDER BY id DESC LIMIT 1'


def _latest(db):
    return db.execute(LATEST).fetchone()


def _journal_frontier(data_dir):
    path = data_dir / RAW_DATABASE
    try:
        path.stat()
    except FileNotFoundError:
        # A calibration may be set before starting capture or in demo mode.
        return '', 0
    # Acknowledgement can prune every event while leaving the allocation frontier.
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.5)) as db:
        row = db.execute("""SELECT identity, COALESCE(
            (SELECT seq FROM sqlite_sequence WHERE name='events'), 0) FROM journal""").fetchone()
    if row is None:
        raise ValueError('Raw Nano journal has no receipt identity')
    return row


def geometry_at(data_dir, journal='', receipt_id=0):
    """Return the applicable revision, or None to use the captured legacy context."""
    path = data_dir / DATABASE
    try:
        path.stat()
    except FileNotFoundError:
        return None
    # Allow SQLite to recover an interrupted calibration save's rollback journal.
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=.5)) as db:
        db.execute('BEGIN')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            return None  # A concurrent initial save has not created the schema yet.
        if version != 1:
            raise ValueError('Unsupported optical calibration database')
        if receipt_id:
            known = db.execute('SELECT 1 FROM revisions WHERE journal=? LIMIT 1', (journal,)).fetchone()
            if known:
                return db.execute("""SELECT optical_path_mm, pivot_to_beam_mm FROM revisions
                    WHERE journal=? AND after_receipt<? ORDER BY after_receipt DESC, id DESC LIMIT 1
                    """, (journal, receipt_id)).fetchone()
        # A new raw journal inherits the current station calibration.
        return _latest(db)


def saved_geometry(settings):
    dimensions = geometry_at(settings.data_dir)
    if dimensions is None:
        dimensions = tuple(getattr(settings, key) for key in OPTICAL_GEOMETRY_FIELDS)
    return dict(zip(OPTICAL_GEOMETRY_FIELDS, dimensions))


def save_geometry(settings, changes):
    optical_geometry(changes)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    # Full backups hold the shared storage lock across both database snapshots.
    with (storage_lock(settings.data_dir, blocking=False),
          closing(sqlite3.connect(settings.data_dir / DATABASE, timeout=.5)) as db, db):
        # With a rollback journal, EXCLUSIVE fences readers as well as writers.
        db.execute('PRAGMA journal_mode=DELETE').fetchone()
        db.execute('PRAGMA synchronous=EXTRA')
        db.execute('BEGIN EXCLUSIVE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            db.execute(SCHEMA)
            db.execute('CREATE INDEX receipt_frontier ON revisions (journal, after_receipt, id)')
            db.execute('PRAGMA user_version=1')
        elif version != 1:
            raise ValueError('Unsupported optical calibration database')
        before = _latest(db)
        defaults = {key: getattr(settings, key) for key in OPTICAL_GEOMETRY_FIELDS}
        if before is not None:
            defaults = dict(zip(OPTICAL_GEOMETRY_FIELDS, before))
        dimensions = optical_geometry({**defaults, **changes})
        if dimensions == before:
            return
        journal, frontier = _journal_frontier(settings.data_dir)
        insert = 'INSERT INTO revisions (journal, after_receipt, optical_path_mm, pivot_to_beam_mm) VALUES (?,?,?,?)'
        # Preserve the inherited value for a replacement journal's earlier receipts.
        if before is not None and not db.execute('SELECT 1 FROM revisions WHERE journal=? LIMIT 1',
                                                 (journal,)).fetchone():
            db.execute(insert, (journal, 0, *before))
        db.execute(insert, (journal, frontier, *dimensions))
