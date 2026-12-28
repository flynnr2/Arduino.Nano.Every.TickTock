"""Replay committed captures; save model state, history and cursor together.

No UART, I2C or network ownership. Processing time never becomes observation
time. A failed transaction is retried from its preceding model state.
"""
from __future__ import annotations

from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
import json
import sqlite3
import threading
import time

from .common import atomic_json, boot_id, read_json, notify_watchdog
from .config import HOT_FIELDS, OPTICAL_GEOMETRY_FIELDS, load_settings, optical_geometry
from .display import DisplayEstimator, MEAN_MODEL, LEGACY_MEAN_MODEL
from .forecast import MODEL, VERSION
from .motion import MODEL as LEGACY_MOTION_MODEL
from .history import HistoryWriter, _connect
from .priming import MeanCheckpoint
from .rating import rated_display
from .recording import ANALYSIS_INPUT
from .exports import secure_open
from .logbook import observe_runtime
from .results import saved_status

STATE_VERSION = (1, MEAN_MODEL, MODEL, VERSION)
RECONCILE_SECONDS = 300
HISTORY_STATE = ('session', '_previous', '_segment', '_segment_reasons', '_continuity',
                 '_pending', '_dropped_seen', '_last_gap', '_last_written_mono',
                 '_last_written_segment', '_start_mono', '_start_epoch', '_writes', '_last_prune', '_health')


def pack(value):
    """Only JSON containers and known deque/tuple types; never executable pickle."""
    if isinstance(value, deque):
        return {'deque': [pack(v) for v in value], 'maxlen': value.maxlen}
    if isinstance(value, tuple):
        return {'tuple': [pack(v) for v in value]}
    if isinstance(value, list):
        return [pack(v) for v in value]
    if isinstance(value, dict):
        return {k: pack(v) for k, v in value.items()}
    return value


def unpack(value):
    if isinstance(value, list):
        return [unpack(v) for v in value]
    if isinstance(value, dict):
        if set(value) == {'deque', 'maxlen'}:
            return deque((unpack(v) for v in value['deque']), maxlen=value['maxlen'])
        if set(value) == {'tuple'}:
            return tuple(unpack(v) for v in value['tuple'])
        return {k: unpack(v) for k, v in value.items()}
    return value


