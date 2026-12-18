"""Refresh acquisition diagnostics without replacing stored PPS evidence."""
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path

import pytest

from pendulum_analysis import pps_presentation
from test_adjustment_continuity import PNG
from test_pps_report_context import Document


def write_json(path, value):
    path.write_text(json.dumps(value))


def write_every_event_status(path):
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerows([('ts_ms', 'raw'),
                          (100, 'STS,PROGRESS_UPDATE,build_id,git=abc123,dirty=0,flags=0018'),
                          (101, 'STS,PROGRESS_UPDATE,cfg,nhz=16000000'),
                          (120, 'STS,PROGRESS_UPDATE,LT,m=120,s=1,t=2,e=P,x=30000,l=40,c=30000,n=30040'),
                          (125, 'STS,PROGRESS_UPDATE,LT,m=125,s=1,t=1,e=T,x=39000,l=40,c=39000,n=39040'),
                          (130, 'STS,PROGRESS_UPDATE,LT,m=130,s=2,t=2,e=P,x=50000,l=40,c=50000,n=50040'),
                          (135, 'STS,PROGRESS_UPDATE,LT,m=135,s=2,t=1,e=K,x=59000,l=175,c=59000,n=59175'),
                          (140, 'STS,PROGRESS_UPDATE,LT,m=140,s=3,t=2,e=P,x=66000,l=40,c=464,n=504'),
                          (5000, 'STS,PROGRESS_UPDATE,LTS,m=5000,d=0,'
                           't1t_n=1,t1t_l=40,t1t_min=40,t1t_max=40,t1t_sp=0,'
                           't1k_n=1,t1k_l=175,t1k_min=175,t1k_max=175,t1k_sp=1,'
                           't2p_n=3,t2p_l=40,t2p_min=40,t2p_max=40,t2p_sp=0')])


def snapshot(directory):
    return {p.relative_to(directory).as_posix(): p.read_bytes()
            for p in directory.rglob('*') if p.is_file()}


def assert_presentation_hashes(directory, manifest):
    for folder, hashes in ((directory, manifest['report_sha256']),
                           (directory / 'diagnostics', manifest['assets_sha256'])):
        for name, digest in hashes.items():
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    assert set(manifest['report_sha256']) == {'report.html', 'report.md'}
    assert set(manifest['assets_sha256']) == set(snapshot(directory / 'diagnostics'))


@pytest.fixture
def stored_report(tmp_path):
    run = tmp_path / 'synthetic-run'
    directory = run / 'pps_analysis'
    directory.mkdir(parents=True)
    (directory / 'csv').mkdir()
    (directory / 'plots').mkdir()
    part = directory / 'part-0001'
    part.mkdir()
    original_source = dict(commit='a' * 40, production_ref='origin/main')
    summary = dict(schema='pendulum-combined-analysis.v1', package='pps', complete=True,
                   production_source=original_source,
                   epochs=[dict(analysis_epoch='group-0001:e0', session='synthetic-session',
                                records=60, eligible=59, excluded=1,
                                detail_report='part-0001/report.html')],
                   pooled_statistics=dict(n=59, mean=-0.125),
                   shared_panels=dict(pps=dict(spot_latency_records=60,
                                              eligible_frequency_intervals=59), regression={}),
                   gaps=[], warnings=[], excluded=[])
    write_json(directory / 'summary.json', summary)
    (directory / 'csv/combined_pps_quality.csv').write_text('source_report,records\ngroup-0001,60\n')
    (directory / 'plots/timeline.png').write_bytes(b'synthetic plot; renderer only links it')
    (part / 'report.html').write_text('Synthetic sealed native report')
    (part / 'report-reuse.json').write_bytes(b'synthetic preserved seal')
    (directory / 'report.html').write_text(
        '<h1>Old report</h1><section id="analysis-reuse-audit"><h2>Legacy prepended audit</h2>'
        'Old mixed-package origins</section><section id="receipt-clock-context">Old clock banner</section>')
    (directory / 'report.md').write_text('Old presentation markdown')
    write_json(directory / 'presentation.json', dict(previous='synthetic presentation'))
    write_json(run / 'selection-audit.json', dict(requested_start_utc='2026-01-01T00:00:00Z',
                                               requested_end_utc_exclusive='2026-01-02T00:00:00Z'))
    write_json(run / 'additional-integrity.json', dict(host_clock_audit=dict(findings=[dict(
        panel='part-0001', approximate_wall_clock_correction_s=12.5,
        pre_correction_receipt_utc_uncertain=True, labels_preserved=True,
        selection_labels_reconstructed=False, streams={})])))
    write_json(run / 'analysis-reuse.json', dict(reports=[dict(package='pps', panel='part-0001',
        action='reused', analysis_origin=original_source)]))
    (run / 'recording-audit.html').write_text('Synthetic original dataset audit')
    return run, directory, original_source


