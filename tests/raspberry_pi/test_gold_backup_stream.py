"""Synthetic source-side gold-backup tests. No station or SSH access."""

import builtins
from contextlib import contextmanager
import hashlib
import importlib.util
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from pendulum_pi import gold_inventory, storage
from pendulum_pi.config import Settings

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/gold_backup_stream.py'
spec = importlib.util.spec_from_file_location('gold_backup_stream', SCRIPT)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
ID = '20261222T103000-capture/segment-000001'


@pytest.fixture
def station(tmp_path):
    settings = Settings(data_dir=tmp_path/'data', archive_dir=tmp_path/'archive', runtime_dir=tmp_path/'run')
    for path in (settings.data_dir, settings.archive_dir, settings.runtime_dir):
        path.mkdir()
    return settings


def member_record(payload):
    return {'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}


def make_archive(station, identity=ID):
    directory = station.archive_dir / identity
    directory.mkdir(parents=True)
    members = {'manifest.json': b'{"session":"example"}\n', 'PCPS.CSV.gz': b'compressed bytes',
               'PCSW.CSV': b'seq,period\n1,2.0\n', 'RAW.jsonl': b'{"serial":"sample"}\n'}
    for name, payload in members.items():
        (directory / name).write_bytes(payload)
    archive = {'format_version': 2, 'kind': 'nano', 'id': identity,
               'files': {name: member_record(payload) for name, payload in members.items()}}
    members['archive.json'] = json.dumps(archive).encode()
    (directory/'archive.json').write_bytes(members['archive.json'])
    with storage.storage_lock(station.archive_dir):
        gold_inventory.seed_index(station.archive_dir)
    return directory, members


def test_inventory_lists_sealed_packages_without_opening_their_directories(station, monkeypatch):
    _, members = make_archive(station)

    def unexpected(*args, **kwargs):
        pytest.fail('Inventory operation opened a segment directory')

    monkeypatch.setattr(server, 'segment_directory', unexpected)
    output = io.BytesIO()
    server.serve(station, {'op': 'inventory'}, output)
    files = {name: member_record(payload) for name, payload in members.items()}
    assert json.loads(output.getvalue()) == {'version': 1, 'packages': [
        {'id': ID, 'digest': gold_inventory.package_digest(files),
         'bytes': sum(len(payload) for payload in members.values())},
    ]}


def test_sealed_stream_waits_for_an_in_progress_archive_publication(station, monkeypatch):
    _, members = make_archive(station)
    attempts = []

    @contextmanager
    def busy_once(root, *, exclusive, blocking):
        attempts.append(root)
        assert exclusive is False and blocking is False
        if len(attempts) == 1:
            raise BlockingIOError('storage writer is active')
        with storage.storage_lock(root, exclusive=exclusive, blocking=blocking):
            yield

    delays = []
    monkeypatch.setattr(server, 'storage_lock', busy_once)
    monkeypatch.setattr(server.time, 'sleep', delays.append)
    request = {'op': 'package', 'id': ID,
               'digest': gold_inventory.package_digest({name: member_record(data) for name, data in members.items()})}
    output = io.BytesIO()
    server.serve(station, request, output)
    header, payload = output.getvalue().split(b'\n', 1)
    assert json.loads(header)['id'] == ID
    assert payload == b''.join(members[name] for name in sorted(members))
    assert attempts == [station.archive_dir, station.archive_dir]
    assert len(delays) == 1


def test_backup_request_exits_busy_without_a_header_when_the_writer_stays_locked(station, monkeypatch):
    response = io.BytesIO()
    diagnostics = io.StringIO()
    monkeypatch.setattr(server, 'sys', SimpleNamespace(
        argv=[str(SCRIPT)],
        stdin=SimpleNamespace(buffer=io.BytesIO(b'{"op":"active"}\n')),
        stdout=SimpleNamespace(buffer=response),
        stderr=diagnostics,
    ))
    monkeypatch.setattr(server, 'load_settings', lambda path: station)
    clock = iter((0, server.STORAGE_LOCK_WAIT_SECONDS))
    monkeypatch.setattr(server.time, 'monotonic', lambda: next(clock))
    with storage.storage_lock(station.data_dir), pytest.raises(SystemExit) as result:
        server.main()
    assert result.value.code == 75
    assert response.getvalue() == b''
    assert diagnostics.getvalue() == 'Gold backup: storage lock remained busy after 15 seconds\n'


def test_legacy_stream_uses_its_exact_installed_inventory_module(tmp_path, monkeypatch):
    streamer = tmp_path / SCRIPT.name
    shutil.copyfile(SCRIPT, streamer)
    shutil.copyfile(gold_inventory.__file__, tmp_path/'gold_inventory.py')
    monkeypatch.setattr(server, '__file__', str(streamer))
    original_import = builtins.__import__

    def old_runtime(name, *args, **kwargs):
        if name == 'pendulum_pi.gold_inventory':
            raise ModuleNotFoundError(name=name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', old_runtime)
    module, legacy = server.load_inventory()
    assert legacy
    assert Path(module.__file__) == tmp_path/'gold_inventory.py'


def test_legacy_catalogue_indexes_only_missing_verified_acknowledgements(station, monkeypatch):
    old, _ = make_archive(station)
    recent_id = ID.replace('000001', '000002')
    recent, members = make_archive(station, recent_id)
    # Regular inventory must never revisit either saved payload or an indexed acknowledgement.
    (old/'archive.json').unlink()
    (recent/'RAW.jsonl').unlink()
    missing_id = ID.replace('000001', '000003')
    catalogue = {'segments': [
        {'id': ID, 'archive': {'verified': True, 'path': str(old)}},
        {'id': recent_id, 'archive': {'verified': True, 'path': str(recent)}},
        {'id': missing_id, 'archive': {'verified': False}},
    ]}
    (station.data_dir/'catalogue.json').write_text(json.dumps(catalogue))
    monkeypatch.setattr(server, 'LEGACY_INVENTORY', True)

    def forbidden_scan(*args, **kwargs):
        pytest.fail('Routine legacy inventory walked archive directories')
    monkeypatch.setattr(server.inventory, '_archive_identities', forbidden_scan)
    original = server.inventory._read_package
    lookups = []

    def track(root, identity):
        lookups.append(identity)
        return original(root, identity)
    monkeypatch.setattr(server.inventory, '_read_package', track)

    for _ in range(2):
        output = io.BytesIO()
        server.serve(station, {'op': 'inventory'}, output)
        packages = json.loads(output.getvalue())['packages']
        assert [p['id'] for p in packages] == [ID, recent_id]
        assert packages[-1]['bytes'] == sum(len(payload) for payload in members.values())
    assert lookups == [recent_id]


def test_legacy_catalogue_cannot_select_a_different_archive_path(station, monkeypatch):
    make_archive(station)
    monkeypatch.setattr(server, 'LEGACY_INVENTORY', True)
    (station.data_dir/'catalogue.json').write_text(json.dumps({'segments': [
        {'id': ID, 'archive': {'verified': True, 'path': '/wrong/archive'}},
    ]}))
    with pytest.raises(ValueError, match='archive path changed'):
        server.serve(station, {'op': 'inventory'}, io.BytesIO())


def test_sealed_request_only_opens_indexed_package_and_streams_verbatim(station, monkeypatch):
    _, members = make_archive(station)
    files = {name: member_record(payload) for name, payload in members.items()}
    request = {'op': 'package', 'id': ID, 'digest': gold_inventory.package_digest(files)}
    original = server.open_member
    opened = []

    def track(directory, name):
        opened.append(name)
        return original(directory, name)

    monkeypatch.setattr(server, 'open_member', track)
    output = io.BytesIO()
    server.serve(station, request, output)
    header, payload = output.getvalue().split(b'\n', 1)
    assert json.loads(header) == {'version': 1, 'kind': 'sealed', 'id': ID,
                                  'digest': request['digest'], 'files': files}
    assert payload == b''.join(members[name] for name in sorted(members))
    assert opened == sorted(files)


@pytest.mark.parametrize('change', ['digest', 'symlink', 'length'])
def test_sealed_request_fails_before_publishing_header(station, change, tmp_path):
    directory, members = make_archive(station)
    digest = gold_inventory.package_digest({n: member_record(v) for n, v in members.items()})
    path = directory/'RAW.jsonl'
    if change == 'digest':
        digest = '0' * 64
    elif change == 'symlink':
        external = tmp_path/'external'
        path.rename(external)
        path.symlink_to(external)
    else:
        path.write_bytes(b'short')
    output = io.BytesIO()
    with pytest.raises((ValueError, OSError)):
        server.serve(station, {'op': 'package', 'id': ID, 'digest': digest}, output)
    assert not output.getvalue()


def test_active_snapshot_uses_manifest_prefix_and_hashes_only_gold_bytes(station, monkeypatch):
    directory = station.data_dir / ID
    directory.mkdir(parents=True)
    gold = {'RAW.jsonl': b'{"complete":1}\n', 'PCPS.CSV': b'seq\n1\n'}
    for name, prefix in gold.items():
        (directory/name).write_bytes(prefix + b'new uncommitted suffix')
    (directory/'ANALYSIS.jsonl').write_bytes(b'replay')
    manifest = {
        'session': ID.split('/')[0], 'segment': 1, 'files': dict.fromkeys([*gold, 'ANALYSIS.jsonl'], {}),
        'committed_bytes': {**{name: len(prefix) for name, prefix in gold.items()}, 'ANALYSIS.jsonl': 6},
    }
    raw = json.dumps(manifest).encode()
    (directory/'manifest.json').write_bytes(raw)
    status = {'boot_id': 'same-boot', 'updated_monotonic': 12, 'logging': {
        'active': True, 'session': manifest['session'], 'segment': 1, 'path': '/untrusted/status/path'}}
    (station.runtime_dir/'status.json').write_text(json.dumps(status))
    monkeypatch.setattr(server, 'boot_id', lambda: 'same-boot')
    monkeypatch.setattr(server.time, 'monotonic', lambda: 13)

    result = io.BytesIO()
    server.serve(station, {'op': 'active'}, result)
    result.seek(0)
    header = json.loads(result.readline())
    members = {**gold, 'manifest.json': raw}
    assert header == {'version': 1, 'kind': 'active', 'id': ID, 'digest': member_record(raw)['sha256'],
                      'files': {name: {'bytes': len(data)} for name, data in members.items()}}
    for name in sorted(members):
        assert result.read(len(members[name])) == members[name]
    assert json.loads(result.readline()) == {'sha256': {
        name: member_record(data)['sha256'] for name, data in members.items()}}
    assert result.read() == b''


@pytest.mark.parametrize('raw', [
    b'{"op":"inventory","path":"/etc"}\n',
    b'{"op":"active"}\n{}\n',
    b'{"op":"active"}',
    b'0\n',
    b'x' * 5000 + b'\n',
    b'{"op":"package","id":"../segment-000001","digest":"' + b'a' * 64 + b'"}\n',
])
def test_request_rejects_unbounded_or_unapproved_inputs(raw):
    with pytest.raises(ValueError):
        server.read_request(io.BytesIO(raw))
