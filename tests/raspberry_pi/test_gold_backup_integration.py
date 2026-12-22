"""Run the real client and source protocol through a synthetic SSH executable."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from pendulum_pi.config import Settings, save_settings
from pendulum_pi import gold_inventory, storage

SOURCE = Path(__file__).resolve().parents[2] / 'Raspberry.Pi'
FIRST = 'synthetic-session/segment-000001'
SECOND = 'synthetic-session/segment-000002'


def add_package(settings, identity, raw):
    directory = settings.archive_dir / identity
    directory.mkdir(parents=True)
    source = {'manifest.json': b'{"contract":"synthetic"}\n',
              'RAW.jsonl': raw, 'PCPS.CSV': b'seq\n1\n', 'PCSW.CSV': b'seq\n1\n'}
    for name, payload in source.items():
        (directory/name).write_bytes(payload)
    envelope = {'format_version': 2, 'kind': 'nano', 'id': identity, 'files': {
        name: {'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        for name, payload in source.items()
    }}
    (directory/'archive.json').write_text(json.dumps(envelope))
    return directory


def test_incremental_gold_backup_round_trips_and_resumes(tmp_path):
    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run',
                        archive_dir=tmp_path/'archive')
    for path in (settings.data_dir, settings.runtime_dir, settings.archive_dir):
        path.mkdir()
    config = tmp_path/'config.json'
    save_settings(config, settings)

    first = add_package(settings, FIRST, b'{"frame":"first"}\n')
    with storage.storage_lock(settings.archive_dir):
        assert gold_inventory.seed_index(settings.archive_dir) == 1

    active = settings.data_dir / 'synthetic-session' / 'segment-000003'
    active.mkdir(parents=True)
    prefix = b'{"frame":"committed"}\n'
    (active/'RAW.jsonl').write_bytes(prefix + b'not yet committed')
    manifest = {'session': 'synthetic-session', 'segment': 3, 'files': {'RAW.jsonl': {}},
                'committed_bytes': {'RAW.jsonl': len(prefix)}}
    (active/'manifest.json').write_text(json.dumps(manifest))
    status = {'boot_id': 'synthetic-boot', 'updated_monotonic': time.monotonic(),
              'logging': {'active': True, 'session': manifest['session'], 'segment': 3}}
    (settings.runtime_dir/'status.json').write_text(json.dumps(status))

    trace = tmp_path/'requests.jsonl'
    bin_dir = tmp_path/'bin'
    bin_dir.mkdir()
    ssh = bin_dir/'ssh'
    ssh.write_text(f"""#!{sys.executable}
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
from pendulum_pi.config import load_settings

assert sys.argv[-5:] == ['sudo', '-n', '-u', 'pendulum', '/usr/local/sbin/pendulum-gold-backup']
spec = importlib.util.spec_from_file_location('gold_backup_stream', {str(SOURCE/'deploy/gold_backup_stream.py')!r})
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
server.boot_id = lambda: 'synthetic-boot'
request = server.read_request(sys.stdin.buffer)
with Path({str(trace)!r}).open('a') as log:
    log.write(json.dumps(request) + '\\n')
settings = load_settings(Path({str(config)!r}))
if request.get('id') == os.environ.get('TEST_TRUNCATE_PACKAGE'):
    response = io.BytesIO()
    server.serve(settings, request, response)
    header, payload = response.getvalue().split(b'\\n', 1)
    sys.stdout.buffer.write(header + b'\\n' + payload[:5])
    raise SystemExit(255)
server.serve(settings, request, sys.stdout.buffer)
""")
    ssh.chmod(0o700)
    environment = dict(os.environ, PATH=str(bin_dir)+os.pathsep+os.environ['PATH'],
                       PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE='1')
    destination = tmp_path/'destination'
    command = [sys.executable, '-IB', str(SOURCE/'deploy/backup_client.py'), '--gold',
               '--host', 'synthetic-source', '--destination', str(destination)]

    def run(truncate=''):
        trace.unlink(missing_ok=True)
        result = subprocess.run(command, env=dict(environment, TEST_TRUNCATE_PACKAGE=truncate),
                                text=True, capture_output=True, timeout=25)
        requests = [json.loads(line) for line in trace.read_text().splitlines()]
        return result, requests

    result, requests = run()
    assert result.returncode == 0, result.stderr
    assert [request['op'] for request in requests] == ['inventory', 'package', 'active']
    assert json.loads(result.stdout)['sealed_received'] == 1
    assert json.loads(result.stdout)['active'] == 'received'
    root = destination / 'gold-data'
    digest = gold_inventory.load_package(settings.archive_dir, FIRST)['digest']
    saved = root / 'sealed' / FIRST / digest
    assert (saved/'RAW.jsonl').read_bytes() == (first/'RAW.jsonl').read_bytes()
    assert (saved/'archive.json').read_bytes() == (first/'archive.json').read_bytes()
    assert not (saved/'ANALYSIS.jsonl').exists()
    active_copy = next((root/'active'/'synthetic-session'/'segment-000003').glob('*/RAW.jsonl'))
    assert active_copy.read_bytes() == prefix

    # A committed off-device package is skipped without reopening its Pi files.
    (first/'RAW.jsonl').unlink()
    second = add_package(settings, SECOND, b'{"frame":"second"}\n')
    with storage.storage_lock(settings.archive_dir):
        gold_inventory.note_package(settings.archive_dir, SECOND)
    interrupted, requests = run(truncate=SECOND)
    assert interrupted.returncode != 0
    assert [request.get('id') for request in requests if request['op'] == 'package'] == [SECOND]
    assert not list((root/'sealed'/SECOND).glob('*/receipt.json'))
    assert not list(root.glob('.incoming-*'))

    result, requests = run()
    assert result.returncode == 0, result.stderr
    assert [request.get('id') for request in requests if request['op'] == 'package'] == [SECOND]
    status = json.loads(result.stdout)
    assert status['sealed_skipped'] == status['sealed_received'] == 1
    assert status['active'] == 'skipped'
    receipt = next((root/'sealed'/SECOND).glob('*/receipt.json'))
    assert (receipt.parent/'RAW.jsonl').read_bytes() == (second/'RAW.jsonl').read_bytes()
    assert (saved/'receipt.json').is_file()
