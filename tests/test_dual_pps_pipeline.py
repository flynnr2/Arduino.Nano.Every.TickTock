"""End-to-end package persistence and source/output boundaries, synthetic only."""
import hashlib
import json

import pandas as pd
import pytest

from pendulum_analysis.cli import main
from pendulum_analysis.dual_pps import run_analysis
from test_dual_pps_core import recording


def test_package_freezes_inputs_and_hashes_outputs_without_touching_capture(tmp_path):
    source = tmp_path/'capture'
    recording(source, count=100)
    original = {p.name:p.read_bytes() for p in source.iterdir()}
    output = tmp_path/'report'
    result = run_analysis(source, output, warmup_seconds=0, gates=(1,10), comparison_windows=(7,31))
    assert result['report'].is_file()
    assert result['summary']['metrology']['timescale']['window_seconds'] == 61
    assert result['summary']['metrology']['window_comparison']['common_interval_count'] > 0
    assert result['summary']['provenance']['implementation_sha256']['pipeline.py']
    assert result['summary']['utc_receipts']['coverage']['valid_labels'] == 100
    assert result['summary']['utc_receipts']['coverage']['valid_receipts'] == 0
    assert (output/'csv/utc_rows.csv').is_file()
    assert result['summary']['stability']['available']
    assert (output/'csv/stability_count_mix.csv').is_file()
    assert (output/'csv/stability_longer_stability.csv').is_file()
    assert result['summary']['disruptions']['full']
    assert (output/'csv/disruption_evidence.csv').is_file()
    assert {p.name:p.read_bytes() for p in source.iterdir()} == original
    for name,data in original.items():
        assert (output/'snapshot'/name).read_bytes() == data
    manifest = json.loads((output/'manifest.json').read_text())
    for name,info in manifest['files'].items():
        data = (output/name).read_bytes()
        assert len(data) == info['bytes']
        assert hashlib.sha256(data).hexdigest() == info['sha256']
    with pytest.raises(ValueError, match='not empty'):
        run_analysis(source, output)


def test_baseline_replay_requires_prefix_and_keeps_new_interval_endpoint(tmp_path):
    source = tmp_path/'capture'
    recording(source, count=100)
    baseline = tmp_path/'first'
    run_analysis(source, baseline, warmup_seconds=0, gates=(1,10))
    old_report = (baseline/'report.html').read_bytes()
    recording(source, count=180)
    second = run_analysis(source, tmp_path/'second', baseline=baseline, warmup_seconds=0, gates=(1,10))
    comparison = second['summary']['baseline']
    assert comparison['prefix_verified']
    assert comparison['cutoff_seq'] == 199
    assert comparison['new']['core']['coverage']['paired_rises'] == 80
    assert comparison['new']['metrology']['intervals'] == 80
    assert comparison['new']['metrology']['first_pps_seq_start'] == 199
    assert comparison['previous']['utc_receipts']['coverage']['valid_labels'] == 100
    assert comparison['new']['utc_receipts']['rows'] == 80
    assert second['summary']['utc_receipts']['new']['rows'] == 80
    assert 'new' in second['summary']['stability']['populations']
    assert 'previous_equal_length' in second['summary']['stability']['populations']
    assert second['summary']['disruptions']['new'] is not None
    assert comparison['new']['disruptions'] == second['summary']['disruptions']['new']
    assert (baseline/'report.html').read_bytes() == old_report
    # Same sequence numbers do not justify joining a different clock/capture.
    recording(source, count=180, actual=16_000_001)
    bad = tmp_path/'mismatch'
    with pytest.raises(ValueError, match='unchanged prefix'):
        run_analysis(source, bad, baseline=baseline, warmup_seconds=0, gates=(1,10))
    assert not (bad/'report.html').exists()


def test_recording_directory_is_never_an_output_and_entrypoint_routes(tmp_path, capsys):
    source = tmp_path/'capture'
    recording(source)
    with pytest.raises(ValueError, match='outside'):
        run_analysis(source, source/'report')
    assert not (source/'report').exists()
    with pytest.raises(SystemExit) as exit_info:
        main(['dual-pps','--help'])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    assert '--compare-windows' in help_text
    assert '--utc-context' in help_text