def test_refresh_replaces_legacy_banners_and_preserves_science(stored_report, monkeypatch):
    run, directory, original_source = stored_report
    before = snapshot(run)
    new_source = dict(commit='b' * 40, production_ref='origin/main')
    # Refresh must not call the pooled numerical builders.
    from pendulum_analysis import pooled_pps, pooled_regression

    def unexpected_calculation(*args, **kwargs):
        pytest.fail('Presentation refresh attempted pooled numerical recalculation')

    monkeypatch.setattr(pooled_pps, 'render', unexpected_calculation)
    monkeypatch.setattr(pooled_regression, 'render', unexpected_calculation)
    manifest = pps_presentation.refresh(directory, presentation_source=new_source)
    assert manifest == json.loads((directory / 'presentation.json').read_text())
    assert manifest['schema'] == 'pendulum-diagnostic-presentation.v1'
    assert manifest['complete'] is True
    assert manifest['analysis_source'] == original_source
    assert manifest['presentation_source'] == new_source
    assert manifest['analysis_summary_sha256'] == hashlib.sha256((directory / 'summary.json').read_bytes()).hexdigest()
    audit_path = run / 'additional-integrity.json'
    assert manifest['context_sha256'][str(audit_path)] == hashlib.sha256(audit_path.read_bytes()).hexdigest()
    html = (directory / 'report.html').read_text()
    assert 'Legacy prepended audit' not in html and 'Old clock banner' not in html
    doc = Document(html)
    assert [doc.text(n) for n in doc.nodes if n['tag'] == 'h1'] == ['Acquisition System Diagnostics']
    tabs = [n for n in doc.nodes if n['attrs'].get('role') == 'tab']
    assert [doc.text(n) for n in tabs] == ['PPS ISR & oscillator', 'IR ISR & oscillator', 'IR ISR & PPS ISR']
    panels = []
    for index, tab in enumerate(tabs):
        panel = doc.identified(tab['attrs']['aria-controls'])
        assert panel['attrs']['role'] == 'tabpanel'
        assert panel['attrs']['aria-labelledby'] == tab['attrs']['id']
        assert ('hidden' in panel['attrs']) == (index != 0)
        assert tab['attrs']['aria-selected'] == ('true' if index == 0 else 'false')
        panels.append(panel)
    pps, *capture = panels
    assert [doc.text(n) for n in doc.nodes if n['tag'] == 'h3' and doc.within(n, pps)] == [
        'Overview', 'Capture timing', 'Frequency and stability', 'Environment',
        'Data quality and recording context']
    for panel in capture:
        assert 'Every-event IR captures are unavailable' in doc.text(panel)
    for identity in ('nano-health', 'pi-health', 'diagnostic-sources'):
        support = doc.identified(identity)
        assert not any(doc.within(support, panel) for panel in panels)
        assert f'href="#{identity}"' in html
    for identity in ('receipt-clock-context', 'analysis-reuse-audit'):
        disclosure = doc.identified(identity)
        assert disclosure['tag'] == 'details'
        assert 'open' not in disclosure['attrs']
        assert doc.within(disclosure, pps)
        assert html.index('id="data-quality"') < html.index('id="' + identity + '"')
    assert '../recording-audit.html' in html
    assert 'part-0001/report.html' in html
    assert 'plots/timeline.png' in html
    assert '#data-quality' in (directory / 'report.md').read_text()
    changed = {'pps_analysis/report.html', 'pps_analysis/report.md', 'pps_analysis/presentation.json'}
    after = snapshot(run)
    added = {'pps_analysis/diagnostics/' + name for name in manifest['assets_sha256']}
    assert 'pps_analysis/diagnostics/evidence.json' in added
    assert set(after) == set(before) | added
    assert {name: data for name, data in after.items() if name not in changed | added} == {
        name: data for name, data in before.items() if name not in changed}
    assert_presentation_hashes(directory, manifest)


