"""Recovery tests use synthetic enriched evidence; no device access."""
import hashlib
import gzip
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tarfile

import pytest

SCRIPT=Path(__file__).resolve().parents[2]/'Raspberry.Pi/deploy/backup_client.py'
spec=importlib.util.spec_from_file_location('backup_client',SCRIPT)
backup=importlib.util.module_from_spec(spec);spec.loader.exec_module(backup)


def seal(root):
    entries=[]
    for p in sorted(root.rglob('*')):
        if p.is_file() and p.name != 'BACKUP-MANIFEST.json':
            entries.append({'path':str(p.relative_to(root)),'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'kind':'file'})
    (root/'BACKUP-MANIFEST.json').write_text(json.dumps({'version':1,'started_utc':'2026-11-08T00:00:00Z','entries':entries}))


def seal_nano(directory):
    files = {path.name: {'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
             for path in directory.iterdir() if path.name != 'archive.json'}
    rel = directory.parent.name + '/' + directory.name
    (directory / 'archive.json').write_text(json.dumps(
        {'format_version': 2, 'kind': 'nano', 'id': rel, 'files': files}))


def fixture(root, offset=6):
    data=root/'var/lib/pendulum/data'; segment=data/'session/segment-000001'
    segment.mkdir(parents=True)
    (segment/'ANALYSIS.jsonl').write_bytes(b'{}\n{}\n')
    for name in ('PCSW.CSV','PCPS.CSV'):
        (segment/name).write_text('seq,temperature_C,humidity_pct,pressure_hPa\n1,20.00,50.00,1013.00\n')
    with sqlite3.connect(data/'observatory-history.sqlite3') as db:
        db.execute('CREATE TABLE analysis_offsets(path TEXT, offset INTEGER)')
        db.execute('INSERT INTO analysis_offsets VALUES (?,?)',('session/segment-000001',offset))
    (root/'BACKUP-BASELINE.json').write_text(json.dumps({'data_root':'/var/lib/pendulum/data','archive_root':'/var/lib/archive','hostname':'test-pi','snapshot_boundary_utc':'2026-11-08T00:00:00Z'}))
    seal(root)
    return segment


def test_restored_golden_copy_is_checked_without_reenrichment(tmp_path):
    segment=fixture(tmp_path)
    before=(segment/'PCSW.CSV').read_bytes()
    result=backup.verify(tmp_path)
    assert result['analysis_offsets_verified']==1
    assert result['hostname']=='test-pi'
    assert len(result['enriched_samples'])==2
    assert (segment/'PCSW.CSV').read_bytes()==before
    (segment/'PCSW.CSV').write_text('damaged')
    with pytest.raises(ValueError,match='Restored bytes differ'): backup.verify(tmp_path)


def test_replay_cursors_cannot_exceed_preserved_evidence(tmp_path):
    fixture(tmp_path,offset=200)
    with pytest.raises(ValueError,match='exceeds protected journal'): backup.verify(tmp_path)


def test_replay_cursor_must_end_at_complete_record(tmp_path):
    fixture(tmp_path,offset=4)
    with pytest.raises(ValueError,match='complete journal line'): backup.verify(tmp_path)


@pytest.mark.parametrize('modern',[None,'declared','version'])
def test_archived_legacy_cursor_uses_only_its_declared_journal(tmp_path,modern):
    segment=fixture(tmp_path)
    original=(segment/'ANALYSIS.jsonl').read_bytes()
    (segment/'ANALYSIS.jsonl').unlink()
    archived=tmp_path/'var/lib/archive/session/segment-000001'
    archived.mkdir(parents=True)
    (archived/'RAW.jsonl.gz').write_bytes(gzip.compress(original))
    recording={'format_version':2,'files':{'RAW.jsonl':{'bytes':len(original)}}}
    if modern=='declared': recording['files']['ANALYSIS.jsonl']={'bytes':len(original)}
    if modern=='version': recording['analysis_input_version']=1
    for directory in (segment,archived):
        (directory/'manifest.json').write_text(json.dumps(recording))
    seal_nano(archived)
    seal(tmp_path)
    if modern:
        with pytest.raises(ValueError,match='no preserved journal'): backup.verify(tmp_path)
    else:
        result=backup.verify(tmp_path)
        assert result['analysis_offsets_verified']==result['legacy_raw_offsets_verified']==1
        assert gzip.decompress((archived/'RAW.jsonl.gz').read_bytes())==original


def test_legacy_cursor_cannot_exceed_declared_journal_length(tmp_path):
    segment=fixture(tmp_path)
    (segment/'ANALYSIS.jsonl').rename(segment/'RAW.jsonl')
    (segment/'manifest.json').write_text(json.dumps({'format_version':2,'files':{'RAW.jsonl':{'bytes':3}}}))
    seal(tmp_path)
    with pytest.raises(ValueError,match='declared journal length'): backup.verify(tmp_path)


def test_conflicting_preserved_journal_declarations_fail_closed(tmp_path):
    segment=fixture(tmp_path)
    (segment/'manifest.json').write_text(json.dumps({'format_version':2,'files':{'ANALYSIS.jsonl':{'bytes':6}}}))
    archived=tmp_path/'var/lib/archive/session/segment-000001'
    archived.mkdir(parents=True)
    (archived/'manifest.json').write_text(json.dumps({'format_version':2,'files':{'RAW.jsonl':{'bytes':6}}}))
    seal_nano(archived)
    seal(tmp_path)
    with pytest.raises(ValueError,match='Conflicting preserved'): backup.verify(tmp_path)


def test_legacy_cursor_before_eof_and_unclosed_manifest_are_preserved(tmp_path):
    segment=fixture(tmp_path,offset=3)
    (segment/'ANALYSIS.jsonl').rename(segment/'RAW.jsonl')
    (segment/'manifest.json').write_text(json.dumps({'format_version':2,'files':{'RAW.jsonl':{'bytes':6}}}))
    seal(tmp_path)
    assert backup.verify(tmp_path)['legacy_raw_offsets_verified']==1


def split_replay_fixture(root, *, cursor=6):
    segment = fixture(root, offset=cursor)
    rel = 'session/segment-000001'
    archive = root / 'var/lib/archive'
    nano = archive / rel
    nano.mkdir(parents=True)
    replay = archive / '.replay' / rel
    replay.mkdir(parents=True)
    recording = {'format_version': 2, 'analysis_input_version': 1,
                 'closed_utc': '2026-11-07T00:00:00Z',
                 'committed_bytes': {'ANALYSIS.jsonl': 6},
                 'files': {'ANALYSIS.jsonl': {'bytes': 6}}}
    (nano / 'manifest.json').write_text(json.dumps(recording))
    seal_nano(nano)
    source = segment / 'ANALYSIS.jsonl'
    compressed = gzip.compress(source.read_bytes())
    source.unlink()
    journal = replay / 'ANALYSIS.jsonl.gz'
    journal.write_bytes(compressed)
    package = {'format_version': 2, 'kind': 'replay', 'id': rel,
               'files': {journal.name: {'bytes': len(compressed), 'sha256': hashlib.sha256(compressed).hexdigest()}}}
    (replay / 'archive.json').write_text(json.dumps(package))
    db_path = segment.parents[1] / 'observatory-history.sqlite3'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE analysis_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        db.execute("INSERT INTO analysis_state VALUES (1, '{}')")
    return nano, journal, db_path, rel


def test_restore_accepts_split_replay_package(tmp_path):
    split_replay_fixture(tmp_path)
    seal(tmp_path)
    result = backup.verify(tmp_path)
    assert result['analysis_offsets_verified'] == 1
    assert result['analysis_retired_offsets_verified'] == 0
    assert result['split_replay_packages_verified'] == 1
    assert 'replay_retirement_token' not in result


@pytest.mark.parametrize('combined_version', [1, 2])
def test_restore_rejects_analysis_journal_in_nano_directory(tmp_path, combined_version):
    nano, journal, _, _ = split_replay_fixture(tmp_path)
    journal.rename(nano / journal.name)
    journal.with_name('archive.json').unlink()
    seal_nano(nano)
    proof = nano / 'archive.json'
    if combined_version == 1:
        package = json.loads(proof.read_text())
        package['format_version'] = 1
        del package['kind']
        proof.write_text(json.dumps(package))
    seal(tmp_path)
    # The offline converter can authenticate the original inventory before rewriting it.
    backup.verify_full_inventory(tmp_path)
    with pytest.raises(ValueError, match='(nano archive package manifest|Nano archive package members)'):
        backup.verify(tmp_path)


def test_restore_checks_split_archive_even_with_a_retained_local_copy(tmp_path):
    _, journal, db_path, rel = split_replay_fixture(tmp_path)
    (db_path.parent / rel / 'ANALYSIS.jsonl').write_bytes(gzip.decompress(journal.read_bytes()))
    seal(tmp_path)
    assert backup.verify(tmp_path)['split_replay_packages_verified'] == 1

    receipt = journal.with_name('archive.json')
    package = json.loads(receipt.read_text())
    package['files'][journal.name]['sha256'] = '0' * 64
    receipt.write_text(json.dumps(package))
    seal(tmp_path)
    with pytest.raises(ValueError, match='differs from its package manifest'):
        backup.verify(tmp_path)


@pytest.mark.parametrize('cursor', [0, 3])
def test_restore_checks_committed_split_bytes_beyond_cursor(tmp_path, cursor):
    _, journal, db_path, _ = split_replay_fixture(tmp_path, cursor=cursor)
    if cursor == 0:
        with sqlite3.connect(db_path) as db:
            db.execute('DELETE FROM analysis_offsets')
    compressed = gzip.compress(b'{}\n')
    journal.write_bytes(compressed)
    receipt = journal.with_name('archive.json')
    package = json.loads(receipt.read_text())
    package['files'][journal.name] = {'bytes': len(compressed), 'sha256': hashlib.sha256(compressed).hexdigest()}
    receipt.write_text(json.dumps(package))
    seal(tmp_path)
    with pytest.raises(ValueError, match='durable frontier exceeds protected journal'):
        backup.verify(tmp_path)


@pytest.mark.parametrize('case', ['valid', 'no-marker', 'incomplete', 'open', 'legacy', 'wrong-offset'])
def test_restore_only_waives_missing_journal_for_explicit_completed_modern_expiry(tmp_path, case):
    nano, journal, db_path, rel = split_replay_fixture(tmp_path, cursor=3 if case == 'incomplete' else 6)
    journal.unlink()
    manifest = nano / 'manifest.json'
    record = json.loads(manifest.read_text())
    if case == 'open':
        record.pop('closed_utc')
    if case == 'legacy':
        record.pop('analysis_input_version')
        record['committed_bytes'] = {'RAW.jsonl': 6}
        record['files'] = {'RAW.jsonl': {'bytes': 6}}
    manifest.write_text(json.dumps(record))
    seal_nano(nano)
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE analysis_retired(path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        if case != 'no-marker':
            db.execute('INSERT INTO analysis_retired VALUES (?, ?)', (rel, 3 if case in ('incomplete', 'wrong-offset') else 6))
    seal(tmp_path)
    if case == 'valid':
        result = backup.verify(tmp_path)
        assert result['analysis_offsets_verified'] == result['analysis_retired_offsets_verified'] == 1
        assert 'replay_retirement_token' not in result
    else:
        with pytest.raises(ValueError, match='no preserved journal'):
            backup.verify(tmp_path)


@pytest.mark.parametrize('fault', [None, 'missing-payload', 'bad-token', 'offset', 'orphan', 'archived-hash', 'retired', 'missing-state'])
def test_restore_only_proves_a_fully_verified_frozen_retirement_batch(tmp_path, fault):
    _, journal, db_path, rel = split_replay_fixture(tmp_path)
    token = 'abcdef01' * 4
    if fault == 'missing-payload':
        journal.unlink()
    if fault == 'archived-hash':
        receipt = journal.with_name('archive.json')
        package = json.loads(receipt.read_text())
        package['files'][journal.name]['sha256'] = '0' * 64
        receipt.write_text(json.dumps(package))
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE analysis_retirement_batch (id INTEGER PRIMARY KEY CHECK(id=1), token TEXT NOT NULL)')
        db.execute('INSERT INTO analysis_retirement_batch VALUES (1, ?)', (token.upper() if fault == 'bad-token' else token,))
        db.execute('CREATE TABLE analysis_retirement_pending(path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
        db.execute('INSERT INTO analysis_retirement_pending VALUES (?, ?)', (rel, 3 if fault == 'offset' else 6))
        if fault == 'orphan':
            db.execute('INSERT INTO analysis_retirement_pending VALUES (?, 6)', ('session/segment-000002',))
        if fault == 'missing-state':
            db.execute('DELETE FROM analysis_state')
        if fault == 'retired':
            db.execute('CREATE TABLE analysis_retired(path TEXT PRIMARY KEY, offset INTEGER NOT NULL)')
            db.execute('INSERT INTO analysis_retired VALUES (?, 6)', (rel,))
    seal(tmp_path)
    if fault is None:
        assert backup.verify(tmp_path)['replay_retirement_token'] == token
    else:
        with pytest.raises(ValueError, match='Retirement|retirement|package manifest'):
            backup.verify(tmp_path)


@pytest.mark.parametrize('kind',['traversal','symlink-parent'])
def test_archive_cannot_write_outside_new_restore(tmp_path,kind):
    path=tmp_path/'bad.tar'
    with tarfile.open(path,'w') as tar:
        if kind=='traversal':
            info=tarfile.TarInfo('../outside');info.size=1;tar.addfile(info,io.BytesIO(b'x'))
        else:
            a=tarfile.TarInfo('link');a.type=tarfile.SYMTYPE;a.linkname=str(tmp_path);tar.addfile(a)
            b=tarfile.TarInfo('link/outside');b.type=tarfile.SYMTYPE;b.linkname='/etc';tar.addfile(b)
    with pytest.raises(ValueError): backup.extract(path,tmp_path/'restored')
    assert not (tmp_path/'outside').exists()


@pytest.fixture
def component_client_engine(monkeypatch):
    """Minimal typed verifier isolates the client's transport/intent contract."""
    from types import SimpleNamespace
    calls = []

    def normalize(scopes):
        if not scopes or len(set(scopes)) != len(scopes) or any(s not in {'logbook', 'configuration'} for s in scopes):
            raise ValueError('Unknown or duplicate component scopes')
        return sorted(scopes)

    def verify_component(root, expected_scopes=None):
        header = json.loads((root/'COMPONENT-BACKUP.json').read_text())
        scopes = normalize(header['scopes'])
        if expected_scopes is not None and scopes != normalize(expected_scopes):
            raise ValueError('Requested component scopes differ')
        calls.append(root)
        return dict(schema='pendulum-component-backup.v1', scopes=scopes,
                    manifest_sha256=backup.digest(root/'COMPONENT-BACKUP.json'),
                    recovery_check='hashes+sqlite+component-scopes', hostname='synthetic-pi')

    engine = SimpleNamespace(normalize_scopes=normalize, verify_restored=verify_component,
                             coverage_from_full=lambda *args: {})
    monkeypatch.setattr(backup, 'component_engine', lambda: engine)
    return calls


def component_archive(path, scopes=('logbook',)):
    payload = json.dumps({'schema': 'pendulum-component-backup.v1', 'scopes': list(scopes)}).encode()
    with tarfile.open(path, 'w') as tar:
        info = tarfile.TarInfo('COMPONENT-BACKUP.json'); info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return path.read_bytes()


def mocked_pipeline(tmp_path, monkeypatch, archive_bytes, *, corrupt=False, decrypt_failure=False, snapshot='a'*64):
    import subprocess
    from types import SimpleNamespace
    calls = []
    saved = {}

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[0] == 'ssh':
            if command[-1].endswith('-stream'):
                kwargs['stdout'].write(archive_bytes)
            return SimpleNamespace(stdout='')
        if 'backup' in command:
            saved['bytes'] = Path(command[-1]).read_bytes()
            return SimpleNamespace(stdout=json.dumps({'message_type':'summary', 'snapshot_id':snapshot})+'\n')
        if 'dump' in command:
            if decrypt_failure:
                raise subprocess.CalledProcessError(1, command)
            kwargs['stdout'].write(saved['bytes'] + (b'corrupt' if corrupt else b''))
        return SimpleNamespace(stdout='')

    class Readback:
        def __init__(self, command, **kwargs):
            calls.append((command, kwargs))
            self.stdout = io.BytesIO(saved['bytes'] + (b'corrupt' if corrupt else b''))
            self.returncode = 1 if decrypt_failure else 0
        def __enter__(self): return self
        def __exit__(self, *args): self.stdout.close()
        def wait(self): return self.returncode
        def terminate(self): pass

    monkeypatch.setattr(backup.subprocess, 'Popen', Readback)
    monkeypatch.setattr(backup.subprocess, 'run', run)
    destination = tmp_path/'destination'
    destination.mkdir()
    (destination/'last-verification.json').write_text('preserved full receipt')
    argv = ['backup_client', '--host', 'synthetic-pi', '--destination', str(destination),
            '--password-file', str(tmp_path/'password'), '--publish-receipt']
    return calls, destination, argv


def test_scoped_pipeline_restores_once_and_authenticates_exact_readback(tmp_path, monkeypatch, component_client_engine):
    captured = component_archive(tmp_path/'synthetic.tar')
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, captured)
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--scopes', 'logbook'])
    backup.main()
    ssh = [(cmd, kw) for cmd, kw in calls if cmd[0] == 'ssh']
    assert ssh[0][0][-1] == '/usr/local/sbin/pendulum-component-backup-stream'
    assert json.loads(ssh[0][1]['input']) == {'scopes':['logbook']}
    assert ssh[1][0][-1] == '/usr/local/sbin/pendulum-component-backup-receipt'
    assert ssh[0][0][-4:-1] == ssh[1][0][-4:-1]
    assert_ssh_policy(ssh[0][0])
    assert_ssh_policy(ssh[1][0])
    receipt = json.loads(ssh[1][1]['input'])
    assert receipt['scopes'] == ['logbook'] and receipt['state'] == 'verified'
    assert len(component_client_engine) == 1
    assert receipt['repository_readback'] == 'sha256-exact-archive-match'
    assert receipt['archive_bytes'] == len(captured)
    assert (dest/'last-verification.json').read_text() == 'preserved full receipt'
    assert (dest/'last-component-logbook-verification.json').exists()
    command = next(cmd for cmd, _ in calls if 'backup' in cmd)
    assert 'pendulum-component' in command and 'pendulum-golden' not in command
    assert command[command.index('--stdin-filename')+1] == 'component-snapshot.tar'


@pytest.mark.parametrize('failure', ['corrupt', 'decrypt_failure', 'unsafe_snapshot'])
def test_scoped_pipeline_never_publishes_failed_restore(tmp_path, monkeypatch, component_client_engine, failure):
    import subprocess
    captured = component_archive(tmp_path/'synthetic.tar')
    options = {failure: True} if failure != 'unsafe_snapshot' else {'snapshot':'../unsafe'}
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, captured, **options)
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--scopes','logbook'])
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        backup.main()
    assert not any(cmd[-1].endswith('-receipt') for cmd, _ in calls)
    assert not (dest/'last-component-logbook-verification.json').exists()
    assert (dest/'last-verification.json').read_text() == 'preserved full receipt'


@pytest.mark.parametrize('scopes', [None, 'configuration'])
def test_component_archive_cannot_satisfy_different_client_intent(tmp_path, monkeypatch, component_client_engine, scopes):
    archive = tmp_path/'synthetic.tar'
    captured = component_archive(archive)
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, captured)
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--archive', str(archive)] +
                        (['--scopes',scopes] if scopes else []))
    with pytest.raises(ValueError, match='full backup request|scopes differ'):
        backup.main()
    assert not any('backup' in cmd or cmd[-1].endswith('-receipt') for cmd, _ in calls)


@pytest.mark.parametrize('scopes', ['', 'logbook,logbook', '../data', 'logbook,--arbitrary'])
def test_invalid_scopes_fail_before_transport(tmp_path, monkeypatch, component_client_engine, scopes):
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, b'')
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--scopes',scopes])
    with pytest.raises(SystemExit):
        backup.main()
    assert not calls


