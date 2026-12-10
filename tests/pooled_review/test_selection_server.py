"""Synthetic cache, retry and source-window checks for the local calculator."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.server import PATCH_FIELDS, ReviewCalculator, sources_current


class Context:
    def __init__(self):
        self.parts = [{"id": "part-0001"}, {"id": "part-0002"}]
        self.calls = 0
        self.fail = False

    def build(self, ids, out, *, compare_reference=False, timing_reference="midpoint", row_sink=None):
        self.calls += 1
        if self.fail:
            raise ValueError("Synthetic recoverable calculation failure")
        frame = pd.DataFrame({name: [True, False] if name in {
            "screening_available", "full_screening_available", "in_reference", "after_reference"
        } else [12., np.nan] for name in PATCH_FIELDS})
        frame["part_id"] = ids[0]
        frame["source_row"] = [10, 11]
        row_sink(frame)
        return dict(scopes={"all": {"general": '<img src="assets/chart.png"><a href="#quality">Quality</a>'}},
                    observations={"parts": [dict(id=ids[0], chunks=[dict(id=ids[0]+"-00000")])]})


def calculator(tmp_path):
    c = ReviewCalculator.__new__(ReviewCalculator)
    c.context = Context()
    c.run, c.base, c.out = tmp_path / "run", tmp_path / "base", tmp_path / "out"
    (c.out / "cache").mkdir(parents=True)
    c.fingerprint = {"source": "synthetic-source", "code": "synthetic-code"}
    c.jobs, c.patches, c.chunk_sources = {}, OrderedDict(), {}
    c.lock = threading.RLock()
    c.worker = ThreadPoolExecutor(max_workers=1)
    return c


def completed(c, job):
    deadline = time.monotonic()+5
    while c.jobs[job["key"]]["status"] == "running" and time.monotonic() < deadline:
        time.sleep(.01)
    return c.jobs[job["key"]]


def test_canonical_keys_and_comparison_and_source_changes_invalidate_cache(tmp_path):
    c = calculator(tmp_path)
    first = c.key_for(["part-0002", "part-0001"], False)[0]
    assert first == c.key_for(["part-0001", "part-0002"], False)[0]
    assert first != c.key_for(["part-0001", "part-0002"], True)[0]
    assert first != c.key_for(["part-0001", "part-0002"], False, "exit")[0]
    with pytest.raises(ValueError, match="Timing reference"):
        c.key_for(["part-0001"], False, "unknown")
    c.fingerprint["source"] = "another-source"
    assert first != c.key_for(["part-0001", "part-0002"], False)[0]
    for ids in ([], ["part-9999"], ["part-0001", "part-0001"]):
        with pytest.raises(ValueError):
            c.key_for(ids, False)
    with pytest.raises(ValueError):
        c.key_for(["part-0001"], "false")
    c.worker.shutdown()


def test_source_reuse_detects_changed_intervals_and_context(tmp_path):
    source = tmp_path / "swing_analysis/part-0001/csv/swing_intervals.csv.gz"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"synthetic timing source")
    context = tmp_path / "operator-context.json"
    context.write_text('{"synthetic":true}')
    from pendulum_analysis.review.inputs import sha256
    fingerprint = dict(context={"operator-context.json": sha256(context)},
                       source={"part-0001": {"intervals": {"sha256": sha256(source)}}})
    assert sources_current(tmp_path, fingerprint)
    source.write_bytes(b"changed synthetic timing source")
    assert not sources_current(tmp_path, fingerprint)
    fingerprint["source"]["part-0001"]["intervals"]["sha256"] = sha256(source)
    context.write_text('{"synthetic":"changed"}')
    assert not sources_current(tmp_path, fingerprint)


def test_same_selection_computes_once_then_uses_persistent_cache(tmp_path):
    c = calculator(tmp_path)
    try:
        job = c.submit(["part-0001"])
        assert c.submit(["part-0001"])["key"] == job["key"]
        assert completed(c, job)["status"] == "ready"
        assert c.context.calls == 1
        assert c.submit(["part-0001"])["cached"]
        c.jobs.clear()
        assert c.submit(["part-0001"])["cached"]
        assert c.context.calls == 1
        payload = json.loads((c.out/"cache"/job["key"]/"payload.json").read_text())
        assert payload["observations"]["parts"][0]["chunks"][0]["id"].startswith(job["key"])
        assert payload["scopes"]["all"]["general"].startswith('<img src="/cache/')
        assert 'href="#quality"' in payload["scopes"]["all"]["general"]
    finally:
        c.worker.shutdown()


def test_failed_selection_is_retryable_without_partial_ready_cache(tmp_path):
    c = calculator(tmp_path)
    try:
        c.context.fail = True
        job = c.submit(["part-0001"])
        assert completed(c, job)["status"] == "error"
        assert not (c.out/"cache"/job["key"]/"payload.json").exists()
        c.context.fail = False
        assert completed(c, c.submit(["part-0001"]))["status"] == "ready"
        assert c.context.calls == 2
    finally:
        c.worker.shutdown()


def test_source_window_uses_selected_reference_patch_and_rejects_other_recording(tmp_path):
    c = calculator(tmp_path)
    try:
        job = c.submit(["part-0001"])
        assert completed(c, job)["status"] == "ready"
        ident = "part-0001-00000"
        directory = c.base/"observation_chunks"
        directory.mkdir(parents=True)
        path = directory/(ident+".js")
        source = dict(columns=["source_row", *PATCH_FIELDS, "original_identity"],
                      rows=[[10, *([99.] * len(PATCH_FIELDS)), "first"],
                            [11, *([99.] * len(PATCH_FIELDS)), "second"]])
        path.write_text('window.POOLED_CHUNKS["source"]='+json.dumps(source)+';\n')
        c.chunk_sources[ident] = ("part-0001", path)
        c.jobs.clear()  # A saved selection can be opened after restarting the calculator.
        script = c.chunk(job["key"], ident)
        payload = json.loads(script.partition("]=")[2].removesuffix(";\n"))
        assert payload["rows"][0][payload["columns"].index("original_identity")] == "first"
        assert payload["rows"][0][1] == 12.
        assert payload["rows"][1][1] is None
        boolean_index = payload["columns"].index("in_reference")
        assert payload["rows"][0][boolean_index] is True
        assert payload["rows"][1][boolean_index] is False
        c.chunk_sources["part-0002-00000"] = ("part-0002", path)
        with pytest.raises(ValueError, match="outside the active selection"):
            c.chunk(job["key"], "part-0002-00000")
        c.jobs.clear()
        c.fingerprint["source_patch_schema"] = "changed-column-order"
        with pytest.raises(ValueError, match="unavailable"):
            c.chunk(job["key"], ident)
    finally:
        c.worker.shutdown()


def saved_default(c):
    """A complete synthetic static report with genuine code/source byte hashes."""
    from pendulum_analysis.review.__main__ import report_fingerprint
    from pendulum_analysis.review.inputs import sha256
    from pendulum_analysis.review.server import calculation_revision
    c.run.mkdir()
    for name in ('selection-audit.json', 'operator-context.json', 'operating-regimes.json'):
        (c.run / name).write_text('{}')
    c.base.mkdir()
    (c.base / 'assets').mkdir()
    (c.base / 'observation_chunks').mkdir()
    ids = [part['id'] for part in c.context.parts]
    scopes = {ident: {'general': '<img src="assets/chart.svg"><a href="#quality">Quality</a>'}
              for ident in ['all', *ids]}
    payload = dict(title='Synthetic default report', labels={ident: ident for ident in ['all', *ids]},
                   scopes=scopes, timing_reference='midpoint',
                   selection=dict(recordings=ids, compare_reference=False, timing_reference='midpoint'))
    observations = dict(parts=[], reference=dict(enabled=False), events=[], event_chunks=[])
    for ident in ids:
        chunk = ident + '-00000'
        url = 'observation_chunks/' + chunk + '.js'
        (c.base / url).write_text('window.POOLED_CHUNKS[' + json.dumps(chunk) + ']={"rows":[]};\n')
        observations['parts'].append(dict(id=ident, chunks=[dict(id=chunk, url=url)], overviewFields=['source_row'], overviewRows=[[10]]))
    event_url = 'observation_chunks/events-00000.js'
    (c.base / event_url).write_text('window.POOLED_CHUNKS["events-00000"]={"events":[]};\n')
    observations['event_chunks'].append(dict(id='events-00000', url=event_url))
    history = dict(parts=[dict(id=ident, points=[]) for ident in ids], columns=['source_row'])
    for name, assignment, value in (('scopes', 'window.REVIEW', payload),
                                     ('observations', 'window.REVIEW.observations', observations),
                                     ('phase_history', 'window.REVIEW.observations.phase_history', history)):
        (c.base / f'assets/{name}.js').write_text(assignment + '=' + json.dumps(value) + ';\n')
    (c.base / 'assets/chart.svg').write_text('<svg/>')
    (c.base / 'report.html').write_text('Synthetic complete default report')
    c.fingerprint = dict(source={}, context={name: sha256(c.run / name)
                        for name in ('selection-audit.json', 'operator-context.json', 'operating-regimes.json')},
                         code=calculation_revision(), source_patch_schema=3)
    manifest = dict(schema='pendulum-pooled-report.v1', complete=True, source=c.run.name, datasets=ids,
                    timing_reference='midpoint', fingerprint=report_fingerprint(c.run, 'midpoint', None),
                    output_hashes={p.relative_to(c.base).as_posix(): sha256(p)
                                   for p in c.base.rglob('*') if p.is_file()})
    (c.base / 'build.json').write_text(json.dumps(manifest))
    return manifest


def test_verified_default_static_report_seeds_ready_cache_without_calculation(tmp_path, monkeypatch):
    c = calculator(tmp_path)
    try:
        saved_default(c)
        def no_worker(*args, **kwargs):
            raise AssertionError('Default static population must not calculate again')
        monkeypatch.setattr(c.worker, 'submit', no_worker)
        job = c.submit(['part-0002', 'part-0001'])
        assert job['status'] == 'ready' and job['cached'] is True and job['elapsed_seconds'] == 0
        assert job['reuse']['kind'] == 'verified_static_base'
        assert c.context.calls == 0
        cache = c.out / 'cache' / job['key']
        payload = json.loads((cache / 'payload.json').read_text())
        assert payload['selection']['recordings'] == ['part-0001', 'part-0002']
        assert payload['selection']['compare_reference'] is False
        assert payload['live'] == {'apiPrefix': '/api'}
        assert payload['observations']['phase_history']['parts'][0]['id'] == 'part-0001'
        assert payload['observations']['parts'][0]['overviewRows'] == [[10]]
        for scope in payload['scopes'].values():
            assert 'src="/base/assets/chart.svg"' in scope['general']
            assert 'href="#quality"' in scope['general']
        for part in payload['observations']['parts']:
            chunk, = part['chunks']
            assert chunk['id'] == part['id'] + '-00000'
            assert chunk['url'] == '/base/observation_chunks/' + chunk['id'] + '.js'
            assert '/api/chunks/' not in chunk['url']
        assert payload['observations']['event_chunks'][0]['url'] == '/base/observation_chunks/events-00000.js'
        result = json.loads((cache / 'result.json').read_text())
        assert result['reuse'] == job['reuse']
        assert result['elapsed_seconds'] == 0 and result['fingerprint'] == c.fingerprint
        assert not (cache / 'rows').exists()
        c.jobs.clear()
        assert c.submit(['part-0001', 'part-0002'])['reuse'] == job['reuse']
        assert c.context.calls == 0
    finally:
        c.worker.shutdown()


@pytest.mark.parametrize('mismatch', ['source', 'extra_native_source', 'code', 'timing', 'output', 'incomplete', 'history', 'malformed_payload'])
def test_static_seed_refuses_any_source_code_timing_or_output_mismatch(tmp_path, mismatch):
    c = calculator(tmp_path)
    try:
        manifest = saved_default(c)
        if mismatch == 'source':
            (c.run / 'operator-context.json').write_text('{"changed":true}')
        elif mismatch == 'extra_native_source':
            (c.run / 'pps_analysis').mkdir()
            (c.run / 'pps_analysis/summary.json').write_text('{"new_native_evidence":true}')
        elif mismatch == 'code':
            manifest['fingerprint']['implementation']['review/server.py'] = 'different implementation'
        elif mismatch == 'timing':
            manifest['timing_reference'] = 'exit'
        elif mismatch == 'output':
            (c.base / 'assets/chart.svg').write_text('<svg>damaged output</svg>')
        elif mismatch == 'incomplete':
            manifest['complete'] = False
        elif mismatch == 'malformed_payload':
            from pendulum_analysis.review.inputs import sha256
            path = c.base / 'assets/scopes.js'
            path.write_text('window.REVIEW=null;\n')
            manifest['output_hashes']['assets/scopes.js'] = sha256(path)
        else:
            manifest['fingerprint']['historical_reference'] = [100, 200]
        (c.base / 'build.json').write_text(json.dumps(manifest))
        job = completed(c, c.submit(['part-0001', 'part-0002']))
        assert job['status'] == 'ready' and not job['cached']
        assert c.context.calls == 1
        assert 'reuse' not in job
        assert (c.out / 'cache' / job['key'] / 'rows/part-0001.npz').is_file()
    finally:
        c.worker.shutdown()


@pytest.mark.parametrize('ids,compare,timing', [(['part-0001'], False, 'midpoint'),
                                                (['part-0001', 'part-0002'], True, 'midpoint'),
                                                (['part-0001', 'part-0002'], False, 'exit')])
def test_only_exact_all_recording_default_population_can_reuse_static_base(tmp_path, ids, compare, timing):
    c = calculator(tmp_path)
    try:
        saved_default(c)
        job = completed(c, c.submit(ids, compare, timing))
        assert job['status'] == 'ready' and not job['cached']
        assert c.context.calls == 1
        payload = json.loads((c.out / 'cache' / job['key'] / 'payload.json').read_text())
        assert payload['observations']['parts'][0]['chunks'][0]['url'].startswith('/api/chunks/')
    finally:
        c.worker.shutdown()


def test_persistent_static_seed_is_rechecked_before_reuse_after_base_damage(tmp_path):
    c = calculator(tmp_path)
    try:
        saved_default(c)
        first = c.submit(['part-0001', 'part-0002'])
        assert first['cached']
        c.jobs.clear()
        (c.base / 'assets/chart.svg').write_text('<svg>changed</svg>')
        job = completed(c, c.submit(['part-0001', 'part-0002']))
        assert job['status'] == 'ready' and not job['cached']
        assert c.context.calls == 1
        assert (c.out / 'cache' / job['key'] / 'rows/part-0001.npz').is_file()
    finally:
        c.worker.shutdown()
