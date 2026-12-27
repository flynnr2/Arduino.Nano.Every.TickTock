"""Selective deployment verifies producer evidence without touching acquisition."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pendulum_pi.measurement_csv import header


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
SPEC = importlib.util.spec_from_file_location('capture_continuity', DEPLOY / 'capture_continuity.py')
continuity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(continuity)
SESSION = '20261226T162000-001122334455'
FILES = {'CPS': 'PCPS.CSV', 'CSW': 'PCSW.CSV'}


@pytest.fixture
def station(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'runtime_dir': 'runtime', 'data_dir': 'data'}))
    clock = SimpleNamespace(now=100.0, sleeps=[])

    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(continuity, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    value = {'source': 'serial', 'boot_id': 'boot', 'acquisition_started_monotonic': 50,
             'connected': True, 'ready': True, 'capture_stale': False,
             'transport': {'generation': 3, 'dropped_events': 0, 'dropped_bytes': 0},
             'logging': {'active': True, 'enabled': True, 'session': SESSION, 'segment': 1,
                         'unrecorded': 0, 'flush_seconds': 2},
             'counters': dict.fromkeys(continuity.LOSS_COUNTERS, 0),
             'latest': {'CPS': {'seq': 43, 'drop_pps': 0},
                        'CSW': {'seq': 15, 'drop_pps': 0, 'drop_ir': 0, 'drop_swing': 0}}}
    value['counters'].update(accepted_CPS=600, accepted_CSW=300)

    def publish(recorded=None, *, manifest_only=False, status_only=False):
        segment = value['logging']['segment']
        path = tmp_path / 'data' / SESSION / f'segment-{segment:06d}'
        path.mkdir(parents=True, exist_ok=True)
        offsets = {}
        for tag, name in FILES.items():
            columns = header(tag)
            measurement = path / name
            if not measurement.exists():
                measurement.write_text(','.join(columns) + '\n')
            if recorded is None or tag in recorded:
                fields = dict.fromkeys(columns, '0')
                fields.update(value['latest'][tag])
                with measurement.open('a') as stream:
                    stream.write(','.join(str(fields[field]) for field in columns) + '\n')
            offsets[name] = measurement.stat().st_size
        if not status_only:
            (path / 'manifest.json').write_text(json.dumps({'session': SESSION, 'segment': segment,
                                                           'committed_bytes': offsets}))
        if not manifest_only:
            value['logging']['committed_bytes'] = offsets
            value.update(updated_monotonic=clock.now, last_pps_received_monotonic=clock.now,
                         last_swing_received_monotonic=clock.now)
            (runtime / 'status.json').write_text(json.dumps(value))
        return path

    def advance(*tags):
        clock.now += 1
        for tag in tags:
            record = value['latest'][tag]
            record['seq'] = (record['seq'] + 1) & 0xffffffff
            value['counters']['accepted_' + tag] += 1

    return SimpleNamespace(config=config, value=value, clock=clock, publish=publish, advance=advance)


def test_same_session_progress_accepts_sequence_wrap_and_older_status(station):
    station.value.pop('acquisition_started_monotonic')
    station.value['latest']['CPS']['seq'] = 0xffffffff
    station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    station.publish()

    after = continuity.capture_progress(station.config, before)

    assert after['recording_session'] == before['recording_session']
    assert after['streams']['CPS']['committed']['seq'] == 0
    assert after['streams']['CSW']['committed']['seq'] == 16


@pytest.mark.parametrize('publication', ['manifest_only', 'status_only'])
def test_observing_only_one_commit_publication_does_not_certify_new_rows(station, publication):
    station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    station.publish(**{publication: True})

    with pytest.raises(ValueError, match=r'durably advance CPS, CSW'):
        continuity.capture_progress(station.config, before, timeout=2.5)
    assert station.clock.sleeps == [1, 1, 0.5]


def test_requires_a_committed_swing_after_the_baseline_accepted_sequence(station):
    station.publish()
    station.advance('CSW')
    station.publish(('CPS',))
    before = continuity.capture_snapshot(station.config)
    assert before['streams']['CSW']['committed']['seq'] == 15
    assert before['streams']['CSW']['seq'] == 16
    station.advance('CPS')
    station.publish()

    with pytest.raises(ValueError, match='durably advance CSW'):
        continuity.capture_progress(station.config, before, timeout=1)


@pytest.mark.parametrize('closed_reason', ['rotation', 'storage_limit', None])
def test_rotation_requires_a_normally_closed_segment(station, closed_reason):
    directory = station.publish()
    before = continuity.capture_snapshot(station.config)
    manifest = directory / 'manifest.json'
    saved = json.loads(manifest.read_text())
    manifest.write_text(json.dumps(dict(saved, closed_reason=closed_reason)))
    # Closed measurements might already have been compressed by storage.
    for name in FILES.values():
        (directory / name).unlink()
    station.value['logging']['segment'] = 2
    station.advance('CPS', 'CSW')
    station.publish()

    if closed_reason == 'rotation':
        after = continuity.capture_progress(station.config, before)
        assert after['segment'] == 2
    else:
        with pytest.raises(ValueError, match='did not close by normal rotation'):
            continuity.capture_progress(station.config, before)


def test_capture_waits_for_first_commits_in_new_segment(station, monkeypatch):
    station.publish(recorded=())

    def sleep(seconds):
        station.clock.now += seconds
        station.publish()

    monkeypatch.setattr(continuity.time, 'sleep', sleep)
    baseline = continuity.capture_snapshot(station.config)
    assert baseline['updated_monotonic'] == 101
    assert baseline['streams']['CSW']['committed']['seq'] == 15


@pytest.mark.parametrize(('section', 'key'), [
    ('counters', 'storage_lost_CPS'), ('counters', 'analysis_input_lost'),
    ('counters', 'swing_missing'), ('counters', 'pps_missing'),
    ('transport', 'dropped_bytes'), ('transport', 'dropped_events'),
    ('logging', 'unrecorded'), ('CSW', 'drop_ir'), ('CPS', 'drop_pps'),
])
def test_rejects_capture_loss_even_when_both_streams_durably_advance(station, section, key):
    station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    value = station.value.get(section, station.value['latest'].get(section))
    value[key] = value.get(key, 0) + 1
    station.publish()

    with pytest.raises(ValueError, match=f'loss counter changed.*{key}'):
        continuity.capture_progress(station.config, before)


@pytest.mark.parametrize(('section', 'key', 'replacement', 'message'), [
    (None, 'boot_id', 'different', 'boot_id'),
    (None, 'acquisition_started_monotonic', 60, 'acquisition_started_monotonic'),
    ('transport', 'generation', 4, 'transport_generation'),
    ('logging', 'session', '20261226T162000-ffffffffffff', 'recording_session'),
    ('CSW', 'seq', 30, 'CSW sequence regressed or skipped'),
])
def test_rejects_changed_acquisition_identity_or_unexplained_sequence_jump(
        station, section, key, replacement, message):
    station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    value = station.value if section is None else station.value.get(section, station.value['latest'].get(section))
    value[key] = replacement
    station.publish()

    with pytest.raises(ValueError, match=message):
        continuity.capture_progress(station.config, before)


def test_refuses_truncated_committed_rows(station):
    path = station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    station.publish()
    stream = path / FILES['CPS']
    stream.write_bytes(stream.read_bytes()[:-1])

    with pytest.raises(ValueError, match='Committed measurement boundary is unreadable'):
        continuity.capture_progress(station.config, before)


def test_rotation_retries_when_storage_compresses_between_publications(station, monkeypatch):
    old = station.publish()
    before = continuity.capture_snapshot(station.config)
    manifest = old / 'manifest.json'
    saved = json.loads(manifest.read_text())
    manifest.write_text(json.dumps(dict(saved, closed_reason='rotation')))
    for name in FILES.values():
        (old / name).unlink()

    def sleep(seconds):
        station.clock.now += seconds
        station.value['logging']['segment'] = 2
        station.advance('CPS', 'CSW')
        station.publish()

    monkeypatch.setattr(continuity.time, 'sleep', sleep)
    assert continuity.capture_progress(station.config, before)['segment'] == 2


def test_rejects_an_explicit_raw_journal_error(station):
    station.publish()
    before = continuity.capture_snapshot(station.config)
    station.advance('CPS', 'CSW')
    station.value['transport']['raw_journal_error'] = 'Raw journal reached minimum free space'
    station.publish()

    with pytest.raises(ValueError, match='healthy raw acquisition journal'):
        continuity.capture_progress(station.config, before)


def update(path, **fields):
    value = json.loads(path.read_text())
    value.update(fields)
    path.write_text(json.dumps(value))


@pytest.fixture
def restarted(station):
    root = station.config.parent
    raw = root / 'runtime' / 'nano-receiver.json'
    pointer = root / 'data' / 'nano-session.json'
    transport = dict(station.value['transport'], connected=True, received_bytes=800)
    raw.write_text(json.dumps(dict(identity='journal', boot_id='boot', updated_monotonic=100,
                                   logging_enabled=True, last_id=15, transport=transport)))
    cursor = dict(identity='journal', generation=3, boot='boot', id=12)
    first = station.publish() / 'manifest.json'
    pointer.write_text(json.dumps(dict(session=SESSION, segment=1)))
    update(first, nano_cursor=cursor)
    before = continuity.capture_snapshot(station.config, acquire_restart=True)

    update(first, closed_reason='shutdown', unrecorded_since_service_start=0)
    station.advance('CPS', 'CSW')
    station.value['logging']['segment'] = 2
    station.value['acquisition_started_monotonic'] = 100.5
    second = station.publish() / 'manifest.json'
    update(pointer, segment=2)
    update(second, reason='enrichment_resumed', nano_cursor=dict(cursor, id=18))
    update(raw, transport=dict(transport, received_bytes=960), last_id=18, updated_monotonic=101)
    return SimpleNamespace(config=station.config, before=before, first=first, second=second, raw=raw,
                           pointer=pointer, status=root / 'runtime' / 'status.json')


def test_restart_permission_is_explicit_at_both_ends(restarted):
    with pytest.raises(ValueError, match='identity changed'):
        continuity.capture_progress(restarted.config, restarted.before)
    restarted.before.pop('journal')
    with pytest.raises(ValueError, match='journal baseline'):
        continuity.capture_progress(restarted.config, restarted.before, acquire_restart=True)


def test_restarted_consumer_waits_for_durable_backlog_but_not_the_moving_tail(restarted, station, monkeypatch):
    update(restarted.raw, last_id=20)

    def caught_up(seconds):
        assert seconds == 1
        station.clock.now += seconds
        update(restarted.raw, last_id=23)
        cursor = json.loads(restarted.second.read_text())['nano_cursor']
        update(restarted.second, nano_cursor=dict(cursor, id=20))

    monkeypatch.setattr(continuity.time, 'sleep', caught_up)
    after = continuity.capture_progress(restarted.config, restarted.before, acquire_restart=True)
    assert after['journal']['last_id'] == 23
    assert after['journal']['catch_up_id'] == after['journal']['committed_id'] == 20


@pytest.mark.parametrize('file,field,value,error', [
    ('raw', 'identity', 'new', 'journal changed'),
    ('raw', 'boot_id', 'new', 'healthy raw receiver'),
    ('raw', 'logging_enabled', False, 'healthy raw receiver'),
    ('raw', 'updated_monotonic', 10, 'healthy raw receiver'),
    ('raw', 'last_id', 19, 'catch up'),
    ('status', 'boot_id', 'new', 'identity changed'),
    ('status', 'acquisition_started_monotonic', 50, 'Waiting for fresh captures'),
    ('first', 'closed_reason', None, 'normal rotation'),
    ('first', 'closed_reason', 'rotation', 'graceful acquisition shutdown'),
    ('first', 'unrecorded_since_service_start', 1, 'lost records'),
    ('second', 'reason', 'service_start_serial', 'graceful acquisition shutdown'),
    ('pointer', 'segment', 1, 'checkpoint does not match'),
])
def test_restart_requires_same_receiver_and_graceful_durable_resume(restarted, file, field, value, error):
    update(getattr(restarted, file), **{field: value})
    with pytest.raises(ValueError, match=error):
        continuity.capture_progress(restarted.config, restarted.before, acquire_restart=True, timeout=1)


@pytest.mark.parametrize('file,field,key,value,error', [
    ('raw', 'transport', 'received_bytes', 800, 'catch up'),
    ('raw', 'transport', 'generation', 4, 'healthy raw receiver'),
    ('raw', 'transport', 'dropped_events', 1, 'loss counter changed'),
    ('second', 'nano_cursor', 'boot', 'new', 'does not match'),
    ('second', 'nano_cursor', 'identity', 'new', 'does not match'),
    ('first', 'nano_cursor', 'id', 11, 'regressed'),
    ('status', 'counters', 'accepted_CPS', 605, 'sequence regressed or skipped'),
    ('status', 'counters', 'analysis_input_lost', 1, 'loss counter changed'),
    ('status', 'logging', 'unrecorded', 1, 'loss counter changed'),
])
def test_restart_does_not_waive_receiver_or_consumer_loss(restarted, file, field, key, value, error):
    path = getattr(restarted, file)
    nested = json.loads(path.read_text())[field]
    nested[key] = value
    update(path, **{field: nested})
    with pytest.raises(ValueError, match=error):
        continuity.capture_progress(restarted.config, restarted.before, acquire_restart=True, timeout=1)


def test_normal_rotation_after_acquire_restart_retains_the_session_reason(station, restarted):
    # Recorder.tick closes a segment with 'rotation' and calls _open() on the
    # same session. The reason set by Recorder.start is unchanged.
    update(restarted.second, closed_reason='rotation', unrecorded_since_service_start=0)
    station.advance('CPS', 'CSW')
    station.value['logging']['segment'] = 3
    third = station.publish() / 'manifest.json'
    cursor = json.loads(restarted.second.read_text())['nano_cursor']
    update(third, reason='enrichment_resumed', nano_cursor=dict(cursor, id=24))
    update(restarted.pointer, segment=3)
    update(restarted.raw, last_id=24, updated_monotonic=102)
    after = continuity.capture_progress(station.config, restarted.before, acquire_restart=True)
    assert after['journal']['committed_id'] == 24