def test_default_pipeline_retains_full_snapshot_and_receipt_helpers(tmp_path, monkeypatch, component_client_engine):
    tree = tmp_path/'full'; tree.mkdir(); fixture(tree)
    archive = tmp_path/'full.tar'
    with tarfile.open(archive,'w') as tar:
        for path in tree.rglob('*'):
            if path.is_file(): tar.add(path, arcname=path.relative_to(tree))
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, archive.read_bytes())
    monkeypatch.setattr(backup.sys, 'argv', argv)
    backup.main()
    ssh = [(cmd, kw) for cmd, kw in calls if cmd[0] == 'ssh']
    assert ssh[0][0][-1] == '/usr/local/sbin/pendulum-backup-stream'
    assert ssh[0][1]['input'] == b''
    assert ssh[1][0][-1] == '/usr/local/sbin/pendulum-backup-receipt'
    assert ssh[0][0][-4:-1] == ssh[1][0][-4:-1]
    assert_ssh_policy(ssh[0][0])
    assert_ssh_policy(ssh[1][0])
    assert json.loads((dest/'last-verification.json').read_text())['state'] == 'verified'
    command = next(cmd for cmd, _ in calls if 'backup' in cmd)
    assert 'pendulum-golden' in command
    assert command[command.index('--stdin-filename')+1] == 'snapshot.tar'


