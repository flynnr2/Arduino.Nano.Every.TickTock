"""Exercise off-device package receipts and resume with a synthetic SSH process."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/gold_backup_client.py'
spec = importlib.util.spec_from_file_location('test_gold_backup_consumer', SCRIPT)
gold = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gold)

SEGMENT = '20261222T010000-012345abcdef/segment-000001'
SEALED = {'archive.json': b'{}\n', 'manifest.json': b'{"closed_utc":"2026-12-22T03:00:00Z"}\n',
          'PCPS.CSV.gz': b'original PPS', 'PCSW.CSV.gz': b'original swing', 'RAW.jsonl.gz': b'original raw'}
ACTIVE = {'manifest.json': b'{"committed_bytes":{}}\n', 'PCPS.CSV': b'committed prefix'}


def pack(kind, members):
    files = {name: {'bytes': len(value)} for name, value in members.items()}
    hashes = {name: sha256(value).hexdigest() for name, value in members.items()}
    if kind == 'sealed':
        for name, digest in hashes.items():
            files[name]['sha256'] = digest
        identity = sha256(json.dumps(files,sort_keys=True,separators=(',', ':')).encode()).hexdigest()
    else:
        identity = hashes['manifest.json']
    header = dict(version=1, kind=kind, id=SEGMENT, digest=identity, files=files)
    payload = (json.dumps(header).encode() + b'\n' + b''.join(members[name] for name in sorted(members)))
    if kind == 'active':
        payload += json.dumps({'sha256': hashes}).encode() + b'\n'
    return identity, payload


def remote(tmp_path, sealed=SEALED, active=ACTIVE, *, change=lambda value: value,
           exit_code=0, busy=None):
    digest, packet = pack('sealed', sealed)
    packages = [{'id': SEGMENT, 'digest': digest, 'bytes': sum(map(len, sealed.values()))}]
    responses = {'inventory': json.dumps(dict(version=1,packages=packages)).encode() + b'\n',
                 'package': change(packet),
                 'active': pack('active', active)[1] if active else b'{"version":1,"kind":"inactive"}\n'}
    history = tmp_path/'requests'
    script = tmp_path/'remote.py'
    script.write_text(f'''
import json
from pathlib import Path
import sys
request = json.load(sys.stdin.buffer)
log = Path({str(history)!r})
earlier = log.read_text().splitlines() if log.exists() else []
with log.open('a') as handle:
    handle.write(json.dumps(request) + '\\n')
busy = {busy or {}!r}
if sum(json.loads(line) == request for line in earlier) < busy.get(request['op'], 0):
    sys.exit(75)
sys.stdout.buffer.write({responses!r}[request['op']])
if request['op'] == 'package':
    sys.exit({exit_code})
''')
    return [sys.executable, str(script)], history, digest


def test_publishes_both_packages_then_skips_existing_receipts(tmp_path):
    command, requests, digest = remote(tmp_path)
    destination = tmp_path/'encrypted'
    destination.mkdir(mode=0o700)
    result = gold.backup(command, destination)
    assert result == dict(state='verified', sealed_received=1, sealed_skipped=0,
                          sealed_bytes=sum(map(len, SEALED.values())), active='received')
    sealed = destination/'gold-data'/'sealed'/SEGMENT/digest
    assert {name:(sealed/name).read_bytes() for name in SEALED} == SEALED
    assert json.loads((sealed/'receipt.json').read_text())['digest'] == digest
    active_digest = sha256(ACTIVE['manifest.json']).hexdigest()
    assert (destination/'gold-data'/'active'/SEGMENT/active_digest/'PCPS.CSV').read_bytes() == ACTIVE['PCPS.CSV']

    result = gold.backup(command, destination)
    assert result == dict(state='verified', sealed_received=0, sealed_skipped=1, sealed_bytes=0, active='skipped')
    assert [json.loads(line)['op'] for line in requests.read_text().splitlines()] == [
        'inventory','package','active','inventory','active']


def test_retries_only_busy_requests_and_verifies_in_one_run(tmp_path, monkeypatch, capsys):
    command, requests, _ = remote(tmp_path, busy={'inventory': 1, 'package': 2, 'active': 1})
    destination = tmp_path/'encrypted'
    destination.mkdir(mode=0o700)
    delays = []
    monkeypatch.setattr(gold.time, 'sleep', delays.append)
    monkeypatch.setattr(gold.random, 'uniform', lambda low, high: 0)

    result = gold.backup(command, destination)

    assert result['state'] == 'verified'
    assert result['sealed_received'] == 1 and result['active'] == 'received'
    assert [json.loads(line)['op'] for line in requests.read_text().splitlines()] == [
        'inventory', 'inventory', 'package', 'package', 'package', 'active', 'active']
    assert delays == [5, 5, 10, 5]
    assert f'Gold storage busy for {SEGMENT} (attempt 2/6)' in capsys.readouterr().err
    assert len(list(destination.rglob('receipt.json'))) == 2


def test_exhausted_active_retry_retains_only_verified_sealed_receipt(tmp_path, monkeypatch):
    command, requests, digest = remote(tmp_path, busy={'active': 2})
    destination = tmp_path/'encrypted'
    destination.mkdir(mode=0o700)
    monkeypatch.setattr(gold, 'STORAGE_BUSY_BACKOFF_SECONDS', (5,))
    monkeypatch.setattr(gold.time, 'sleep', lambda delay: None)

    with pytest.raises(gold.StorageBusy, match='storage still busy for active after 2 attempts'):
        gold.backup(command, destination)

    root = destination/'gold-data'
    assert list(root.rglob('receipt.json')) == [root/'sealed'/SEGMENT/digest/'receipt.json']
    assert not list(root.glob('.incoming-*'))
    assert [json.loads(line)['op'] for line in requests.read_text().splitlines()] == [
        'inventory', 'package', 'active', 'active']


@pytest.mark.parametrize('mutate,exit_code', [
    (lambda packet: packet[:-1] + b'!', 0),
    (lambda packet: packet[:-1], 0),
    (lambda packet: packet + b'!', 0),
    (lambda packet: packet, 12),
    (lambda packet: b'', 12),
    (lambda packet: packet, 75),
])
def test_failed_stream_never_publishes_partial_package(tmp_path, mutate, exit_code):
    command, requests, digest = remote(tmp_path, change=mutate, exit_code=exit_code)
    destination = tmp_path/'encrypted'
    destination.mkdir(mode=0o700)
    with pytest.raises((ValueError, gold.subprocess.CalledProcessError)):
        gold.backup(command, destination)
    root = destination/'gold-data'
    assert not (root/'sealed'/SEGMENT/digest).exists()
    assert not tuple(root.glob('.incoming-*'))
    assert [json.loads(line)['op'] for line in requests.read_text().splitlines()] == ['inventory', 'package']


def test_rejects_archive_member_outside_gold_allowlist(tmp_path):
    command, _, _ = remote(tmp_path, SEALED | {'ANALYSIS.jsonl.gz': b'not gold'})
    destination = tmp_path/'encrypted'
    destination.mkdir(mode=0o700)
    with pytest.raises(ValueError,match='members'):
        gold.backup(command,destination)
    assert not list(destination.rglob('receipt.json'))


def restored_archive(tmp_path):
    archive = tmp_path/'restored-nano'
    package = archive/SEGMENT
    package.mkdir(parents=True)
    session, _ = SEGMENT.split('/')
    members = {name: value for name, value in SEALED.items() if name != 'archive.json'}
    members['manifest.json'] = json.dumps(dict(session=session, segment=1,
                                              closed_utc='2026-12-22T03:00:00+00:00')).encode()
    index = {name: {'bytes': len(value), 'sha256': sha256(value).hexdigest()} for name, value in members.items()}
    members['archive.json'] = json.dumps(dict(format_version=2, kind='nano', id=SEGMENT, files=index)).encode()
    for name, value in members.items():
        (package/name).write_bytes(value)
    (archive/'.replay').mkdir()
    (archive/'.replay'/'ANALYSIS.jsonl.gz').write_bytes(b'Excluded replay data')
    return archive, package, members


def test_local_seed_receipt_matches_the_ssh_inventory(tmp_path):
    archive, _, members = restored_archive(tmp_path)
    destination = tmp_path/'encrypted'
    command, requests, digest = remote(tmp_path, members, active=None)
    seed = gold.subprocess.run([sys.executable, '-I', str(SCRIPT), '--seed-archive', str(archive),
                                '--destination', str(destination)], capture_output=True, check=True)
    assert json.loads(seed.stdout) == dict(state='verified', sealed_seeded=1, sealed_skipped=0,
                                         sealed_bytes=sum(map(len, members.values())))
    assert gold.seed_archive(archive, destination)['sealed_skipped'] == 1
    result = gold.backup(command, destination)
    assert result['sealed_skipped'] == 1 and result['sealed_bytes'] == 0
    assert [json.loads(line)['op'] for line in requests.read_text().splitlines()] == ['inventory', 'active']
    copied = destination/'gold-data'/'sealed'/SEGMENT/digest
    assert {name:(copied/name).read_bytes() for name in members} == members


@pytest.mark.parametrize('defect', ['overlong', 'truncated', 'extra', 'symlink', 'checksum', 'manifest'])
def test_invalid_local_seed_never_publishes_receipt(tmp_path, defect):
    archive, package, _ = restored_archive(tmp_path)
    if defect == 'manifest':
        manifest = b'{"not_a_manifest":true}'
        (package/'manifest.json').write_bytes(manifest)
        metadata = json.loads((package/'archive.json').read_bytes())
        metadata['files']['manifest.json'] = {'bytes': len(manifest), 'sha256': sha256(manifest).hexdigest()}
        (package/'archive.json').write_text(json.dumps(metadata))
    elif defect == 'extra':
        (package/'unexpected.csv').touch()
    else:
        file = package/'RAW.jsonl.gz'
        contents = file.read_bytes()
        if defect == 'symlink':
            outside = tmp_path/'elsewhere'
            outside.write_bytes(contents)
            file.unlink()
            file.symlink_to(outside)
        else:
            file.write_bytes({'overlong': contents+b'x', 'truncated': contents[:-1],
                              'checksum': contents[:-1]+b'x'}[defect])
    destination = tmp_path/'encrypted'
    with pytest.raises((OSError, ValueError)):
        gold.seed_archive(archive, destination)
    assert not list(destination.rglob('receipt.json'))
    assert not list(destination.rglob('.incoming-*'))
