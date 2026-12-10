"""Shared reports consume local products without rendering separate reports."""
import hashlib
import json
from pathlib import Path
import re

import pandas as pd
import pytest

from test_adjustment_continuity import recording, ORIGIN, PNG
from test_pps_presentation_refresh import assert_presentation_hashes, write_every_event_status
from test_pps_report_context import Document


@pytest.fixture(autouse=True)
def fast_images(monkeypatch):
    from matplotlib.figure import Figure
    monkeypatch.setattr(Figure, 'savefig', lambda self, path, *a, **kw: Path(path).write_bytes(PNG))


@pytest.mark.parametrize('package', ['suite', 'pps'])
def test_default_cli_pools_runs_without_rendering_details(tmp_path, monkeypatch, package):
    from pendulum_analysis.suite import report as suite_report
    from pendulum_analysis.pps import report as pps_report
    from pendulum_analysis.suite.__main__ import main as suite_main
    from pendulum_analysis.pps.historical_main import main as pps_main
    def forbidden(*args, **kwargs):
        raise AssertionError('Independent detail plot rendering must be optional')
    monkeypatch.setattr(suite_report, 'plot_clock', forbidden)
    monkeypatch.setattr(pps_report, 'make_plots', forbidden)
    source = tmp_path/'source'
    first_segment = recording(source, 1, range(360), range(179), session='a')
    recording(source, 1, range(360), range(179), session='b', receipt_offset=1000)
    if package == 'pps':
        status = first_segment / 'STS.CSV'
        write_every_event_status(status)
    out = tmp_path/'out'
    main = suite_main if package == 'suite' else pps_main
    assert main([str(source), '--out', str(out)]) == 0
    summary = json.loads((out/'summary.json').read_text())
    assert summary['collection_mode'] == 'combined'
    assert summary['detail_reports'] is False
    assert summary['preferred_environment_model'] == 'temperature_density'
    assert 'preferred_environment_model_status' in summary
    assert list(out.rglob('report.html')) == [out/'report.html']
    assert len(summary['epochs']) == 2
    assert summary['gaps'][0]['receipt_separation_s'] > 600
    assert not summary['gaps'][0]['filled']
    assert all(e['detail_report'] is None for e in summary['epochs'])
    assert 'pps' in summary['shared_panels']
    if package == 'suite':
        assert 'swing' in summary['shared_panels']
    else:
        manifest = json.loads((out/'presentation.json').read_text())
        assert manifest['schema'] == 'pendulum-diagnostic-presentation.v1'
        assert 'Acquisition System Diagnostics' in (out/'report.html').read_text()
        assert 'Individual epoch reports' not in (out/'report.html').read_text()
        assert manifest['coverage']['trace_records'] == 5
        recorded = next(row for row in manifest['diagnostic_sources'] if row['kind'] == 'sts')
        assert recorded['path'] == str(status)
        assert recorded['session'] == 'a'
        assert recorded['selected_trace_records'] == 5
        assert_presentation_hashes(out, manifest)
    timeline = pd.read_csv(out/'csv/timeline.csv.gz')
    assert timeline.analysis_epoch.nunique() == 2
    for index in (1, 2):
        product = out/f'data/run-{index:04d}'
        assert (product/'summary.json').is_file()
        assert not (product/'report.html').exists()


def test_single_clock_only_suite_uses_shared_report_and_regime_provenance(tmp_path):
    from pendulum_analysis.suite.__main__ import main
    source = recording(tmp_path/'source', 1, range(120), range(59))
    (source/'PCSW.CSV').unlink()
    regimes = tmp_path/'regimes.json'
    regimes.write_text(json.dumps(dict(schema='pendulum-analysis-regimes.v1', regimes=[
        dict(id='closed', start_utc=ORIGIN.isoformat())])))
    out = tmp_path/'out'
    assert main([str(source), '--out', str(out), '--regimes', str(regimes)]) == 0
    summary = json.loads((out/'summary.json').read_text())
    assert summary['package'] == 'pps'
    assert summary['regimes']['regimes'][0]['id'] == 'closed'
    assert summary['pooled_statistics']['n'] == 119
    assert 'regression' in summary['shared_panels']
    assert 'Acquisition System Diagnostics' in (out/'report.html').read_text()


def test_default_pooled_pps_loads_available_daily_audits(tmp_path):
    from pendulum_analysis.pps.historical_main import main
    source = recording(tmp_path / 'source', 1, range(120), range(59))
    run = tmp_path / 'daily'
    run.mkdir()
    (run / 'selection-audit.json').write_text(json.dumps(dict(
        requested_start_utc=ORIGIN.isoformat(), requested_end_utc_exclusive='2026-01-02T00:00:00Z')))
    (run / 'analysis-reuse.json').write_text(json.dumps(dict(reports=[dict(
        package='pps', panel='synthetic-part', action='computed', analysis_origin=dict(commit='a' * 40))])))
    out = run / 'pps_analysis'
    assert main([str(source), '--out', str(out)]) == 0
    html = (out / 'report.html').read_text()
    assert 'id="analysis-reuse-audit"' in html
    assert html.index('Data quality and recording context') < html.index('id="analysis-reuse-audit"')
    assert 'synthetic-part' in html
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['report_context']['reuse']['reports'][0]['analysis_origin']['commit'] == 'a' * 40


def test_invalid_regimes_fail_before_analysis(tmp_path):
    from pendulum_analysis.suite.__main__ import run
    with pytest.raises(ValueError, match='Regime'):
        run(tmp_path/'missing', tmp_path/'out', collection_mode='combined',
            regimes=dict(schema='pendulum-analysis-regimes.v1', regimes=[dict(id='bad', start_utc='2001-01-01')]))
    assert not (tmp_path/'out').exists()


