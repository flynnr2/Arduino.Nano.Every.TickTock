"""Verify selective activation against the installed acquisition producer's files."""
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import stat
import time

STREAMS = {'CPS': ('PCPS.CSV', 'last_pps_received_monotonic', ('drop_pps',)),
           'CSW': ('PCSW.CSV', 'last_swing_received_monotonic', ('drop_ir', 'drop_swing'))}
LOSS_COUNTERS = ('malformed', 'fragments', 'before_ready', 'duplicates', 'swing_missing', 'pps_missing',
                 'restarts', 'storage_lost_CSW', 'storage_lost_CPS',
                 'not_logged_disabled_CSW', 'not_logged_disabled_CPS')
IDENTITY = ('boot_id', 'acquisition_started_monotonic', 'transport_generation', 'recording_session')
SESSION = re.compile(r'[0-9]{8}T[0-9]{6}-[a-f0-9]{12}')
UINT32 = (1 << 32) - 1
HALF_RANGE = 1 << 31
DOCUMENT_LIMIT = 1024 * 1024
LINE_LIMIT = 4096


class NotCommitted(ValueError):
    """A healthy segment has not yet published both measurement rows."""


@contextmanager
def regular_file(path):
    # An unexpected FIFO must never block a deployment check.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f'Expected a regular acquisition file: {path.name}')
        yield stream


def document(path):
    with regular_file(path) as stream:
        data = stream.read(DOCUMENT_LIMIT + 1)
    if len(data) > DOCUMENT_LIMIT:
        raise ValueError(f'Acquisition document exceeds its size limit: {path.name}')
    return mapping(json.loads(data), path.name)


def mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'Invalid acquisition {label}')
    return value


def counter(value, label, maximum=None):
    if type(value) is not int or value < 0 or maximum is not None and value > maximum:
        raise ValueError(f'Invalid acquisition {label}')
    return value


def recent(now, value, maximum):
    return type(value) in (int, float) and 0 <= now - value <= maximum


def paths(config_path):
    path = Path(config_path).resolve()
    config = document(path)
    runtime, data = config.get('runtime_dir', 'runtime'), config.get('data_dir', 'data')
    if any(not isinstance(directory, str) or not directory for directory in (runtime, data)):
        raise ValueError('Invalid acquisition directory configuration')
    return tuple((path.parent / Path(directory).expanduser()).resolve() for directory in (runtime, data))


def status(runtime, *, restarting_from=None):
    value = document(runtime / 'status.json')
    # An intentional enrichment restart leaves the final stopped status on
    # disk. The new process publishes before it has received both stream types.
    if restarting_from is not None and (
            value.get('acquisition_started_monotonic') == restarting_from['acquisition_started_monotonic']
            or not value.get('ready') or value.get('capture_stale')
            or any(value.get(field) is None for _, field, _ in STREAMS.values())):
        raise NotCommitted('Waiting for fresh captures from restarted acquisition')
    now = time.monotonic()
    updated = value.get('updated_monotonic')
    if (not recent(now, updated, 5) or value.get('source') != 'serial'
            or value.get('connected') is not True or value.get('ready') is not True
            or value.get('stopped') or value.get('capture_stale') is not False):
        raise ValueError('Fresh healthy serial acquisition is required for targeted activation')
    logging = mapping(value.get('logging'), 'logging status')
    if logging.get('active') is not True or logging.get('enabled') is not True or logging.get('error'):
        raise ValueError('Active durable recording is required for targeted activation')
    session = logging.get('session')
    boot = value.get('boot_id')
    started = value.get('acquisition_started_monotonic')
    # Older installed producers publish the boot, transport and recording
    # session identities without a separate process start timestamp.
    if (not isinstance(session, str) or not SESSION.fullmatch(session)
            or not isinstance(boot, str) or not boot
            or started is not None and (type(started) not in (int, float) or not 0 <= started <= updated)):
        raise ValueError('Invalid acquisition session identity')
    segment = counter(logging.get('segment'), 'segment')
    interval = logging.get('flush_seconds')
    if segment < 1 or type(interval) not in (int, float) or not 0.1 <= interval <= 60:
        raise ValueError('Invalid acquisition segment or flush interval')
    counters = mapping(value.get('counters'), 'counters')
    transport = mapping(value.get('transport'), 'transport')
    if transport.get('raw_journal_error'):
        raise ValueError('A healthy raw acquisition journal is required for targeted activation')
    losses = {key: counter(counters.get(key), key) for key in LOSS_COUNTERS}
    losses['analysis_input_lost'] = counter(counters.get('analysis_input_lost', 0), 'analysis_input_lost')
    losses.update(unrecorded=counter(logging.get('unrecorded'), 'unrecorded'),
                  dropped_events=counter(transport.get('dropped_events'), 'dropped_events'),
                  dropped_bytes=counter(transport.get('dropped_bytes'), 'dropped_bytes'))
    latest = mapping(value.get('latest'), 'latest captures')
    streams = {}
    for tag, (_, received, _) in STREAMS.items():
        record = mapping(latest.get(tag), tag)
        if not recent(now, value.get(received), 10):
            raise ValueError(f'Fresh {tag} capture is required for targeted activation')
        streams[tag] = {'seq': counter(record.get('seq'), f'{tag} sequence', UINT32),
                        'accepted': counter(counters.get('accepted_' + tag), f'accepted_{tag}')}
        for key in ('drop_ir', 'drop_pps', 'drop_swing') if tag == 'CSW' else ('drop_pps',):
            losses[f'{tag}.{key}'] = counter(record.get(key), f'{tag}.{key}', UINT32)
    return {'boot_id': boot, 'acquisition_started_monotonic': started,
            'transport_generation': counter(transport.get('generation'), 'transport generation'),
            'recording_session': session, 'segment': segment, 'updated_monotonic': updated,
            'pps_seq': streams['CPS']['seq'], 'accepted_CPS': streams['CPS']['accepted'],
            'streams': streams, 'loss_counters': losses, 'flush_seconds': interval,
            'committed_bytes': mapping(logging.get('committed_bytes'), 'committed bytes')}