def test_refresh_integrates_saved_capture_and_host_evidence(stored_report, monkeypatch):
    from matplotlib.figure import Figure

    monkeypatch.setattr(Figure, 'savefig', lambda self, path, *a, **kw: Path(path).write_bytes(PNG))
    run, directory, _ = stored_report
    # The present-day layout must work from saved coordinates without any
    # legacy PNG serving as a placeholder.
    with gzip.open(directory / 'csv/combined_pps_intervals.csv.gz', 'wt') as stream:
        stream.write('edge_tcb0,latency16,cap16,spot_latency_valid,spot_raw_edge_valid,spot_phase_valid,nominal_hz\n'
                     '65520,40,12,True,True,True,16000000\n'
                     '65530,47,18,True,True,True,16000000\n'
                     '65540,,22,False,True,True,16000000\n')
    source = run / 'sources' / 'synthetic-segment'
    source.mkdir(parents=True)
    status = source / 'STS.CSV'
    write_every_event_status(status)
    pi = source / 'PI.CSV'
    with pi.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('ts_ms', 'epoch', 'category', 'key', 'value', 'msg'))
        for milliseconds, wall, queued in ((100, 1_700_000_000, 0), (30_100, 1_700_000_030, 1)):
            payload = dict(transport={'queued': queued}, boot_id='synthetic',
                           logging=dict(session='test', segment=1, last_sync_duration_seconds=0.012))
            writer.writerow((milliseconds, wall, 'health', 'snapshot', '', json.dumps(payload)))
    host = run / 'host-health.jsonl'
    condition = dict(event='condition_probe', epoch=1_700_000_000, monotonic=21,
                     boot_id='synthetic', result={'temperature': {'value': 43}})
    host.write_text(json.dumps(condition) + '\n')
    before = {path: path.read_bytes() for path in (status, pi, host)}

    manifest = pps_presentation.refresh(directory, host_health=host)

    assert {path: path.read_bytes() for path in before} == before
    assert manifest['coverage']['trace_records'] == 5
    evidence = json.loads((directory / 'diagnostics/evidence.json').read_text())
    assert evidence['coverage'] == manifest['coverage']
    assert {row['channel']: row['records'] for row in evidence['statistics']} == {
        'IR tick': 1, 'IR tock': 1, 'PPS trace': 3}
    assert evidence['pi']['snapshot_count'] == 2
    assert evidence['pi']['host_records'][0]['temperature']['value'] == 43
    assert {row['path']: row['sha256'] for row in manifest['diagnostic_sources']} == {
        str(path): hashlib.sha256(data).hexdigest() for path, data in before.items()}
    doc = Document((directory / 'report.html').read_text())
    for view, count in (('ir-oscillator', 3), ('ir-pps', 5)):
        panel = doc.identified('panel-' + view)
        images = [n for n in doc.nodes if n['tag'] == 'img' and doc.within(n, panel)]
        assert len(images) == count
        assert all(n['attrs']['src'].startswith('data:image/png;base64,') for n in images)
        assert 'Every-event IR captures are unavailable' not in doc.text(panel)
    pi_health = doc.identified('pi-health')
    assert pi_health['tag'] == 'details'
    assert {n['attrs']['alt'] for n in doc.nodes if n['tag'] == 'img' and doc.within(n, pi_health)} == {
        'Recorded Pi host conditions', 'Recorded receiver and storage samples'}
    links = {n['attrs']['href'] for n in doc.nodes if n['tag'] == 'a'}
    assert 'diagnostics/capture_edge_separation_pairs.csv' in links
    assert 'diagnostics/ir_pps_phase_bins.csv' in links
    assert 'diagnostics/capture_plot_counts.csv' in links
    assert 'diagnostics/evidence.json' in links
    assert all((directory / link).is_file() for link in links if link.startswith('diagnostics/'))
    signed_separation = doc.identified('signed-capture-separation')
    assert signed_separation['tag'] == 'details' and 'open' not in signed_separation['attrs']
    assert 'plots/ir_pps_phase.png' in manifest['assets_sha256']
    assert 'plots/ir_pps_phase_density.png' in manifest['assets_sha256']
    assert manifest['capture_products']['contention']['history']['density_rows'] > 0
    assert 'diagnostic_ir_pps_phase.py' in manifest['implementation_sha256']
    for view, panel in (('pps', 'pps'), ('ir', 'ir-oscillator')):
        details = doc.identified(view + '-local-phase')
        assert details['tag'] == 'details' and 'open' not in details['attrs']
        assert doc.within(details, doc.identified('panel-' + panel))
        assert 'Captures with cap16 and latency' in doc.text(details)
        assert {link['attrs']['href'] for link in doc.nodes
                if link['tag'] == 'a' and doc.within(link, details)} == {
            f'diagnostics/{view}_local_phase_counts.csv',
            f'diagnostics/{view}_local_phase_bins.csv',
            f'diagnostics/{view}_local_phase_coordinates.csv.gz',
        }
    phase = manifest['pps_presentation']['phase']['channels'][0]
    assert phase['records'] == 3 and phase['phase_latency_records'] == 2
    assert len(evidence['summaries']['records']) == 1
    for view in ('ir', 'comparison'):
        disclosure = doc.identified(view + '-trace-continuity')
        assert 'Recorded summaries' in doc.text(disclosure)
        assert 'Fully reconciled windows' in doc.text(disclosure)
        assert "'family': 'LTS'" not in doc.text(disclosure)
    markdown = (directory / 'report.md').read_text()
    for link in ('pps_local_phase_bins.csv', 'ir_local_phase_bins.csv', 'capture_plot_counts.csv',
                 'capture_edge_separation_pairs.csv', 'ir_pps_phase_bins.csv'):
        assert f'](diagnostics/{link})' in markdown
    assert 'Median latency (cycles)' in markdown
    assert 'summary_reported_captures' not in markdown
    assert_presentation_hashes(directory, manifest)


