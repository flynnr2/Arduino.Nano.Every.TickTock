"""Resume the two independent copies by durable file positions across rotations."""
import importlib.util
import json
from pathlib import Path
import threading

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi' / 'deploy'


def load(name):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


health = load('reboot_health')
receiver = load('diagnostics_receiver')


def write_records(path, numbers, mode='w'):
    with path.open(mode) as handle:
        for number in numbers:
            print(json.dumps(dict(event='health', record_id=str(number))), file=handle)


def test_reconnect_across_multiple_rotations(tmp_path):
    path = tmp_path / 'health.jsonl'
    write_records(path, [0])
    follower = health.SpoolFollower(tmp_path, path.name, 'disk_health', 3)
    first, = follower.poll()
    follower.close()
    write_records(path, range(1, 200), 'a')
    path.rename(tmp_path / 'health.jsonl.2')
    write_records(tmp_path / 'health.jsonl.1', range(200, 320))
    write_records(path, range(320, 400))
    resumed = health.SpoolFollower(tmp_path, path.name, 'disk_health', 3, first['resume']['disk_health'])
    try:
        records = list(resumed.poll(100)) + list(resumed.poll(400))
        assert [int(event['source_id']) for event in records] == list(range(1, 400))
    finally:
        resumed.close()


def test_inode_reused_and_record_changed_marks_gap_and_replays(tmp_path):
    path = tmp_path / 'health.jsonl'
    write_records(path, [1])
    follower = health.SpoolFollower(tmp_path, path.name, 'disk_health', 3)
    first, = follower.poll()
    follower.close()
    write_records(path, [2, 3])
    resumed = health.SpoolFollower(tmp_path, path.name, 'disk_health', 3, first['resume']['disk_health'])
    try:
        gap, second, third = resumed.poll()
        assert gap['data']['reason'] == 'cursor_outside_retained_files'
        assert (second['source_id'], third['source_id']) == ('2', '3')
    finally:
        resumed.close()


def test_receiving_identical_disk_and_ram_records_saves_both_cursors(tmp_path):
    output = tmp_path / 'records'
    pos = [3, 29, 'a' * 64]
    event = dict(stream='health', source_id='item', data={'event': 'health'})
    store = receiver.EvidenceStore(output)
    try:
        assert store.receive(dict(event, resume={'ram_health': pos}))
        assert not store.receive(dict(event, resume={'disk_health': pos}))
    finally:
        store.close()
    reopened = receiver.EvidenceStore(output)
    try:
        assert reopened.cursors == dict(ram_health=pos, disk_health=pos)
    finally:
        reopened.close()


def test_live_stream_continues_during_blocked_disk_read(tmp_path, monkeypatch):
    live = tmp_path / 'ram'
    live.mkdir()
    write_records(live / 'health.jsonl', [1])
    entered, release = threading.Event(), threading.Event()

    def blocked(*_args):
        entered.set()
        release.wait(3)

    monkeypatch.setattr(health, 'disk_backfill', blocked)
    import os
    r, w = os.pipe()

    class InertJournal:
        stdout = os.fdopen(r, 'rb')
        def poll(self):
            return None
        def kill(self):
            pass
        def wait(self, timeout):
            pass

    journal = InertJournal()
    monkeypatch.setattr(health.subprocess, 'Popen', lambda *a, **kw: journal)
    stop = threading.Event()
    stream = health.stream_records(tmp_path, stop, live_directory=live)
    try:
        first = next(stream)
        assert 'ram_health' in first['resume'] and entered.wait(1)
        assert next(stream)['data']['event'] == 'stream_heartbeat'
        write_records(live / 'health.jsonl', [2], 'a')
        assert next(stream)['source_id'] == '2'
    finally:
        release.set()
        stream.close()
        journal.stdout.close()
        os.close(w)


def test_forced_ssh_command_reads_only_expected_receiver_token():
    token = json.dumps({'disk_health': [15, 32, 'a' * 64]})
    requested = receiver.ssh_command('receiver.example', token)[-1]
    assert health.stream_checkpoint(None, requested) == token
    assert health.stream_checkpoint('explicit', requested) == 'explicit'
    assert health.stream_checkpoint(None, requested + ' --other') is None
    assert health.stream_checkpoint(None, requested.replace('--stream', '--once')) is None
    assert health.stream_checkpoint(None, 'unterminated "') is None