def assert_ssh_policy(command, compression=None):
    assert command[:2] == ['ssh', '-T']
    options = [command[i+1] for i, value in enumerate(command) if value == '-o']
    if compression is None:
        compression = command[-1] == '/usr/local/sbin/pendulum-backup-stream'
    assert set(options) == {'BatchMode=yes', 'ConnectTimeout=10', 'ConnectionAttempts=1',
                            'ServerAliveInterval=15', 'ServerAliveCountMax=3',
                            'TCPKeepAlive=yes', 'ClearAllForwardings=yes',
                            'ControlMaster=no', 'ControlPath=none',
                            'Compression=yes' if compression else 'Compression=no'}


@pytest.mark.parametrize('scopes', [None, ['logbook']])
def test_disconnected_capture_closes_and_discards_partial_before_fresh_attempt(tmp_path, monkeypatch, scopes):
    import subprocess
    from types import SimpleNamespace
    incoming = tmp_path/'snapshot.tar'
    files = []
    sleeps = []

    def run(command, **kwargs):
        assert_ssh_policy(command)
        out = kwargs['stdout']
        assert out.tell() == 0
        assert not incoming.exists()
        for previous in files:
            assert previous.closed
            assert not Path(previous.name).exists()
            assert previous.name != out.name
        files.append(out)
        if len(files) < 3:
            out.write(b'incomplete tar bytes')
            raise subprocess.CalledProcessError(255, command)
        out.write(b'fresh complete tar bytes')
        return SimpleNamespace(stdout='')

    def sleep(seconds):
        assert files[-1].closed
        assert not Path(files[-1].name).exists()
        sleeps.append(seconds)

    monkeypatch.setattr(backup.subprocess, 'run', run)
    monkeypatch.setattr(backup.time, 'sleep', sleep)
    log = io.StringIO()
    backup.capture('synthetic-pi', scopes, incoming, log)
    assert incoming.read_bytes() == b'fresh complete tar bytes'
    assert sleeps == [2, 4]
    assert not list(tmp_path.glob('*.partial'))
    assert 'Capture attempt 3/3' in log.getvalue()


