"""Durable operator observations, independent of recording retention and capture validity.

The database contains annotations only. No operation here changes measurement
rows, capture continuity, acquisition configuration, or the clock itself.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import ipaddress
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .results import RECEIVER_STATUS_FRESH_SECONDS, elapsed

TITLES = {
    'note': 'General observation', 'case-open': 'Case opened', 'case-close': 'Case closed',
    'check': 'Checked · all normal', 'winding': 'Winding', 'time-set': 'Time set',
    'rating': 'Rating adjustment', 'stoppage': 'Clock stopped', 'restart': 'Clock restarted',
    'coa': 'COA / service', 'disruption': 'Disruption', 'reference': 'Reference period starts',
    'vibration': 'Vibration detected', 'earthquake': 'Earthquake association',
    'recording-gap': 'Recording gap', 'service-restart': 'Application restart',
    'processing-lag': 'Acquisition processing delayed',
    'configuration-change': 'Configuration changed', 'measurement-anomaly': 'Measurement change',
}
MANUAL_TYPES = frozenset(list(TITLES)[:12])


class LogbookError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def utc(value=None):
    """Canonical UTC with fixed precision, requiring explicit timezone for text."""
    if value is None or value == 'now':
        number = time.time()
    elif type(value) in (int, float):
        number = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('timezone missing')
            number = parsed.timestamp()
        except (ValueError, OverflowError, OSError) as error:
            raise LogbookError('Use an ISO timestamp with timezone or a Unix timestamp') from error
    else:
        raise LogbookError('Invalid event timestamp')
    try:
        finite = math.isfinite(number)
    except OverflowError:
        finite = False
    if not finite or not 0 <= number <= 32503680000:
        raise LogbookError('Event timestamp is outside the supported range')
    return datetime.fromtimestamp(number, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _text(value, name, limit, default=''):
    if value is None:
        value = default
    if not isinstance(value, str) or len(value) > limit or '\x00' in value:
        raise LogbookError(f'{name} must be text of at most {limit} characters')
    return value.strip()


def _json(value, name, limit=10000):
    """Bound arbitrary descriptive fields, refusing non-finite/deep input."""
    def check(item, depth=0):
        if depth > 6:
            raise LogbookError(f'{name} is too deeply nested')
        if item is None or type(item) in (str, bool, int, float):
            if isinstance(item, str) and ('\x00' in item or len(item) > 4000):
                raise LogbookError(f'{name} contains invalid or oversized text')
            if type(item) in (int, float):
                try:
                    finite = math.isfinite(item)
                except OverflowError:
                    finite = False
                if not finite:
                    raise LogbookError(f'{name} contains a non-finite number')
        elif isinstance(item, list) and len(item) <= 100:
            for child in item:
                check(child, depth + 1)
        elif isinstance(item, dict) and len(item) <= 100:
            for key, child in item.items():
                if not isinstance(key, str) or len(key) > 100:
                    raise LogbookError(f'{name} contains an invalid key')
                check(child, depth + 1)
        else:
            raise LogbookError(f'{name} contains unsupported or oversized data')
    check(value)
    encoded = json.dumps(value, allow_nan=False, ensure_ascii=False)
    if len(encoded.encode()) > limit:
        raise LogbookError(f'{name} is too large')
    return json.loads(encoded)


def attribution(value):
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - {'station', 'operator', 'ip', 'browser', 'location', 'provenance'}:
        raise LogbookError('Invalid attribution fields')
    result = {key: _text(value.get(key), key, limit) for key, limit in
              (('station', 120), ('operator', 120), ('ip', 128), ('browser', 512))}
    result['station'] = result['station'] or 'Unlabelled station'
    result['operator'] = result['operator'] or 'Operator not stated'
    if not isinstance(value.get('provenance', {}), dict):
        raise LogbookError('Attribution provenance must be an object')
    result['provenance'] = _json(value.get('provenance', {}), 'provenance', 2000)
    result['location'] = None
    location = value.get('location')
    if location is not None:
        if not isinstance(location, dict):
            raise LogbookError('Location must be an object or null')
        lat, lon = location.get('latitude'), location.get('longitude')
        if (type(lat) not in (int, float) or type(lon) not in (int, float)
                or not -90 <= lat <= 90 or not -180 <= lon <= 180):
            raise LogbookError('Location needs valid latitude and longitude')
        source = _text(location.get('source', 'manual'), 'location source', 80).lower()
        detected = source in {'detected', 'device', 'geolocation', 'browser', 'browser geolocation'}
        loc = {'latitude': lat, 'longitude': lon, 'source': 'detected' if detected else 'manual'}
        if detected:
            accuracy = location.get('accuracy')
            if accuracy is not None:
                try:
                    valid = type(accuracy) in (int, float) and math.isfinite(accuracy) and accuracy >= 0
                except OverflowError:
                    valid = False
                if not valid:
                    raise LogbookError('Location accuracy must be a non-negative number')
                loc['accuracy'] = accuracy
            capture = location.get('captured_at', location.get('captured'))
            if capture is not None:
                loc['captured_at'] = utc(capture)
        else:
            loc['entered_at'] = utc(location.get('entered_at', location.get('entered')))
        result['location'] = loc
    # Location provenance can itself contain stale coordinates. Clearing the
    # effective location must not sneak those coordinates into future events.
    if result['location'] is None and isinstance(result['provenance'], dict):
        result['provenance'] = {k: v for k, v in result['provenance'].items()
                                if 'location' not in k.lower() and 'gps' not in k.lower()}
    return result


def validate_event(payload, *, automatic=False):
    allowed = {'type', 'title', 'occurred_at', 'end_at', 'time_certainty', 'notes', 'details',
               'attribution', 'related_ids', 'assessment', 'client_id'}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise LogbookError('Unsupported event fields')
    kind = payload.get('type')
    if not isinstance(kind, str) or kind not in (TITLES if automatic else MANUAL_TYPES):
        raise LogbookError('Unknown event type')
    occurred = utc(payload.get('occurred_at'))
    end = utc(payload['end_at']) if payload.get('end_at') is not None else None
    if end is not None and end < occurred:
        raise LogbookError('Event end must not precede its start')
    certainty = _text(payload.get('time_certainty', 'exact'), 'time certainty', 40).lower()
    if certainty not in {'exact', 'approximate', 'bounded', 'observed', 'predicted'}:
        raise LogbookError('Invalid time certainty')
    notes = _text(payload.get('notes'), 'notes', 4000)
    details = payload.get('details', {})
    if not isinstance(details, dict):
        raise LogbookError('Event details must be an object')
    details = _json(details, 'details')
    for key in ('method', 'change', 'intent', 'reason', 'deferred', 'deferred_note',
                'deferred_work', 'outcome', 'stop_kind', 'observation', 'correction',
                'service_type', 'initial_symptoms', 'other_task', 'work', 'lubricant',
                'parts', 'before_setting', 'after_setting', 'evidence', 'winding', 'kind'):
        if key in details and not isinstance(details[key], str):
            raise LogbookError(f'details.{key} must be text')
    bounds = details.get('time_bounds')
    if certainty == 'bounded' or bounds is not None:
        if not isinstance(bounds, dict) or set(bounds) != {'lower', 'upper'}:
            raise LogbookError('Bounded time needs lower and upper timestamps')
        if bounds['lower'] in (None, 'now') or bounds['upper'] in (None, 'now'):
            raise LogbookError('Time bounds must be explicit timestamps')
        bounds = {key: utc(value) for key, value in bounds.items()}
        if not bounds['lower'] <= occurred <= bounds['upper']:
            raise LogbookError('Event time must fall within its time bounds')
        details['time_bounds'] = bounds
    if kind == 'note' and not notes:
        raise LogbookError('An observation needs a note')
    if kind == 'reference' and not (notes or details.get('reason')):
        raise LogbookError('A reference period needs a reason')
    if kind == 'rating' and not all(isinstance(details.get(k), str) and details[k].strip()
                                  for k in ('method', 'change')):
        raise LogbookError('A rating adjustment needs its method and actual change')
    if kind == 'time-set' and not details.get('correction', '').strip():
        raise LogbookError('A time-setting entry needs the size and direction of the correction')
    if kind == 'coa' and not (isinstance(details.get('reason'), str) and details['reason'].strip()):
        raise LogbookError('A service record needs its reason')
    checklist = details.get('checklist', details.get('tasks', {}))
    if not isinstance(checklist, dict) or any(not isinstance(v, str) or v.lower() not in
            {'', 'not recorded', 'done', 'deferred', 'not applicable'} for v in checklist.values()):
        raise LogbookError('Checklist tasks must be Not recorded, Done, Deferred, or Not applicable')
    if isinstance(checklist, dict) and any(str(v).lower() == 'deferred' for v in checklist.values()):
        if not (details.get('deferred_work') or details.get('deferred_note') or details.get('deferred')):
            raise LogbookError('Deferred work needs a reason and next action')
    comparison = details.get('comparison')
    if comparison is not None:
        keys = {'before_start', 'before_end', 'after_start', 'after_end'}
        if not isinstance(comparison, dict) or set(comparison) - keys:
            raise LogbookError('Comparison windows need before/after start and end timestamps')
        for prefix in ('before', 'after'):
            start_key, end_key = prefix + '_start', prefix + '_end'
            if start_key in comparison or end_key in comparison:
                if any(comparison.get(key) in (None, 'now', '') for key in (start_key, end_key)):
                    raise LogbookError('Each comparison window needs explicit start and end timestamps')
                lower, upper = utc(comparison[start_key]), utc(comparison[end_key])
                if lower >= upper:
                    raise LogbookError('Comparison window start must precede its end')
                comparison[start_key], comparison[end_key] = lower, upper
    related = payload.get('related_ids', [])
    if (not isinstance(related, list) or len(related) > 20
            or any(not isinstance(item, str) or len(item) > 64 for item in related)):
        raise LogbookError('Invalid related event identifiers')
    client_id = _text(payload.get('client_id'), 'client identifier', 128)
    if client_id and not re.fullmatch(r'[A-Za-z0-9_.:-]+', client_id):
        raise LogbookError('Client identifier must use letters, digits, dots, underscores, colons or hyphens')
    return {'type': kind, 'title': _text(payload.get('title'), 'title', 160) or TITLES[kind],
            'occurred_at': occurred, 'end_at': end, 'time_certainty': certainty, 'notes': notes,
            'details': details, 'attribution': attribution(payload.get('attribution')),
            'related_ids': list(dict.fromkeys(related)), 'assessment': _json(payload.get('assessment'), 'assessment', 2000),
            'client_id': client_id or None}


def connection_context(peer, browser, *, proxy_headers=False):
    try:
        ip = str(ipaddress.ip_address(peer))
    except (ValueError, TypeError):
        ip = ''
    browser = _text((browser or '')[:512], 'browser', 512)
    observed = {'ip': ip, 'browser': browser, 'observed_at': utc(),
                'ip_source': 'connection-peer', 'browser_source': 'reported-user-agent',
                'proxy_headers_present': bool(proxy_headers)}
    # This is a useful editable label, not a machine identity or authentication.
    family = next((name for token, name in (('Edg/', 'Edge'), ('OPR/', 'Opera'),
                   ('Firefox/', 'Firefox'), ('CriOS/', 'Chrome'), ('Chrome/', 'Chrome'),
                   ('Version/', 'Safari')) if token in browser), 'Browser')
    platform = next((name for token, name in (('iPhone', 'iPhone'), ('iPad', 'iPad'),
                     ('Android', 'Android'), ('Windows', 'Windows'), ('Macintosh', 'macOS'),
                     ('Linux', 'Linux')) if token in browser), '')
    label = family + (' on ' + platform if platform else '')
    # Deliberately use the peer rather than untrusted forwarding headers.
    return {'defaults': {'station': ' · '.join(v for v in (label, ip) if v),
                         'operator': '', 'ip': ip, 'browser': browser, 'location': None},
            'observed': observed, 'location_role': 'submitting-device-not-clock-site'}


def _open_interval(event):
    return (event.get('end_at') is None and
            (event['type'] == 'recording-gap' and not event['details'].get('recovery') or event['type'] == 'coa' and
             event['details'].get('outcome', '').strip().lower() == 'in progress'))


def _service_state(db, event):
    if event['type'] == 'coa':
        tasks = event['details'].get('checklist', event['details'].get('tasks', {}))
        deferred = sum(value.lower() == 'deferred' for value in tasks.values())
        db.execute('INSERT OR REPLACE INTO logbook_service_state VALUES (?,?,?)',
                   (event['id'], int(_open_interval(event)), deferred))
    else:
        db.execute('DELETE FROM logbook_service_state WHERE event_id=?', (event['id'],))


@contextmanager
def _db(root, *, timeout=2):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'logbook.sqlite3'
    if path.is_symlink():
        raise LogbookError('Logbook database must not be a symlink', 503)
    db = sqlite3.connect(path, timeout=timeout)
    db.row_factory = sqlite3.Row
    # A rare clock-discontinuous recovery has no trustworthy UTC end. Its
    # source facts remain readable without leaving an ongoing shaded interval.
    db.create_function('logbook_interval_open', 1,
                       lambda document: int(_open_interval(json.loads(document))), deterministic=True)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.executescript('''
            CREATE TABLE IF NOT EXISTS logbook_events (
                id TEXT PRIMARY KEY, type TEXT NOT NULL, occurred_at TEXT NOT NULL,
                end_at TEXT, source TEXT NOT NULL, source_key TEXT UNIQUE,
                client_id TEXT UNIQUE, revision INTEGER NOT NULL, document TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS logbook_time ON logbook_events(occurred_at);
            CREATE INDEX IF NOT EXISTS logbook_kind_time ON logbook_events(type,occurred_at);
            CREATE TABLE IF NOT EXISTS logbook_revisions (
                event_id TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL,
                PRIMARY KEY(event_id,revision)
            );
            CREATE TABLE IF NOT EXISTS logbook_runtime (
                key TEXT PRIMARY KEY, document TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS logbook_service_state (
                event_id TEXT PRIMARY KEY, ongoing INTEGER NOT NULL, deferred INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS logbook_service_open ON logbook_service_state(ongoing);
            CREATE INDEX IF NOT EXISTS logbook_service_deferred ON logbook_service_state(deferred);
        ''')
        # One-time upgrade for development databases created before the service
        # lookup was introduced. Current requests never scan all event documents.
        if db.execute('PRAGMA user_version').fetchone()[0] < 1:
            for row in db.execute("SELECT document FROM logbook_events WHERE type='coa'"):
                _service_state(db, json.loads(row[0]))
            db.execute('PRAGMA user_version=1')
            db.commit()
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def create_event(root, payload, *, observed=None, snapshot=None, source='manual', source_key=None, timeout=2):
    if source not in {'manual', 'automatic'}:
        raise LogbookError('Invalid event source')
    event = validate_event(payload, automatic=source == 'automatic')
    if source == 'automatic' and not source_key:
        raise LogbookError('Automatic events require a stable source identifier')
    if source_key is not None:
        source_key = _text(source_key, 'source identifier', 256)
    with _db(root, timeout=timeout) as db:
        db.execute('BEGIN IMMEDIATE')
        if source_key:
            existing = db.execute('SELECT document FROM logbook_events WHERE source_key=?', (source_key,)).fetchone()
            if existing:
                return json.loads(existing[0])
        if event['client_id']:
            existing = db.execute('SELECT document FROM logbook_events WHERE client_id=?', (event['client_id'],)).fetchone()
            if existing:
                prior = json.loads(existing[0])
                # Retry identity must not silently stand in for different input.
                keys = ('type', 'title', 'end_at', 'time_certainty', 'notes', 'details', 'attribution', 'related_ids', 'assessment')
                if payload.get('occurred_at') not in (None, 'now'):
                    keys += ('occurred_at',)
                if any(prior.get(k) != event.get(k) for k in keys):
                    raise LogbookError('Client identifier already belongs to another entry', 409)
                return prior
        for related in event['related_ids']:
            if not db.execute('SELECT 1 FROM logbook_events WHERE id=?', (related,)).fetchone():
                raise LogbookError('Related event does not exist')
        saved_snapshot = _json(snapshot or {}, 'snapshot', 10000)
        if event['type'] in {'rating', 'coa'}:
            context = {'derived_for_occurred_at': event['occurred_at'], 'derived_at': utc()}
            for label, opening, closing in (('case', 'case-open', 'case-close'), ('clock', 'stoppage', 'restart')):
                row = db.execute('SELECT id,type,occurred_at FROM logbook_events '
                                 'WHERE type IN (?,?) AND occurred_at<=? '
                                 'ORDER BY occurred_at DESC,id DESC LIMIT 1',
                                 (opening, closing, event['occurred_at'])).fetchone()
                context[label] = {'event_id': row['id'] if row else None,
                                  'state': ('open' if label == 'case' else 'stopped') if row and row['type'] == opening
                                  else ('closed' if label == 'case' else 'running') if row else 'unknown',
                                  'confirmed_at': row['occurred_at'] if row else None}
            context['service_event_ids'] = [row[0] for row in db.execute(
                "SELECT id FROM logbook_events WHERE type='coa' AND occurred_at<=? "
                'AND (end_at>=? OR id IN (SELECT event_id FROM logbook_service_state WHERE ongoing=1)) '
                'ORDER BY occurred_at DESC,id DESC LIMIT 20', (event['occurred_at'], event['occurred_at']))]
            saved_snapshot['operator_context'] = context
        event.update(id=uuid.uuid4().hex, recorded_at=utc(), updated_at=None,
                     source=source, source_key=source_key, revision=1,
                     observed=_json(observed or {}, 'observed', 2000),
                     snapshot=_json(saved_snapshot, 'snapshot', 10000))
        if source == 'automatic':
            event['attribution'] = None
        encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
        db.execute('INSERT INTO logbook_events VALUES (?,?,?,?,?,?,?,?,?)',
                   (event['id'], event['type'], event['occurred_at'], event['end_at'], source,
                    source_key, event['client_id'], 1, encoded))
        db.execute('INSERT INTO logbook_revisions VALUES (?,?,?)', (event['id'], 1, encoded))
        _service_state(db, event)
        return event


def revise_event(root, ident, patch, *, observed=None):
    if not isinstance(patch, dict) or type(patch.get('revision')) is not int:
        raise LogbookError('Supply the current revision when correcting an entry')
    reason = _text(patch.get('correction_reason'), 'correction reason', 1000)
    if not reason:
        raise LogbookError('A correction needs a reason')
    editor = attribution(patch.get('editor', {}))
    changes = {k: v for k, v in patch.items() if k not in {'revision', 'correction_reason', 'editor'}}
    if not changes:
        raise LogbookError('No correction supplied')
    with _db(root) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT document FROM logbook_events WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise LogbookError('Logbook entry not found', 404)
        prior = json.loads(row[0])
        if prior['revision'] != patch['revision']:
            raise LogbookError('Entry changed; reload before correcting it', 409)
        if 'attribution' in changes or 'client_id' in changes:
            raise LogbookError('Original attribution and retry identity are preserved')
        if prior['source'] == 'automatic' and set(changes) - {'notes', 'assessment', 'related_ids'}:
            raise LogbookError('Automatic detection facts are preserved; add notes or assessment')
        base = {k: prior.get(k) for k in ('type', 'title', 'occurred_at', 'end_at', 'time_certainty',
                                          'notes', 'details', 'attribution', 'related_ids', 'assessment', 'client_id')}
        base.update(changes)
        valid = validate_event(base, automatic=prior['source'] == 'automatic')
        for related in valid['related_ids']:
            if not db.execute('SELECT 1 FROM logbook_events WHERE id=?', (related,)).fetchone():
                raise LogbookError('Related event does not exist')
        event = dict(prior, **valid)
        if prior['source'] == 'automatic':
            event['attribution'] = None
        event.update(revision=prior['revision'] + 1, updated_at=utc(),
                     correction={'reason': reason, 'editor': editor,
                                 'observed': _json(observed or {}, 'observed', 2000)})
        encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
        db.execute('UPDATE logbook_events SET type=?,occurred_at=?,end_at=?,revision=?,document=? WHERE id=?',
                   (event['type'], event['occurred_at'], event['end_at'], event['revision'], encoded, ident))
        db.execute('INSERT INTO logbook_revisions VALUES (?,?,?)', (ident, event['revision'], encoded))
        _service_state(db, event)
        return event


def get_event(root, ident, *, revisions=False):
    with _db(root) as db:
        row = db.execute('SELECT document FROM logbook_events WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise LogbookError('Logbook entry not found', 404)
        event = json.loads(row[0])
        if revisions:
            event['revisions'] = [json.loads(r[0]) for r in db.execute(
                'SELECT document FROM logbook_revisions WHERE event_id=? ORDER BY revision', (ident,))]
        return event


def list_events(root, start=None, end=None, *, limit=500):
    end = utc(end)
    if start is None:
        start = utc(datetime.fromisoformat(end.replace('Z', '+00:00')).timestamp() - 30 * 86400)
    else:
        start = utc(start)
    if start >= end:
        raise LogbookError('Logbook range must have start before end')
    if (datetime.fromisoformat(end.replace('Z', '+00:00')) - datetime.fromisoformat(start.replace('Z', '+00:00'))).total_seconds() > 366 * 86400:
        raise LogbookError('Logbook ranges are limited to 366 days')
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise LogbookError('Logbook limit must be between 1 and 1000')
    with _db(root) as db:
        rows = db.execute('''SELECT document FROM logbook_events
            WHERE occurred_at<=? AND (occurred_at>=? OR end_at>=?
                OR (type='recording-gap' AND end_at IS NULL AND logbook_interval_open(document))
                OR id IN (SELECT event_id FROM logbook_service_state WHERE ongoing=1))
            ORDER BY occurred_at DESC,id DESC LIMIT ?''', (end, start, start, limit + 1)).fetchall()
        events = [json.loads(row[0]) for row in rows[:limit]]
        state = {}
        intervals = []
        for label, opening, closing in (('case', 'case-open', 'case-close'), ('clock', 'stoppage', 'restart')):
            latest = db.execute('SELECT document FROM logbook_events WHERE type IN (?,?) ORDER BY occurred_at DESC,id DESC LIMIT 1',
                                (opening, closing)).fetchone()
            last = json.loads(latest[0]) if latest else None
            state[label] = {'value': ('open' if label == 'case' else 'stopped') if last and last['type'] == opening
                            else ('closed' if label == 'case' else 'running') if last else 'unknown',
                            'event_id': last['id'] if last else None, 'confirmed_at': last['occurred_at'] if last else None}
            preceding = db.execute('SELECT document FROM logbook_events WHERE type IN (?,?) AND occurred_at<? ORDER BY occurred_at DESC,id DESC LIMIT 1',
                                   (opening, closing, start)).fetchone()
            operations = ([json.loads(preceding[0])] if preceding else []) + [json.loads(r[0]) for r in db.execute(
                'SELECT document FROM logbook_events WHERE type IN (?,?) AND occurred_at>=? AND occurred_at<=? ORDER BY occurred_at,id LIMIT 10001',
                (opening, closing, start, end))]
            if len(operations) > 10000:
                raise LogbookError('Too many operation boundaries; choose a narrower range', 429)
            active = None
            for op in operations:
                if op['type'] == opening:
                    if active is None:
                        active = op
                elif active:
                    intervals.append({'event_id': active['id'], 'end_event_id': op['id'], 'type': opening,
                                      'start': active['occurred_at'], 'end': op['occurred_at'],
                                      'time_certainty': active['time_certainty'], 'open': False,
                                      'title': 'Case open' if label == 'case' else 'Known stopped interval',
                                      'onset_unknown': 'found stopped' in active['details'].get('observation', '').lower(),
                                      'time_bounds': active['details'].get('time_bounds')})
                    active = None
            if active:
                intervals.append({'event_id': active['id'], 'end_event_id': None, 'type': opening,
                                  'start': active['occurred_at'], 'end': None, 'open': True,
                                  'time_certainty': active['time_certainty'],
                                  'title': 'Case open' if label == 'case' else 'Known stopped interval',
                                  'onset_unknown': 'found stopped' in active['details'].get('observation', '').lower(),
                                  'time_bounds': active['details'].get('time_bounds')})
        intervals.extend({'event_id': event['id'], 'type': event['type'], 'start': event['occurred_at'],
                          'end': event['end_at'], 'open': False, 'title': event['title'],
                          'time_certainty': event['time_certainty']} for event in events if event.get('end_at'))
        intervals.extend({'event_id': event['id'], 'type': event['type'], 'start': event['occurred_at'],
                          'end': None, 'open': True, 'title': event['title'],
                          'time_certainty': event['time_certainty']} for event in events
                         if _open_interval(event))
        followups = {}
        for name, predicate in (('open_services', 'ongoing=1'), ('deferred', 'deferred>0')):
            followups[name + '_total'] = db.execute(
                'SELECT COUNT(*) FROM logbook_service_state WHERE ' + predicate).fetchone()[0]
            followups[name] = [json.loads(row[0]) for row in db.execute(
                'SELECT e.document FROM logbook_events e JOIN logbook_service_state s ON s.event_id=e.id '
                'WHERE ' + predicate + ' ORDER BY e.occurred_at DESC,e.id DESC LIMIT 20')]
        followups['truncated'] = any(followups[name + '_total'] > 20 for name in ('open_services', 'deferred'))
        latest_row = db.execute('SELECT document FROM logbook_events ORDER BY occurred_at DESC,id DESC LIMIT 1').fetchone()
        latest = json.loads(latest_row[0]) if latest_row else None
        if latest:
            latest = {key: latest[key] for key in ('id', 'type', 'title', 'occurred_at', 'recorded_at')}
        return {'events': events, 'intervals': intervals, 'state': state,
                'start': start, 'end': end, 'truncated': len(rows) > limit,
                'followups': followups, 'latest_entry': latest}


def _write_runtime_observation(root, state):
    with _db(root, timeout=.1) as db:
        db.execute("INSERT OR REPLACE INTO logbook_runtime VALUES ('acquisition',?)",
                   (json.dumps(state, allow_nan=False),))


def _runtime_lag_event(root, snapshot, at, source_key, receiver_mono):
    return create_event(root, {
        'type': 'processing-lag', 'occurred_at': at,
        'notes': 'Recent serial capture candidates were queued while acquisition processed older input.',
        'details': {'capture_state': 'processing_backlog',
                    'capture_processing_lag_seconds': snapshot.get('capture_processing_lag_seconds'),
                    'last_enqueued_capture_age_seconds': snapshot.get('last_enqueued_capture_age_seconds'),
                    'receiver_observed_monotonic': receiver_mono}},
        source='automatic', source_key=source_key,
        observed={'device': 'pendulum-pi', 'observed_at': at}, timeout=.1)


def observe_runtime(root, snapshot):
    """Observe acquisition and independent receiver health from the analysis task.

    A recording rotation alone is never called a restart. Boot identity or a
    decrease in acquisition-process uptime supplies the restart evidence.
    Missing/stale status files do not establish a gap or a stopped pendulum.
    """
    if not isinstance(snapshot, dict):
        return []
    mono, uptime = snapshot.get('updated_monotonic'), snapshot.get('uptime_seconds')
    now = time.monotonic()
    age = elapsed(now, mono)
    if age is None:
        return []
    try:
        boot = _text(snapshot.get('boot_id'), 'boot identity', 128)
        if not boot or type(uptime) not in (int, float) or not math.isfinite(uptime) or uptime < 0:
            return []
        if snapshot.get('updated_utc') is None:
            return []
        at = utc(snapshot['updated_utc'])
    except (LogbookError, OverflowError):
        return []
    instance = f'{boot}:{mono-uptime:.1f}'
    backlog = snapshot.get('capture_state') == 'processing_backlog'
    # saved_status supplies this timestamp only for contemporaneous backlog
    # evidence from a receiver matching the validated acquisition connection.
    receiver_mono = snapshot.get('receiver_backlog_observed_monotonic')
    receiver_age = elapsed(now, receiver_mono)
    receiver_fresh = (backlog and not snapshot.get('stopped') and receiver_age is not None
                      and receiver_age <= RECEIVER_STATUS_FRESH_SECONDS and receiver_mono >= mono)
    fresh = age <= 10
    if not fresh and not receiver_fresh:
        return []
    with _db(root, timeout=.1) as db:
        row = db.execute("SELECT document FROM logbook_runtime WHERE key='acquisition'").fetchone()
        previous = json.loads(row[0]) if row else None
    previous_lag = bool(previous and previous.get(
        'lag_instance', previous.get('instance') if previous.get('lag') else None) == instance)
    if not fresh:
        if not previous or previous_lag:
            return []
        event = _runtime_lag_event(root, snapshot, utc(),
                                   'runtime-lag:' + instance + ':' + previous['at'], receiver_mono)
        # Preserve the last acquisition observation and its open gap. The
        # receiver can show a backlog while capture or storage health is unknown.
        _write_runtime_observation(root, dict(previous, lag=True, lag_instance=instance))
        return [event]
    restarted = bool(previous and (previous['boot'] != boot or uptime + 1 < previous['uptime']))
    logging = snapshot.get('logging') if isinstance(snapshot.get('logging'), dict) else {}
    counters = snapshot.get('counters') if isinstance(snapshot.get('counters'), dict) else {}
    transport = snapshot.get('transport') if isinstance(snapshot.get('transport'), dict) else {}
    loss = {key: counters.get(key) for key in (
        'swing_missing', 'pps_missing', 'storage_lost_CSW', 'storage_lost_CPS')}
    loss['receiver_queue_drops'] = transport.get('dropped_events', counters.get('receiver_queue_drops'))
    loss = {key: value for key, value in loss.items() if type(value) is int and value >= 0}
    storage_unavailable = bool(logging.get('error') or
                               logging.get('enabled') is True and logging.get('active') is False)
    repeated = previous and not restarted and mono == previous.get('mono')
    previous_loss = previous.get('loss', {}) if previous and not restarted else {}
    increments = {key: value - previous_loss[key] for key, value in loss.items()
                  if key in previous_loss and value > previous_loss[key]}
    gap = bool(snapshot.get('stopped') or storage_unavailable or increments
               or snapshot.get('capture_stale') and not backlog
               or previous and previous['gap'] and (backlog or repeated))
    lag = backlog and (not gap or previous_lag)
    current = {'boot': boot, 'mono': mono, 'uptime': uptime, 'at': at, 'gap': gap, 'lag': lag,
               'lag_instance': instance if lag else None,
               'instance': instance, 'gap_event': None, 'loss': loss}
    produced = []
    if previous:
        if restarted:
            produced.append(create_event(root, {
                'type': 'service-restart', 'occurred_at': at,
                'notes': 'Acquisition boot identity changed or process uptime restarted. This does not establish a pendulum stoppage.',
                'details': {'previous_boot': previous['boot'], 'boot': boot,
                            'uptime_seconds': uptime}}, source='automatic',
                source_key='runtime-restart:' + current['instance'],
                observed={'device': 'pendulum-pi', 'observed_at': at}, timeout=.1))
        if lag and not previous_lag:
            produced.append(_runtime_lag_event(root, snapshot, at,
                            'runtime-lag:' + instance + ':' + previous['at'],
                            receiver_mono if receiver_fresh else None))
        # A process restart or a backlog during an observed gap does not split
        # the gap. Close it once acquisition confirms fresh captures again.
        if gap and not previous['gap']:
            event = create_event(root, {
                'type': 'recording-gap', 'occurred_at': at,
                'notes': 'Acquisition detected missing captures, stopped acquisition, or unavailable recording. Start is the detection time. Physical clock state is unknown.',
                'details': {'capture_stale': bool(snapshot.get('capture_stale')),
                            'capture_state': snapshot.get('capture_state'),
                            'acquisition_stopped': bool(snapshot.get('stopped')),
                            'recording_unavailable': storage_unavailable,
                            'recording_error': str(logging.get('error') or '')[:1000],
                            'loss_increments': increments}},
                source='automatic', source_key='runtime-gap:' + current['instance'] + ':' + previous['at'],
                observed={'device': 'pendulum-pi', 'observed_at': at}, timeout=.1)
            current['gap_event'] = event['id']
            produced.append(event)
        elif gap:
            current['gap_event'] = previous.get('gap_event')
        elif previous.get('gap_event'):
            # Internal source update closes its own measured detection interval;
            # the original detection remains in the revision history.
            with _db(root, timeout=.1) as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT document FROM logbook_events WHERE id=?',
                                 (previous['gap_event'],)).fetchone()
                if row:
                    event = json.loads(row[0])
                    if event['end_at'] is None and _open_interval(event):
                        if at >= event['occurred_at']:
                            event['end_at'] = at
                        else:
                            event['details']['recovery'] = {
                                'observed_at': at, 'time_certainty': 'unknown-duration',
                                'reason': 'UTC moved backwards; recovery precedes detection in wall-clock time'}
                        event.update(updated_at=utc(), revision=event['revision'] + 1,
                                     source_update={'reason': 'Acquisition reports recovery', 'observed_at': at})
                        encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
                        db.execute('UPDATE logbook_events SET end_at=?,revision=?,document=? WHERE id=?',
                                   (event['end_at'], event['revision'], encoded, event['id']))
                        db.execute('INSERT INTO logbook_revisions VALUES (?,?,?)',
                                   (event['id'], event['revision'], encoded))
                        produced.append(event)
    _write_runtime_observation(root, current)
    return produced
