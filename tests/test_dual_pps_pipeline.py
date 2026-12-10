"""End-to-end package persistence and source/output boundaries, synthetic only."""
import hashlib
import json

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
    assert '--compare-windows' in capsys.readouterr().out
