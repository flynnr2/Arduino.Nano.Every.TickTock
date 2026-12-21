import csv
import gzip
import json
from types import SimpleNamespace

import pytest

from pendulum_pi import motion_recording
from pendulum_pi.motion_recording import MotionRecording, RAW_FIELDS, SUMMARY_FIELDS


def test_records_exact_sample_schema_and_minute_summary(tmp_path):
    first = (120_001, 1, 1, 0, 0, 5, 10)
    second = (120_011, 1, 3, 10, 1000, 5, 10)
    third = (180_001, 2, 1, 0, 0, 5, 10)
    with MotionRecording(tmp_path, threshold_mg=300) as recording:
        recording.sample(first)
        recording.read_errors = 3
        recording.fifo_overruns = 2
        recording.sample(second)
        recording.sample(third)
    assert recording.samples == 3
    assert recording.sequence_gaps == 1
    raw_files = sorted(tmp_path.glob('raw-*.csv.gz'))
    assert [path.name.rsplit('-', 1)[1] for path in raw_files] == ['120.csv.gz', '180.csv.gz']
    for path, samples in zip(raw_files, ((first, second), (third,))):
        with gzip.open(path, 'rt', newline='') as stream:
            fieldnames, *rows = csv.reader(stream)
        assert tuple(fieldnames) == RAW_FIELDS
        assert [tuple(map(int, row)) for row in rows] == list(samples)
    with (tmp_path / 'minute-summary.csv').open(newline='') as stream:
        fieldnames, first_minute, second_minute = csv.reader(stream)
    assert tuple(fieldnames) == SUMMARY_FIELDS
    assert list(map(float, first_minute)) == [120, 2, 1, 122, 0, 0, 122, 122, 3, 2, 0]
    assert list(map(float, second_minute)) == [180, 1, 0, 0, 0, 0, 0, 0, 3, 2, 0]


def test_saves_uno_pre_and_post_trigger_windows(tmp_path):
    with MotionRecording(tmp_path) as recording:
        for elapsed in range(0, 26_000, 100):
            recording.sample((180_000 + elapsed, 1, elapsed // 100, elapsed,
                              1000 if elapsed == 12_000 else 0, 0, 0))
    [path] = tmp_path.glob('event-*.csv.gz')
    with gzip.open(path, 'rt', newline='') as stream:
        samples = list(csv.DictReader(stream))
    assert [int(row['elapsed_ms']) for row in samples] == list(range(2_000, 22_001, 100))
    events = [json.loads(line) for line in (tmp_path / 'events.jsonl').read_text().splitlines()]
    crossing, = (event for event in events if event['kind'] == 'threshold_crossing')
    clip, = (event for event in events if event['kind'] == 'event_clip')
    assert crossing['elapsed_ms'] == clip['first_trigger_ms'] == clip['last_trigger_ms'] == 12_000
    assert crossing['threshold_mg'] == 150
    assert clip['peak_mg'] == 244
    assert clip['trigger_samples'] == 1
    assert clip['samples'] == len(samples)
    assert clip['file'] == path.name


def test_caps_repeated_triggers_and_flushes_active_tail_on_exit(tmp_path):
    with MotionRecording(tmp_path) as recording:
        for elapsed in range(0, 61_000, 100):
            x = 0 if elapsed == 0 else 2000 if elapsed % 200 == 0 else -2000
            recording.sample((180_000 + elapsed, 1, elapsed // 100, elapsed, x, 0, 0))
    events = [json.loads(line) for line in (tmp_path / 'events.jsonl').read_text().splitlines()]
    first, second = (event for event in events if event['kind'] == 'event_clip')
    assert (first['first_trigger_ms'], first['last_trigger_ms']) == (100, 60_000)
    assert (second['first_trigger_ms'], second['last_trigger_ms']) == (60_100, 60_900)
    assert recording.clips_saved == 2


def test_continuous_recording_rotates_at_midnight_preserving_sequence(tmp_path, monkeypatch):
    midnight = 86400
    monkeypatch.setattr(motion_recording, 'time', SimpleNamespace(time=lambda: midnight - .1))
    old = ((midnight * 1000 - 99, 1, 1, 0, 1, 2, 3),
           (midnight * 1000 - 79, 1, 3, 20, 1000, 2, 3))
    new = (midnight * 1000 + 1, 1, 5, 100, 3, 4, 5)
    with MotionRecording(tmp_path, None, daily=True) as recording:
        recording.sample(old[0])
        recording.fifo_overruns += 1
        # A drain can record a fault just after midnight before its earlier samples.
        recording.event('fifo_overrun', midnight + .01)
        recording.sample(old[1])
        recording.sample(new)

    assert recording.samples == 3
    assert recording.sequence_gaps == 2
    [previous, current] = sorted(tmp_path.glob('1970-01-*/session-*'))
    assert [previous.parent.name, current.parent.name] == ['1970-01-01', '1970-01-02']
    assert not list(tmp_path.rglob('event-*.csv.gz'))
    for folder, rows in ((previous, old), (current, (new,))):
        assert folder.stat().st_mode & 0o777 == 0o700
        [raw] = folder.glob('raw-*.csv.gz')
        with gzip.open(raw, 'rt', newline='') as stream:
            fields, *samples = csv.reader(stream)
        assert tuple(fields) == RAW_FIELDS
        assert [tuple(map(int, sample)) for sample in samples] == list(rows)
        with (folder / 'minute-summary.csv').open(newline='') as stream:
            [summary] = csv.DictReader(stream)
        assert summary['sequence_gaps'] == '1'
        assert summary['device_fifo_overruns'] == '1'
    events = [json.loads(line) for line in (previous / 'events.jsonl').read_text().splitlines()]
    assert 'fifo_overrun' in {event['kind'] for event in events}
    continued = [json.loads(line) for line in (current / 'events.jsonl').read_text().splitlines()]
    assert {event['kind'] for event in continued} == {'raw_trial_chunk'}
    assert {event['session'] for event in events + continued} == {recording.session}


def test_continuous_restarts_do_not_overwrite_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(motion_recording, 'time', SimpleNamespace(time=lambda: 120))
    for value in (1, 2):
        with MotionRecording(tmp_path, None, daily=True) as recording:
            recording.sample((120_001, 1, 1, 0, value, 0, 0))
    raw_files = list(tmp_path.rglob('raw-*.csv.gz'))
    assert len(raw_files) == 2
    data = []
    for file in raw_files:
        with gzip.open(file, 'rt', newline='') as stream:
            [row] = csv.DictReader(stream)
        data.append(row['x_counts'])
    assert sorted(data) == ['1', '2']


def test_continuous_reserve_keeps_existing_chunks_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(motion_recording, 'time', SimpleNamespace(time=lambda: 120))
    available = SimpleNamespace(free=10000)
    monkeypatch.setattr(motion_recording.shutil, 'disk_usage', lambda _: available)
    with pytest.raises(OSError, match='free-space reserve'):
        with MotionRecording(tmp_path, None, daily=True, min_free_bytes=1000) as recording:
            recording.sample((120_001, 1, 1, 0, 1, 0, 0))
            recording.sample((180_001, 1, 2, 60_000, 2, 0, 0))
            # Still over the reserve, but the next compressed minute would consume it.
            available.free = 1001

    [raw] = tmp_path.rglob('raw-*.csv.gz')
    assert raw.name.endswith('-120.csv.gz')
    assert list(tmp_path.rglob('.raw-*')) == []
    with gzip.open(raw, 'rt', newline='') as stream:
        [row] = csv.DictReader(stream)
    assert row['x_counts'] == '1'