def segment_manifest(data, session, segment):
    directory = data / session / f'segment-{segment:06d}'
    if directory.parent.is_symlink() or directory.is_symlink():
        raise ValueError('Unexpected symlink in acquisition segment path')
    saved = document(directory / 'manifest.json')
    if saved.get('session') != session or saved.get('segment') != segment:
        raise ValueError('Acquisition segment manifest identity does not match status')
    return directory, saved


def csv_fields(line):
    try:
        return next(csv.reader([line.decode('utf-8')], strict=True))
    except (UnicodeError, csv.Error) as error:
        raise ValueError('Malformed committed measurement row') from error


def durable_row(path, limit, drop_fields):
    if not limit:
        return None
    with regular_file(path) as stream:
        header = stream.readline(LINE_LIMIT)
        if not header.endswith(b'\n'):
            raise ValueError(f'Invalid measurement header in {path.name}')
        if limit <= len(header):
            return None
        start = max(len(header), limit - LINE_LIMIT)
        stream.seek(start)
        raw = stream.read(limit - start)
    if len(raw) != limit - start or not raw.endswith(b'\n'):
        raise ValueError(f'Committed measurement boundary is unreadable in {path.name}')
    row_start = raw.rfind(b'\n', 0, len(raw) - 1) + 1
    if row_start == 0 and start != len(header):
        raise ValueError(f'Committed measurement row exceeds its size limit in {path.name}')
    columns, fields = csv_fields(header), csv_fields(raw[row_start:])
    if len(columns) != len(fields) or not {'seq', *drop_fields} <= set(columns):
        raise ValueError(f'Invalid committed measurement columns in {path.name}')
    row = dict(zip(columns, fields))
    return {key: counter(int(row[key]), f'committed {path.name} {key}', UINT32)
            for key in ('seq', *drop_fields)}


def receiver(runtime, expected):
    """Sample the independent serial owner, even while acquisition is stopped."""
    raw = document(runtime / 'nano-receiver.json')
    transport = mapping(raw.get('transport'), 'raw transport')
    identity = raw.get('identity')
    updated = raw.get('updated_monotonic')
    if (not recent(time.monotonic(), updated, 5) or not isinstance(identity, str) or not identity
            or raw.get('logging_enabled') is not True or raw.get('error')
            or transport.get('connected') is not True or transport.get('error')
            or raw.get('boot_id') != expected['boot_id']
            or counter(transport.get('generation'), 'raw generation') != expected['transport_generation']):
        raise ValueError('Expected the same healthy raw receiver throughout acquisition restart')
    for key in ('dropped_events', 'dropped_bytes'):
        if counter(transport.get(key), key) != expected['loss_counters'][key]:
            raise ValueError(f'Raw receiver loss counter changed ({key})')
    received = counter(transport.get('received_bytes'), 'received bytes')
    previous = expected.get('journal')
    if previous and (identity != previous['identity'] or received < previous['received_bytes']
                     or updated < previous['updated_monotonic']):
        raise ValueError('Raw journal changed or receiver regressed during acquisition restart')
    # Pruning all acknowledged rows leaves an empty journal between receipts.
    last = 0 if 'last_id' in raw and raw['last_id'] is None else counter(raw.get('last_id'), 'raw last ID')
    return dict(identity=identity, received_bytes=received, updated_monotonic=updated, last_id=last)