class Analysis:
    def __init__(self, settings):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.connection = _connect(settings.data_dir / 'observatory-history.sqlite3')
        self.connection.execute('PRAGMA synchronous=FULL')
        self.connection.execute('CREATE TABLE IF NOT EXISTS analysis_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        self.connection.execute('CREATE TABLE IF NOT EXISTS analysis_offsets (path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        self.connection.commit()
        self.display = DisplayEstimator(settings.pps_holdover_seconds, settings.forecast_cycle_length)
        self.history = HistoryWriter(settings)
        self.latest = {}
        self.recording_session = None
        self.result = None
        self.last_loss = None
        self.checkpoint = MeanCheckpoint(settings.data_dir, boot_id(), 'serial')
        row = self.connection.execute('SELECT payload FROM analysis_state WHERE id=1').fetchone()
        if row:
            self.restore(json.loads(row[0]))
        elif self.connection.execute('SELECT 1 FROM analysis_offsets WHERE offset>0 LIMIT 1').fetchone():
            raise ValueError('Saved analysis state is missing while replay progress exists; restore the database before continuing')
        self.checkpoint.start()
        self.health = {'state': 'waiting', 'error': None, 'processed_records': 0}
        self.last_scan = float('-inf')
        self.scan_hint = None
        self.paths = {}

    def state(self):
        objects = {name: pack(obj.__dict__) for name, obj in
                   (('clock', self.display.clock), ('window', self.display.window),
                    ('forecaster', self.display.forecaster))}
        motion = self.display.motion
        objects['motion'] = pack({key: value for key, value in vars(motion).items() if key != 'dimensions'})
        unavailable = motion.dimensions is None
        objects['motion_model'] = LEGACY_MOTION_MODEL if unavailable else motion.geometry()[0]
        if unavailable:
            objects['motion_geometry_unavailable'] = True
        elif motion.dimensions != (None, None):
            objects['motion_geometry'] = dict(zip(OPTICAL_GEOMETRY_FIELDS, motion.dimensions))
        objects['display'] = pack({k: v for k, v in self.display.__dict__.items()
                                   if k not in ('clock', 'window', 'forecaster', 'motion')})
        return dict(version=list(STATE_VERSION), models=objects,
                    history=pack({k: getattr(self.history, k) for k in HISTORY_STATE}),
                    latest=self.latest, recording_session=self.recording_session,
                    last_loss=self.last_loss, result=self.result,
                    priming_pending=self.checkpoint.pending)

    def _state_json(self):
        return json.dumps(self.state(), allow_nan=False, separators=(',', ':'))

    def restore(self, state):
        version = state.get('version')
        legacy = version == [1, LEGACY_MEAN_MODEL, MODEL, VERSION]
        if not legacy and version != list(STATE_VERSION):
            raise ValueError('Saved analysis model differs; migration/rebuild required before replay can continue')
        self.display = DisplayEstimator()
        # Additive migration: preserve the existing clock, mean, forecast and
        # replay cursor. Old checkpoints start motion with fresh captures only.
        if 'motion' in state['models']:
            motion = self.display.motion
            geometry = state['models'].get('motion_geometry', {})
            motion.configure(optical_geometry(geometry))
            if state['models'].get('motion_model') != motion.geometry()[0]:
                raise ValueError('Saved motion model differs; explicit migration required')
            if state['models'].get('motion_geometry_unavailable'):
                motion.configure(None)
            values = unpack(state['models']['motion'])
            if set(values) != set(vars(motion)) - {'dimensions'}:
                raise ValueError('Saved motion fields differ; explicit migration required')
            vars(motion).update(values)
        for name in ('clock', 'window', 'forecaster'):
            target = getattr(self.display, name)
            values = unpack(state['models'][name])
            if legacy and name == 'window':
                values['filling_periods'] = values.pop('filling_swings')
            if set(values) != set(target.__dict__):
                raise ValueError('Saved analysis fields differ; explicit model migration required')
            target.__dict__.update(values)
        values = unpack(state['models']['display'])
        if legacy:
            values['last_period_at'] = values.pop('last_swing_at')
            values['previous_period'] = values.pop('previous_swing')
        expected = set(self.display.__dict__) - {'clock', 'window', 'forecaster', 'motion'}
        if set(values) != expected:
            raise ValueError('Saved display fields differ; explicit model migration required')
        self.display.__dict__.update(values)
        for key, value in unpack(state['history']).items():
            if key not in HISTORY_STATE:
                raise ValueError('Unknown history checkpoint field')
            setattr(self.history, key, value)
        self.latest = state['latest']
        self.recording_session = state['recording_session']
        self.last_loss = state.get('last_loss')
        self.result = state['result']
        if legacy and self.result is not None:
            # Recreate the derived snapshot at its original observation time.
            # The saved capture, window, forecast and replay cursor stay paired.
            snapshot = self.display.snapshot(self.result['updated_monotonic'])
            self.result['display'] = rated_display(snapshot, self.result['display']['target_period_s'])
        self.checkpoint.pending = state.get('priming_pending')

    def _discovery_hint(self):
        # Recording._open replaces this marker after publishing each manifest,
        # even on rotation within a session. Status can arrive late or be stale.
        # Neither hint supplies a path, ordering or a committed byte count.
        try:
            marker = (self.settings.data_dir / 'last_session.json').stat()
            stamp = (marker.st_ino, marker.st_mtime_ns)
        except FileNotFoundError:
            stamp = None
        status = read_json(self.settings.runtime_dir / 'status.json')
        logging = status.get('logging') if isinstance(status, dict) else None
        if isinstance(logging, dict):
            return stamp, logging.get('session'), logging.get('segment')
        return stamp, None, None

    def _offset(self, path):
        row = self.connection.execute('SELECT offset FROM analysis_offsets WHERE path=?', (path,)).fetchone()
        return row[0] if row else 0

    def discover(self, hint=None):
        # Observe the hint before walking so rotations during a scan cause
        # another reconciliation. Always include any intervening segments.
        if hint is None:
            hint = self._discovery_hint()
        unreadable = 0
        # Retain only ordering and commit metadata. The full manifests also
        # contain settings, headers and diagnostics for every recorded stream.
        segments, previous = {}, {}
        for path in self.settings.data_dir.glob('*/segment-*/manifest.json'):
            if any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
                continue
            info = read_json(path)
            if not isinstance(info, dict) or not isinstance(info.get('files', {}), dict):
                if not path.exists():
                    continue
                # Legacy directories need not contain replay data. A damaged
                # unrelated manifest must not stall the live stream. Never
                # silently abandon an open or pending input we already know.
                key = path.parent.relative_to(self.settings.data_dir).as_posix()
                current = (path.parent.parent.name == hint[1] and type(hint[2]) is int
                           and path.parent.name == f'segment-{hint[2]:06d}')
                if key in self.paths or current or (path.parent / ANALYSIS_INPUT).exists():
                    raise ValueError('Saved capture manifest is unreadable')
                unreadable += 1
                continue
            if ANALYSIS_INPUT in info.get('files', {}):
                session = info['session']
                previous.setdefault(session, info.get('previous_session'))
                segments.setdefault(session, []).append((
                    info['segment'], path.parent.relative_to(self.settings.data_dir).as_posix(),
                    info.get('committed_bytes', {}).get(ANALYSIS_INPUT, 0), bool(info.get('closed_utc'))))

        # Follow predecessors across wall-clock steps without a Python stack
        # frame per session. Popping each link also bounds malformed cycles.
        paths = {}
        for session in sorted(segments):
            chain = []
            while session in previous:
                chain.append(session)
                session = previous.pop(session)
            for current in reversed(chain):
                for _, path, limit, closed in sorted(segments.pop(current)):
                    paths[path] = limit, closed
        for path, (limit, _) in self.paths.items():
            if path in paths:
                if paths[path][0] < limit:
                    raise ValueError('Committed analysis input moved backwards')
            elif self._offset(path) < limit:
                raise ValueError('Unconsumed analysis input disappeared')
        self.paths = paths
        self.health['unreadable_manifests'] = unreadable
        self.scan_hint = hint
        self.last_scan = time.monotonic()

    def consume(self, value, path, offset, *, batch=False):
        if value.get('version') != 1 or value.get('tag') not in ('CSW', 'CPS'):
            raise ValueError('Unsupported saved capture input')
        before = None if batch else self._state_json()
        try:
            config = value['settings']
            settings = replace(self.settings, **config)
            session = value['logging']['session']
            if session != self.recording_session:
                if self.recording_session is not None:
                    # Preserve only the mean priming facility at a new capture
                    # timeline; PPS qualification and forecasts start afresh.
                    self.checkpoint = self._new_checkpoint(value['source'])
                    if not value['logging'].get('reason', '').startswith('service_start'):
                        self.checkpoint.pending = None
                    self.display.reset()
                self.latest = {}
                self.recording_session = session
                self.last_loss = None
            loss = tuple(value['counters'].get(k, 0) for k in
                         ('storage_lost_CSW', 'storage_lost_CPS', 'analysis_input_lost', 'receiver_queue_drops'))
            if self.last_loss is not None and tuple(self.last_loss) != loss:
                self.display.reset()
                self.checkpoint.pending = None
            self.last_loss = list(loss)
            self.display.configure(settings.pps_holdover_seconds, settings.forecast_cycle_length)
            geometry = (None if value.get('optical_geometry_unavailable') else
                        optical_geometry(value.get('optical_geometry', {})))
            self.display.motion.configure(geometry)
            revision = self.display.estimate_revision
            self.display.observe(value['tag'], value['values'], value['nominal_hz'], value['mono'], value['epoch'])
            if revision != self.display.estimate_revision and self.latest:
                self.checkpoint.pending = None
            self.latest[value['tag']] = value['values']
            if value['source'] == 'serial' and value['boot_id'] == self.checkpoint.boot_id:
                self.checkpoint.restore(self.display, value['mono'], value['epoch'], value['time_health'])
            result = dict(updated_monotonic=value['mono'], observed_epoch=value['epoch'],
                          updated_utc=datetime.fromtimestamp(value['epoch'], timezone.utc).isoformat(),
                          boot_id=value['boot_id'], source=value['source'], connected=True, ready=True,
                          capture_stale=False, last_capture_age_seconds=0,
                          logging=value['logging'], counters=value['counters'], latest=dict(self.latest),
                          display=rated_display(self.display.snapshot(value['mono']), settings.target_period_s),
                          environment=value['environment'], time_health=value['time_health'],
                          mean_checkpoint=dict(self.checkpoint.health),
                          capture_provenance={'path': path, 'offset': offset, 'tag': value['tag'], 'seq': value['values']['seq']})
            # _write may prune before its insertion. The insertion, summaries,
            # complete causal model and replay cursor share the final transaction.
            self.history._write(self.connection, result, settings, managed_transaction=True)
            result['history'] = self.history.snapshot()
            self.result = result
            self.connection.execute('INSERT OR REPLACE INTO analysis_offsets VALUES (?,?)', (path, offset))
            if not batch:
                self.save_state()
                self.connection.commit()
        except Exception:
            if not batch:
                self.connection.rollback()
                self.restore(json.loads(before))
            raise
        if not batch:
            self.submit_checkpoint()
        self.health.update(state='processing', error=None,
                           processed_records=self.health['processed_records'] + 1,
                           processed_frontier=result['capture_provenance'])

    def _new_checkpoint(self, source):
        self.checkpoint.close()
        result = MeanCheckpoint(self.settings.data_dir, boot_id(), source)
        result.start()
        return result

    def save_state(self):
        self.connection.execute('INSERT OR REPLACE INTO analysis_state VALUES (1,?)',
                                (self._state_json(),))

    def submit_checkpoint(self, *, force=False):
        if self.result and self.result['source'] == 'serial' and self.result['boot_id'] == self.checkpoint.boot_id:
            self.checkpoint.submit(self.display, self.result['updated_monotonic'],
                                   self.result['observed_epoch'], self.result['time_health'], force=force)

    def step(self, max_records=128):
        hint = self._discovery_hint()
        if hint != self.scan_hint or time.monotonic() - self.last_scan >= RECONCILE_SECONDS:
            self.discover(hint)
        processed = 0
        finished = []
        before = None
        try:
            # Maintenance pins every replay input until this transaction's
            # cursor is committed (storage.analysis_consumed). All input streams
            # close before that commit, so replay does not need the export lock:
            # holding it here makes unrelated archive work stall live results.
            with self.connection:
                for path, (limit, closed) in self.paths.items():
                    offset = self._offset(path)
                    # Closed manifests are immutable. The cursor alone proves
                    # when a closed segment no longer needs routine polling.
                    if not closed:
                        manifest_path = self.settings.data_dir / path / 'manifest.json'
                        manifest = read_json(manifest_path)
                        if not isinstance(manifest, dict):
                            if not manifest_path.exists() and offset == limit:
                                finished.append(path)
                                continue
                            raise ValueError('Saved capture manifest is unreadable')
                        frontier = manifest.get('committed_bytes', {}).get(ANALYSIS_INPUT, 0)
                        if frontier < limit:
                            raise ValueError('Committed analysis input moved backwards')
                        limit, closed = frontier, bool(manifest.get('closed_utc'))
                        self.paths[path] = limit, closed
                    if limit < offset:
                        raise ValueError('Committed analysis input moved backwards')
                    if limit == offset:
                        if closed:
                            finished.append(path)
                        continue
                    with secure_open(self.settings.data_dir, path + '/' + ANALYSIS_INPUT) as stream:
                        stream.seek(offset)
                        while stream.tell() < limit and processed < max_records:
                            remaining = limit - stream.tell()
                            raw = stream.readline(min(remaining, 65536) + 1)
                            if not raw.endswith(b'\n') or len(raw) > min(remaining, 65536):
                                raise ValueError('Incomplete or oversized record within committed frontier')
                            value = json.loads(raw)
                            if before is None:
                                # Save one rollback image immediately before
                                # mutation. Decode it only on transaction failure.
                                before = self._state_json(), dict(self.health)
                            self.consume(value, path, stream.tell(), batch=True)
                            processed += 1
                            if processed % 8 == 0:
                                notify_watchdog()
                        if closed and stream.tell() == limit:
                            finished.append(path)
                    if processed >= max_records:
                        break
                if processed:
                    self.save_state()
        except Exception:
            if before is not None:
                state, self.health = before
                self.restore(json.loads(state))
            self.last_scan = float('-inf')
            raise
        # Never forget closed work across a rolled-back transaction.
        for path in finished:
            del self.paths[path]
        if processed:
            self.submit_checkpoint()
        self.health.update(state='caught_up' if processed < max_records else 'catching_up', error=None)
        return processed

    def publish(self):
        now = time.monotonic()
        capture = read_json(self.settings.runtime_dir / 'status.json', {}) or {}
        received = capture.get('transport', {}).get('last_received_monotonic')
        processed = self.result.get('updated_monotonic') if self.result and self.result.get('boot_id') == boot_id() else None
        self.health['processing_lag_seconds'] = max(0, received - processed) if received is not None and processed is not None else None
        atomic_json(self.settings.runtime_dir / 'analysis.json',
                    dict(published_monotonic=now, result=self.result, health=self.health))
        notify_watchdog()

    def close(self):
        self.submit_checkpoint(force=True)
        self.checkpoint.close()
        self.connection.close()


def run_analysis(settings, config_path, stop=None):
    stop = stop or threading.Event()
    settings.runtime_dir.mkdir(parents=True, exist_ok=True)
    with (settings.runtime_dir / 'analysis.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('another analysis worker owns this runtime directory') from None
        app = Analysis(settings)
        next_logbook_observation = 0.0
        try:
            while not stop.is_set():
                try:
                    updated = load_settings(config_path)
                    app.settings = replace(app.settings, **{k: getattr(updated, k) for k in HOT_FIELDS})
                    count = app.step()
                except BlockingIOError:
                    app.health.update(state='waiting_for_storage')
                    count = 0
                except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
                    app.health.update(state='error', error=str(error))
                    count = 0
                # Annotation work runs outside the acquisition process and does
                # not change analysis transactions or measurement validity.
                if time.monotonic() >= next_logbook_observation:
                    try:
                        observe_runtime(app.settings.data_dir, saved_status(app.settings))
                        app.health.pop('logbook_error', None)
                    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
                        app.health['logbook_error'] = str(error)
                    next_logbook_observation = time.monotonic() + 5
                app.publish()
                # Leave margin inside the ten-second result freshness limit,
                # including recorder sync and analysis transaction delays.
                stop.wait(.01 if count >= 128 else 1)
        finally:
            app.close()
