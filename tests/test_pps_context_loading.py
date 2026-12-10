"""Optional PPS presentation context comes from explicit, unchanged audit files."""
import json
from pathlib import Path

import pytest

from pendulum_analysis.pps_report_context import load_context, supplementary_quality


def write_json(path, value):
    path.write_text(json.dumps(value))


def test_loads_recorded_audits_and_relative_evidence_without_changes(tmp_path):
    run = tmp_path / 'recorded-run'
    run.mkdir()
    out = run / 'pps_analysis'
    integrity = dict(host_clock_audit=dict(findings=[dict(panel='part-0001')]))
    reuse = dict(reports=[dict(package='pps', panel='part-0001', action='reused',
                              analysis_origin=dict(commit='a' * 40))])
    selection = dict(requested_start_utc='2026-01-01T00:00:00Z',
                     requested_end_utc_exclusive='2026-01-02T00:00:00Z',
                     semantics='Synthetic receipt-selected window.')
    for name, value in [('additional-integrity.json', integrity),
                        ('analysis-reuse.json', reuse), ('selection-audit.json', selection)]:
        write_json(run / name, value)
    (run / 'report.html').write_text('Synthetic redirect')
    (run / 'recording-audit.html').write_text('Synthetic original dataset audit')
    (run / 'comparison').mkdir()
    plot = run / 'comparison/host_clock_part-0001.png'
    plot.write_bytes(b'synthetic image placeholder')
    before = {p: p.read_bytes() for p in run.rglob('*') if p.is_file()}

    context = load_context(run, out)

    assert context['integrity'] == integrity and context['reuse'] == reuse
    assert context['selection'] == {key: value for key, value in selection.items() if key != 'semantics'}
    assert context['links'] == dict(integrity='../additional-integrity.json',
                                    reuse='../analysis-reuse.json', dataset='../recording-audit.html')
    assert context['clock_plots'] == [dict(panel='part-0001', path='../comparison/host_clock_part-0001.png')]
    assert selection['requested_start_utc'] in context['recording_note']
    assert selection['requested_end_utc_exclusive'] in context['recording_note']
    assert selection['semantics'] in context['recording_note']
    assert str(plot) in context['source_files']
    assert all(Path(p).is_absolute() and Path(p).is_file() for p in context['source_files'])
    assert all((out / link).resolve().is_file() for link in context['links'].values())
    assert {p: p.read_bytes() for p in run.rglob('*') if p.is_file()} == before
    assert not out.exists()


def test_missing_audits_remain_unknown_and_dataset_link_falls_back(tmp_path):
    run = tmp_path / 'run'
    run.mkdir()
    (run / 'report.html').write_text('Synthetic dataset page')
    context = load_context(run, tmp_path / 'view')
    assert context['integrity'] == context['reuse'] == context['selection'] == {}
    assert context['clock_plots'] == []
    assert set(context['links']) == {'dataset'}
    assert context['links']['dataset'] == '../run/report.html'
    assert 'recording_note' not in context
    # Exercise the actual quality presentation rather than interpreting an empty
    # context as evidence that the clock was checked and found clean.
    class Recorder:
        def __init__(self):
            self.paragraphs = []

        def paragraph(self, value):
            self.paragraphs.append(value)

        def link(self, *args):
            pass

    doc = Recorder()
    supplementary_quality(doc, {}, context)
    assert any('not supplied' in paragraph for paragraph in doc.paragraphs)


@pytest.mark.parametrize('name', ['additional-integrity.json', 'analysis-reuse.json',
                                 'selection-audit.json'])
@pytest.mark.parametrize('contents', ['{invalid JSON', '[]', 'null'])
def test_present_invalid_audits_are_rejected(tmp_path, name, contents):
    (tmp_path / name).write_text(contents)
    with pytest.raises(ValueError):
        load_context(tmp_path, tmp_path / 'report')
    assert (tmp_path / name).read_text() == contents


def test_only_existing_clock_plots_are_linked_once(tmp_path):
    (tmp_path / 'comparison').mkdir()
    (tmp_path / 'comparison/host_clock_part-0001.png').write_bytes(b'synthetic')
    write_json(tmp_path / 'additional-integrity.json', dict(host_clock_audit=dict(findings=[
        dict(panel='part-0001'), dict(panel='part-0001'), dict(panel='part-0002'),
        dict(panel='../outside'), {}])))
    context = load_context(tmp_path, tmp_path / 'pps_analysis')
    assert context['clock_plots'] == [dict(panel='part-0001', path='../comparison/host_clock_part-0001.png')]
    assert len(context['source_files']) == len(set(context['source_files']))
