import csv
import gzip
import json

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
