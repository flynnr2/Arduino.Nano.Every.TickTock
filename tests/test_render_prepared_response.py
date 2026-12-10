"""Synthetic-only offline display handoff and embedded-data safety checks."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('render_prepared_response', ROOT / 'scripts/render_prepared_response.py')
viewer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(viewer)
from pendulum_pi.prepared_response import MODEL, SCHEMA, _digest

SYNTHETIC_BOUNDARY = 981201600


def seal(value):
    value['model']['reference_sha256'] = _digest(value['result']['references'])
    value['id'] = _digest({k: v for k, v in value.items() if k != 'id'})
    return value


def artifact(target=2):
    start = SYNTHETIC_BOUNDARY + 1000
    refs = [dict(run='synthetic-run', training_cycles=20, offsets_s=[0.] * 15,
                 training_start_receipt=start, training_end_receipt=start + 30)]
    return seal(dict(schema=SCHEMA, id='', created_at=start + 100,
        coverage=dict(start=start, end=start + 100, session=None, max_points=32,
                      clean_boundary=SYNTHETIC_BOUNDARY, spans_clean_boundary=False),
        model=dict(name=MODEL, algorithm=3, implementation_sha256='a' * 64, reference_sha256=''),
        inputs=dict(files=[], sha256=_digest([])), reference_lineage=dict(mode='explicit-new-reference'),
        result=dict(implementation_sha256='a' * 64, model=MODEL,
            cycles=[dict(time=start + 35, period_s=2.001, run='synthetic-run', count=15,
                         start_receipt=start + 20, end_receipt=start + 50, duration_s=30.015)],
            swings=[dict(time=start + 36, period_s=1.999, raw_period_s=2.002, run='synthetic-run',
                         reference_training=False, inferred_receipt_utc=True)],
            counts=dict(cycles=1, swings=1), references=refs, warnings=['Synthetic quality warning'], panels=[], source_audit=[],
            generated_at=start + 100, target_period_s=target, requested_start=start, requested_end=start + 100,
            reduced=False, time_semantics='RAW host receipt UTC', message='Synthetic prepared result')))


def embedded(html):
    return json.loads(re.search(r'<script id="prepared-data" type="application/json">(.*?)</script>', html, re.S)[1])


def test_exact_handoff_no_mutation_and_hostile_embedded_strings():
    value = artifact()
    value['result']['warnings'].append('</script><script>alert("bad")</script>&\u2028')
    value['result']['references'][0]['extra'] = '<img src=x onerror=alert(1)>'
    seal(value)
    before = copy.deepcopy(value)
    html = viewer.render_html(value)
    assert value == before
    assert embedded(html) == value  # All scientific values and provenance survive unchanged.
    assert '</script><script>alert' not in html
    assert '<img src=x' not in html
    assert r'\u003c/script\u003e' in html
    assert 'connect-src \'none\'' in html
    assert '<option value="rate">' in html
    assert 'fetch(' not in html
    for target in (None, 0, -1):
        assert '<option value="rate">' not in viewer.render_html(artifact(target))


def test_cli_preserves_input_and_existing_output(tmp_path):
    # A v1 artifact with a numeric boundary remains readable without the
    # station file that originally defined its clean period.
    source = tmp_path / 'prepared.json'
    source.write_text(json.dumps(artifact()))
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / 'view.html'
    viewer.main([str(source), '--output', str(output)])
    assert embedded(output.read_text()) == json.loads(source.read_text())
    original_html = output.read_bytes()
    with pytest.raises(SystemExit):
        viewer.main([str(source), '--output', str(output)])
    with pytest.raises(SystemExit):
        viewer.main([str(source), '--output', str(source)])
    assert output.read_bytes() == original_html
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum


def test_invalid_handoff_does_not_create_output(tmp_path):
    source = tmp_path / 'bad.json'
    bad = artifact()
    bad['result']['cycles'][0]['period_s'] += .1
    source.write_text(json.dumps(bad))
    output = tmp_path / 'view.html'
    with pytest.raises(SystemExit):
        viewer.main([str(source), '--output', str(output)])
    assert not output.exists()


def test_handoff_rejects_inconsistent_boundary_claim(tmp_path, capsys):
    value = artifact()
    value['coverage'].update(clean_boundary=None, spans_clean_boundary=True)
    seal(value)
    source = tmp_path / 'bad.json'
    source.write_text(json.dumps(value))
    output = tmp_path / 'view.html'
    with pytest.raises(SystemExit) as error:
        viewer.main([str(source), '--output', str(output)])
    assert error.value.code == 1
    assert 'Invalid clean-data boundary' in capsys.readouterr().err
    assert not output.exists()


def test_browser_math_and_continuity():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is needed to verify browser display transformations')
    script = '''const assert = require('node:assert/strict');
const {hasTarget, measure, canJoin} = require(process.argv[1]);
assert.equal(measure({period_s:2}, 'period', null), 2);
assert.equal(measure({period_s:2}, 'rate', 2), 0);
assert.equal(measure({period_s:1}, 'rate', 2), 86400);
assert.equal(measure({period_s:4}, 'rate', 2), -43200);
assert.equal(measure({period_s:2}, 'rate', null), null);
for (const t of [null, 0, -1, NaN, Infinity, '2']) assert.equal(hasTarget(t), false);
assert.equal(canJoin({run:'a'}, {run:'a'}), true);
assert.equal(canJoin({run:'a'}, {run:'b'}), false);
assert.equal(canJoin(null, {run:'a'}), false);
'''
    subprocess.run([node, '-e', script, str(ROOT / 'scripts/prepared_response_viewer.js')], check=True)
