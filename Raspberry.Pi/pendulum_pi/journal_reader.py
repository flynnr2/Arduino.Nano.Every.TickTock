"""Replay only committed Nano receipts. The serial owner never waits for this worker."""
from __future__ import annotations

from contextlib import closing
import json
import queue
import socket
import sqlite3
import time

from .common import read_json
from .raw_capture import CONTROL, DATABASE, LIVE, STATUS
from .transport import Input, Reader


def latest_segment(data):
    session = read_json(data / 'last_session.json', {}).get('session')
    if not session:
        return None
    directory = data / session
    segments = sorted(directory.glob('segment-*'), reverse=True)
    for segment in segments:
        path = segment / 'manifest.json'
        if path.exists():
            manifest = json.loads(path.read_text())
            if manifest['session'] != session:
                raise ValueError('Journal checkpoint belongs to a different session')
            if 'nano_cursor' in manifest:
                manifest['last_segment'] = int(segments[0].name.split('-')[1])
                return manifest
    return None


class JournalReader(Reader):
    """Use the existing bounded queue, with backpressure confined to replay."""

    def __init__(self, settings):
        super().__init__(settings)
        self.name = 'journal-reader'
        self.identity = None
        self.position = 0
        self.transport = {}
        self.raw_error = None
        self.raw_last_id = None
        self.validated_generation = None

    def mark_ready(self, generation):
        # Metadata may reach the journal just before its transport heartbeat.
        self.validated_generation = generation
        self.ready.set()
        return generation == self.generation and self.connected

    def snapshot(self):
        result = super().snapshot()
        result.update(self.transport)
        result.update(queued=self.events.qsize() + self.transport.get('queued', 0),
                      raw_journal_error=self.raw_error, raw_journal_id=self.raw_last_id)
        return result

    def _status(self):
        status = read_json(self.settings.runtime_dir / STATUS, {})
        live = 0 <= time.monotonic() - status.get('updated_monotonic', -10) < 5
        transport = dict(status.get('transport', {}))
        self.raw_error = status.get('error') if live else 'Raw receiver heartbeat missing'
        self.raw_last_id = status.get('last_id')
        self.dropped_events = transport.get('dropped_events', self.dropped_events)
        self.dropped_bytes = transport.get('dropped_bytes', self.dropped_bytes)
        self.connected = live and transport.get('connected', False)
        self.generation = transport.get('generation', self.generation)
        transport.update(connected=self.connected, generation=self.generation)
        if self.raw_error:
            transport['error'] = self.raw_error
        self.transport = transport

    def _controls(self, channel):
        action = 'metadata'
        if self.reconnect.is_set():
            action = 'reconnect'
        elif self.ready.is_set() and self.validated_generation == self.generation:
            action = 'ready'
        address = str(self.settings.runtime_dir / CONTROL)
        try:
            channel.sendto(json.dumps([action, self.generation, '', '']).encode(), address)
            if action == 'reconnect':
                self.reconnect.clear()
            if action == 'ready':
                ident, command, generation = self.commands.get_nowait()
                channel.sendto(json.dumps(['command', generation, ident, command]).encode(), address)
        except (queue.Empty, OSError):
            # Never resend a command whose delivery is uncertain. Commands owns
            # the acknowledgement timeout and reconnect policy.
            return

    def _follow(self, db, channel):
        # systemd orders process creation. The file can appear before the
        # writer has committed its schema transaction on the first start.
        while not db.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone():
            if self.stop.wait(.1):
                return
        identity, = db.execute('SELECT identity FROM journal').fetchone()
        if self.identity and self.identity != identity:
            raise RuntimeError('Nano journal identity changed, inspect the saved cursor')
        self.identity = identity
        next_status = 0
        while not self.stop.is_set():
            if time.monotonic() >= next_status:
                self._status()
                self._controls(channel)
                next_status = time.monotonic() + .25
            # Materialise a bounded batch. Release the WAL reader before any
            # wait for downstream capacity, so checkpoints can always advance.
            rows = db.execute('SELECT id,boot,kind,raw,mono,epoch,generation,fragment,'
                              'command_id,detail,settings FROM events WHERE id>? ORDER BY id LIMIT 128',
                              (self.position,)).fetchall()
            if not rows:
                try:
                    event = json.loads(channel.recv(8192))
                except TimeoutError:
                    continue
                event['raw'] = bytes.fromhex(event['raw'])
                self._enqueue(Input(**event))
            for ident, boot, kind, raw, mono, epoch, generation, fragment, command, detail, context in rows:
                if self.stop.is_set():
                    return
                if ident != self.position + 1:
                    raise RuntimeError('Missing unacknowledged Nano journal rows')
                self._enqueue(Input(kind, raw, mono, epoch, generation, bool(fragment),
                                    command, detail, ident, boot, json.loads(context)))
                self.position = ident

    def _enqueue(self, event):
        while not self.stop.is_set():
            try:
                self.events.put(event, timeout=.1)
                return
            except queue.Full:
                pass

    def run(self):
        path = self.settings.data_dir / DATABASE
        live = self.settings.runtime_dir / LIVE
        try:
            while not path.exists():
                if self.stop.wait(.1):
                    return
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
                live.unlink(missing_ok=True)
                channel.bind(str(live))
                channel.settimeout(.1)
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    self._follow(db, channel)
        except Exception as exc:
            self.error = f'{type(exc).__name__}: {exc}'
        finally:
            self.done.set()
