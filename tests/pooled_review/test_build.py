"""A failed or stale report build must preserve source data and prior reports."""
import json

import pytest

from pendulum_analysis.review import __main__ as builder


def setup(tmp_path, monkeypatch):
    run = tmp_path / 'recording'
    run.mkdir()
    for name in ('selection-audit.json', 'operator-context.json', 'operating-regimes.json'):
        (run / name).write_text('{}')
    calls = []
    def make(source, stage, reference, timing_reference):
        calls.append(timing_reference)
        (stage / 'report.html').write_text('Synthetic complete report')
        (stage / 'build.json').write_text(json.dumps(dict(schema='pendulum-pooled-report.v1', complete=True)))
    monkeypatch.setattr(builder, 'make_report', make)
    return run, calls


def test_report_reuse_checks_source_code_assets_and_complete_output(tmp_path, monkeypatch):
    run, calls = setup(tmp_path, monkeypatch)
    out = run / 'analysis_report'
    builder.build_report(run, out)
    builder.build_report(run, out)
    assert calls == ['midpoint']
    (out / 'report.html').write_text('Synthetic damaged output')
    builder.build_report(run, out)
    assert calls == ['midpoint', 'midpoint']
    (run / 'operator-context.json').write_text('{"synthetic":true}')
    builder.build_report(run, out)
    assert len(calls) == 3
    builder.build_report(run, out, timing_reference='exit')
    assert calls[-1] == 'exit'


def test_failed_rebuild_keeps_previous_completed_output(tmp_path, monkeypatch):
    run, _ = setup(tmp_path, monkeypatch)
    out = run / 'analysis_report'
    builder.build_report(run, out)
    (run / 'selection-audit.json').write_text('{"synthetic":true}')
    def failed(*args):
        raise ValueError('Synthetic interrupted export')
    monkeypatch.setattr(builder, 'make_report', failed)
    with pytest.raises(ValueError, match='interrupted export'):
        builder.build_report(run, out)
    assert (out / 'report.html').read_text() == 'Synthetic complete report'
    assert json.loads((out / 'build.json').read_text())['complete'] is True


@pytest.mark.parametrize('directory', ['parts', 'sources', 'swing_analysis', 'pps_analysis'])
def test_native_or_source_directories_are_never_replaced(tmp_path, monkeypatch, directory):
    run, calls = setup(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='separate output'):
        builder.build_report(run, run / directory)
    assert not calls


def test_unrelated_build_manifest_does_not_authorize_replacement(tmp_path, monkeypatch):
    run, calls = setup(tmp_path, monkeypatch)
    out = tmp_path / 'unrelated'
    out.mkdir()
    (out / 'build.json').write_text('{"schema":"synthetic-other-tool"}')
    (out / 'notes.txt').write_text('Synthetic preserved notes')
    with pytest.raises(ValueError, match='another report format'):
        builder.build_report(run, out)
    assert (out / 'notes.txt').read_text() == 'Synthetic preserved notes'
    assert not calls
