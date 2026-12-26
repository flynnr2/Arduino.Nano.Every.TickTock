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


def status(runtime):
    value = document(runtime / 'status.json')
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


def read_committed(data, observed):
    directory, saved = segment_manifest(data, observed['recording_session'], observed['segment'])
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


def capture_snapshot(config_path):
    """Read a healthy acquisition baseline, including both durable measurements."""
    runtime, data = paths(config_path)
    observed = status(runtime)
    deadline = time.monotonic() + observed['flush_seconds'] + 10
    while True:
        result = read_committed(data, observed)
        if all(stream['committed'] for stream in result['streams'].values()):
            return result
        pause(deadline, 'Both acquisition measurement streams need committed rows before activation')
        current = status(runtime)
        check_status(observed, current)
        observed = current


def check_status(before, current):
    for key in IDENTITY:
        if before[key] != current[key]:
            raise ValueError(f'Acquisition identity changed during targeted activation ({key})')
    if current['segment'] < before['segment'] or current['updated_monotonic'] < before['updated_monotonic']:
        raise ValueError('Acquisition recording or status regressed during targeted activation')
    for name, previous in before['loss_counters'].items():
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


def capture_progress(config_path, before, *, timeout=None):
    """Require both streams to commit measurements accepted after the baseline."""
    runtime, data = paths(config_path)
    deadline = time.monotonic() + (before['flush_seconds'] + 12 if timeout is None else timeout)
    while True:
        current = status(runtime)
        check_status(before, current)
        result = read_committed(data, current)
        advances = [passed(before, result, tag) for tag in STREAMS]
        if all(advances):
            for segment in range(before['segment'], result['segment']):
                if time.monotonic() > deadline:
                    raise ValueError('Acquisition segment rotation check exceeded its time limit')
                _, saved = segment_manifest(data, before['recording_session'], segment)
                if saved.get('closed_reason') != 'rotation':
                    raise ValueError(f'Acquisition segment {segment} did not close by normal rotation')
            return result
        missing = ', '.join(tag for tag, advanced in zip(STREAMS, advances) if not advanced)
        pause(deadline, f'Acquisition did not durably advance {missing} across targeted activation')