def test_declared_utc_context_is_preserved_and_receipt_stats_use_committed_rows(tmp_path):
    source = tmp_path/'capture'
    recording(source, count=100)
    pps = pd.read_csv(source/'PCPS.CSV', dtype=str, keep_default_na=False)
    labels = pd.to_datetime(pps.pps_utc, utc=True)
    lags = pd.to_timedelta([-1000]*50 + [25]*50, unit='ms')
    pps['receipt_utc'] = (labels + lags).astype(str)
    pps['pps_utc_source'] = 'nmea_rmc'
    pps.to_csv(source/'PCPS.CSV', index=False)
    committed = (source/'PCPS.CSV').stat().st_size
    # Complete, uncommitted bytes must not leak into either analysis population.
    with (source/'PCPS.CSV').open('ab') as stream:
        stream.write(b'uncommitted,invalid,row\n')
    manifest = json.loads((source/'manifest.json').read_text())
    manifest['committed_bytes'] = {'PCPS.CSV': committed}
    (source/'manifest.json').write_text(json.dumps(manifest))
    context = tmp_path/'utc-context.json'
    context.write_text(json.dumps({
        'analysis_start_utc': str(labels.iloc[50]),
        'clock_boundaries': [{'utc': str(labels.iloc[50]), 'label': 'Operator-declared clock change'}],
        'receipt_context': {'recorder': 'Synthetic test recorder', 'serial_read_timeout_seconds': .2},
    }))
    raw_context = context.read_bytes()
    output = tmp_path/'report'
    result = run_analysis(source, output, warmup_seconds=0, gates=(1,10), utc_context=context)
    utc = result['summary']['utc_receipts']
    assert utc['coverage']['rows'] == 50
    assert utc['selection']['source_rows'] == 100
    assert utc['selection']['excluded_rows'] == 50
    assert utc['full']['apparent_lag_ms']['mean'] == pytest.approx(25)
    assert [regime['rows'] for regime in utc['regimes']] == [50]
    assert result['summary']['core']['coverage']['pps_rows'] == 100
    retained = pd.read_csv(output/'csv/utc_rows.csv')
    assert len(retained) == 100 and retained.analysis_included.sum() == 50
    assert (output/'utc-context.json').read_bytes() == raw_context
    assert result['summary']['provenance']['utc_context_sha256'] == hashlib.sha256(raw_context).hexdigest()
    html = result['report'].read_text()
    assert 'GNSS UTC labels and host receipt timing' in html
    assert 'Operator-declared clock change' in html
    assert 'href="csv/utc_rows.csv"' in html


@pytest.mark.parametrize('context', [[], {'unexpected': 1}, {'clock_boundaries': {}},
    {'clock_boundaries': [{'utc': '2033-01-01T00:00:00', 'label': 'No timezone'}]},
    {'analysis_start_utc': '2033-01-01T00:00:00'}, {'analysis_start_utc': None},
    {'receipt_context': []}])
def test_invalid_utc_context_fails_before_creating_report(tmp_path, context):
    source = tmp_path/'capture'
    recording(source)
    context_path = tmp_path/'context.json'
    context_path.write_text(json.dumps(context))
    output = tmp_path/'report'
    with pytest.raises(ValueError, match='UTC'):
        run_analysis(source, output, utc_context=context_path)
    assert not output.exists()


def test_later_reports_inherit_verified_baseline_utc_selection_and_allow_override(tmp_path):
    source = tmp_path/'capture'
    recording(source, count=100)
    context = tmp_path/'utc-context.json'
    context.write_text(json.dumps({'analysis_start_utc': '2033-01-01T00:00:50Z'}))
    baseline = tmp_path/'first'
    first = run_analysis(source, baseline, warmup_seconds=0, gates=(1,), utc_context=context)
    assert first['summary']['utc_receipts']['coverage']['rows'] == 50
    original = (baseline/'report.html').read_bytes()
    recording(source, count=180)
    inherited = run_analysis(source, tmp_path/'second', baseline=baseline, warmup_seconds=0, gates=(1,))
    assert inherited['summary']['utc_receipts']['coverage']['rows'] == 130
    assert inherited['summary']['utc_receipts']['new']['rows'] == 80
    assert inherited['summary']['baseline']['previous']['utc_receipts']['coverage']['rows'] == 50
    assert (tmp_path/'second/utc-context.json').read_bytes() == context.read_bytes()
    assert (baseline/'report.html').read_bytes() == original
    empty = tmp_path/'empty-context.json'
    empty.write_text('{}\n')
    overridden = run_analysis(source, tmp_path/'third', baseline=baseline, warmup_seconds=0,
                              gates=(1,), utc_context=empty)
    assert overridden['summary']['utc_receipts']['coverage']['rows'] == 180
