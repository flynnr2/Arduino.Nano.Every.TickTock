import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.dual_pps.metrology import analyze_metrology
from pendulum_analysis.pps.timescale import TimescaleConfig, U32, build_timescale


def capture(count=330, *, hz=16_000_000, actual_hz=15_999_984, first_seq=1):
    tick = U32 - hz // 2 + np.arange(count, dtype=np.int64) * actual_hz
    raw = tick % U32
    seq = (first_seq + np.arange(count)) % U32
    pps = pd.DataFrame({
        "seq": seq, "edge_tcb0": raw, "cap16": raw % (2**16),
        "now32": (raw + 92) % U32, "latency16": 92,
        "drop_pps": 1, "gps_status": 2, "holdover_age_ms": 0,
        "_tick": tick, "_elapsed_s": np.arange(count, dtype=float),
    })
    rise = tick.astype(float) - 2
    high = actual_hz // 10
    following = np.r_[rise[1:], np.nan]
    pairs = pd.DataFrame({
        "pps_index": np.arange(count), "pps_seq": seq, "pps_tick": tick,
        "ir_tick": rise, "ir_fall_tick": rise + high, "next_ir_tick": following,
        "high_ticks": high, "low_ticks": following - rise - high, "delta_ticks": -2,
    })
    return pps, pairs


def test_affine_clock_and_counter_wrap_reuse_production_map():
    pps, pairs = capture()
    result = analyze_metrology(pps, pairs, warmup_seconds=0, gates=(1, 100))
    summary, tables = result["summary"], result["tables"]
    assert summary["timescale"]["estimator"] == "canonical_metrology"
    assert summary["timescale"]["window_seconds"] == 61
    assert len(summary["timescale"]["source_sha256"]) == 64
    assert summary["intervals"] == len(pps) - 2
    assert summary["continuity_segments"] == 1
    for channel in ("direct", "ir"):
        ch = summary["channels"][channel]
        assert ch["nominal_residual_cycles"]["mean"] == -16
        assert ch["nominal_residual_ns"]["mean"] == -1000
        assert ch["production_residual_ns"]["rms"] < 1e-5
    assert summary["pulse_widths"]["high"]["production"]["duration_us"]["mean"] == pytest.approx(
        1e6 * 1_599_998 / 15_999_984,
    )

    scale = build_timescale(pps, TimescaleConfig())
    gates = tables["gate_residuals"].query('channel == "direct" and gate_seconds == 100')
    raw = pps.set_index("seq").edge_tcb0
    endpoints = np.column_stack((raw.loc[gates.pps_seq_start], raw.loc[gates.pps_seq_end]))
    assert (gates.pps_seq_end - gates.pps_seq_start).eq(100).all()
    replay = scale.calibrate_ticks(endpoints, seq=gates.pps_seq_end, period_hint_s=1.)
    assert replay.calibration_valid.all()
    np.testing.assert_allclose(gates.production_residual_ns, (replay.period_s - 100) * 1e9, atol=0.001)
    json.dumps(summary, allow_nan=False)


def test_gaps_and_missing_pairs_break_disjoint_gates():
    pps, pairs = capture(count=80)
    pps.loc[20, "gps_status"] = 1
    pps.loc[40:, "drop_pps"] = 2
    pps.loc[48, "holdover_age_ms"] = 3000
    pairs = pairs.drop(60)
    pairs.loc[65, "next_ir_tick"] = np.nan
    result = analyze_metrology(pps, pairs, warmup_seconds=0, gates=(1, 7))
    intervals = result["tables"]["interval_residuals"]
    endings = intervals.pps_seq_end.to_numpy()
    assert not set((21, 22, 41, 49, 50, 61, 62, 67)).intersection(endings)
    assert result["summary"]["continuity_segments"] >= 6
    for gate in result["tables"]["gate_residuals"].itertuples():
        chunk = intervals.loc[intervals.segment.eq(gate.segment)]
        assert len(chunk.loc[chunk.pps_seq_end.between(gate.pps_seq_start + 1, gate.pps_seq_end)]) == gate.gate_seconds
    stats = result["tables"]["gate_statistics"]
    assert stats.query('method == "nominal" and gate_seconds == 7').n.eq(
        sum(len(group) // 7 for _, group in intervals.groupby("segment")),
    ).all()


def test_after_sequence_handles_wrap_and_keeps_boundary_endpoint():
    pps, pairs = capture(count=30, first_seq=U32 - 10)
    result = analyze_metrology(pps, pairs, warmup_seconds=0, after_seq=U32 - 2, gates=(1,))
    intervals = result["tables"]["interval_residuals"]
    assert intervals.pps_seq_start.iloc[0] == U32 - 2
    assert intervals.pps_seq_end.iloc[0] == U32 - 1
    assert intervals.pps_seq_end.iloc[1] == 0


def test_warmup_uses_elapsed_pps_seconds_and_keeps_the_boundary():
    pps, pairs = capture(count=102)
    result = analyze_metrology(pps, pairs, warmup_seconds=90, gates=(1,))
    assert result["summary"]["first_pps_seq_start"] == 91
    assert result["summary"]["intervals"] == 11


def test_all_windows_compare_identical_support_and_withhold_center():
    pps, pairs = capture(count=84, hz=1_000_000, actual_hz=1_000_016)
    center = 44
    old = int(pps.loc[center, "_tick"])
    pps.loc[center, ["_tick", "edge_tcb0", "cap16", "now32"]] = (
        old + 1, (old + 1) % U32, (old + 1) % (2**16), (old + 93) % U32,
    )
    pairs.loc[center, "pps_tick"] = old + 1
    result = analyze_metrology(
        pps, pairs, nominal_hz=1_000_000., warmup_seconds=0,
        gates=(1, 5), comparison_windows=(7, 31, 61),
    )
    comparison = result["summary"]["window_comparison"]
    table = result["tables"]["window_comparison"]
    assert comparison["common_interval_count"] == 22
    assert table.query('gate_seconds == 1').n.eq(22).all()
    assert table.query('gate_seconds == 5').n.eq(4).all()
    phase = result["tables"]["held_out_phase_predictions"]
    spike = phase.loc[phase.pps_seq == pps.seq[center], "prediction_residual_ns"]
    assert len(spike) == 3
    np.testing.assert_allclose(spike, 1000, atol=1e-5)
    np.testing.assert_allclose(
        phase.loc[phase.pps_seq == pps.seq[center + 1], "prediction_residual_ns"],
        0, atol=1e-5,
    )


def test_missing_calibration_reports_unavailable_statistics():
    pps, pairs = capture(count=40)
    pps["gps_status"] = 0
    result = analyze_metrology(pps, pairs, warmup_seconds=0, gates=(1, 10), comparison_windows=(7, 31))
    summary, tables = result["summary"], result["tables"]
    assert summary["intervals"] == 0
    assert summary["channels"]["direct"]["production_residual_ns"]["rms"] is None
    assert summary["window_comparison"]["common_interval_count"] == 0
    assert tables["interval_residuals"].empty
    assert tables["gate_residuals"].empty
    assert tables["gate_statistics"].n.eq(0).all()
    json.dumps(summary, allow_nan=False)
