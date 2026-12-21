"""Real offline handoff, immutable enriched evidence and bounded saved lookup."""
from dataclasses import replace
from datetime import datetime, timezone
import copy
import gzip
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pendulum_pi.common import atomic_json
from pendulum_pi.prepared_response import (MAX_BYTES, _digest, import_prepared_response,
    lookup_prepared_response, offline_main, validate_prepared_response)
from pendulum_pi.response_history import calculate
from test_response_history import BASE, setup


def hashes(root):
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def artifact(tmp_path, *, with_station_reference=False):
    settings, _, _ = setup(tmp_path, n=900, split=450)
    # Preserve original captured environmental context byte-for-byte, even
    # though response metrology intentionally consumes only PPS/SW/receipts.
    (settings.data_dir/'one/segment-000001/ANALYSIS.jsonl').write_bytes(
        b'{"sensor_age_seconds":0.25,"pressure_pa":101325,"source":"captured"}\n')
    archive = tmp_path/'archive'
    source = settings.data_dir/'one/segment-000001'
    dest = archive/'one/segment-000001'; dest.mkdir(parents=True)
    (dest/'manifest.json').write_bytes((source/'manifest.json').read_bytes())
    physical = {}
    for name in ('PCSW.CSV', 'PCPS.CSV', 'RAW.jsonl'):
        content = gzip.compress((source/name).read_bytes())
        (dest/(name+'.gz')).write_bytes(content)
        physical[name+'.gz'] = dict(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        (source/name).unlink()
    manifest = (dest/'manifest.json').read_bytes()
    physical['manifest.json'] = dict(sha256=hashlib.sha256(manifest).hexdigest(), bytes=len(manifest))
    atomic_json(dest/'archive.json', dict(format_version=2, kind='nano', id='one/segment-000001',
                                       files=physical))
    settings = replace(settings, archive_dir=archive)
    expected = calculate(settings, dict(start=BASE, end=BASE+2000, max_points=1200))
    before = hashes(settings.data_dir), hashes(archive)
    output = tmp_path/'result.json'
    command = ['prepare', '--data-root', str(settings.data_dir), '--archive-root', str(archive),
                  '--cache-dir', str(tmp_path/'computer-cache'),
                  '--reference-cache', str(settings.runtime_dir/'offline-response-cache/captures.sqlite3'),
                  '--start', str(BASE), '--end', str(BASE+2000), '--output', str(output)]
    boundary = BASE+500 if with_station_reference else None
    if boundary is not None:
        reference = tmp_path/'station-reference.json'
        atomic_json(reference, dict(schema='pendulum-station-reference.v1',
                                    occurred_at=datetime.fromtimestamp(boundary, timezone.utc).isoformat(),
                                    notes='Synthetic reference'))
        command += ['--station-reference', str(reference)]
    repository = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(repository/'Raspberry.Pi'), str(repository))))
    completed = subprocess.run([sys.executable, '-m', 'pendulum_pi.response_history', *command], env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    assert before == (hashes(settings.data_dir), hashes(archive))
    value = json.loads(output.read_text())
    assert value['coverage']['clean_boundary'] == boundary
    assert value['coverage']['spans_clean_boundary'] is with_station_reference
    assert value['reference_lineage']['mode'] == 'preserved-cache'
    assert value['result']['cycles'] == expected['cycles']
    assert value['result']['swings'] == expected['swings']
    assert value['result']['references'] == expected['references']
    assert any(f['path'].endswith('ANALYSIS.jsonl') for f in value['inputs']['files'])
    assert {f['root'] for f in value['inputs']['files']} == {'data', 'archive'}
    return settings, output, value


@pytest.mark.parametrize('with_station_reference', [False, True])
def test_copied_archive_union_frozen_reference_and_prepared_handoff(tmp_path, monkeypatch, with_station_reference):
    settings, output, value = artifact(tmp_path, with_station_reference=with_station_reference)
    monkeypatch.setattr('pendulum_pi.response_history.calculate', lambda *a, **k:pytest.fail('Computation during lookup'))
    missing = lookup_prepared_response(settings, BASE, BASE+2000)
    assert missing['state'] == 'unavailable' and not missing['updating']
    assert not (settings.data_dir.parent/'prepared-response').exists()
    metadata = import_prepared_response(settings, output)
    ready = lookup_prepared_response(settings, BASE, BASE+2000)
    assert ready['state'] == 'ready' and ready['prepared_id'] == metadata['id']
    assert ready['references'] == value['result']['references']
    assert ready['available'][0]['start'] == BASE
    # A reduced artifact cannot claim scientific populations for a new cut.
    assert lookup_prepared_response(settings, BASE+1, BASE+2000)['state'] == 'unavailable'
    assert not list(settings.runtime_dir.rglob('*.job.json'))


def test_import_rejects_tamper_schema_and_invalid_cycle(tmp_path):
    settings, output, original = artifact(tmp_path)
    bad = copy.deepcopy(original); bad['result']['cycles'][0]['period_s'] += .01
    with pytest.raises(ValueError, match='hash mismatch'):
        validate_prepared_response(bad)
    bad['schema'] = 'unknown'; bad['id'] = _digest({k:v for k,v in bad.items() if k != 'id'})
    with pytest.raises(ValueError, match='schema'):
        validate_prepared_response(bad)
    bad = copy.deepcopy(original); bad['result']['cycles'][0]['count'] = 14
    bad['id'] = _digest({k:v for k,v in bad.items() if k != 'id'})
    with pytest.raises(ValueError, match='15 complete'):
        validate_prepared_response(bad)
    huge = tmp_path/'huge.json'; huge.write_bytes(b' '*(MAX_BYTES+1))
    with pytest.raises(ValueError, match='size limit'):
        import_prepared_response(settings, huge)
    symlink = tmp_path/'link.json'; symlink.symlink_to(output)
    with pytest.raises(OSError):
        import_prepared_response(settings, symlink)


def test_prepare_requires_reference_choice_and_external_workspace(tmp_path):
    settings, _, _ = setup(tmp_path, n=50, split=25)
    common = ['prepare', '--data-root', str(settings.data_dir), '--cache-dir', str(settings.data_dir/'cache'),
              '--start', str(BASE), '--end', str(BASE+2000), '--output', str(tmp_path/'out.json')]
    with pytest.raises(SystemExit):
        offline_main(common)
    with pytest.raises(SystemExit):
        offline_main(common+['--new-reference'])