@pytest.mark.parametrize('returncode, attempts', [(255, 3), (1, 1)])
def test_capture_failures_preserve_last_receipt_and_never_publish(tmp_path, monkeypatch, component_client_engine,
                                                              returncode, attempts):
    import subprocess
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, b'')
    normal_run = backup.subprocess.run
    streams = []

    def run(command, **kwargs):
        if command[0] == 'ssh':
            calls.append((command, kwargs))
            assert command[-1].endswith('-stream')
            streams.append(kwargs['stdout'])
            kwargs['stdout'].write(b'partial synthetic tar')
            raise subprocess.CalledProcessError(returncode, command)
        return normal_run(command, **kwargs)

    monkeypatch.setattr(backup.subprocess, 'run', run)
    monkeypatch.setattr(backup.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(backup.sys, 'argv', argv)
    with pytest.raises(subprocess.CalledProcessError):
        backup.main()
    assert len(streams) == attempts
    assert all(stream.closed and not Path(stream.name).exists() for stream in streams)
    assert not any('backup' in cmd or cmd[-1].endswith('-receipt') for cmd, _ in calls)
    assert (dest/'last-verification.json').read_text() == 'preserved full receipt'
    assert not list((dest/'reports').glob('*.json'))


def test_corrupt_successful_capture_is_not_retried(tmp_path, monkeypatch, component_client_engine):
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, b'not a tar')
    monkeypatch.setattr(backup.sys, 'argv', argv)
    with pytest.raises(tarfile.ReadError):
        backup.main()
    assert len([cmd for cmd, _ in calls if cmd[0] == 'ssh']) == 1
    assert not any('backup' in cmd or cmd[-1].endswith('-receipt') for cmd, _ in calls)
    assert (dest/'last-verification.json').read_text() == 'preserved full receipt'