def cursor_id(saved, observed, journal):
    cursor = mapping(saved.get('nano_cursor'), 'durable Nano cursor')
    if (cursor.get('identity') != journal['identity'] or cursor.get('boot') != observed['boot_id']
            or counter(cursor.get('generation'), 'cursor generation') != observed['transport_generation']):
        raise ValueError('Durable Nano cursor does not match the raw receiver')
    return counter(cursor.get('id'), 'durable cursor ID')


def read_committed(data, observed, *, journal=None):
    directory, saved = segment_manifest(data, observed['recording_session'], observed['segment'])
    if journal is not None:
        # The consumer follows this durable pointer at startup. A valid cursor
        # in a different segment would not establish the resume boundary.
        pointer = document(data / 'nano-session.json')
        if (pointer.get('session') != observed['recording_session']
                or counter(pointer.get('segment'), 'checkpoint segment') != observed['segment']):
            raise ValueError('Nano checkpoint does not match the acquisition recording')
        observed['journal'] = dict(journal, committed_id=cursor_id(saved, observed, journal))
        observed['segment_reason'] = saved.get('reason')
    offsets = mapping(saved.get('committed_bytes'), 'manifest committed bytes')
    for tag, (filename, _, drop_fields) in STREAMS.items():
        # Status and manifest are independently published. The smaller offset
        # is durable and cannot be newer than the validated status counters.
        limit = min(counter(offsets.get(filename), filename),
                    counter(observed['committed_bytes'].get(filename), filename))
        stream = observed['streams'][tag]
        try:
            row = durable_row(directory / filename, limit, drop_fields)
        except FileNotFoundError:
            # A stale but fresh-enough status can still name a just-closed
            # segment while storage replaces its plain files with gzip files.
            _, latest = segment_manifest(data, observed['recording_session'], observed['segment'])
            if latest.get('closed_reason') != 'rotation':
                raise
            row = None
        if row and ((stream['seq'] - row['seq']) & UINT32) >= HALF_RANGE:
            raise ValueError(f'Committed {tag} sequence is ahead of acquisition status')
        stream.update(committed=row, committed_bytes=limit)
    observed.pop('committed_bytes')
    return observed


def capture_snapshot(config_path, *, acquire_restart=False):
    """Read a healthy acquisition baseline, including both durable measurements."""
    runtime, data = paths(config_path)
    observed = status(runtime)
    deadline = time.monotonic() + observed['flush_seconds'] + 10
    while True:
        if acquire_restart and observed['acquisition_started_monotonic'] is None:
            raise ValueError('Expected acquisition process start evidence for restart')
        journal = receiver(runtime, observed) if acquire_restart else None
        result = read_committed(data, observed, journal=journal)
        if all(stream['committed'] for stream in result['streams'].values()):
            return result
        pause(deadline, 'Both acquisition measurement streams need committed rows before activation')
        current = status(runtime)
        check_status(observed, current)
        observed = current


def check_status(before, current, *, acquire_restart=False):
    for key in IDENTITY:
        if acquire_restart and key == 'acquisition_started_monotonic':
            if current[key] is None or current[key] <= before['updated_monotonic']:
                raise ValueError('Expected a new acquisition process after the baseline')
            continue
        if before[key] != current[key]:
            raise ValueError(f'Acquisition identity changed during targeted activation ({key})')
    if current['segment'] < before['segment'] or current['updated_monotonic'] < before['updated_monotonic']:
        raise ValueError('Acquisition recording or status regressed during targeted activation')
    for name, previous in before['loss_counters'].items():
        # Only this recorder-local counter resets. Verify the old total on its
        # shutdown manifest and require no losses from the resumed process.
        if acquire_restart and name == 'unrecorded':
            previous = 0
        if current['loss_counters'][name] != previous:
            raise ValueError(f'Acquisition loss counter changed during targeted activation ({name})')
    for tag, old in before['streams'].items():
        new = current['streams'][tag]
        delta = (new['seq'] - old['seq']) & UINT32
        if delta >= HALF_RANGE or delta != new['accepted'] - old['accepted']:
            raise ValueError(f'Acquisition {tag} sequence regressed or skipped during targeted activation')


