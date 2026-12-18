"""Real encrypted-repository recovery from synthetic cold and incremental captures."""
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import io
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
@pytest.mark.parametrize('cache_mode', ['warm-cache', 'seed-from-repository', 'upgrade-recording-only-cache'])
def test_cold_then_incremental_real_restic_restore_needs_neither_cache_nor_source(tmp_path, monkeypatch, cache_mode):
    monkeypatch.setenv('RESTIC_CACHE_DIR', str(tmp_path / 'restic-cache'))
    data = tmp_path / 'pi' / 'data'
    archive = tmp_path / 'pi' / 'archive'; archive.mkdir(parents=True)
    closed = recording(data, 1, b'{"synthetic":true}\n' * 65536, closed=True)
    active = recording(data, 2, b'{"synthetic":"active"}\n', closed=False)
    app = tmp_path / 'pi' / 'opt' / 'pendulum'
    monkeypatch.setattr(snapshot, 'APPLICATION_ROOT', app)
    changed_app = app / 'releases' / 'synthetic' / 'main.py'
    environment = app / 'venvs' / 'synthetic' / 'library.bin'
    rollback_json = app / 'rollback-synthetic' / 'config.json'
    checkpoint = app / 'logbook-checkpoints' / 'synthetic' / 'snapshot.sqlite3'
    application_files = [changed_app, environment, rollback_json, checkpoint]
    for path in application_files: path.parent.mkdir(parents=True, exist_ok=True)
    changed_app.write_bytes(b'old application source\n' * 256)
    changed_app.chmod(0o640)
    environment.write_bytes(b'synthetic environment dependency\0' * 8192)
    rollback_json.write_bytes(b'{"synthetic":"rollback configuration"}')
    with sqlite3.connect(checkpoint) as db:
        db.execute('CREATE TABLE synthetic_checkpoint(value TEXT)')
        db.execute('INSERT INTO synthetic_checkpoint VALUES (?)', ('preserved state',))
    application_link = app / 'current'; application_link.symlink_to('releases/synthetic')
    with sqlite3.connect(data / 'observatory-history.sqlite3') as db:
        db.execute('CREATE TABLE analysis_offsets(path TEXT, offset INTEGER)')
        for directory in (closed, active):
            db.execute('INSERT INTO analysis_offsets VALUES (?,?)',
                       (str(directory.relative_to(data)), (directory / 'ANALYSIS.jsonl').stat().st_size))
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                for root in (data, app) for path in root.rglob('*')
                if path.is_file() and not path.is_symlink()}
    original_metadata = {path: path.lstat() for path in [*application_files, application_link]}

    destination = tmp_path / 'backup'
    password = tmp_path / 'credentials' / 'restic.key'
    captures = []

    def local_transport(host, scopes, incoming, log, *, reuse=None, **kwargs):
        assert host == 'synthetic-pi' and scopes is None
        baseline = dict(hostname=host, started_utc=snapshot.utc_now(),
                        data_root=str(data), archive_root=str(archive), helper_revision='a' * 40)
        with tempfile.TemporaryDirectory(dir=tmp_path) as scratch, incoming.open('xb') as out:
            snapshot.stream_snapshot(data, archive, [data, archive, app], out, scratch, baseline,
                                     lambda: (123, {active}), lambda message: log.write(message + '\n'),
                                     reuse=reuse)
        if cache_mode == 'upgrade-recording-only-cache' and not captures:
            # Old full archives classified app bytes as ordinary files or late
            # JSON. Preserve the declared synthetic root while exercising that
            # historical manifest shape against the current cache seeder.
            with tarfile.open(incoming, 'r:') as tar:
                archived = [(item, tar.extractfile(item).read() if item.isfile() else None) for item in tar]
            replacement = incoming.with_suffix('.legacy.tar')
            with tarfile.open(replacement, 'w') as tar:
                for item, raw in archived:
                    if item.name == 'BACKUP-MANIFEST.json':
                        manifest = json.loads(raw)
                        for entry in manifest['entries']:
                            if entry['kind'] == 'application-file':
                                entry['kind'] = 'late-state-file' if entry['path'].endswith('.json') else 'file'
                        raw = json.dumps(manifest, indent=2).encode(); item.size = len(raw)
                    tar.addfile(item, io.BytesIO(raw) if raw is not None else None)
            replacement.replace(incoming)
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
    assert cold['reused_application_files'] == cold['reused_files'] == 0
    expected_by_snapshot = [original.copy()]
    metadata_by_snapshot = [original_metadata]
    if cache_mode == 'seed-from-repository':
        shutil.rmtree(destination / 'closed-recording-cache')
    elif cache_mode == 'upgrade-recording-only-cache':
        cache = client.ClosedCache(destination, 'synthetic-pi')
        index = json.loads(cache.index.read_text())
        closed_names = {path.as_posix().lstrip('/') for path in closed.iterdir()}
        cache.index.write_text(json.dumps({name: item for name, item in index.items() if name in closed_names}))
        cache.capabilities.unlink()
        assert cache.index.exists() and any(cache.objects.iterdir())
    changed_app.write_bytes(b'new application source\n' * 256)
    original[changed_app] = hashlib.sha256(changed_app.read_bytes()).hexdigest()
    expected_by_snapshot.append(original.copy())
    metadata_by_snapshot.append({path: path.lstat() for path in [*application_files, application_link]})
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
    assert warm['reused_application_files'] == len(application_files) - 1
    assert warm['reused_files'] == warm['reused_closed_files'] + warm['reused_application_files']
    assert warm['reused_application_bytes'] == sum(path.stat().st_size for path in application_files if path != changed_app)
    assert changed_app.as_posix().lstrip('/') in captures[1]['names']
    assert application_link.as_posix().lstrip('/') in captures[1]['names']
    for path in application_files:
        if path != changed_app:
            assert path.as_posix().lstrip('/') not in captures[1]['names']
    assert closed.joinpath('ANALYSIS.jsonl').as_posix().lstrip('/') not in captures[1]['names']
    assert warm['repository_readback'] == 'sha256-exact-archive-match'
    assert warm['analysis_offsets_verified'] == 2
    assert warm['phase_seconds']['encrypted_readback'] >= 0
    assert ('cache_seed' in warm['phase_seconds']) == (cache_mode != 'warm-cache')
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
            for path, metadata in metadata_by_snapshot[number].items():
                header = tar.getmember(path.as_posix().lstrip('/'))
                assert header.mode == metadata.st_mode & 0o777
                assert header.uid == metadata.st_uid and header.gid == metadata.st_gid
                assert header.mtime == metadata.st_mtime
            assert tar.getmember(application_link.as_posix().lstrip('/')).linkname == 'releases/synthetic'
        restored = tmp_path / f'offline-restored-{number}'
        client.extract(recovered, restored)
        verified = client.verify(restored, expected_scopes=[])
        assert verified['analysis_offsets_verified'] == 2
        assert verified['manifest_sha256'] == report['manifest_sha256']
        for source, expected_sha256 in expected_by_snapshot[number].items():
            if source.suffix != '.sqlite3' or source.is_relative_to(app):
                assert hashlib.sha256(restored.joinpath(source.as_posix().lstrip('/')).read_bytes()).hexdigest() == expected_sha256
    subprocess.run(restic + ['check', '--read-data'], check=True, capture_output=True)