def test_actual_component_format_dispatch_and_scope_intent(tmp_path):
    root = tmp_path.resolve()
    config = root/'synthetic-config.json'
    config.write_text(json.dumps({'data_dir':str(root/'synthetic-data')}))
    archive = root/'synthetic-component.tar'
    with archive.open('wb') as output:
        backup.component_engine().capture(['configuration'], config_path=config, output=output,
                                          hostname='synthetic-pi', helper_revision='a'*40)
    restored = root/'restored'
    backup.extract(archive, restored)
    receipt = backup.verify(restored, expected_scopes=['configuration'])
    assert receipt['schema'] == 'pendulum-component-backup.v1'
    assert receipt['scopes'] == ['configuration']
    assert backup.verify(restored)['manifest_sha256'] == receipt['manifest_sha256']
    with pytest.raises(ValueError, match='full backup request'):
        backup.verify(restored, expected_scopes=[])
    with pytest.raises(ValueError):
        backup.verify(restored, expected_scopes=['logbook'])
    artifact = restored/receipt['scope_inventory'][0]['path']
    artifact.write_text('{}')
    with pytest.raises(ValueError):
        backup.verify(restored, expected_scopes=['configuration'])


def test_full_verification_adds_only_proven_component_coverage(tmp_path):
    fixture(tmp_path)
    config = tmp_path/'var/lib/pendulum/config.json'
    config.write_text(json.dumps({'data_dir':'/var/lib/pendulum/data'}))
    baseline_path = tmp_path/'BACKUP-BASELINE.json'
    baseline = json.loads(baseline_path.read_text())
    baseline['helper_revision'] = 'a'*40
    baseline_path.write_text(json.dumps(baseline))
    seal(tmp_path)
    receipt = backup.verify(tmp_path, expected_scopes=[])
    assert receipt['recovery_check'] == 'hashes+sqlite+enriched-records+analysis-offsets'
    coverage = receipt['component_coverage']
    assert coverage['schema'] == 'pendulum-component-backup.v1'
    assert coverage['scopes'] == ['configuration']
    assert coverage['scope_inventory'][0]['state'] == 'present'
    assert 'scopes' not in receipt
    assert receipt['analysis_offsets_verified'] == 1


