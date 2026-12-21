"""Exercise migration with byte-preserved combined and split archives."""
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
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
    return data, archive, tmp_path / 'converted'


def command(station):
    _, archive, output = station
    return migration.main([
        '--archive-root', str(archive), '--output-dir', str(output),
    ])


def inventory(members):
    return {
        name: {'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        for name, payload in members.items()
    }


def archive_contents(directory):
    return {child.name: child.read_bytes() for child in directory.iterdir()}


def enriched_csv():
    return b'epoch,temperature_C,humidity_pct,pressure_hPa\n123,18,32,1010\n'


def write_legacy(archive, number, *, replay):
    session = 'session-abc'
    identity = f'{session}/segment-{number:06d}'
    directory = archive / identity
    directory.mkdir(parents=True)
    logical = {'PCSW.CSV': enriched_csv(), 'PCPS.CSV': enriched_csv(), 'RAW.jsonl': b'{}\n'}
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


def test_conversion_preserves_originals_and_restores_split_and_nano_only(station, capsys):
    data, archive, output = station
    split, combined = write_legacy(archive, 1, replay=True)
    nano_only, old_nano = write_legacy(archive, 2, replay=False)
    rollback = archive / '.rollback' / split
    rollback.mkdir(parents=True)
    (rollback / 'archive.json').write_bytes(combined['archive.json'])

    assert command(station) == 0
    report = json.loads(capsys.readouterr().out)
    assert [record['id'] for record in report['converted_segments']] == [split, nano_only]
    assert report['converted_segments'][0]['archive_json'] == inventory(combined)['archive.json']
    assert archive_contents(archive / split) == combined
    assert archive_contents(archive / nano_only) == old_nano
    assert not (archive / '.replay').exists()
    assert (output / rollback.relative_to(archive) / 'archive.json').read_bytes() == combined['archive.json']
    assert_split(output, data, split, combined)
    assert_split(output, data, nano_only, old_nano)


@pytest.mark.parametrize('damage', ['checksum', 'unexpected', 'symlink'])
def test_bad_archive_produces_no_output(station, capsys, damage):
    _, archive, output = station
    write_legacy(archive, 1, replay=True)
    identity, _ = write_legacy(archive, 2, replay=True)
    package = archive / identity
    journal = package / 'ANALYSIS.jsonl.gz'
    if damage == 'checksum':
        journal.write_bytes(bytes(len(journal.read_bytes())))
    elif damage == 'unexpected':
        (package / 'unlisted').write_bytes(b'unexpected')
    else:
        payload = journal.read_bytes()
        journal.unlink()
        (archive / 'journal').write_bytes(payload)
        journal.symlink_to(archive / 'journal')
    assert command(station) == 1
    assert damage in capsys.readouterr().err
    assert not output.exists()
    assert not (archive / '.replay').exists()


def test_requires_separate_new_output(station, capsys):
    _, archive, output = station
    write_legacy(archive, 1, replay=True)
    assert migration.main([
        '--archive-root', str(archive), '--output-dir', str(archive / 'nested'),
    ]) == 1
    assert 'separate from restored input' in capsys.readouterr().err
    assert command(station) == 0
    capsys.readouterr()
    assert command(station) == 1
    assert 'already exists' in capsys.readouterr().err


def test_reuses_verified_replay_package_from_interrupted_legacy_migration(station):
    data, archive, output = station
    identity, legacy = write_legacy(archive, 1, replay=True)
    replay = archive / '.replay' / identity
    replay.mkdir(parents=True)
    name = 'ANALYSIS.jsonl.gz'
    (replay / name).write_bytes(legacy[name])
    envelope = json.dumps({
        'format_version': 2, 'kind': 'replay', 'id': identity,
        'files': inventory({name: legacy[name]}),
    }).encode()
    (replay / 'archive.json').write_bytes(envelope)
    assert command(station) == 0
    assert (output / replay.relative_to(archive) / 'archive.json').read_bytes() == envelope
    assert archive_contents(archive / identity) == legacy
    assert_split(output, data, identity, legacy)


@pytest.mark.parametrize('damage', ['nano', 'replay', 'retired'])
def test_standalone_conversion_verifies_existing_split_packages(station, capsys, damage):
    data, archive, output = station
    identity, _ = write_legacy(archive, 1, replay=True)
    assert command(station) == 0
    capsys.readouterr()
    next_output = output.with_name('next-output')
    if damage == 'nano':
        (output / identity / 'PCSW.CSV.gz').write_bytes(b'corrupt')
    elif damage == 'replay':
        (output / '.replay' / identity / 'ANALYSIS.jsonl.gz').write_bytes(b'corrupt')
    else:
        (output / '.replay' / identity / 'ANALYSIS.jsonl.gz').unlink()
    assert command((data, output, next_output)) == 1
    expected = 'use a full restored backup' if damage == 'retired' else 'checksum mismatch'
    assert expected in capsys.readouterr().err
    assert not next_output.exists()


@pytest.fixture
def full_backup(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from backup_client import verify

    source = tmp_path / 'backup'
    archive = source / 'srv/archive'
    archive.mkdir(parents=True)
    data = source / 'var/data'
    data.mkdir(parents=True)
    identity, legacy = write_legacy(archive, 1, replay=True)
    (source / 'BACKUP-BASELINE.json').write_text(json.dumps({
        'hostname': 'synthetic-pi', 'data_root': '/var/data', 'archive_root': '/srv/archive',
    }))
    application = source / 'opt/pendulum/application.txt'
    application.parent.mkdir(parents=True)
    application.write_bytes(b'original version')
    # The live verifier checks a saved cursor against the preserved journal.
    with sqlite3.connect(data / 'observatory-history.sqlite3') as db:
        db.execute('CREATE TABLE analysis_offsets (path TEXT PRIMARY KEY, offset INTEGER)')
        db.execute('INSERT INTO analysis_offsets VALUES (?, ?)', (identity, 15))
    manifest = source / 'BACKUP-MANIFEST.json'
    entries = [
        {'path': path.relative_to(source).as_posix(), 'kind': 'file',
         **inventory({'file': path.read_bytes()})['file']}
        for path in sorted(source.rglob('*')) if path.is_file()
    ]
    manifest.write_text(json.dumps({
        'version': 1, 'entries': entries, 'started_utc': '2026-04-01T00:00:00+00:00',
    }))
    return source, identity, legacy, verify


def test_full_conversion_rechecks_backup_inventory_and_replay_cursor(full_backup, capsys):
    source, identity, legacy, verify = full_backup
    with pytest.raises(ValueError):
        verify(source, expected_scopes=[])
    output = source.parent / 'converted'
    manifest = source / 'BACKUP-MANIFEST.json'
    original_manifest = manifest.read_bytes()
    assert migration.main(['--restored-tree', str(source), '--output-dir', str(output)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['original_backup_manifest_sha256'] == hashlib.sha256(original_manifest).hexdigest()
    assert report['converted_backup_verification']['analysis_offsets_verified'] == 1
    assert report['converted_backup_verification']['split_replay_packages_verified'] == 1
    assert verify(output, expected_scopes=[]) == report['converted_backup_verification']
    provenance = json.loads((output / 'BACKUP-REPLAY-CONVERSION.json').read_text())
    assert provenance['converted_segments'] == report['converted_segments']
    assert provenance['original_backup_manifest_sha256'] == report['original_backup_manifest_sha256']
    assert (output / 'opt/pendulum/application.txt').read_bytes() == b'original version'
    assert archive_contents(source / 'srv/archive' / identity) == legacy
    assert manifest.read_bytes() == original_manifest
    assert_split(output / 'srv/archive', output / 'var/data', identity, legacy)


def test_full_conversion_rejects_damage_outside_the_archive(full_backup, capsys):
    source, _, _, _ = full_backup
    output = source.parent / 'converted'
    (source / 'BACKUP-BASELINE.json').write_bytes(b'{}')
    assert migration.main(['--restored-tree', str(source), '--output-dir', str(output)]) == 1
    assert 'Restored bytes differ' in capsys.readouterr().err
    assert not output.exists()
