"""Both analysis front ends consume the same offline PPS model."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.config import AnalysisConfig
from pendulum_analysis.derive import add_derived_fields, add_pps_calibration
from pendulum_analysis.canonical_v2 import prepare_pcsw_frame
from pendulum_analysis.suite.common import Settings
from pendulum_analysis.suite.clock import analyze_clock
from pendulum_analysis.suite.swings import analyze_swings

U32 = 2**32
UTC_ORIGIN = pd.Timestamp("2001-02-03T12:00:00Z")
UTC_EDGES = [f"edge{i}_utc" for i in range(5)]
UTC_FIELDS = [*UTC_EDGES, "utc_valid", "utc_basis", "utc_reason"]


def recording():
    hz = 16_000_016
    e = np.arange(100, dtype=np.int64)*hz
    pps = pd.DataFrame(dict(source_row=np.arange(100)+2, seq=np.arange(100), edge_tcb0=e%U32,
        cap16=e%65536, latency16=20, now32=(e+20)%U32, gps_status=2, holdover_age_ms=0, drop_pps=0))
    start = (1+np.arange(40)*2)*hz
    swings = pd.DataFrame(dict(source_row=np.arange(40)+2, seq=np.arange(40),drop_ir=0,drop_pps=0,drop_swing=0))
    offsets = [0, 15_000_000, hz, hz+15_000_000, 2*hz]
    for i, offset in enumerate(offsets):
        swings[f'edge{i}_tcb0'] = (start+offset)%U32
    for name,value in [('tick',15_000_000),('tick_block',hz-15_000_000),('tock',15_000_000),('tock_block',hz-15_000_000),
                       ('open_A',15_000_000),('block_A',hz-15_000_000),('half_A',hz),
                       ('open_B',15_000_000),('block_B',hz-15_000_000),('half_B',hz),('full',2*hz)]:
        swings[name]=value
    return pps,swings


def label_pps(pps):
    utc = UTC_ORIGIN + pd.to_timedelta(pps.seq, unit="s")
    return pps.assign(pps_utc=utc.dt.strftime("%Y-%m-%dT%H:%M:%SZ"), pps_utc_source="nmea_rmc")


def test_canonical_and_suite_share_metrology_and_preserve_raw_ticks():
    pps, swings = recording()
    pps = label_pps(pps)
    cfg = AnalysisConfig()
    derived = add_derived_fields(swings,cfg)
    calibrated = add_pps_calibration(derived,pps,cfg)
    frame = prepare_pcsw_frame(calibrated,cfg,pps)
    # The legacy canonical frontend retains exit timing; compare like references.
    suite = analyze_swings(swings,analyze_clock(pps,Settings()),Settings(timing_reference='exit'))
    assert frame.full_s.iloc[0] == pytest.approx(2.000002)
    assert np.allclose(frame.full_pps_adj_s,2,atol=1e-12)
    assert np.allclose(calibrated.period_s,suite.frame.full_pps_s,atol=1e-12)
    assert np.allclose(calibrated.rate_ppm,0,atol=1e-6)
    pd.testing.assert_frame_equal(calibrated[swings.columns],swings)
    from pendulum_analysis.filters import locked_mask
    assert locked_mask(calibrated).all()
    assert frame.attrs['pps_timescale']['window_seconds']==61
    pd.testing.assert_frame_equal(frame[UTC_FIELDS], suite.frame[UTC_FIELDS])
    assert str(frame.edge0_utc.dtype) == "datetime64[ns, UTC]"
    assert frame.edge0_utc.iloc[0] == UTC_ORIGIN + pd.Timedelta(seconds=1)
    assert frame.utc_valid.all()


def test_suite_missing_pulse_keeps_counter_epoch_and_resumes_calibration():
    pps, swings = recording()
    # Hardware dropped a pulse: surviving packet numbers can still be consecutive.
    pps=pps.drop(index=20).reset_index(drop=True)
    pps['seq']=np.arange(len(pps))
    clock=analyze_clock(pps,Settings())
    suite=analyze_swings(swings,clock,Settings())
    assert clock.frame.epoch.nunique()==1
    assert not suite.frame.calibrated_valid.iloc[9]
    assert suite.frame.calibrated_valid.iloc[12:].all()
    assert not suite.frame.utc_valid.any()
    assert suite.frame[UTC_EDGES].isna().all().all()


def test_suite_utc_preserves_physical_edges_after_odd_pairing_and_midpoint(monkeypatch):
    from pendulum_analysis.suite import impulse_alignment

    pps, swings = recording()

    def frozen_odd_anchor(frame, cfg):
        return pd.DataFrame([dict(epoch=0, status="aligned", anchor_phase30=7,
                                  ambiguous_windows=0)]), pd.DataFrame()

    monkeypatch.setattr(impulse_alignment, "find_anchors", frozen_odd_anchor)
    cfg = Settings(impulse_alignment=True, timing_reference="midpoint")
    suite = analyze_swings(swings, analyze_clock(label_pps(pps), cfg), cfg)
    assert suite.frame.timing_reference.eq("midpoint").all()
    assert suite.source_frame.timing_reference.eq("exit").all()
    assert suite.frame.tick_source_row.iloc[0] == suite.source_frame.source_row.iloc[1]
    assert not suite.frame.calibrated_valid.iloc[-1]
    assert suite.frame.utc_valid.all()
    pd.testing.assert_frame_equal(suite.frame[UTC_FIELDS], suite.source_frame[UTC_FIELDS])


def test_parser_local_epoch_labels_do_not_participate_in_alignment():
    pps,swings=recording()
    clock=analyze_clock(pps,Settings())
    clock.frame['epoch']=17
    suite=analyze_swings(swings,clock,Settings())
    assert suite.frame.exit_calibrated_valid.all()
    assert suite.frame.calibrated_valid.iloc[1:].all()
    assert not suite.frame.calibrated_valid.iloc[0]  # no preceding block in this input
    assert np.allclose(suite.frame.full_pps_s.iloc[1:],2)


def test_missing_pps_has_no_calibrated_fallback():
    _, swings = recording()
    cfg = AnalysisConfig()
    frame = prepare_pcsw_frame(add_derived_fields(swings,cfg),cfg,pd.DataFrame())
    assert frame.full_s.notna().all()
    assert frame.period_s.isna().all()
    assert frame.full_pps_adj_s.isna().all()
    assert frame.pps_adjustment_status.eq("unavailable").all()


def test_calibration_preserves_input_gps_status_and_uses_matched_support():
    pps, swings = recording()
    swings['gps_status'] = 0
    frame=add_pps_calibration(add_derived_fields(swings,AnalysisConfig()),pps,AnalysisConfig())
    from pendulum_analysis.filters import locked_mask
    assert frame.gps_status.eq(0).all()
    assert locked_mask(frame).all()


def test_calibrated_allan_does_not_bridge_rejected_pps_span():
    from pendulum_analysis.allan import compute_allan
    from pendulum_analysis.filters import add_filter_flags
    pps,swings=recording()
    cfg=AnalysisConfig(min_allan_diffs=1)
    frame=add_pps_calibration(add_derived_fields(swings,cfg),pps,cfg)
    frame.loc[:18,'period_s']=2.0
    frame.loc[20:,'period_s']=2.002
    frame.loc[19,'period_s']=np.nan
    frame.loc[19,'pps_calibration_valid']=False
    frame,_=add_filter_flags(frame,cfg)
    result=compute_allan(frame,cfg)
    assert len(result)>0
    assert np.allclose(result.adev_fractional,0,atol=1e-12)


@pytest.fixture
def labelled_csv_run(tmp_path):
    pps, swings = recording()
    pps = label_pps(pps)
    pps.loc[20, ["pps_utc", "pps_utc_source"]] = ""
    receipt = UTC_ORIGIN + pd.Timedelta(hours=4, milliseconds=12)
    for frame, seconds in ((pps, pps.seq), (swings, 3 + 2 * swings.seq)):
        frame["receipt_utc"] = (receipt + pd.to_timedelta(seconds, unit="s")).map(lambda value: value.isoformat())
    pps = pps.drop(columns="source_row").rename(columns={"edge_tcb0": "edge_tick", "gps_status": "pps_state_before"})
    edges = {f"edge{i}_tcb0": f"edge{i}_tick" for i in range(5)}
    swings = swings[["receipt_utc", "seq", *edges, "drop_ir", "drop_swing"]].rename(columns=edges)
    run = tmp_path / "recording"
    run.mkdir()
    pps.to_csv(run / "PCPS.CSV", index=False)
    swings.to_csv(run / "PCSW.CSV", index=False)
    return run, receipt + pd.Timedelta(seconds=3)


def assert_exported_edge_utc(path, expected_receipt):
    frame = pd.read_csv(path, keep_default_na=False)
    assert pd.Timestamp(frame.edge0_utc.iloc[0]) == UTC_ORIGIN + pd.Timedelta(seconds=1)
    fractional_ns = round(15_000_000 / 16_000_016 * 1_000_000_000)
    assert pd.Timestamp(frame.edge1_utc.iloc[0]) == UTC_ORIGIN + pd.Timedelta(seconds=1, nanoseconds=fractional_ns)
    assert frame.receipt_utc.iloc[0] == pytest.approx(expected_receipt.timestamp(), rel=0, abs=1e-6)
    gap = frame.loc[frame.seq.eq(9)].iloc[0]
    assert not gap.utc_valid
    assert gap.utc_basis == "pps_utc:nmea_rmc"
    assert gap.utc_reason == "no_valid_utc_bracket"
    assert gap[["edge1_utc", "edge2_utc", "edge3_utc"]].eq("").all()
    assert pd.Timestamp(gap.edge0_utc) == UTC_ORIGIN + pd.Timedelta(seconds=19)
    assert pd.Timestamp(gap.edge4_utc) == UTC_ORIGIN + pd.Timedelta(seconds=21)
    return frame


def test_combined_suite_cli_exports_capture_utc_separately_from_receipts(tmp_path, labelled_csv_run):
    from pendulum_analysis.cli import main

    run, receipt = labelled_csv_run
    out = tmp_path / "suite"
    assert main([str(run), "--out", str(out), "--no-pendulum-components"]) == 0
    native = out / "data" / "run-0001"
    selected = assert_exported_edge_utc(native / "csv" / "swing_intervals.csv.gz", receipt)
    source = assert_exported_edge_utc(native / "csv" / "swing_source_intervals.csv.gz", receipt)
    pd.testing.assert_frame_equal(selected[UTC_FIELDS], source[UTC_FIELDS])
    assert selected.loc[selected.seq.eq(9), "calibrated_valid"].all()
    assert not selected.calibrated_valid.iloc[0]  # Midpoint needs the preceding optical passage.
    assert selected.utc_valid.iloc[0]
    summary = json.loads((native / "summary.json").read_text())
    assert summary["swings"]["capture_utc"] == {"records_with_all_edges": 39, "records_with_any_edge": 40}
    assert summary["clock"]["timescale"]["utc_labelled_captures"] == 99
    combined = json.loads((out / "summary.json").read_text())
    assert pd.Timestamp(combined["epochs"][0]["first_receipt_utc"]).round("us") == receipt


def test_archived_canonical_cli_preserves_capture_utc_from_pcps(tmp_path, labelled_csv_run):
    from pendulum_analysis.historical_cli import main

    run, receipt = labelled_csv_run
    out = tmp_path / "canonical"
    assert main([str(run), "--out", str(out), "--analysis-profile", "core"]) == 0
    frame = assert_exported_edge_utc(out / "pcsw" / "csv" / "01_derived_intervals_sampled_v2.csv", receipt)
    assert frame.loc[frame.seq.eq(9), "pps_calibration_valid"].all()
    quality = json.loads((out / "combined" / "summary" / "01_data_quality_summary_v2.json").read_text())
    assert quality["capture_utc"] == {"records_with_all_edges": 39, "records_with_any_edge": 40}
