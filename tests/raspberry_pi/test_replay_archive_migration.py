"""Exercise migration with byte-preserved combined and split archives."""
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys

import pytest

from pendulum_pi import storage
from pendulum_pi.rebuild import member


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/migrate-replay-archives.py'
SPEC = importlib.util.spec_from_file_location('migrate_replay_archives', SCRIPT)
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


@pytest.fixture
def station(tmp_path):
    archive = tmp_path / 'archive'
    archive.mkdir()
    data = tmp_path / 'data'
    data.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({
        'data_dir': str(data),
        'archive_dir': str(archive),
        'runtime_dir': str(tmp_path / 'runtime'),
        'min_free_mb': 0,
    }))
    work = tmp_path / 'work'
    return config, data, archive, work


def command(station, operation, *selection):
    config, _, _, work = station
    return migration.main([
        operation, '--config', str(config), '--work-dir', str(work), *selection,
    ])


def inventory(members):
    return {
        name: {'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        for name, payload in members.items()
    }


def archive_contents(directory):
    return {child.name: child.read_bytes() for child in directory.iterdir()}


def write_restore_proof(work, identity, *, wrong_inventory=False):
    digest = hashlib.sha256((work / 'inventory.json').read_bytes()).hexdigest()
    (work / 'restore-verification.json').write_text(json.dumps({
        'state': 'verified', 'inventory_sha256': '0' * 64 if wrong_inventory else digest,
        'repository_readback': 'sha256-exact-archive-match', 'verified_segments': [identity],
    }))


def write_legacy(archive, number, *, replay):
    session = 'session-abc'
    identity = f'{session}/segment-{number:06d}'
    directory = archive / identity
    directory.mkdir(parents=True)
    logical = {'PCSW.CSV': b'epoch,value\n123,4\n', 'RAW.jsonl': b'{}\n'}
    if replay:
        logical['ANALYSIS.jsonl'] = b'{"sequence":1}\n{"sequence":2}\n'
    declared = {name: len(payload) for name, payload in logical.items()}
    manifest = {
        'format_version': 2,
        'session': session,
        'segment': number,
        'started_utc': '2026-04-01T00:00:00+00:00',
        'closed_utc': '2026-04-02T00:00:00+00:00',
        'closed_reason': 'rotation',
        'committed_bytes': declared,
        'files': {name: {'bytes': size} for name, size in declared.items()},
    }
    if replay:
        manifest['analysis_input_version'] = 1
    members = {
        name + '.gz': gzip.compress(payload, mtime=0) for name, payload in logical.items()
    }
    members['manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
    envelope = {'format_version': 1, 'id': identity, 'files': inventory(members)}
    members['archive.json'] = (json.dumps(envelope, indent=2) + '\n').encode()
    for name, payload in members.items():
        (directory / name).write_bytes(payload)
    return identity, members


def assert_split(archive, data, identity, legacy):
    expected = {name: payload for name, payload in legacy.items() if name != 'archive.json'}
    replay_name = 'ANALYSIS.jsonl.gz'
    nano = archive / identity
    replay = archive / '.replay' / identity
    nano_members = archive_contents(nano)
    assert json.loads(nano_members.pop('archive.json')) == {
        'format_version': 2,
        'kind': 'nano',
        'id': identity,
        'files': inventory(nano_members),
    }
    assert replay_name not in nano_members
    restored = dict(nano_members)
    if replay_name in expected:
        replay_members = archive_contents(replay)
        assert json.loads(replay_members.pop('archive.json')) == {
            'format_version': 2,
            'kind': 'replay',
            'id': identity,
            'files': inventory(replay_members),
        }
        assert replay_members.keys() == {replay_name}
        restored.update(replay_members)
        with member([data, archive], identity, 'ANALYSIS.jsonl') as stream:
            assert stream.read() == gzip.decompress(legacy[replay_name])
    else:
        assert not replay.exists()
    assert restored == expected
    storage._verify_archive_set(data, archive, identity, inventory(expected))


def test_stage_preserves_originals_and_restores_split_and_nano_only(station, capsys):
    _, data, archive, work = station
    split, combined = write_legacy(archive, 1, replay=True)
    nano_only, old_nano = write_legacy(archive, 2, replay=False)

    assert command(station, 'stage', '--all') == 0
    assert json.loads(capsys.readouterr().out)['verified_segments'] == 2
    assert archive_contents(archive / split) == combined
    assert archive_contents(archive / nano_only) == old_nano
    assert not (archive / '.replay').exists()
    assert not (data / 'catalogue.json').exists()

    restored = work.parent / 'restored'
    shutil.copytree(work / 'nano', restored)
    shutil.copytree(work / 'replay', restored / '.replay')
    assert_split(restored, data, split, combined)
    assert_split(restored, data, nano_only, old_nano)


def exchange_for_test():
    if sys.platform.startswith('linux'):
        return migration.exchange_directories()

    def simulate_exchange(left, right):
        temporary = left.with_name('.test-exchange')
        left.rename(temporary)
        right.rename(left)
        temporary.rename(right)

    return simulate_exchange


@pytest.mark.parametrize('interrupt_after_exchange', [False, True])
def test_apply_retries_interrupted_exchange_and_keeps_exact_originals(
        station, monkeypatch, capsys, interrupt_after_exchange):
    _, data, archive, work = station
    identity, legacy = write_legacy(archive, 1, replay=True)
    assert command(station, 'stage', '--id', identity) == 0
    capsys.readouterr()
    write_restore_proof(work, identity)
    active = archive / identity
    retained = work / 'nano' / identity
    original_inode = active.stat().st_ino
    replay = archive / '.replay' / identity
    exchange = exchange_for_test()
    attempts = []

    def interrupt_once(left, right):
        assert (left, right) == (active, retained)
        assert (replay / 'ANALYSIS.jsonl.gz').read_bytes() == legacy['ANALYSIS.jsonl.gz']
        attempts.append((left, right))
        first_attempt = len(attempts) == 1
        if not first_attempt or interrupt_after_exchange:
            exchange(left, right)
        if first_attempt:
            raise OSError('interrupted package exchange')

    monkeypatch.setattr(migration, 'exchange_directories', lambda: interrupt_once)
    assert command(station, 'apply') == 1
    assert 'interrupted package exchange' in capsys.readouterr().err
    original = retained if interrupt_after_exchange else active
    assert archive_contents(original) == legacy
    assert original.stat().st_ino == original_inode

    assert command(station, 'apply') == 0
    assert command(station, 'apply') == 0
    assert len(attempts) == (1 if interrupt_after_exchange else 2)
    assert archive_contents(retained) == legacy
    assert retained.stat().st_ino == original_inode
    assert_split(archive, data, identity, legacy)


@pytest.mark.parametrize('damage', ['source-before-stage', 'source-before-apply', 'staged-replay'])
def test_bad_checksum_blocks_archive_switch(station, monkeypatch, capsys, damage):
    _, _, archive, work = station
    identity, legacy = write_legacy(archive, 1, replay=True)
    source = archive / identity
    if damage == 'source-before-stage':
        damaged = source / 'ANALYSIS.jsonl.gz'
        operation = 'stage'
        selection = ('--id', identity)
    else:
        assert command(station, 'stage', '--id', identity) == 0
        capsys.readouterr()
        write_restore_proof(work, identity)
        location = source if damage == 'source-before-apply' else work / 'replay' / identity
        damaged = location / 'ANALYSIS.jsonl.gz'
        operation = 'apply'
        selection = ()
    payload = damaged.read_bytes()
    damaged.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    before = archive_contents(source)

    def unexpected_exchange(*args):
        pytest.fail('a damaged package reached the directory exchange')

    monkeypatch.setattr(migration, 'exchange_directories', lambda: unexpected_exchange)
    assert command(station, operation, *selection) == 1
    assert 'checksum mismatch' in capsys.readouterr().err
    assert archive_contents(source) == before
    assert (source / 'archive.json').read_bytes() == legacy['archive.json']
    assert not (archive / '.replay').exists()


def test_apply_requires_restore_of_exact_staged_inventory(station, capsys):
    _, _, archive, work = station
    identity, legacy = write_legacy(archive, 1, replay=True)
    assert command(station, 'stage', '--id', identity) == 0
    capsys.readouterr()
    assert command(station, 'apply') == 1
    assert 'restore-verification.json' in capsys.readouterr().err
    write_restore_proof(work, identity, wrong_inventory=True)
    assert command(station, 'apply') == 1
    assert 'restore-verification.json' in capsys.readouterr().err
    assert archive_contents(archive / identity) == legacy
    assert not (archive / '.replay').exists()