def test_refresh_preserves_saved_seismic_report_and_links(stored_report):
    from pendulum_analysis.seismic.report import render

    _, directory, _ = stored_report
    seismic = directory / 'seismic'
    render(dict(schema='pendulum-earthquake-watch.v1', events=[]), seismic)
    summary_path = directory / 'summary.json'
    summary = json.loads(summary_path.read_text())
    summary['earthquake_watch'] = dict(path='seismic/context.json', network_access=False)
    write_json(summary_path, summary)
    original_summary = summary_path.read_bytes()
    saved = snapshot(seismic)

    manifest = pps_presentation.refresh(directory)

    assert 'href="seismic/report.html"' in (directory / 'report.html').read_text()
    assert '](seismic/report.html)' in (directory / 'report.md').read_text()
    assert snapshot(seismic) == saved
    assert summary_path.read_bytes() == original_summary
    assert_presentation_hashes(directory, manifest)


def test_pi_snapshot_plot_keeps_recording_boundaries_and_gaps():
    from pendulum_analysis.diagnostic_presentation import _snapshot_runs

    common = dict(source='synthetic/PI.CSV', boot_id='boot-a', session='run-a', segment=1)
    snapshots = [dict(common, ts_ms=stamp) for stamp in (
        100, 90_100, 180_101, 200, 30_200, None, 60_200,
    )]
    snapshots.extend([
        dict(common, ts_ms=80_200, segment=2),
        dict(common, ts_ms=100_200, segment=2, session='run-b'),
        dict(common, ts_ms=120_200, segment=2, session='run-b', boot_id='boot-b'),
        dict(common, ts_ms=140_200, segment=2, session='run-b', boot_id='boot-b', source='independent/PI.CSV'),
    ])

    assert [[row['ts_ms'] for row in group] for group in _snapshot_runs(snapshots)] == [
        [100, 90_100], [180_101], [200, 30_200], [60_200], [80_200], [100_200], [120_200], [140_200],
    ]


