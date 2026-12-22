import hashlib
import json

import pytest

from pendulum_pi import gold_inventory, storage
from pendulum_pi.config import Settings


def test_initialize_from_sealed_metadata_without_reading_payloads(tmp_path):
    archival = tmp_path / 'archive'
    identity = 'old-session/segment-000001'
    package = archival / identity
    package.mkdir(parents=True)
    (archival / '.replay' / identity).mkdir(parents=True)
    files = {name: {'bytes': 6, 'sha256': '0' * 64} for name in ('manifest.json', 'RAW.jsonl.gz')}
    raw = json.dumps({'format_version': 2, 'kind': 'nano', 'id': identity, 'files': files}).encode()
    (package / 'archive.json').write_bytes(raw)

    with storage.storage_lock(archival):
        assert gold_inventory.seed_index(archival) == 1

    # Catalogue reads must succeed without ever revisiting the source package.
    (archival / 'old-session').rename(archival / 'offline-session')
    files['archive.json'] = {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    wanted = {'digest': gold_inventory.package_digest(files), 'files': files}
    assert gold_inventory.load_package(archival, identity) == wanted
    assert gold_inventory.list_packages(archival) == [
        {'id': identity, 'digest': wanted['digest'], 'bytes': sum(record['bytes'] for record in files.values())},
    ]
    with storage.storage_lock(archival):
        assert gold_inventory.seed_index(archival) == 1


def test_storage_indexes_new_package_without_indexing_replay(tmp_path):
    config = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run',
                      archive_dir=tmp_path / 'archive', min_free_mb=0, compression_enabled=False)
    config.archive_dir.mkdir()
    identity = 'test-session/segment-000001'
    segment = config.data_dir / identity
    segment.mkdir(parents=True)
    names = ('PCPS.CSV', 'PCSW.CSV', 'RAW.jsonl', 'ANALYSIS.jsonl')
    raw = b'line\n'
    for name in names:
        (segment / name).write_bytes(raw)
    (segment / 'manifest.json').write_text(json.dumps({
        'session': 'test-session', 'segment': 1,
        'started_utc': '2026-12-22T17:00:00Z', 'closed_utc': '2026-12-22T18:00:00Z',
        'closed_reason': 'rotation', 'files': {name: {'bytes': len(raw), 'rows': 1} for name in names},
    }))
    with storage.storage_lock(config.archive_dir):
        assert gold_inventory.seed_index(config.archive_dir) == 0

    assert not storage.maintain_storage(config)['errors']

    entry = gold_inventory.load_package(config.archive_dir, identity)
    assert set(entry['files']) == {'archive.json', 'manifest.json', 'PCPS.CSV', 'PCSW.CSV', 'RAW.jsonl'}
    assert entry['files']['RAW.jsonl']['sha256'] == hashlib.sha256(raw).hexdigest()
    assert (config.archive_dir / '.replay' / identity / 'ANALYSIS.jsonl').is_file()


def test_invalid_package_does_not_publish_partial_index(tmp_path):
    package = tmp_path / 'session' / 'segment-000001'
    package.mkdir(parents=True)
    (package / 'archive.json').write_text('{}')
    with storage.storage_lock(tmp_path), pytest.raises(ValueError, match='Invalid version 2'):
        gold_inventory.seed_index(tmp_path)
    with pytest.raises(FileNotFoundError, match='not been initialized'):
        gold_inventory.list_packages(tmp_path)


def test_explicit_archive_reconciliation_recovers_catalogue_gap(tmp_path):
    def acknowledge(identity):
        package = tmp_path / identity
        package.mkdir(parents=True)
        files = {name: {'bytes': 6, 'sha256': '0' * 64} for name in ('manifest.json', 'RAW.jsonl.gz')}
        (package/'archive.json').write_text(json.dumps({
            'format_version': 2, 'kind': 'nano', 'id': identity, 'files': files,
        }))
        return package

    old = 'session/segment-000001'
    old_package = acknowledge(old)
    with storage.storage_lock(tmp_path):
        assert gold_inventory.seed_index(tmp_path) == 1
    (old_package/'archive.json').unlink()
    recent = 'session/segment-000002'
    acknowledge(recent)
    # Reconciliation is an explicit metadata scan. Previously indexed files
    # and acknowledgements need not be readable again.
    with storage.storage_lock(tmp_path):
        assert gold_inventory.reconcile_archive(tmp_path) == 1
        assert gold_inventory.reconcile_archive(tmp_path) == 0
    assert [entry['id'] for entry in gold_inventory.list_packages(tmp_path)] == [old, recent]
