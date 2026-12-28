"""Single UART owner. Only acknowledged journal rows may be reclaimed."""
from __future__ import annotations

import argparse
from contextlib import closing
import fcntl
import json
from pathlib import Path
import queue
import secrets
import shutil
import signal
import socket
import sqlite3
import threading
import time

from .commands import IDENT, validate_command
from .common import atomic_json, boot_id, notify_watchdog, read_json
from .config import MEASUREMENT_FIELDS, OPTICAL_GEOMETRY_FIELDS, load_settings
from .transport import Reader

DATABASE = 'nano-inbox.sqlite3'
CONTROL = 'nano-control.sock'
LIVE = 'nano-monitor.sock'
STATUS = 'nano-receiver.json'
ACK = 'nano-consumed.json'
CHECKPOINT = 'nano-session.json'
JOURNAL_MIB = 128


def checkpoint_manifest(data):
    """Find the replay boundary even after a legacy recorder ran during rollback."""
    pointer = read_json(data / CHECKPOINT)
    if not pointer:
        return None
    directory = data / pointer['session'] / f"segment-{pointer['segment']:06d}"
    manifest = json.loads((directory / 'manifest.json').read_text())
    if (manifest['session'], manifest['segment']) != (pointer['session'], pointer['segment']):
        raise ValueError('Nano checkpoint manifest identity mismatch')
    return manifest


def open_journal(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(settings.data_dir / DATABASE, timeout=2)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    page_size = db.execute('PRAGMA page_size').fetchone()[0]
    db.execute(f'PRAGMA max_page_count={JOURNAL_MIB * 1024**2 // page_size}')
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS journal (identity TEXT PRIMARY KEY)')
        if db.execute('SELECT identity FROM journal').fetchone() is None:
            db.execute('INSERT INTO journal VALUES (?)', (secrets.token_hex(16),))
        db.execute('''CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, boot TEXT, kind TEXT, raw BLOB,
            mono REAL, epoch REAL, generation INTEGER, fragment INTEGER,
            command_id TEXT, detail TEXT, settings TEXT)''')
        # A restored backup can pair an earlier SQLite snapshot with later
        # committed outputs. Never allocate a new receipt below that frontier.
        manifest = checkpoint_manifest(settings.data_dir)
        cursor = (manifest or {}).get('nano_cursor')
        if cursor and cursor['identity'] == db.execute('SELECT identity FROM journal').fetchone()[0]:
            row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            if row is None:
                db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES ('events',?)", (cursor['id'],))
            elif row[0] < cursor['id']:
                db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='events'", (cursor['id'],))
    return db


def append(db, batch, boot, settings):
    """Commit a bounded batch, retaining wire bytes and original receipt clocks."""
    fields = {key: getattr(settings, key) for key in MEASUREMENT_FIELDS}
    fields.update((key, value) for key in OPTICAL_GEOMETRY_FIELDS
                  if (value := getattr(settings, key)) is not None)
    context = json.dumps(fields)
    with db:
        db.executemany('''INSERT INTO events
            (boot,kind,raw,mono,epoch,generation,fragment,command_id,detail,settings)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            [(boot, event.kind, event.raw, event.mono, event.epoch, event.generation,
              event.fragment, event.command_id, event.detail, context) for event in batch])


def prune(db, runtime, identity):
    ack = read_json(runtime / ACK, {})
    if ack.get('identity') == identity and type(ack.get('id')) is int:
        with db:
            db.execute('DELETE FROM events WHERE id IN '
                       '(SELECT id FROM events WHERE id <= ? ORDER BY id LIMIT 2048)', (ack['id'],))


def handle_controls(channel, reader):
    """Datagrams are single-use. A late request cannot cross a UART connection."""
    for _ in range(32):
        try:
            data = channel.recv(1024)
        except BlockingIOError:
            break
        try:
            action, generation, ident, command = json.loads(data)
            if generation != reader.generation or not reader.connected:
                continue
            if action == 'ready':
                reader.mark_ready(generation)
            elif action == 'metadata':
                reader.ready.clear()
            elif action == 'reconnect':
                reader.reconnect.set()
            elif action == 'command' and IDENT.fullmatch(ident) and reader.ready.is_set():
                reader.commands.put_nowait((ident, validate_command(command), generation))
        except (ValueError, TypeError, queue.Full):
            continue


def monitor(channel, runtime, batch):
    # When the operator pauses logging, live monitoring goes through /run only.
    for event in batch:
        try:
            payload = dict(vars(event), raw=event.raw.hex())
            channel.sendto(json.dumps(payload).encode(), str(runtime / LIVE))
        except OSError:
            return


def receive(settings, config, stop, reader, db, channel):
    runtime = settings.runtime_dir
    identity = db.execute('SELECT identity FROM journal').fetchone()[0]
    boot = boot_id()
    reader.generation = secrets.randbits(48)
    reader.start()
    next_status = next_prune = 0
    batch = []
    error = None
    try:
        while True:
            handle_controls(channel, reader)
            if stop.is_set():
                reader.stop.set()
            now = time.monotonic()
            if now >= next_status:
                try:
                    updated = load_settings(config)
                    if updated.data_dir == settings.data_dir and updated.runtime_dir == runtime:
                        settings = updated
                except (OSError, ValueError, TypeError):
                    pass  # Retain the last validated configuration.
                first, last = db.execute('SELECT (SELECT min(id) FROM events), '
                                         '(SELECT max(id) FROM events)').fetchone()
                atomic_json(runtime / STATUS, dict(
                    identity=identity, boot_id=boot, updated_monotonic=now,
                    first_id=first, last_id=last, logging_enabled=settings.logging_enabled,
                    error=error, transport=reader.snapshot()))
                notify_watchdog()
                next_status = now + .5
            if now >= next_prune:
                prune(db, runtime, identity)
                next_prune = now + 15
            if not batch:
                try:
                    batch.append(reader.events.get(timeout=.1))
                except queue.Empty:
                    if reader.done.is_set():
                        if reader.error and not stop.is_set():
                            raise RuntimeError(reader.error)
                        return
                    continue
                deadline = time.monotonic() + .15
                while len(batch) < 128:
                    try:
                        batch.append(reader.events.get(timeout=max(0, deadline - time.monotonic())))
                    except queue.Empty:
                        break
                if not settings.logging_enabled:
                    monitor(channel, runtime, batch)
                    batch.clear()
                    continue
            try:
                if shutil.disk_usage(settings.data_dir).free < settings.min_free_mb * 1024**2:
                    raise OSError('Raw journal reached minimum free space')
                append(db, batch, boot, settings)
                batch.clear()
                error = None
            except (OSError, sqlite3.Error) as exc:
                # Preserve this batch in memory and report pressure. Never evict
                # unconsumed input to make space for newer arrivals.
                error = str(exc)
                if stop.wait(.25):
                    raise
    finally:
        reader.stop.set()
        reader.join(timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    settings = load_settings(args.config)
    runtime = settings.runtime_dir
    runtime.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with (runtime / 'nano-raw.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(open_journal(settings)) as db, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
            (runtime / CONTROL).unlink(missing_ok=True)
            channel.bind(str(runtime / CONTROL))
            channel.setblocking(False)
            receive(settings, args.config, stop, Reader(settings), db, channel)


if __name__ == '__main__':
    main()