def test_refresh_retains_all_child_origins_without_daily_scalar_source(stored_report):
    _, directory, original_source = stored_report
    path = directory / 'summary.json'
    summary = json.loads(path.read_text())
    summary.pop('production_source')
    origins = [original_source, dict(commit='c' * 40, production_ref='origin/main')]
    summary['production_sources'] = origins
    write_json(path, summary)
    before = path.read_bytes()
    manifest = pps_presentation.refresh(directory)
    assert manifest['analysis_source'] is None
    assert manifest['analysis_sources'] == origins
    assert path.read_bytes() == before


@pytest.mark.parametrize('change', [dict(schema='pendulum-clock-swing-suite.v1'),
                                     dict(package='swing'), dict(complete=False), dict(complete=None)])
def test_rejected_input_leaves_old_presentation_untouched(stored_report, change):
    run, directory, _ = stored_report
    summary = json.loads((directory / 'summary.json').read_text())
    summary.update(change)
    write_json(directory / 'summary.json', summary)
    before = snapshot(run)
    with pytest.raises(ValueError, match='complete combined PPS'):
        pps_presentation.refresh(directory)
    assert snapshot(run) == before


def test_invalid_present_audit_cannot_clobber_existing_reports(stored_report):
    run, directory, _ = stored_report
    (run / 'additional-integrity.json').write_text('{invalid synthetic audit')
    before = snapshot(run)
    with pytest.raises(ValueError):
        pps_presentation.refresh(directory)
    assert snapshot(run) == before


@pytest.mark.parametrize('existing_assets', [False, True])
def test_failed_promotion_restores_documents_manifest_and_assets(stored_report, monkeypatch, existing_assets):
    run, directory, _ = stored_report
    if existing_assets:
        (directory / 'diagnostics/plots').mkdir(parents=True)
        (directory / 'diagnostics/plots/previous.png').write_bytes(b'previous synthetic chart')
        (directory / 'diagnostics/evidence.json').write_bytes(b'previous evidence')
    before = snapshot(run)
    replace = os.replace

    def fail_manifest_promotion(source, destination):
        if Path(destination) == directory / 'presentation.json':
            assert (directory / 'diagnostics/evidence.json').is_file()
            assert (directory / 'report.html').read_bytes() != before['pps_analysis/report.html']
            assert (directory / 'report.md').read_bytes() != before['pps_analysis/report.md']
            raise OSError('Synthetic promotion failure')
        return replace(source, destination)

    monkeypatch.setattr(os, 'replace', fail_manifest_promotion)
    with pytest.raises(OSError, match='Synthetic promotion failure'):
        pps_presentation.refresh(directory)
    assert snapshot(run) == before
    assert (directory / 'diagnostics').exists() == existing_assets


def test_cli_refreshes_explicit_context_without_recalculation(stored_report, capsys):
    run, directory, _ = stored_report
    assert pps_presentation.main([str(directory), '--context-run', str(run)]) == 0
    assert capsys.readouterr().out.strip() == str(directory / 'report.html')
    assert (directory / 'presentation.json').is_file()
    assert '12.500000' in (directory / 'report.html').read_text()


def test_cli_invalid_audit_returns_error_and_keeps_old_report(stored_report, capsys):
    run, directory, _ = stored_report
    (run / 'analysis-reuse.json').write_text('null')
    before = snapshot(run)
    with pytest.raises(SystemExit) as error:
        pps_presentation.main([str(directory), '--context-run', str(run)])
    assert error.value.code == 2
    assert 'Diagnostic report failed' in capsys.readouterr().err
    assert snapshot(run) == before
