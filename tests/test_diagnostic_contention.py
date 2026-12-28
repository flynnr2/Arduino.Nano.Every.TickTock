"""Exercise proximity, separation exposure and coverage on synthetic traces."""
from collections import Counter
import json

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.diagnostic_contention import analyze_contention, make_contention_plots
from pendulum_analysis.diagnostic_ir_pps_phase import _plot_timeline


PPS, TICK, TOCK = "PPS trace", "IR tick", "IR tock"
U32 = 2 ** 32
U16 = 2 ** 16


def _frame(samples, cohort="capture-a", nominal_hz=16_000_000):
    """Encode trigger times and order the witnesses by reconstructed sample time."""
    rows = []
    sequence = Counter()
    for channel, trigger, latency, *overrides in sorted(samples, key=lambda row: row[1] + row[2]):
        timer = 2 if channel == PPS else 1
        sequence[timer] += 1
        index = overrides[0] if overrides else sequence[timer]
        capture = (trigger + timer * 5) % U16
        rows.append(dict(channel=channel, cohort=cohort, source="synthetic",
                         source_row=len(rows) + 1, x=(trigger - (4 if timer == 1 else 0)) % U32,
                         l=latency, c=capture, s=index, m=((trigger + latency) * 1000 // nominal_hz) % U32,
                         ts_ms=1234, t=timer, e={PPS: "P", TICK: "T", TOCK: "K"}[channel]))
    return pd.DataFrame(rows)


def _close_samples(base=30000):
    return [
        (TICK, base - 5000, 40), (PPS, base - 3300, 40),
        (PPS, base, 240), (TOCK, base + 3, 175),
        (TICK, base + 6000, 40), (PPS, base + 9000, 40),
    ]


def test_full_range_exposes_ordinary_noncoincident_capture_population(tmp_path):
    frame = _frame([
        (PPS, 30000, 40), (TICK, 39000, 620), (PPS, 50000, 40),
        (TOCK, 59000, 40), (PPS, 66000, 40), (TICK, 80000, 40), (PPS, 95536, 40),
    ])
    result = make_contention_plots(frame, tmp_path, embedded=False)
    assert len(result["figures"]) == 1
    assert (tmp_path / "plots/capture_edge_separation.png").is_file()
    assert "No bracketed arrivals within" in result["close_note"]
    assert not result["metadata"]["has_close_arrivals"]
    assert "No exposure" in result["summary_table"]
    assert str(tmp_path) not in result["support_links"]
    metadata = result["metadata"]
    pairs = pd.read_csv(tmp_path / metadata["pairs_csv"])
    matched = pairs.loc[pairs.coverage.eq("matched")]
    assert len(matched) == 5
    assert {"unbracketed_recording_or_run_edge", "matched"} == set(pairs.coverage)
    assert matched.loc[matched.latency_cycles.eq(620), "delta_other_minus_target_cycles"].item() == -9000
    assert all(row["close_matched"] == 0 for row in result["summary"]["channels"])
    assert min(row["minimum_absolute_separation_us"] for row in result["summary"]["channels"]) == 437.5
    bins = pd.read_csv(tmp_path / metadata["close_bins_csv"])
    assert bins.captures.eq(0).all()
    assert bins.spike_fraction.isna().all()
    assert bins.analysis_flags.eq(0).all()
    assert bins.analysis_flag_fraction.isna().all()
    json.dumps(result["summary"], allow_nan=False)


def test_close_software_service_order_and_ir_filter_do_not_shift_hardware_pair(tmp_path):
    frame = _frame(_close_samples())
    result = make_contention_plots(frame, tmp_path)
    assert "data:image/png;base64," in result["figures"][0]
    pairs = pd.read_csv(tmp_path / result["metadata"]["pairs_csv"])
    close = pairs.loc[pairs.close_exposure.eq(True)].set_index("channel")
    assert set(close.index) == {TOCK, PPS}
    assert close.loc[TOCK, "record"] < close.loc[PPS, "record"]
    assert close.loc[TOCK, "edge_timestamp32"] == close.loc[PPS, "edge_timestamp32"] - 1
    assert close.loc[TOCK, "trigger_cycles"] == close.loc[PPS, "trigger_cycles"] + 3
    assert close.loc[TOCK, "delta_other_minus_target_cycles"] == -3
    assert close.loc[PPS, "delta_other_minus_target_us"] == 3 / 16
    assert close.observed_presample_windows_intersect.eq(True).all()
    assert close.tcb0_wrap_flag.eq(False).all()
    exposure = pd.read_csv(tmp_path / result["metadata"]["close_bins_csv"])
    occupied = exposure.loc[exposure.captures.gt(0)]
    assert occupied.captures.sum() == occupied.spikes_ge160.sum() == 2
    assert occupied.spike_fraction.eq(1).all()
    assert occupied.analysis_flags.sum() == 2
    assert occupied.analysis_flag_fraction.eq(1).all()
    assert result["metadata"]["has_close_arrivals"]
    assert result["close_note"] is None


def test_ir_phase_bins_use_preceding_pps_and_retain_long_intervals(tmp_path):
    base = 30_000
    frame = _frame([
        (PPS, base, 63), (TICK, base + 310_000, 89), (TICK, base + 800_000, 90),
        (TOCK, base + 16_000_000, 100), (PPS, base + 24_000_000, 63),
    ])
    result = make_contention_plots(frame, tmp_path, embedded=False)
    assert (tmp_path / "plots/ir_pps_phase.png").is_file()
    pairs = pd.read_csv(tmp_path / result["metadata"]["pairs_csv"])
    tock = pairs.loc[pairs.channel.eq(TOCK)].iloc[0]
    assert tock.delta_other_minus_target_us == 500_000
    assert tock.preceding_pps_elapsed_cycles == 16_000_000
    assert tock.preceding_pps_elapsed_us == 1_000_000
    assert pairs.loc[pairs.channel.eq(PPS), "preceding_pps_elapsed_us"].isna().all()
    bins = pd.read_csv(tmp_path / result["metadata"]["phase_bins_csv"]).set_index(["channel", "bin_start_ms"])
    assert bins.captures.sum() == 3
    assert bins.loc[(TICK, 0), "flags_per_1000"] == 0
    assert bins.loc[(TICK, 50), "flags_per_1000"] == 1000
    assert pd.isna(bins.loc[(TICK, 100), "flags_per_1000"])
    assert bins.loc[(TOCK, 1000), "analysis_flags"] == 1
    assert pd.isna(bins.loc[(TOCK, 1000), "bin_end_ms"])


def test_ir_timeline_uses_subsecond_scale_and_marks_extended_waits():
    phases = np.r_[np.linspace(500, 900, 200), [1500, 12720]]
    samples = pd.DataFrame(dict(channel=TICK, clock_run=1, receipt_epoch=1_790_000_000 + np.arange(len(phases)),
                                preceding_pps_elapsed_us=phases * 1000, analysis_spike=False))
    samples.loc[len(samples) - 1, "analysis_spike"] = True
    figure, axis = plt.subplots()
    try:
        dated, label, note = _plot_timeline(axis, samples)
        low, high = np.quantile(phases[:200], [.005, .995])
        assert dated == len(samples)
        assert axis.get_ylim()[0] < low < high < axis.get_ylim()[1] < 1000
        assert "Central 99% of sub-second captures" in label
        assert "1 below, 3 above" in label
        assert "2 ≥1 s" in label
        assert "12.72 seconds" in note
        assert len(axis.collections[-2].get_offsets()) == 1
        assert len(axis.collections[-1].get_offsets()) == 1
        assert not axis.collections[-1].get_facecolors().size
        np.testing.assert_array_equal(samples.preceding_pps_elapsed_us, phases * 1000)
    finally:
        plt.close(figure)


def test_full_history_uses_exact_pps_utc_and_canonical_swing_edges(tmp_path):
    hz = 16_000_000
    ticks = np.arange(10) * hz + 30_000
    frame = _frame([(PPS, int(tick), 63) for tick in ticks] + [
        (TICK, int(ticks[1] + 12), 160), (TOCK, int(ticks[1] + hz // 2), 63),
        (TICK, int(ticks[3] - 100), 63), (TOCK, int(ticks[4] + hz // 3), 63),
    ])
    utc = pd.date_range("2026-12-14T00:00:00Z", periods=len(ticks), freq="s")
    pps = pd.DataFrame(dict(seq=np.arange(1, len(ticks) + 1), edge_tcb0=ticks,
                            gps_status=2, cap16=ticks % U16, latency16=63, now32=ticks + 63,
                            drop_pps=0, pps_utc=utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            pps_utc_source="nmea_rmc"))
    pps.loc[3, "pps_utc"] = ""
    swing = pd.DataFrame({f"edge{i}_tcb0": ticks[[1, 3, 5]] + hz // 3 + i * hz // 2 for i in range(5)})
    swing["seq"] = [1, 2, 3]
    pps_path, swing_path = tmp_path / "PCPS.CSV", tmp_path / "PCSW.CSV"
    pps.to_csv(pps_path, index=False)
    swing.to_csv(swing_path, index=False)
    result = make_contention_plots(
        frame, tmp_path, embedded=False,
        capture_inputs=dict(pcps=(pps_path, ""), pcsw=(swing_path, ""), swing_period_s=2.0),
    )
    history = result["metadata"]["history"]
    assert history["time_basis"] == "PPS-derived capture UTC"
    assert history["capture_utc_rows"] == 3
    assert history["close_rows"] == 1
    assert history["unwrapped_exits"] == 4
    assert "PPS-derived capture UTC" in result["phase_plot"]["figures"][0]
    assert set(result["history_plot"]["figure_names"]) == {
        "ir_pps_phase_density", "ir_pps_close_arrivals", "ir_pps_unwrapped_phase",
    }


def test_analysis_thresholds_are_inclusive_and_use_target_wrap_independently():
    frame = _frame([
        (PPS, 40000, 63), (TICK, 41000, 89), (TOCK, 42000, 90),
        (PPS, 44500, 159), (PPS, 64000, 63),
        (TICK, U16 - 290, 90), (PPS, U16 - 10, 149), (TOCK, U16 + 8, 149),
        (TICK, U16 + 20, 150), (PPS, U16 + 30, 150), (TOCK, U16 + 50, 160),
        (PPS, 69000, 63), (TICK, 70000, 63), (PPS, 73000, 63),
    ])
    summary, pairs = analyze_contention(frame)
    assert summary["analysis_threshold_away_cycles"] == 90
    assert summary["analysis_threshold_near_wrap_cycles"] == 150
    matched = pairs.loc[pairs.coverage.eq("matched")].set_index("trigger_cycles")
    assert matched.loc[[41000, 42000, U16 - 290, U16 + 8, U16 + 20, U16 + 50],
                       "analysis_spike"].tolist() == [False, True, True, False, True, True]
    opposite_only = matched.loc[U16 - 290]
    assert opposite_only.tcb0_wrap_flag and not opposite_only.target_tcb0_wrap_flag
    assert opposite_only.analysis_threshold_cycles == 90
    near_limit = matched.loc[U16 + 20]
    assert near_limit.analysis_threshold_cycles == 150
    assert not near_limit.spike_ge160
    assert matched.loc[U16 + 50, "spike_ge160"]

    channels = {row["channel"]: row for row in summary["channels"]}
    assert channels[TICK]["away_from_wrap_analysis_flags"] == 1
    assert channels[TICK]["near_wrap_analysis_flags"] == 1
    assert channels[TOCK]["matched_firmware_spikes"] == 1
    assert all(row["matched_target_away"] + row["matched_target_near_wrap"] == row["matched"]
               for row in channels.values())


def test_missing_opposite_capture_path_does_not_claim_no_close_exposure(tmp_path):
    frame = _frame([(TICK, 30000, 40), (TOCK, 40000, 40)])
    result = make_contention_plots(frame, tmp_path)
    assert 'Unavailable: no bracketed matches' in result['summary_table']
    assert 'No exposure in bracketed matches' not in result['summary_table']
    assert all(row['matched'] == 0 for row in result['summary']['channels'])


@pytest.mark.parametrize("latency,crosses,sample_phase", [(500, True, 250), (200, False, -50)])
def test_tcb0_flags_sample_window_independently_of_corrected_capture_phase(latency, crosses, sample_phase):
    frame = _frame([
        (PPS, U32 - 12000, 40, U32 - 1), (TICK, U32 - 9000, 40, U32 - 1),
        (PPS, U32 - 255, 40, 0), (TOCK, U32 - 250, latency, 0),
        (PPS, U32 + 7000, 40, 1), (TICK, U32 + 10000, 40, 1),
        (PPS, U32 + 16000, 40, 2),
    ])
    summary, pairs = analyze_contention(frame)
    assert summary["clock_runs"] == 1
    close = pairs.loc[pairs.close_exposure.eq(True)].set_index("channel")
    assert close.loc[TOCK, "edge_phase_cycles"] == -254
    assert close.loc[TOCK, "trigger_phase_cycles"] == -250
    assert close.loc[TOCK, "sample_phase_cycles"] == sample_phase
    assert bool(close.loc[TOCK, "sample_window_crosses_tcb0_wrap"]) == crosses
    assert close.loc[PPS, "delta_other_minus_target_cycles"] == 5
    assert close.tcb0_wrap_flag.eq(True).all()
    assert all(row["close_away"] == 0 for row in summary["channels"])


def test_sequence_gap_and_reported_drops_remove_uncertain_exposure():
    gap = _frame([
        (PPS, 18000, 40, 1), (TICK, 21000, 40), (TOCK, 23990, 160),
        (PPS, 24000, 40, 3), (TICK, 28000, 40),
    ])
    _, pairs = analyze_contention(gap)
    tock = pairs.loc[pairs.channel.eq(TOCK)].iloc[0]
    assert tock.coverage == "other_stream_sequence_gap"
    assert pd.isna(tock.other_record)
    assert (int(tock.other_before_source_row), int(tock.other_after_source_row)) == (1, 3)

    frame = _frame(_close_samples())
    summaries = {
        "records": [{"source": "synthetic", "source_row": 7}],
        "windows": [{"source_row": 7, "status": "partial", "reasons": ["reported_trace_drops"]}],
    }
    summary, pairs = analyze_contention(frame, summaries=summaries)
    assert summary["blocked_summary_windows"] == 1
    assert "matched" not in set(pairs.coverage)
    assert "affected_trace_summary_window" in set(pairs.coverage)


def test_never_match_across_clock_reset_cohort_or_ambiguous_elapsed_gap():
    early = _frame([(PPS, 29000, 40), (PPS, 31000, 40)])
    late = _frame([(TICK, 30000, 40)], cohort="capture-b")
    summary, pairs = analyze_contention(pd.concat([early, late], ignore_index=True))
    assert summary["clock_runs"] == 2
    assert pairs.coverage.eq("no_other_stream_in_run").all()

    # Shared counter values alone could appear adjacent after a hidden timer wrap.
    reset = late.assign(cohort="capture-a", m=200000, x=32000)
    tail = _frame([(PPS, 33000, 40)]).assign(m=200001, s=3, source_row=4)
    summary, pairs = analyze_contention(pd.concat([early, reset, tail], ignore_index=True))
    assert summary["clock_runs"] == 2
    assert pairs.loc[pairs.channel.eq(TICK), "coverage"].item() == "unbracketed_recording_or_run_edge"

    reset = early.assign(m=10, source_row=[3, 4])
    summary, pairs = analyze_contention(pd.concat([early, reset], ignore_index=True))
    assert summary["clock_runs"] == 2
    assert pairs.coverage.eq("no_other_stream_in_run").all()


def test_exact_zero_separation_and_equal_distance_have_explicit_coverage():
    frame = _frame([
        (TICK, 20000, 80), (PPS, 24000, 80), (TOCK, 25000, 80),
        (PPS, 26000, 80), (TICK, 26000, 80), (PPS, 28000, 80), (TOCK, 30000, 80),
    ])
    _, pairs = analyze_contention(frame)
    ties = pairs.loc[pairs.trigger_cycles.eq(25000)]
    assert ties.coverage.item() == "equidistant_other_edges"
    exact = pairs.loc[pairs.trigger_cycles.eq(26000)]
    assert exact.coverage.eq("matched").all()
    assert exact.delta_other_minus_target_cycles.eq(0).all()
    assert exact.loc[exact.channel.eq(TICK), "preceding_pps_elapsed_us"].item() == 0


def _continuous_samples(hz, latency=175, pps_gap=0):
    start = 30_000
    second = start + hz + pps_gap
    return [
        (TICK, start - 5000, 40), (PPS, start, 40), (TOCK, start + 400, latency),
        (TICK, start + hz // 2, 40), (PPS, second, 40), (TOCK, second + 400, latency),
        (TICK, second + hz // 2, 40), (PPS, second + hz, 40),
    ]


def test_daily_pairs_pool_segment_exposure_at_the_recorded_counter_rates(tmp_path):
    first_hz, second_hz = 16_000_000, 8_000_000
    first = _frame(_continuous_samples(first_hz)).assign(
        nominal_hz=first_hz, source="recording-a", session="a", segment="1",
        identity_basis="recorded", receipt_epoch=lambda frame: 1_790_000_000 + frame.m / 1000,
    )
    second = _frame(_continuous_samples(second_hz, latency=63), "capture-b", second_hz).assign(
        nominal_hz=second_hz, source="recording-b", session="b", segment="2",
        identity_basis="recorded", receipt_epoch=lambda frame: 1_790_007_200 + frame.m / 1000,
    )
    unknown = first.assign(cohort="capture-c", source="recording-c", nominal_hz=None)
    result = make_contention_plots(pd.concat([first, second, unknown], ignore_index=True), tmp_path,
                                   continuous_segments=True, embedded=False)
    summary = result["summary"]
    assert summary["clock_runs"] == summary["matched_clock_runs"] == 2
    assert summary["nominal_hz"] is None
    assert summary["nominal_hz_values"] == [second_hz, first_hz]
    assert summary["coverage_counts"]["unknown_nominal_hz"] == len(unknown)
    # The capture-rate cutoff and bin exposure use the combined numerator and denominator.
    tock = next(row for row in summary["channels"] if row["channel"] == TOCK)
    assert tock["close_away"] == 4
    assert tock["close_away_spikes"] == 2
    assert tock["minimum_absolute_separation_us"] == 25
    metadata = result["metadata"]
    bins = pd.read_csv(tmp_path / metadata["phase_bins_csv"]).set_index(["channel", "bin_start_ms"])
    assert bins.loc[(TOCK, 0), "captures"] == 4
    assert bins.loc[(TOCK, 0), "flags_per_1000"] == 500
    assert metadata["history"]["close_rows"] == 4
    assert metadata["history"]["time_basis"] == "Host receipt UTC"
    assert metadata["phase_rows"] == metadata["phase_timeline_rows"]
    pairs = pd.read_csv(tmp_path / metadata["pairs_csv"]).set_index("record")
    matched = pairs.loc[pairs.coverage.eq("matched")]
    for field in ["cohort", "source", "clock_run"]:
        assert matched[field].tolist() == pairs.loc[matched.other_record, field].tolist()
    assert set(matched.loc[matched.channel.eq(TOCK), "preceding_pps_elapsed_us"]) == {25, 50}
    json.dumps(summary, allow_nan=False)


@pytest.mark.parametrize("boundary", [
    "recording_boundary", "cohort_start", "counter_or_uptime_discontinuity",
    "pps_sequence_gap", "ir_sequence_gap", "pps_cadence_gap",
])
def test_daily_pairs_stop_at_recording_and_hardware_discontinuities(boundary):
    hz = 16_000_000
    frame = _frame(_continuous_samples(hz, pps_gap=hz if boundary == "pps_cadence_gap" else 0))
    later = frame.source_row.ge(5)
    expected_reason = boundary
    if boundary == "recording_boundary":
        frame.loc[later, "source"] = "other-recording"
    elif boundary == "cohort_start":
        frame.loc[later, "cohort"] = "capture-b"
    elif boundary == "counter_or_uptime_discontinuity":
        frame.loc[later, "m"] -= frame.loc[later, "m"].iloc[0]
    elif boundary == "pps_sequence_gap":
        frame.loc[later & frame.channel.eq(PPS), "s"] += 1
        expected_reason = "timer_sequence_gap"
    elif boundary == "ir_sequence_gap":
        frame.loc[frame.source_row.ge(4) & frame.channel.ne(PPS), "s"] += 1
        expected_reason = "timer_sequence_gap"

    summary, pairs = analyze_contention(frame, continuous_segments=True)
    assert summary["clock_runs"] == 2
    assert summary["clock_run_boundary_counts"][expected_reason] == (2 if boundary == "cohort_start" else 1)
    first, second = pairs.loc[pairs.channel.eq(TOCK)].itertuples()
    assert first.coverage == "unbracketed_recording_or_run_edge"
    assert pd.isna(first.other_record)
    assert second.coverage == "matched"
    assert second.clock_run == pairs.set_index("record").loc[second.other_record, "clock_run"]


def test_daily_receipt_gap_keeps_hardware_continuity_and_summary_issues_stay_in_cohort():
    frame = _frame(_continuous_samples(16_000_000))
    frame.loc[frame.source_row.ge(5), "ts_ms"] += 30_000
    frame["receipt_epoch"] = 1_790_000_000 + frame.ts_ms / 1000
    summary, pairs = analyze_contention(frame, continuous_segments=True)
    assert summary["clock_runs"] == 1
    assert pairs.loc[pairs.channel.eq(TOCK), "coverage"].eq("matched").all()

    pooled = pd.concat([frame, frame.assign(cohort="capture-b")], ignore_index=True)
    record = {"cohort": "capture-a", "source": "synthetic", "source_row": 8}
    summaries = {
        "records": [record, {**record, "cohort": "capture-b"}],
        "windows": [{**record, "status": "partial", "reasons": ["reported_trace_drops"]}],
    }
    summary, pairs = analyze_contention(pooled, summaries=summaries, continuous_segments=True)
    assert summary["clock_runs"] == 2
    assert summary["blocked_summary_windows"] == 1
    tocks = pairs.loc[pairs.channel.eq(TOCK)]
    assert tocks.loc[tocks.cohort.eq("capture-a"), "coverage"].eq("affected_trace_summary_window").all()
    assert tocks.loc[tocks.cohort.eq("capture-b"), "coverage"].eq("matched").all()
