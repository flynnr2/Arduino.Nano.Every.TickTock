"""Bounded, read-only evidence for recorders preserved across an installation."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from capture_continuity import counter, document, mapping, paths, recent, regular_file


CONFIG = Path('/var/lib/pendulum/config.json')
MOTION = Path('/var/lib/pendulum-motion/continuous')
BOOT = Path('/proc/sys/kernel/random/boot_id')
RECORDERS = ('raw', 'sensors', 'motion')


def identities(names):
    if not names:
        return {}
    result = subprocess.run(['systemctl', 'show', *(f'pendulum-{name}.service' for name in names),
                             '--property=Id,LoadState,ActiveState,MainPID,InvocationID'],
                            capture_output=True, text=True, timeout=10, check=True)
    found = {}
    for paragraph in result.stdout.strip().split('\n\n'):
        props = dict(line.split('=', 1) for line in paragraph.splitlines())
        name = props['Id'].removeprefix('pendulum-').removesuffix('.service')
        pid = int(props['MainPID'])
        invocation = props['InvocationID']
        if (props['LoadState'] != 'loaded' or props['ActiveState'] != 'active'
                or pid <= 0 or not re.fullmatch('[a-f0-9]{32}', invocation)):
            raise ValueError(f'Expected a running {name} recorder')
        found[name] = dict(pid=pid, invocation=invocation)
    if set(found) != set(names):
        raise ValueError('Incomplete recorder identities')
    return found


def raw(runtime, boot):
    value = document(runtime / 'nano-receiver.json')
    transport = mapping(value.get('transport'), 'raw transport')
    identity = value.get('identity')
    if (not recent(time.monotonic(), value.get('updated_monotonic'), 5) or value.get('boot_id') != boot
            or not isinstance(identity, str) or not identity or value.get('error')
            or transport.get('connected') is not True or transport.get('error')):
        raise ValueError('Raw receiver is stale or disconnected')
    cursor = None
    if value.get('logging_enabled') is True:
        cursor = value.get('last_id')
        if cursor is None:  # An empty journal may simply have been fully acknowledged.
            consumed = document(runtime / 'nano-consumed.json')
            if consumed.get('identity') != identity:
                raise ValueError('Raw journal identity mismatch')
            cursor = consumed.get('id')
        cursor = counter(cursor, 'journal cursor')
    return dict(identity=identity, cursor=cursor,
                **{key: counter(transport.get(key), key) for key in
                   ('generation', 'received_bytes', 'dropped_events', 'dropped_bytes')})


def sensors(data, boot, interval, since=None):
    database = data / 'sensor-history.sqlite3'
    if database.is_symlink() or not database.is_file():
        raise ValueError('Sensor history is unavailable')
    # Indexed, bounded range. Never run a migration, repair or archive scan here.
    limit = 4096
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=.5)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        rows = db.execute('SELECT mono, substr(payload,1,32769) FROM samples WHERE boot=? AND mono>=? '
                          'ORDER BY mono DESC LIMIT ?', (boot, since or 0, limit if since is not None else 1))
        latest = previous = None
        for stamp, payload in rows:
            if len(payload) > 32768:
                raise ValueError('Oversized sensor history row')
            record = mapping(json.loads(payload), 'sensor history')
            if previous is not None and previous - stamp > interval * 2 + 1:
                raise ValueError('Sensor history gap during deployment')
            readings = []
            for device in ('sht4x', 'bmp280'):
                value = mapping(record.get(device), device)
                good = value.get('last_good_monotonic')
                if value.get('ok') is not True or not recent(stamp, good, interval * 2 + 1):
                    raise ValueError(f'Failed or stale {device} reading')
                readings.append(good)
            if latest is None:
                latest = [stamp, *readings]
            previous = stamp
    if (latest is None or not recent(time.monotonic(), latest[0], interval * 2 + 2)
            or since is not None and previous != since):
        raise ValueError('Missing, stale or incomplete sensor history')
    return latest


def motion(pid):
    # Follow the writer's open summary, avoiding directory walks or decompression.
    directory = Path('/proc') / str(pid) / 'fd'
    for index, fd in enumerate(directory.iterdir()):
        if index >= 256:
            break
        try:
            path = Path(os.readlink(fd))
        except FileNotFoundError:
            continue
        if (path.name == 'minute-summary.csv' and path.parent.parent.parent == MOTION
                and re.fullmatch(r'session-\d+-' + str(pid) + r'-[a-z0-9_]+', path.parent.name)):
            return path
    raise ValueError('No open minute summary for the active motion recorder')


def minutes(path):
    # UTC days rotate into a new directory with the same session and PID.
    from csv import DictReader
    with regular_file(path) as stream:
        header = stream.readline(1024)
        start = stream.tell()
        tail = max(start, os.fstat(stream.fileno()).st_size - 65536)
        if tail != start:
            stream.seek(tail)
            stream.readline(1024)
        raw_rows = stream.read(65536).splitlines(keepends=True)
    complete = [row.decode() for row in raw_rows if row.endswith(b'\n')]
    rows = []
    session = path.parent.name.split('-')
    for value in DictReader([header.decode(), *complete]):
        stamp, samples, gaps, errors, overruns = (int(value[key]) for key in
            ('minute_epoch', 'samples', 'sequence_gaps', 'device_read_errors', 'device_fifo_overruns'))
        if (stamp % 60 or samples <= 0 or min(gaps, errors, overruns) < 0):
            raise ValueError('Invalid or discontinuous motion minute summaries')
        rows.append([stamp, gaps, errors, overruns])
    if rows:
        chunk = path.parent / f'raw-{session[1]}-{session[2]}-{rows[-1][0]}.csv.gz'
        if chunk.is_symlink() or not chunk.is_file() or chunk.stat().st_size <= 0:
            raise ValueError('Motion summary has no committed sample file')
    return rows


def snapshot(names=None, config=CONFIG, *, exclude=()):
    if names is None:
        if not config.exists() and not Path('/opt/pendulum/installed-manifest.json').exists():
            return {}  # Initial host provisioning before application installation.
        settings = document(config)
        names = [name for name in RECORDERS if name not in exclude
                 and (name == 'raw' or settings.get(name + '_enabled', True) is not False)]
    if not names:
        return {}
    units = identities(names)
    runtime, data = paths(config)
    boot = BOOT.read_text().strip()
    result = dict(units=units, boot=boot, runtime=str(runtime), data=str(data))
    if 'raw' in units:
        result['raw'] = raw(runtime, boot)
        if result['raw']['cursor'] is None and document(config).get('logging_enabled', True):
            raise ValueError('Raw recorder is not logging')
    if 'sensors' in units:
        interval = document(config).get('sensor_interval_seconds', 1)
        if not .2 <= interval <= 60:
            raise ValueError('Invalid sensor polling interval')
        result['interval'] = interval
        result['sensors'] = sensors(data, boot, interval)
    if 'motion' in units:
        path = motion(units['motion']['pid'])
        rows = minutes(path)
        if not rows or not 0 <= time.time() - rows[-1][0] <= 135:
            raise ValueError('Wait for a recent committed motion minute before deployment')
        result.update(motion=rows[-1], summary=str(path))
    if identities(names) != units:
        raise ValueError('Recorder changed while establishing continuity baseline')
    return result


def advanced(before, target):
    boot, units = before['boot'], before['units']
    if BOOT.read_text().strip() != boot or identities(units) != units:
        raise ValueError('Protected recording service identity changed')
    ready = True
    if 'raw' in units:
        old = before['raw']
        new = raw(Path(before['runtime']), boot)
        if (any(new[k] != old[k] for k in ('identity', 'generation', 'dropped_bytes', 'dropped_events'))
                or new['received_bytes'] < old['received_bytes']
                or (new['cursor'] is None) != (old['cursor'] is None)
                or old['cursor'] is not None and new['cursor'] < old['cursor']):
            raise ValueError('Raw recorder reset, regressed or lost data')
        ready &= new['received_bytes'] > old['received_bytes']
        if old['cursor'] is not None:
            ready &= new['cursor'] > old['cursor']
    if 'sensors' in units:
        old = before['sensors']
        current = sensors(Path(before['data']), boot, before['interval'], old[0])
        ready &= all(a > b for a, b in zip(current, old))
    if 'motion' in units:
        path = motion(units['motion']['pid'])
        previous = Path(before['summary'])
        rows = minutes(path)
        if path != previous:
            if path.parent.name.split('-')[:3] != previous.parent.name.split('-')[:3]:
                raise ValueError('Motion recorder session changed')
            rows = minutes(previous) + rows
        baseline = before['motion']
        if baseline not in rows:
            raise ValueError('Motion continuity baseline is missing')
        last = baseline[0]
        for stamp, gaps, errors, overruns in rows[rows.index(baseline) + 1:]:
            if stamp != last + 60 or gaps or [errors, overruns] != baseline[2:]:
                raise ValueError('Motion samples missing, read errors or FIFO overruns')
            last = stamp
        ready &= last > baseline[0] and last >= target
    return ready


def progress(before):
    if not before:
        return
    target = int(time.time() // 60) * 60
    deadline = time.monotonic() + max(75, before.get('interval', 0) * 2 + 5)
    while not advanced(before, target):
        if time.monotonic() >= deadline:
            raise ValueError('Timed out waiting for preserved recording streams to advance')
        # A committed motion summary cannot appear before the UTC minute ends.
        time.sleep(max(1, min(10, target + 61 - time.time())) if 'motion' in before['units'] else 1)
    if identities(before['units']) != before['units']:
        raise ValueError('Protected recorder restarted during verification')
    print('Verified recorder identity and data progress: ' + ', '.join(before['units']), file=sys.stderr)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('begin', 'end'))
    parser.add_argument('state', type=Path)
    parser.add_argument('--preserved', nargs='*', choices=RECORDERS)
    args = parser.parse_args()
    try:
        if args.mode == 'begin':
            before = snapshot(args.preserved)
            with args.state.open('x') as output:
                json.dump(before, output)
        else:
            progress(document(args.state))
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        raise SystemExit(f'Recording continuity check failed: {error}') from None