def passed(before, current, tag):
    old = before['streams'][tag]
    new = current['streams'][tag]
    if current['segment'] == before['segment']:
        if new['committed_bytes'] < old['committed_bytes']:
            raise ValueError(f'Committed {tag} bytes regressed during targeted activation')
        if new['committed_bytes'] == old['committed_bytes']:
            return False
    row = new['committed']
    if not row or not 0 < ((row['seq'] - old['seq']) & UINT32) < HALF_RANGE:
        return False
    if any(row[key] != before['loss_counters'][f'{tag}.{key}'] for key in STREAMS[tag][2]):
        raise ValueError(f'Committed {tag} row contains changed Nano loss counters')
    return True


def pause(deadline, message):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise NotCommitted(message)
    time.sleep(min(1, remaining))


def check_segments(data, before, result, deadline, *, acquire_restart):
    shutdown = False
    if acquire_restart:
        cursor = before['journal']['committed_id']
    for segment in range(before['segment'], result['segment']):
        if time.monotonic() > deadline:
            raise ValueError('Acquisition segment rotation check exceeded its time limit')
        _, saved = segment_manifest(data, before['recording_session'], segment)
        reason = saved.get('closed_reason')
        if acquire_restart:
            next_id = cursor_id(saved, before, before['journal'])
            losses = counter(saved.get('unrecorded_since_service_start'), 'closed segment losses')
            if next_id < cursor or losses != (0 if shutdown else before['loss_counters']['unrecorded']):
                raise ValueError('Closed segment lost records or regressed its Nano cursor')
            cursor = next_id
            if shutdown and saved.get('reason') != 'enrichment_resumed':
                raise ValueError('Expected enrichment to resume after shutdown')
            if not shutdown and reason == 'shutdown':
                shutdown = True
                continue
        if reason != 'rotation':
            raise ValueError(f'Acquisition segment {segment} did not close by normal rotation')
    if acquire_restart and (not shutdown or result['segment_reason'] != 'enrichment_resumed'
                            or result['journal']['committed_id'] <= cursor):
        raise ValueError('Expected one graceful acquisition shutdown followed by durable journal progress')


def capture_progress(config_path, before, *, timeout=None, acquire_restart=False):
    """Require both streams to commit measurements accepted after the baseline."""
    runtime, data = paths(config_path)
    deadline = time.monotonic() + (before['flush_seconds'] + 12 if timeout is None else timeout)
    target = None
    if acquire_restart and not before.get('journal'):
        raise ValueError('Acquisition restart requires a raw journal baseline')
    while True:
        journal = receiver(runtime, before) if acquire_restart else None
        try:
            current = status(runtime, restarting_from=before if acquire_restart else None)
        except NotCommitted as error:
            pause(deadline, str(error))
            continue
        check_status(before, current, acquire_restart=acquire_restart)
        result = read_committed(data, current, journal=journal)
        advances = [passed(before, result, tag) for tag in STREAMS]
        if acquire_restart:
            # Freeze the backlog at the first post-start receiver heartbeat.
            # The live tail keeps moving and may be ahead by a full flush.
            if target is None and journal['updated_monotonic'] >= result['acquisition_started_monotonic']:
                target = max(before['journal']['last_id'], journal['last_id'])
            if (target is None or result['journal']['committed_id'] < target
                    or journal['received_bytes'] <= before['journal']['received_bytes']):
                pause(deadline, 'Acquisition did not catch up to the raw journal after restart')
                continue
            result['journal']['catch_up_id'] = target
        if all(advances):
            check_segments(data, before, result, deadline, acquire_restart=acquire_restart)
            return result
        missing = ', '.join(tag for tag, advanced in zip(STREAMS, advances) if not advanced)
        pause(deadline, f'Acquisition did not durably advance {missing} across targeted activation')