def full_archive(tmp_path):
    tree = tmp_path/'full'; tree.mkdir(); fixture(tree)
    archive = tmp_path/'full.tar'
    with tarfile.open(archive, 'w') as tar:
        for path in tree.rglob('*'):
            if path.is_file(): tar.add(path, arcname=path.relative_to(tree))
    return tree, archive


def test_extraction_hash_covers_complete_transport_including_tar_padding(tmp_path):
    _, archive = full_archive(tmp_path)
    with archive.open('ab') as stream:
        stream.write(b'opaque transport trailer')
    assert backup.extract(archive, tmp_path/'restore') == backup.digest(archive)
    assert backup.verify(tmp_path/'restore')['analysis_offsets_verified'] == 1


@pytest.mark.parametrize('failure', ['initialize', 'refresh'])
def test_disposable_cache_failure_does_not_prevent_verified_receipt(tmp_path, monkeypatch,
                                                                  component_client_engine, failure):
    _, archive = full_archive(tmp_path)
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, archive.read_bytes())
    if failure == 'initialize':
        def fail(*args): raise ValueError('Synthetic unsafe cache')
        monkeypatch.setattr(backup, 'ClosedCache', fail)
    else:
        def fail(*args): raise OSError('Synthetic cache full')
        monkeypatch.setattr(backup.ClosedCache, 'update', fail)
    monkeypatch.setattr(backup.sys, 'argv', argv)
    backup.main()
    assert any(command[-1].endswith('-receipt') for command, _ in calls)
    result = json.loads((dest/'last-verification.json').read_text())
    assert result['state'] == 'verified' and result['warnings']
    progress = json.loads((dest/'progress.json').read_text())
    assert progress['state'] == 'verified'
    assert result['repository_readback'] == 'sha256-exact-archive-match'


def test_archive_changed_after_semantic_verification_never_publishes(tmp_path, monkeypatch,
                                                                  component_client_engine):
    _, archive = full_archive(tmp_path)
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, archive.read_bytes())
    verify = backup.verify
    def mutate_after_verify(tree, **kwargs):
        result = verify(tree, **kwargs)
        with archive.open('ab') as stream: stream.write(b'changed after extraction')
        return result
    monkeypatch.setattr(backup, 'verify', mutate_after_verify)
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--archive', str(archive)])
    with pytest.raises(ValueError, match='restoration differs'):
        backup.main()
    assert not any(command[-1].endswith('-receipt') for command, _ in calls)
    assert (dest/'last-verification.json').read_text() == 'preserved full receipt'
    assert json.loads((dest/'progress.json').read_text())['state'] == 'failed'


