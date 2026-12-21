"""Full snapshots select live state after streaming immutable closed evidence."""
from contextlib import closing
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tarfile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/backup_snapshot.py'
spec = importlib.util.spec_from_file_location('snapshot_boundary_helper', SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
client_spec = importlib.util.spec_from_file_location('boundary_backup_client', SCRIPT.with_name('backup_client.py'))
client = importlib.util.module_from_spec(client_spec)
client_spec.loader.exec_module(client)


def segment(root, number, raw, *, closed=False, committed=None):
    folder = root / 'synthetic-session' / f'segment-{number:06d}'
    folder.mkdir(parents=True)
    (folder / 'ANALYSIS.jsonl').write_bytes(raw)
    manifest = dict(format_version=2, analysis_input_version=1,
                    files={'ANALYSIS.jsonl': {'bytes': len(raw)}},
                    committed_bytes={'ANALYSIS.jsonl': len(raw) if committed is None else committed})
    if closed:
        manifest['closed_utc'] = '2026-11-15T12:00:00+00:00'
    (folder / 'manifest.json').write_text(json.dumps(manifest))
    return folder


class DuringBulk(io.BytesIO):
    """A slow receiver gives capture a turn during the first bulk write."""
    def __init__(self, callback):
        super().__init__(); self.callback = callback
    def write(self, block):
        result = super().write(block)
        if self.callback:
            callback, self.callback = self.callback, None
            callback()
        return result


def members(output):
    with tarfile.open(fileobj=io.BytesIO(output.getvalue()), mode='r:') as archive:
        names = archive.getnames()
        assert len(names) == len(set(names)), 'The full backup cannot contain duplicate paths'
        return {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}


def run(tmp_path, data, archive, output, open_dirs, configuration_path=None):
    scratch = tmp_path / 'scratch'; scratch.mkdir()
    baseline = dict(hostname='synthetic-pi', started_utc='2026-11-15T11:00:00+00:00', data_root=str(data), archive_root=str(archive))
    backup.stream_snapshot(data, archive, [data, archive, data], output, scratch, baseline,
                           lambda: (123, set(open_dirs)), lambda message: None, configuration_path=configuration_path)
    return baseline


def test_live_frontier_new_segments_and_database_selected_after_bulk_without_rewriting_sources(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    old = segment(data, 1, b'closed original evidence\n' * 4096, closed=True)
    for family in ('PCSW.CSV', 'PCPS.CSV'):
        (old / family).write_bytes(b'seq,temperature_C,humidity_pct,pressure_hPa\n1,20.0,50.0,1013.0\n')
    active = segment(data, 2, b'before\n')
    # Lifecycle/reference JSON remains mutable and belongs to the late pass.
    state = old / 'lifecycle.json'; state.write_text('{"value":"before"}')
    db = data / 'model.sqlite3'
    writer = sqlite3.connect(db)
    writer.execute('CREATE TABLE analysis_offsets (path TEXT, offset INTEGER)')
    writer.commit()
    open_dirs = [active]
    observed = {}
    def capture_progresses():
        observed['bulk_before_late_boundary'] = backup.utc_now()
        active_file = active / 'ANALYSIS.jsonl'
        active_file.write_bytes(b'before\nafter bulk\n')
        manifest = json.loads((active / 'manifest.json').read_text())
        manifest['closed_utc'] = '2026-11-15T12:01:00+00:00'
        manifest['files']['ANALYSIS.jsonl']['bytes'] = active_file.stat().st_size
        manifest['committed_bytes']['ANALYSIS.jsonl'] = active_file.stat().st_size
        (active / 'manifest.json').write_text(json.dumps(manifest))
        latest = segment(data, 3, b'new durable line\nuncommitted tail\n', committed=len(b'new durable line\n'))
        open_dirs[:] = [latest]
        state.write_text('{"value":"after bulk"}')
        writer.execute('INSERT INTO analysis_offsets VALUES (?,?)',
                       ('synthetic-session/segment-000003', len(b'new durable line\n')))
        writer.commit()
        observed['sources'] = {p: p.read_bytes() for p in data.rglob('*') if p.is_file()}
    output = DuringBulk(capture_progresses)
    try:
        baseline = run(tmp_path, data, archive, output, open_dirs)
    finally:
        writer.close()
    tar_path = tmp_path / 'full.tar'; tar_path.write_bytes(output.getvalue())
    tree = tmp_path / 'restored-full'
    client.extract(tar_path, tree)
    verified = client.verify(tree, expected_scopes=[])
    assert verified['analysis_offsets_verified'] == 1
    assert verified['snapshot_boundary_utc'] == baseline['snapshot_boundary_utc']
    restored = members(output)
    rel = lambda path: path.as_posix().lstrip('/')
    latest = data / 'synthetic-session/segment-000003'
    assert restored[rel(latest / 'ANALYSIS.jsonl')] == b'new durable line\n'
    assert restored[rel(active / 'ANALYSIS.jsonl')] == b'before\nafter bulk\n'
    assert restored[rel(state)] == b'{"value":"after bulk"}'
    assert baseline['snapshot_boundary_utc'] >= observed['bulk_before_late_boundary']
    assert baseline['early_immutable_files'] == 2
    assert baseline['sqlite'][str(db)]['analysis_offsets'] == [('synthetic-session/segment-000003', len(b'new durable line\n'))]
    for path, original in observed['sources'].items():
        assert path.read_bytes() == original
    manifest = json.loads(restored['BACKUP-MANIFEST.json'])
    for entry in manifest['entries']:
        assert hashlib.sha256(restored[entry['path']]).hexdigest() == entry['sha256']
    restored_db = tmp_path / 'restored.sqlite3'; restored_db.write_bytes(restored[rel(db)])
    with closing(sqlite3.connect(restored_db)) as connection:
        assert connection.execute('PRAGMA quick_check').fetchall() == [('ok',)]
        assert connection.execute('SELECT offset FROM analysis_offsets').fetchone()[0] == len(b'new durable line\n')


def test_inactive_interrupted_segment_is_not_early_immutable(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    interrupted = segment(data, 1, b'preserved interrupted\n')
    closed = segment(data, 2, b'closed\n', closed=True)
    selected = backup.early_recording_files(data, archive, set())
    assert not any(path.parent == interrupted for path in selected)
    assert {path.name for path in selected if path.parent == closed} == {'manifest.json', 'ANALYSIS.jsonl'}
    assert backup.early_recording_files(data, archive, {closed}) == {}


@pytest.mark.parametrize('replace', [False, True])
def test_early_closed_evidence_mutation_or_replacement_aborts(tmp_path, replace):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'original immutable\n' * 4096, closed=True)
    source = closed / 'ANALYSIS.jsonl'
    def mutate():
        if replace:
            source.unlink()
        source.write_bytes(b'x' * len(b'original immutable\n' * 4096))
    with pytest.raises(RuntimeError, match='(Closed evidence changed|Early immutable evidence changed)'):
        run(tmp_path, data, archive, DuringBulk(mutate), [])


def test_nano_archive_evidence_is_early_but_archive_inventory_is_late(tmp_path):
    data = tmp_path / 'data'; data.mkdir()
    archive = tmp_path / 'archive'
    closed = segment(archive, 1, b'archive evidence\n' * 4096, closed=True)
    source = closed / 'ANALYSIS.jsonl'
    source.rename(closed / 'RAW.jsonl')
    acknowledgement = closed / 'archive.json'
    raw = seal_nano(archive, closed)
    selected = backup.early_recording_files(data, archive, set())
    assert closed / 'RAW.jsonl' in selected
    assert acknowledgement not in selected
    output = io.BytesIO(); run(tmp_path, data, archive, output, [])
    restored = members(output)
    assert restored[acknowledgement.as_posix().lstrip('/')] == raw


def test_combined_v1_archive_is_rejected_before_early_transfer(tmp_path):
    data = tmp_path / 'data'
    archive = tmp_path / 'archive'
    closed = segment(archive, 1, b'archive evidence\n', closed=True)
    acknowledgement = closed / 'archive.json'
    package = json.loads(seal_nano(archive, closed))
    package['format_version'] = 1
    del package['kind']
    acknowledgement.write_text(json.dumps(package))
    with pytest.raises(RuntimeError, match='Invalid nano archive acknowledgement'):
        backup.early_recording_files(data, archive, set())


@pytest.mark.parametrize('kind', ['manifest', 'segment', 'session', 'root'])
def test_recording_symlinks_fail_before_early_transfer(tmp_path, kind):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'closed\n', closed=True)
    original = {'manifest': closed / 'manifest.json', 'segment': closed,
                'session': closed.parent, 'root': data}[kind]
    moved = tmp_path / ('moved-' + kind)
    original.rename(moved); original.symlink_to(moved, target_is_directory=moved.is_dir())
    with pytest.raises(RuntimeError, match='symlink'):
        run(tmp_path, data, archive, io.BytesIO(), [])


def test_rotation_during_late_inventory_retries_and_includes_latest_segment(tmp_path, monkeypatch):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    segment(data, 1, b'closed\n' * 4096, closed=True)
    active = segment(data, 2, b'previous durable\n')
    open_dirs = [active]
    original_inventory = backup.inventory
    calls = []
    def rotating_inventory(roots):
        paths = original_inventory(roots); calls.append(True)
        if len(calls) == 1:
            old_manifest = active / 'manifest.json'
            value = json.loads(old_manifest.read_text()); value['closed_utc'] = '2026-11-15T12:02:00+00:00'
            old_manifest.write_text(json.dumps(value))
            open_dirs[:] = [segment(data, 3, b'latest durable\nuncommitted\n', committed=len(b'latest durable\n'))]
        return paths
    monkeypatch.setattr(backup, 'inventory', rotating_inventory)
    output = io.BytesIO(); baseline = run(tmp_path, data, archive, output, open_dirs)
    assert len(calls) == 2
    latest = data / 'synthetic-session/segment-000003'
    assert baseline['active_recording_directories'] == [str(latest)]
    assert members(output)[(latest / 'ANALYSIS.jsonl').as_posix().lstrip('/')] == b'latest durable\n'


def test_capture_and_state_can_advance_during_late_transfer_without_changing_selected_bytes(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    segment(data, 1, b'E' * 65536, closed=True)
    segment(data, 2, b'L' * 65536)  # Interrupted evidence must be copied in full, late.
    active = segment(data, 3, b'selected durable\n')
    state = data / 'last_session.json'; state.write_text('{"phase":"selected"}')
    class DuringLate(io.BytesIO):
        advanced = False
        def write(self, block):
            result = super().write(block)
            if not self.advanced and b'L' * 100 in block:
                self.advanced = True
                with (active / 'ANALYSIS.jsonl').open('ab') as source:
                    source.write(b'capture keeps running\n')
                state.write_text('{"phase":"advanced"}')
                manifest_path = active / 'manifest.json'
                value = json.loads(manifest_path.read_text())
                value['committed_bytes']['ANALYSIS.jsonl'] = (active / 'ANALYSIS.jsonl').stat().st_size
                manifest_path.write_text(json.dumps(value))
            return result
    output = DuringLate(); run(tmp_path, data, archive, output, [active])
    assert output.advanced
    restored = members(output)
    assert restored[(active / 'ANALYSIS.jsonl').as_posix().lstrip('/')] == b'selected durable\n'
    assert restored[state.as_posix().lstrip('/')] == b'{"phase":"selected"}'
    assert state.read_text() == '{"phase":"advanced"}'
    assert (active / 'ANALYSIS.jsonl').read_bytes().endswith(b'capture keeps running\n')


def test_declared_noncanonical_json_stays_late(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'closed\n' * 4096, closed=True)
    manifest_path = closed / 'manifest.json'; value = json.loads(manifest_path.read_text())
    for name in ('lifecycle.json', 'reference.json'):
        (closed / name).write_text('{"phase":"before"}')
        value['files'][name] = {'bytes': (closed / name).stat().st_size}
    manifest_path.write_text(json.dumps(value))
    selected = backup.early_recording_files(data, archive, set())
    assert {path.name for path in selected} == {'manifest.json', 'ANALYSIS.jsonl'}
    def update_state():
        for name in ('lifecycle.json', 'reference.json'):
            (closed / name).write_text('{"phase":"late"}')
    output = DuringBulk(update_state); run(tmp_path, data, archive, output, [])
    restored = members(output)
    for name in ('lifecycle.json', 'reference.json'):
        assert restored[(closed / name).as_posix().lstrip('/')] == b'{"phase":"late"}'


@pytest.mark.parametrize('phase', ['bulk', 'late_transfer'])
def test_storage_root_change_aborts_before_publishing_full_snapshot(tmp_path, phase):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    segment(data, 1, b'E' * 65536, closed=True)
    segment(data, 2, b'L' * 65536)
    config = data / 'config.json'
    config.write_text(json.dumps(dict(data_dir=str(data), archive_dir=str(archive))))
    class RootChange(io.BytesIO):
        changed = False
        def write(self, block):
            result = super().write(block)
            marker = b'E' if phase == 'bulk' else b'L'
            if not self.changed and marker * 100 in block:
                self.changed = True
                config.write_text(json.dumps(dict(data_dir=str(tmp_path / 'different-data'), archive_dir=str(archive))))
            return result
    output = RootChange()
    with pytest.raises(RuntimeError, match='Storage roots changed'):
        run(tmp_path, data, archive, output, [], configuration_path=config)
    assert output.changed
    assert b'BACKUP-MANIFEST.json' not in output.getvalue()


def test_format_one_source_manifests_are_preserved_locally_and_in_nano_archives(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    modern = segment(data, 1, b'modern closed evidence\n', closed=True)
    expected = {}
    for root in (data, archive):
        legacy = segment(root, 2, b'original legacy journal\n', closed=True)
        legacy_manifest = {'format_version': 1, 'closed_utc': '2026-09-27T13:00:00+00:00',
                           'closed_reason': 'rotation', 'columns': {}, 'session': 'synthetic-session',
                           'segment': 2, 'started_utc': '2026-09-27T12:00:00+00:00'}
        (legacy / 'manifest.json').write_text(json.dumps(legacy_manifest))
        for family in ('PCSW.CSV', 'PCPS.CSV'):
            (legacy / family).write_bytes(b'seq,temperature_C,humidity_pct,pressure_hPa\n1,20.0,50.0,1013.0\n')
        (legacy / 'ANALYSIS.jsonl').rename(legacy / 'RAW.jsonl')
        if root == archive:
            archived = legacy
            seal_nano(archive, legacy)
        expected.update({path: path.read_bytes() for path in legacy.iterdir()})
    selected = backup.early_recording_files(data, archive, set())
    assert {path.parent for path in selected} == {modern, archived}
    output = io.BytesIO(); baseline = run(tmp_path, data, archive, output, [])
    restored = members(output)
    assert baseline['early_immutable_files'] == 6
    manifest = json.loads(restored['BACKUP-MANIFEST.json'])
    entries = {entry['path']: entry for entry in manifest['entries']}
    for source, original in expected.items():
        relative = source.as_posix().lstrip('/')
        assert source.read_bytes() == original
        assert restored[relative] == original
        assert (entries[relative]['kind'] == 'early-immutable-recording') == (
            source.parent == archived and source.name != 'archive.json')
    tar_path = tmp_path / 'legacy-full.tar'; tar_path.write_bytes(output.getvalue())
    tree = tmp_path / 'legacy-restored'; client.extract(tar_path, tree)
    assert client.verify(tree, expected_scopes=[])['recovery_check'] == 'hashes+sqlite+enriched-records+analysis-offsets'


def reuse_hint(path):
    return {path.as_posix().lstrip('/'): {'bytes': path.stat().st_size,
                                         'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}}


def incremental_run(tmp_path, data, archive, hints, output=None, open_dirs=()):
    scratch = tmp_path / 'incremental-scratch'; scratch.mkdir()
    baseline = dict(hostname='synthetic-pi', started_utc='2026-12-09T12:00:00+00:00',
                    data_root=str(data), archive_root=str(archive))
    output = output if output is not None else io.BytesIO()
    backup.stream_snapshot(data, archive, [data, archive], output, scratch, baseline,
                           lambda: (123, set(open_dirs)), lambda message: None, reuse=hints)
    return baseline, members(output)


def test_incremental_reuse_hashes_current_closed_bytes_and_declares_complete_logical_inventory(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'preserved closed journal\n' * 8192, closed=True)
    source = closed / 'ANALYSIS.jsonl'
    original = source.read_bytes(); hint = reuse_hint(source)
    baseline, restored = incremental_run(tmp_path, data, archive, hint)
    name = source.as_posix().lstrip('/')
    assert name not in restored
    assert baseline['reused_closed_files'] == 1
    assert baseline['reused_closed_bytes'] == len(original)
    assert source.read_bytes() == original
    reuse = json.loads(restored['BACKUP-REUSE.json'])
    assert reuse == {'version': 1, 'entries': [dict(path=name, **hint[name])]}
    manifest = json.loads(restored['BACKUP-MANIFEST.json'])
    assert manifest['version'] == 2
    entries = {entry['path']: entry for entry in manifest['entries']}
    assert entries[name]['kind'] == 'early-immutable-recording'
    assert entries[name]['sha256'] == hint[name]['sha256']
    assert entries[name]['bytes'] == len(original)
    assert entries[name]['mtime'] == source.stat().st_mtime
    assert entries['BACKUP-REUSE.json']['sha256'] == hashlib.sha256(restored['BACKUP-REUSE.json']).hexdigest()
    assert set(baseline['phase_seconds']) == {'closed_recordings', 'sqlite_snapshots',
                                             'late_selection', 'late_transfer', 'total'}
    assert all(value >= 0 for value in baseline['phase_seconds'].values())


def seal_nano(archive, directory):
    files = {path.name: reuse_hint(path)[path.as_posix().lstrip('/')]
             for path in directory.iterdir() if path.name != 'archive.json'}
    raw = json.dumps(dict(format_version=2, kind='nano', id=directory.relative_to(archive).as_posix(),
                          files=files)).encode()
    (directory / 'archive.json').write_bytes(raw)
    return raw


def test_split_archive_journal_is_reusable_and_acknowledgement_is_captured(tmp_path):
    import gzip
    data = tmp_path/'data'; data.mkdir()
    archive = tmp_path/'archive'
    closed = segment(archive, 1, b'closed replay input\n', closed=True)
    identity = closed.relative_to(archive)
    replay = archive/'.replay'/identity
    replay.mkdir(parents=True)
    source = replay/'ANALYSIS.jsonl.gz'
    local = closed/'ANALYSIS.jsonl'
    source.write_bytes(gzip.compress(local.read_bytes()))
    local.unlink()
    seal_nano(archive, closed)
    hint = reuse_hint(source)
    name = source.as_posix().lstrip('/')
    acknowledgement = replay/'archive.json'
    raw = json.dumps(dict(format_version=2, kind='replay', id=identity.as_posix(),
                          files={source.name: hint[name]})).encode()
    acknowledgement.write_bytes(raw)
    baseline, restored = incremental_run(tmp_path, data, archive, hint)
    assert baseline['reused_closed_files'] == 1
    assert json.loads(restored['BACKUP-REUSE.json'])['entries'] == [dict(path=name, **hint[name])]
    assert restored[acknowledgement.as_posix().lstrip('/')] == raw


@pytest.mark.parametrize('wrong', ['hash', 'size'])
def test_wrong_reuse_hint_falls_back_to_complete_source_payload(tmp_path, wrong):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    source = segment(data, 1, b'original closed source\n', closed=True) / 'ANALYSIS.jsonl'
    hint = reuse_hint(source); name = source.as_posix().lstrip('/')
    if wrong == 'hash': hint[name]['sha256'] = '0' * 64
    else: hint[name]['bytes'] += 1
    baseline, restored = incremental_run(tmp_path, data, archive, hint)
    assert restored[name] == source.read_bytes()
    assert 'BACKUP-REUSE.json' not in restored
    assert json.loads(restored['BACKUP-MANIFEST.json'])['version'] == 1
    assert baseline['reused_closed_files'] == 0


def test_reuse_hints_cannot_omit_mutable_state_interrupted_or_active_recordings(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'closed\n', closed=True)
    interrupted = segment(data, 2, b'interrupted\n')
    active = segment(data, 3, b'active durable\n')
    state = closed / 'lifecycle.json'; state.write_text('{"mutable":true}')
    paths = [state, interrupted / 'ANALYSIS.jsonl', active / 'ANALYSIS.jsonl', active / 'manifest.json']
    hints = {}
    for path in paths: hints.update(reuse_hint(path))
    baseline, restored = incremental_run(tmp_path, data, archive, hints, open_dirs=[active])
    assert baseline['reused_closed_files'] == 0
    for path in paths:
        assert restored[path.as_posix().lstrip('/')] == path.read_bytes()


def test_source_content_change_after_hint_cannot_be_silently_reused(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    source = segment(data, 1, b'old bytes\n', closed=True) / 'ANALYSIS.jsonl'
    hints = reuse_hint(source)
    source.write_bytes(b'new bytes\n')
    baseline, restored = incremental_run(tmp_path, data, archive, hints)
    assert baseline['reused_closed_files'] == 0
    assert restored[source.as_posix().lstrip('/')] == b'new bytes\n'


def test_reused_closed_source_mutation_after_hash_aborts(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'original immutable\n' * 4096, closed=True)
    source = closed / 'ANALYSIS.jsonl'; hints = reuse_hint(source)
    segment(data, 2, b'late interrupted payload\n' * 4096)
    def mutate():
        source.write_bytes(b'x' * source.stat().st_size)
    with pytest.raises(RuntimeError, match='Early immutable evidence changed'):
        incremental_run(tmp_path, data, archive, hints, DuringBulk(mutate))


@pytest.mark.parametrize('payload', [
    b'{', b'[]', b'{"version":true,"reuse":{}}', b'{"version":2,"reuse":{}}',
    b'{"version":1,"reuse":{},"extra":true}',
    b'{"version":1,"reuse":{},"reuse":{}}',
    json.dumps({'version': 1, 'reuse': {'../escape': {'bytes': 1, 'sha256': 'a' * 64}}}).encode(),
    json.dumps({'version': 1, 'reuse': {'/absolute': {'bytes': 1, 'sha256': 'a' * 64}}}).encode(),
    json.dumps({'version': 1, 'reuse': {'a//b': {'bytes': 1, 'sha256': 'a' * 64}}}).encode(),
    json.dumps({'version': 1, 'reuse': {'a': {'bytes': True, 'sha256': 'a' * 64}}}).encode(),
    json.dumps({'version': 1, 'reuse': {'a': {'bytes': -1, 'sha256': 'a' * 64}}}).encode(),
    json.dumps({'version': 1, 'reuse': {'a': {'bytes': 1, 'sha256': 'bad'}}}).encode(),
])
def test_invalid_incremental_requests_fail_closed(payload):
    with pytest.raises(ValueError):
        backup.read_reuse_request(io.BytesIO(payload))


def test_optional_request_is_bounded_and_legacy_empty_stdin_is_accepted(monkeypatch):
    assert backup.read_reuse_request(io.BytesIO()) == {}
    assert backup.read_reuse_request(io.BytesIO(b'  \n')) == {}
    valid = {'version': 1, 'reuse': {'some/file': {'bytes': 17, 'sha256': 'a' * 64}}}
    assert backup.read_reuse_request(io.BytesIO(json.dumps(valid).encode())) == valid['reuse']
    monkeypatch.setattr(backup, 'REUSE_REQUEST_LIMIT', 8)
    with pytest.raises(ValueError, match='too large'):
        backup.read_reuse_request(io.BytesIO(b' ' * 9))


def test_optional_request_transport_handles_eof_and_partial_timeout():
    read_fd, write_fd = backup.os.pipe()
    payload = json.dumps({'version': 1, 'reuse': {}}).encode()
    backup.os.write(write_fd, payload); backup.os.close(write_fd)
    with backup.os.fdopen(read_fd, 'rb') as stream:
        assert backup.read_reuse_request(stream, transport_timeout=1) == {}
    read_fd, write_fd = backup.os.pipe()
    try:
        backup.os.write(write_fd, b'{')
        with backup.os.fdopen(read_fd, 'rb') as stream:
            with pytest.raises(ValueError, match='timed out'):
                backup.read_reuse_request(stream, transport_timeout=.001)
    finally:
        backup.os.close(write_fd)


def test_legacy_transport_without_eof_proceeds_without_reuse(monkeypatch):
    read_fd, write_fd = backup.os.pipe()
    monkeypatch.setattr(backup.select, 'select', lambda *_: ([], [], []))
    try:
        with backup.os.fdopen(read_fd, 'rb') as stream:
            assert backup.read_reuse_request(stream, transport_timeout=1) == {}
    finally:
        backup.os.close(write_fd)


def test_delta_materialization_preserves_manifest_and_symlink_source_metadata(tmp_path):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    closed = segment(data, 1, b'cached closed evidence\n', closed=True)
    source = closed / 'ANALYSIS.jsonl'
    active = segment(data, 2, b'active durable\n')
    late_manifest = active / 'manifest.json'
    late_manifest.chmod(0o640)
    backup.os.utime(late_manifest, (1796800000.25, 1796800000.25))
    link = data / 'installed-current'; link.symlink_to('/synthetic/installed-target')
    backup.os.utime(link, (1796800001.5, 1796800001.5), follow_symlinks=False)
    hints = reuse_hint(source)
    output = io.BytesIO()
    incremental_run(tmp_path, data, archive, hints, output, open_dirs=[active])
    payload = tmp_path / 'delta.tar'; payload.write_bytes(output.getvalue())
    tree = tmp_path / 'restored-delta'; client.extract(payload, tree)
    class Cache:
        def object(self, sha256):
            assert sha256 == hints[source.as_posix().lstrip('/')]['sha256']
            return source
    assert client.materialize_reuse(tree, Cache(), hints)
    packed = tmp_path / 'portable-full.tar'; client.pack_full(tree, packed)
    with tarfile.open(packed, 'r:') as full:
        manifest = json.loads(full.extractfile('BACKUP-MANIFEST.json').read())
        entries = {entry['path']: entry for entry in manifest['entries']}
        for path in (late_manifest, link):
            name = path.as_posix().lstrip('/')
            metadata = path.lstat(); entry = entries[name]; header = full.getmember(name)
            assert entry['mode'] == header.mode == metadata.st_mode & 0o777
            assert entry['uid'] == header.uid == metadata.st_uid
            assert entry['gid'] == header.gid == metadata.st_gid
            assert entry['mtime'] == header.mtime == metadata.st_mtime
        assert full.getmember(link.as_posix().lstrip('/')).linkname == '/synthetic/installed-target'


def test_reuse_hashing_bounds_reads_to_selected_length_and_aborts_source_growth(tmp_path, monkeypatch):
    data = tmp_path / 'data'; archive = tmp_path / 'archive'; archive.mkdir()
    source = segment(data, 1, b'A' * 32, closed=True) / 'ANALYSIS.jsonl'
    hints = reuse_hint(source)
    original_open = Path.open
    read_sizes = []
    class GrowingSource:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): return self
        def __exit__(self, *args): self.stream.close()
        def fileno(self): return self.stream.fileno()
        def read(self, size):
            read_sizes.append(size)
            result = self.stream.read(size)
            if len(read_sizes) == 1:
                with original_open(source, 'ab') as writer:
                    writer.write(b'G' * 64)
            return result
    def opened(path, mode='r', *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        return GrowingSource(stream) if path == source and mode == 'rb' else stream
    monkeypatch.setattr(Path, 'open', opened)
    with pytest.raises(RuntimeError, match='Closed evidence changed during reuse hashing'):
        incremental_run(tmp_path, data, archive, hints)
    assert read_sizes == [32]