def test_standard_diagnostics_links_unchanged_native_reports_and_retains_charts(tmp_path):
    from pendulum_analysis.pps.historical_main import main
    source = tmp_path/'source'
    recording(source, 1, range(360), range(179), session='a')
    recording(source, 1, range(360), range(179), session='b', receipt_offset=1000)
    out = tmp_path/'out'
    assert main([str(source), '--out', str(out), '--detail-reports']) == 0
    reports = sorted(out.rglob('report.html'))
    assert len(reports) == 3
    html, md = (out/'report.html').read_text(), (out/'report.md').read_text()
    doc = Document(html)
    pps_panel = doc.identified('panel-pps')
    topics = ['Overview', 'Capture timing', 'Frequency and stability', 'Environment']
    historical_topics = topics + ['Data quality and recording context']
    assert [doc.text(n) for n in doc.nodes if n['tag'] == 'h3' and doc.within(n, pps_panel)] == historical_topics
    assert re.findall(r'^### (.*)$', md, re.M)[:len(historical_topics)] == historical_topics
    assert len(re.findall(r'<details\b', html)) == html.count('</details>')
    manifest = json.loads((out/'presentation.json').read_text())
    assert_presentation_hashes(out, manifest)
    styled = manifest['pps_presentation']['style']['assets']
    assert styled
    retained = manifest['pps_presentation']['style']['sources']
    assert retained[str(out/'summary.json')] == manifest['analysis_summary_sha256']
    for path, digest in retained.items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest

    capture_replacements = {
        'plots/combined_pps_capture_overview.png': ('pps_oscillator_latency.png', 'pps_oscillator_wrap_phase.png'),
        'plots/combined_pps_cap16.png': ('pps_local_phase.png',),
    }
    originals = sorted((out/'plots').glob('*.png'))
    assert set(capture_replacements).issubset({image.relative_to(out).as_posix() for image in originals})
    expected_embedded = 0
    for image in originals:
        name = image.relative_to(out).as_posix()
        if name in capture_replacements:
            links = ['diagnostics/plots/' + filename for filename in capture_replacements[name]]
        elif name in styled:
            links = [styled[name]]
        else:
            assert html.count(f'src="{name}"') == 1
            assert md.count(f']({name})') == 1
            continue
        assert md.count(f']({name})') == html.count(f'src="{name}"') == 0
        for link in links:
            assert (out/link).is_file()
            assert md.count(f']({link})') == 1
        expected_embedded += len(links)
    embedded = [n for n in doc.nodes if n['tag'] == 'img' and doc.within(n, pps_panel)
                and n['attrs']['src'].startswith('data:image/png;base64,')]
    assert len(embedded) == expected_embedded

    child_links = {n['attrs']['href'] for n in doc.nodes if n['tag'] == 'a' and doc.within(n, pps_panel)}
    for path in (report for report in reports if report.parent != out):
        html = path.read_text()
        assert re.findall(r'<h2\b[^>]*>(.*?)</h2>', html) == topics
        assert len(re.findall(r'<details\b', html)) == html.count('</details>')
        child_md = path.with_suffix('.md').read_text()
        assert re.findall(r'^## (.*)$', child_md, re.M) == topics
        assert '<details>' in child_md
        assert html.count('data:image/png;base64,') == 3
        link = path.relative_to(out).as_posix()
        assert link in child_links
        assert f']({link})' in md


def test_swing_epoch_and_combined_reports_keep_every_chart_and_topic(tmp_path):
    from pendulum_analysis.suite.__main__ import main
    source = tmp_path/'source'
    recording(source, 1, range(360), range(179), session='a')
    recording(source, 1, range(360), range(179), session='b', receipt_offset=1000)
    out = tmp_path/'out'
    assert main([str(source), '--out', str(out), '--detail-reports', '--swing-pca', '--swing-spectra']) == 0
    reports = sorted(out.rglob('report.html'))
    assert len(reports) == 3
    topics = ['Overview', 'Phase pattern and contributions', 'Local variation and stability',
              'Optical motion and paired response', 'Environment', 'Calibration and supporting detail']
    from html.parser import HTMLParser
    class Outline(HTMLParser):
        def __init__(self):
            super().__init__(); self.active = False; self.headings = []
        def handle_starttag(self, tag, attrs):
            if tag == 'h2': self.active = True
        def handle_endtag(self, tag):
            if tag == 'h2': self.active = False
        def handle_data(self, data):
            if self.active: self.headings.append(data)
    for path in reports:
        html = path.read_text()
        md = path.with_suffix('.md').read_text()
        outline = Outline(); outline.feed(html)
        assert outline.headings == topics
        assert re.findall(r'^## (.*)$', md, re.M) == topics
        assert len(re.findall(r'<details\b', html)) == html.count('</details>')
        for image in (path.parent/'plots').glob('*.png'):
            assert md.count('](plots/' + image.name + ')') == 1, image.name
            if path.parent == out:
                assert html.count('src="plots/' + image.name + '"') == 1
        if path.parent != out:
            summary = json.loads((path.parent/'summary.json').read_text())
            assert html.count('data:image/png;base64,') == len(summary['plots'])
            assert 'complete cycles with equal exposure' in md
            assert 'contributions-e0--data' in html
            assert 'rolling-chart' in html
    assert 'incomplete-cycle exposure' in (out/'report.md').read_text()