@pytest.mark.parametrize('name', ['BACKUP-MANIFEST.json', 'BACKUP-BASELINE.json', 'database'])
def test_semantic_verification_never_borrows_external_metadata_or_database(tmp_path, name):
    tree = tmp_path/'restore'; tree.mkdir(); fixture(tree)
    path = tree/name if name != 'database' else tree/'var/lib/pendulum/data/observatory-history.sqlite3'
    external = tmp_path/'external'; path.rename(external); path.symlink_to(external)
    if name == 'database':
        manifest = json.loads((tree/'BACKUP-MANIFEST.json').read_text())
        for entry in manifest['entries']:
            if entry['path'] == path.relative_to(tree).as_posix():
                entry.update(kind='symlink', target=str(external))
        (tree/'BACKUP-MANIFEST.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='symbolic link'):
        backup.verify(tree, expected_scopes=[])


@pytest.mark.parametrize('change', ['manifest', 'content'])
def test_portable_archive_rejects_changes_after_verification(tmp_path, change):
    tree = tmp_path/'restore'; tree.mkdir(); fixture(tree)
    result = backup.verify(tree, expected_scopes=[])
    if change == 'manifest':
        with (tree/'BACKUP-MANIFEST.json').open('a') as stream: stream.write(' ')
    else:
        (tree/'var/lib/pendulum/data/session/segment-000001/PCSW.CSV').write_bytes(b'changed')
    with pytest.raises((ValueError, OSError), match='changed|unexpected end'):
        backup.pack_full(tree, tmp_path/'portable.tar', expected_manifest_sha256=result['manifest_sha256'])


def test_cache_objects_and_index_must_be_regular_private_files(tmp_path):
    import os
    dest = tmp_path/'destination'; dest.mkdir()
    cache = backup.ClosedCache(dest, 'synthetic-pi')
    os.mkfifo(cache.index)
    with pytest.raises(ValueError, match='cache index'):
        cache.available()
    cache.index.unlink()
    sha256 = 'a'*64
    os.mkfifo(cache.objects/sha256)
    with pytest.raises(ValueError, match='symbolic link'):
        cache.object(sha256)


def test_cache_index_caps_large_inventories_without_disabling_all_reuse():
    entries = {f'path/{n:06}': {'bytes': n, 'sha256':'a'*64} for n in range(100005)}
    bounded = backup.bounded_cache_index(entries)
    assert len(bounded) == 100000
    assert len(json.dumps({'version':1, 'reuse':bounded}).encode()) <= 16 * 1024**2


def test_cache_update_keeps_its_bounded_index_readable(tmp_path, monkeypatch):
    limit = 64 * 1024
    monkeypatch.setattr(backup, 'REUSE_INDEX_MAX_BYTES', limit)
    destination = tmp_path / 'destination'
    destination.mkdir()
    cache = backup.ClosedCache(destination, 'synthetic-pi')
    digest = hashlib.sha256(b'').hexdigest()
    (cache.objects / digest).write_bytes(b'')
    tree = tmp_path / 'verified'
    tree.mkdir()
    entries = [
        {'path': f'archive/session/segment-{number:06}/ANALYSIS.jsonl.gz',
         'bytes': 0, 'sha256': digest, 'kind': 'early-immutable-recording'}
        for number in range(650)
    ]
    (tree / 'BACKUP-MANIFEST.json').write_text(json.dumps({'entries': entries}))
    (tree / 'BACKUP-BASELINE.json').write_text('{}')
    for entry in entries:
        path = tree / entry['path']
        path.parent.mkdir(parents=True)
        path.touch()

    cache.update(tree)

    stored = json.loads(cache.index.read_bytes())
    assert len(json.dumps(stored, indent=2).encode()) > limit
    assert cache.index.stat().st_size <= limit
    assert 0 < len(stored) < len(entries)
    assert cache.available() == stored


def test_readback_stream_counts_bytes_and_rejects_process_failure():
    import subprocess
    import sys
    counter = [0]
    result = backup.readback_digest([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(b"a" * 1200000)'], counter)
    assert result == hashlib.sha256(b'a'*1200000).hexdigest()
    assert counter == [1200000]
    with pytest.raises(subprocess.CalledProcessError):
        backup.readback_digest([sys.executable, '-c', 'import sys; sys.stdout.write("partial"); sys.exit(3)'], [0])


@pytest.mark.parametrize('compression', [False, True])
def test_full_transport_compression_is_explicit_and_connection_is_not_shared(compression):
    cmd = backup.ssh_command('synthetic-pi', '/usr/local/sbin/pendulum-backup-stream', compression=compression)
    assert_ssh_policy(cmd, compression=compression)
    assert cmd[-4:] == ['synthetic-pi', 'sudo', '-n', '/usr/local/sbin/pendulum-backup-stream']


def test_capture_wire_metrics_use_only_the_successful_attempt(tmp_path):
    log = tmp_path/'capture.log'
    log.write_text('Capture attempt 1/3\nTransferred: sent 80, received 900 bytes, in 1.0 seconds\n'
                   'SSH transport failed (255)\nCapture attempt 2/3\n'
                   'Transferred: sent 50, received 700 bytes, in 2.0 seconds\n')
    assert backup.capture_metrics(log) == dict(capture_attempts=2, ssh_wire_sent_bytes=50,
                                              ssh_wire_received_bytes=700,
                                              ssh_wire_metric_scope='successful_capture_connection')
    log.write_text('Capture attempt 1/3\nNo native accounting available\n')
    assert backup.capture_metrics(log) == {'capture_attempts':1}


def test_full_compression_opt_out_preserves_verification(tmp_path, monkeypatch, component_client_engine):
    _, archive = full_archive(tmp_path)
    calls, dest, argv = mocked_pipeline(tmp_path, monkeypatch, archive.read_bytes())
    monkeypatch.setattr(backup.sys, 'argv', argv + ['--no-ssh-compression'])
    backup.main()
    cmd = next(cmd for cmd, _ in calls if cmd[0]=='ssh' and cmd[-1].endswith('-stream'))
    assert_ssh_policy(cmd, compression=False)
    receipt = json.loads((dest/'last-verification.json').read_text())
    assert receipt['state']=='verified' and receipt['ssh_compression'] is False
    assert receipt['repository_readback']=='sha256-exact-archive-match'


@pytest.mark.parametrize('fallback', [False, True])
def test_cached_files_materialize_without_changing_cache_permissions_and_remain_hashed(tmp_path, monkeypatch, fallback):
    import errno
    source=tmp_path/'object';source.write_bytes(b'original bytes');source.chmod(0o600)
    target=tmp_path/'restored'
    expected={'bytes':source.stat().st_size,'sha256':backup.digest(source)}
    if fallback:
        def no_links(*args, **kwargs): raise OSError(errno.EXDEV, 'Synthetic filesystem boundary')
        monkeypatch.setattr(backup.os, 'link', no_links)
    stats={};backup.link_or_copy_cached(source,target,expected,stats)
    assert target.read_bytes()==source.read_bytes()
    assert source.stat().st_mode & 0o777 == 0o600
    assert (source.stat().st_ino == target.stat().st_ino) is (not fallback)
    assert stats == {'copied_files' if fallback else 'hardlinked_files':1}


def test_cached_inode_corruption_after_link_cannot_pass_semantic_verification(tmp_path):
    tree=tmp_path/'restore';tree.mkdir();segment=fixture(tree)
    target=segment/'PCSW.CSV';source=tmp_path/'cache-object';target.rename(source)
    expected={'bytes':source.stat().st_size,'sha256':backup.digest(source)}
    backup.link_or_copy_cached(source,target,expected)
    source.write_bytes(b'x'*expected['bytes'])
    with pytest.raises(ValueError,match='Restored bytes differ'):
        backup.verify(tree)


def test_legacy_application_files_seed_cache_but_data_and_links_remain_separate(tmp_path):
    tree=tmp_path/'restore';tree.mkdir();fixture(tree)
    app=tree/'opt/pendulum/rollback-old/config.json';app.parent.mkdir(parents=True);app.write_text('{"saved":true}')
    (tree/'opt/pendulum/current').symlink_to('/opt/pendulum/releases/old')
    # seal records regular files only; keep the link out of this synthetic manifest.
    (tree/'opt/pendulum/current').unlink()
    seal(tree)
    backup.verify(tree)
    dest=tmp_path/'backup';dest.mkdir();cache=backup.ClosedCache(dest,'synthetic-pi')
    cache.update(tree)
    index=cache.available()
    assert index == {app.relative_to(tree).as_posix():dict(bytes=app.stat().st_size,sha256=backup.digest(app))}
    assert cache.has_application_inventory()
    (tree/'opt/pendulum/current').symlink_to('/opt/pendulum/releases/old')
    baseline=json.loads((tree/'BACKUP-BASELINE.json').read_text())
    assert not backup.application_entry(dict(path='opt/pendulum/current',kind='symlink'),baseline)
    assert not backup.application_entry(dict(path='var/lib/pendulum/data/observatory-history.sqlite3',kind='file'),baseline)
    baseline['data_root']='/opt/pendulum/private-data'
    assert not backup.application_entry(dict(path='opt/pendulum/private-data/history.sqlite3',kind='file'),baseline)


def test_capture_metrics_report_negotiated_receive_compression(tmp_path):
    log=tmp_path/'capture.log'
    log.write_text('Capture attempt 1/3\ndebug1: kex: server->client cipher: aes128-gcm MAC: <implicit> compression: zlib@openssh.com\nTransferred: sent 50, received 700 bytes, in 2.0 seconds\n')
    assert backup.capture_metrics(log)['ssh_receive_compression'] == 'zlib@openssh.com'
    log.write_text('Capture attempt 1/3\ndebug1: kex: server->client cipher: aes128-gcm MAC: <implicit> compression: none\n')
    assert backup.capture_metrics(log)['ssh_receive_compression'] == 'none'
