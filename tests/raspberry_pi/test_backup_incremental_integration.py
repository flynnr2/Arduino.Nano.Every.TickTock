"""Real encrypted-repository recovery from synthetic cold and incremental captures."""
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
RESTIC = shutil.which('restic')


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / filename)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


client = module('incremental_integration_client', 'backup_client.py')
snapshot = module('incremental_integration_snapshot', 'backup_snapshot.py')


def recording(data, number, journal, *, closed):
    directory = data / 'synthetic-session' / f'segment-{number:06d}'
    directory.mkdir(parents=True)
    files = {'ANALYSIS.jsonl': journal}
    csv = b'seq,temperature_C,humidity_pct,pressure_hPa\n1,20.00,50.00,1013.00\n'
    files.update({'PCPS.CSV': csv, 'PCSW.CSV': csv})
    for name, raw in files.items():
        (directory / name).write_bytes(raw)
    manifest = dict(format_version=2, analysis_input_version=1,
                    files={name: {'bytes': len(raw)} for name, raw in files.items()},
                    committed_bytes={name: len(raw) for name, raw in files.items()})
    if closed:
        manifest['closed_utc'] = '2026-12-09T11:00:00Z'
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    return directory


@pytest.mark.skipif(RESTIC is None, reason='restic executable is required for encrypted recovery integration')
@pytest.mark.parametrize('seed_existing_snapshot', [False, True], ids=['warm-cache', 'seed-from-repository'])
def test_cold_then_incremental_real_restic_restore_needs_neither_cache_nor_source(tmp_path, monkeypatch, seed_existing_snapshot):
    monkeypatch.setenv('RESTIC_CACHE_DIR', str(tmp_path / 'restic-cache'))
    data = tmp_path / 'pi' / 'data'
    archive = tmp_path / 'pi' / 'archive'; archive.mkdir(parents=True)
    closed = recording(data, 1, b'{"synthetic":true}\n' * 65536, closed=True)
    active = recording(data, 2, b'{"synthetic":"active"}\n', closed=False)
    with sqlite3.connect(data / 'observatory-history.sqlite3') as db:
        db.execute('CREATE TABLE analysis_offsets(path TEXT, offset INTEGER)')
        for directory in (closed, active):
            db.execute('INSERT INTO analysis_offsets VALUES (?,?)',
                       (str(directory.relative_to(data)), (directory / 'ANALYSIS.jsonl').stat().st_size))
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in data.rglob('*') if path.is_file()}
    destination = tmp_path / 'backup'
    password = tmp_path / 'credentials' / 'restic.key'
    captures = []

    def local_transport(host, scopes, incoming, log, *, reuse=None, **kwargs):
        assert host == 'synthetic-pi' and scopes is None
        baseline = dict(hostname=host, started_utc=snapshot.utc_now(),
                        data_root=str(data), archive_root=str(archive), helper_revision='a' * 40)
        with tempfile.TemporaryDirectory(dir=tmp_path) as scratch, incoming.open('xb') as out:
            snapshot.stream_snapshot(data, archive, [data, archive], out, scratch, baseline,
                                     lambda: (123, {active}), lambda message: log.write(message + '\n'),
                                     reuse=reuse)
        with tarfile.open(incoming, 'r:') as tar:
            manifest = json.loads(tar.extractfile('BACKUP-MANIFEST.json').read())
            captures.append(dict(bytes=incoming.stat().st_size, requested=reuse or {},
                                 version=manifest['version'], names=tar.getnames()))

    # Give two invocations distinct report names even on very fast machines.
    class Clock(datetime):
        calls = 0
        base = datetime.now(timezone.utc)
        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            return cls.base + timedelta(seconds=cls.calls)

    monkeypatch.setattr(client, 'capture', local_transport)
    monkeypatch.setattr(client, 'datetime', Clock)
    monkeypatch.setattr(client.sys, 'argv', ['backup_client.py', '--host', 'synthetic-pi',
                                           '--destination', str(destination), '--password-file', str(password)])
    try:
        client.main()
    except subprocess.CalledProcessError as error:
        pytest.fail(f'Real backup failed: {error.stderr}')
    cold = json.loads((destination / 'last-verification.json').read_text())
    assert cold['state'] == 'verified' and cold['reused_closed_files'] == 0
    if seed_existing_snapshot:
        # Simulate upgrading a backup computer with an existing verified full
        # snapshot, but no newly introduced disposable recording cache.
        shutil.rmtree(destination / 'closed-recording-cache')
    try:
        client.main()
    except subprocess.CalledProcessError as error:
        pytest.fail(f'Real backup failed: {error.stderr}')
    warm = json.loads((destination / 'last-verification.json').read_text())
    assert warm['state'] == 'verified'
    assert captures[0]['version'] == 1 and not captures[0]['requested']
    assert captures[1]['version'] == 2 and captures[1]['requested']
    assert captures[1]['bytes'] < captures[0]['bytes'] / 5
    assert warm['reused_closed_files'] == len(list(closed.iterdir()))
    assert closed.joinpath('ANALYSIS.jsonl').as_posix().lstrip('/') not in captures[1]['names']
    assert warm['repository_readback'] == 'sha256-exact-archive-match'
    assert warm['analysis_offsets_verified'] == 2
    assert warm['phase_seconds']['encrypted_readback'] >= 0
    assert ('cache_seed' in warm['phase_seconds']) == seed_existing_snapshot
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in original} == original

    # Recovery is independent of the disposable cache, source Pi and client reuse code.
    shutil.rmtree(destination / 'closed-recording-cache')
    shutil.rmtree(tmp_path / 'pi')
    monkeypatch.setattr(client, 'materialize_reuse', lambda *_: pytest.fail('Stored full archives cannot require reuse materialization'))
    restic = [RESTIC, '--repo', str(destination / 'repository'), '--password-file', str(password)]
    for number, report in enumerate((cold, warm)):
        recovered = tmp_path / f'offline-{number}.tar'
        with recovered.open('xb') as out:
            subprocess.run(restic + ['dump', report['snapshot_id'], 'snapshot.tar'],
                           check=True, stdout=out, stderr=subprocess.PIPE)
        assert hashlib.sha256(recovered.read_bytes()).hexdigest() == report['archive_sha256']
        with tarfile.open(recovered, 'r:') as tar:
            manifest = json.loads(tar.extractfile('BACKUP-MANIFEST.json').read())
            assert manifest['version'] == 1
            assert closed.joinpath('ANALYSIS.jsonl').as_posix().lstrip('/') in tar.getnames()
        restored = tmp_path / f'offline-restored-{number}'
        client.extract(recovered, restored)
        verified = client.verify(restored, expected_scopes=[])
        assert verified['analysis_offsets_verified'] == 2
        assert verified['manifest_sha256'] == report['manifest_sha256']
        for source, expected_sha256 in original.items():
            if source.suffix != '.sqlite3':
                assert hashlib.sha256(restored.joinpath(source.as_posix().lstrip('/')).read_bytes()).hexdigest() == expected_sha256
    subprocess.run(restic + ['check', '--read-data'], check=True, capture_output=True)
