"""Replay production PPS calibration on paired direct and conditioned captures."""

from collections.abc import Iterable
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from ..pps import timescale


GATES = (1, 2, 10, 60, 100, 300, 600, 1000, 3600)
CHANNELS = ("direct", "ir")
INTERVAL_KEYS = (
    "segment", "pps_seq_start", "pps_seq_end", "gnss_utc_end", "elapsed_seconds",
)
GATE_KEYS = (
    "channel", "gate_seconds", *INTERVAL_KEYS, "nominal_residual_ns",
    "production_residual_ns", "nominal_residual_cycles", "production_residual_cycles",
)


def _stats(values):
    x = np.asarray(values, dtype=float)
    if not len(x):
        return dict.fromkeys(
            ("n", "mean", "sd", "rms", "median", "p95_absolute", "minimum",
             "maximum", "maximum_absolute"),
        ) | {"n": 0}
    return {
        "n": len(x),
        "mean": float(np.mean(x)),
        "sd": float(np.std(x, ddof=1)) if len(x) > 1 else None,
        "rms": float(np.sqrt(np.mean(x * x))),
        "median": float(np.median(x)),
        "p95_absolute": float(np.percentile(abs(x), 95)),
        "minimum": float(np.min(x)),
        "maximum": float(np.max(x)),
        "maximum_absolute": float(np.max(abs(x))),
    }


def _gate_stats(values, hz):
    stats = _stats(values)
    return {
        "n": stats["n"],
        **{f"{key}_ns": value for key, value in stats.items() if key != "n"},
        **{f"{key}_equivalent_cycles": None if value is None else value * hz / 1e9
           for key, value in stats.items() if key != "n"},
    }


def _positive_integers(values: Iterable[int], name):
    values = tuple(values)
    if any(isinstance(x, (bool, np.bool_)) or not isinstance(x, (int, np.integer))
           or x < 1 for x in values):
        raise ValueError(f"{name} must contain positive integers")
    return tuple(sorted(set(int(x) for x in values)))


def _coordinates(pps, pairs):
    """Collect physically consecutive, adjacent PPS-matched width cycles."""
    pairs = pairs.sort_values("pps_index", kind="stable")
    index = pairs.pps_index.to_numpy(dtype=float)
    if not np.all(np.isfinite(index) & (index == np.floor(index))
                  & (index >= 0) & (index < len(pps))):
        raise ValueError("paired PPS indices must be valid source row positions")
    index = index.astype(np.int64)
    if np.any(np.diff(index) == 0):
        raise ValueError("paired PPS indices must be unique")
    seq = pps.seq.to_numpy(dtype=np.int64)
    pps_tick = pairs.pps_tick.to_numpy(dtype=np.int64)
    if (not np.array_equal(seq[index], pairs.pps_seq.to_numpy())
            or not np.array_equal(pps.edge_tcb0.to_numpy()[index], pps_tick % timescale.U32)):
        raise ValueError("paired PPS coordinates must match their source rows")

    rise = pairs.ir_tick.to_numpy(dtype=float, na_value=np.nan)
    fall = pairs.ir_fall_tick.to_numpy(dtype=float, na_value=np.nan)[:-1]
    following = pairs.next_ir_tick.to_numpy(dtype=float, na_value=np.nan)[:-1]
    adjacent = (np.diff(index) == 1) & (np.diff(seq[index]) % timescale.U32 == 1)
    ordered = ((following == rise[1:]) & (rise[:-1] < fall) & (fall < following)
               & (following - rise[:-1] < timescale.U32 / 2))
    complete = adjacent & ordered
    return (
        index[:-1][complete],
        index[1:][complete],
        np.column_stack((pps_tick[:-1], pps_tick[1:]))[complete],
        np.column_stack((rise[:-1], fall, following))[complete],
    )


def _calibrate(scale, direct, optical, sequence):
    direct_result = scale.calibrate_ticks(direct % timescale.U32, seq=sequence, period_hint_s=1.)
    optical_result = scale.calibrate_ticks(optical % timescale.U32, seq=sequence, period_hint_s=1.)
    same_epoch = (direct_result.counter_segment == optical_result.counter_segment)
    valid = (direct_result.calibration_valid & optical_result.calibration_valid & same_epoch)
    return direct_result, optical_result, valid.to_numpy()


def _segments(source_rows):
    return np.cumsum(np.r_[0, np.diff(source_rows) != 1]) if len(source_rows) else np.zeros(0, dtype=int)


def _interval_table(pps, left, right, direct, optical, fit, ir_fit, valid, hz):
    positions = np.flatnonzero(valid)
    left, right = left[positions], right[positions]
    direct, optical = direct[positions], optical[positions]
    seq = pps.seq.to_numpy()
    direct_cycles = direct[:, 1] - direct[:, 0]
    ir_cycles = optical[:, 2] - optical[:, 0]
    direct_seconds = fit.period_s.to_numpy()[positions]
    ir_seconds = ir_fit.period_s.to_numpy()[positions]
    utc = pps.get("pps_utc", pd.Series("", index=pps.index)).fillna("").to_numpy()
    table = pd.DataFrame({
        "segment": _segments(right),
        "pps_seq_start": seq[left],
        "pps_seq_end": seq[right],
        "gnss_utc_end": utc[right],
        "elapsed_seconds": pps._elapsed_s.to_numpy()[right],
        "direct_interval_cycles": direct_cycles,
        "ir_interval_cycles": ir_cycles.astype(np.int64),
        "direct_corrected_seconds": direct_seconds,
        "ir_corrected_seconds": ir_seconds,
        "fit_frequency_hz": fit.frequency_hz.to_numpy()[positions],
    })
    for channel, cycles, corrected in (("direct", direct_cycles, direct_seconds),
                                       ("ir", ir_cycles, ir_seconds)):
        table[f"{channel}_nominal_residual_cycles"] = cycles - hz
        table[f"{channel}_nominal_residual_ns"] = (cycles - hz) * (1e9 / hz)
        table[f"{channel}_corrected_residual_ns"] = (corrected - 1) * 1e9
        table[f"{channel}_corrected_residual_cycles"] = (corrected - 1) * hz
    widths = np.diff(optical, axis=1)
    corrected_widths = np.diff(ir_fit[["edge0_s", "edge1_s", "edge2_s"]].to_numpy()[positions], axis=1)
    for i, level in enumerate(("high", "low")):
        tick = widths[:, i]
        table[f"{level}_ticks"] = tick.astype(np.int64)
        table[f"{level}_nominal_us"] = tick * (1e6 / hz)
        table[f"{level}_local_pps_us"] = tick * 1e6 / direct_cycles
        table[f"{level}_production_us"] = corrected_widths[:, i] * 1e6
    table["duty_percent"] = corrected_widths[:, 0] / ir_seconds * 100
    return table


def _gate_ranges(groups, gate):
    for ids in groups:
        count = len(ids) // gate
        yield ids[:count * gate].reshape(count, gate), len(ids) - count * gate


def _gates(intervals, gates, hz):
    rows, statistics = [], []
    groups = [group.index.to_numpy() for _, group in intervals.groupby("segment", sort=False)]
    for gate in gates:
        ranges = list(_gate_ranges(groups, gate))
        tails = sum(tail for _, tail in ranges)
        ids = np.concatenate([take for take, _ in ranges], axis=0) if ranges else np.empty((0, gate), dtype=int)
        ends = intervals.iloc[ids[:, -1]][list(INTERVAL_KEYS)].reset_index(drop=True)
        ends["pps_seq_start"] = intervals.pps_seq_start.to_numpy()[ids[:, 0]]
        for channel in CHANNELS:
            nominal_cycles = intervals[f"{channel}_nominal_residual_cycles"].to_numpy()[ids].sum(axis=1)
            nominal = nominal_cycles * (1e9 / hz)
            production = intervals[f"{channel}_corrected_residual_ns"].to_numpy()[ids].sum(axis=1)
            rows.append(ends.assign(channel=channel, gate_seconds=gate, nominal_residual_ns=nominal,
                                    production_residual_ns=production, nominal_residual_cycles=nominal_cycles,
                                    production_residual_cycles=production * hz / 1e9))
            for method, values in (("nominal", nominal), ("production", production)):
                statistics.append({
                    "channel": channel, "method": method, "gate_seconds": gate,
                    "disjoint_complete_gates": len(values), "unused_tail_seconds": tails,
                    "adequate_gate_count": len(values) >= 20, **_gate_stats(values, hz),
                })
    return (pd.concat(rows, ignore_index=True)[list(GATE_KEYS)] if rows
            else pd.DataFrame(columns=GATE_KEYS)), statistics


def _held_out_phase(ticks, hz, half):
    """Predict center phase while omitting the central three observations."""
    x = np.arange(-half, half + 1, dtype=float)
    train = abs(x) > 1
    design = np.polynomial.polynomial.polyvander(x[train] / half, 2)
    weights = np.zeros(len(x))
    weights[train] = np.linalg.pinv(design)[0]
    phase = ticks - ticks[0] - np.arange(len(ticks)) * hz
    return (phase[half:-half] - np.correlate(phase, weights, mode="valid")) * (1e9 / hz)


def _compare(pps, scale, left, right, direct, optical, selected, nominal_hz, window_seconds,
             windows, gates):
    widths = tuple(timescale.TimescaleConfig(nominal_hz, float(w)) for w in windows)
    halfmax = (windows[-1] - 1) // 2
    observations = scale.observations
    source_ticks = observations.ticks.to_numpy()
    eligible = observations.calibration_interval_valid.to_numpy()
    starts = np.flatnonzero(eligible & ~np.r_[False, eligible[:-1]]) - 1
    stops = np.flatnonzero(eligible & ~np.r_[eligible[1:], False]) + 1
    full = np.zeros(len(selected), dtype=bool)
    source_shift = source_ticks[left] - direct[:, 0]
    lo = np.minimum(direct[:, 0], optical[:, 0]) + source_shift
    hi = np.maximum(direct[:, 1], optical[:, 2]) + source_shift
    for start, stop in zip(starts, stops):
        if stop - start >= 2 * halfmax + 1:
            full |= ((left >= start) & (right < stop)
                     & (lo >= source_ticks[start + halfmax]) & (hi <= source_ticks[stop - halfmax - 1]))
    sequence = pps.seq.to_numpy()
    calibrated = {}
    fair = selected & full
    for w, config in zip(windows, widths):
        fit = scale if w == window_seconds else timescale.build_timescale(pps, config)
        direct_result, optical_result, valid = _calibrate(fit, direct, optical, sequence[right])
        fair &= valid
        calibrated[w] = (direct_result.period_s.to_numpy(), optical_result.period_s.to_numpy())
    right = right[fair]
    segments = _segments(right)
    groups = [np.flatnonzero(segments == s) for s in np.unique(segments)]
    results = []
    phase_rows = []
    for w in windows:
        for channel, values in zip(CHANNELS, calibrated[w]):
            residual = (values[fair] - 1) * 1e9
            for gate in gates:
                ranges = list(_gate_ranges(groups, gate))
                accumulated = np.concatenate([residual[take].sum(axis=1) for take, _ in ranges]) if ranges else []
                results.append({
                    "window_seconds": w, "channel": channel, "metric": "production_duration_residual",
                    "gate_seconds": gate, "disjoint_complete_gates": len(accumulated),
                    "unused_tail_seconds": sum(tail for _, tail in ranges),
                    "adequate_gate_count": len(accumulated) >= 20,
                    **_gate_stats(accumulated, nominal_hz),
                })
        half = (w - 1) // 2
        predicted = np.full(len(pps), np.nan)
        if len(right):
            for start, stop in zip(starts, stops):
                if stop - start >= 2 * halfmax + 1:
                    predicted[start + half:stop - half] = _held_out_phase(source_ticks[start:stop], nominal_hz, half)
        x = predicted[right]
        results.append({
            "window_seconds": w, "channel": "direct", "metric": "held_out_phase_prediction",
            "gate_seconds": 0, **_gate_stats(x, nominal_hz),
        })
        phase_rows.append(pd.DataFrame({
            "window_seconds": w, "pps_seq": sequence[right], "prediction_residual_ns": x,
        }))
    summary = {
        "windows_seconds": list(windows), "production_window_seconds": window_seconds,
        "common_interval_count": len(right), "common_interval_counts": {"selected": len(right)},
        "results": results,
        "method": "Identical complete support for all windows and both capture paths. "
                  "Held-out phase prediction excludes the central three PPS observations, uses future "
                  "neighbors and is a diagnostic distinct from production duration correction.",
    }
    return summary, pd.DataFrame(results), pd.concat(phase_rows, ignore_index=True)


def analyze_metrology(pps, pairs, *, nominal_hz=16_000_000., window_seconds=61.,
                      warmup_seconds=90, gates=GATES, comparison_windows=(), after_seq=None):
    """Return JSON-ready metrology summaries and tabular exports on common support."""
    if not np.isfinite(warmup_seconds) or warmup_seconds < 0:
        raise ValueError("warmup_seconds must be finite and nonnegative")
    gates = _positive_integers(gates, "gates")
    windows = _positive_integers(comparison_windows, "comparison_windows")
    if any(w < 7 or w % 2 == 0 for w in windows):
        raise ValueError("comparison_windows must contain odd widths of at least seven points")
    if after_seq is not None and (isinstance(after_seq, (bool, np.bool_))
                                  or not isinstance(after_seq, (int, np.integer))
                                  or not 0 <= after_seq < timescale.U32):
        raise ValueError("after_seq must be an unsigned 32-bit sequence number")
    pps = pps.reset_index(drop=True)
    if "holdover_age_ms" in pps:
        # Treat contradictory locked-with-holdover rows as unavailable before
        # fitting, so the production engine also stops at that boundary.
        pps = pps.assign(gps_status=pps.gps_status.where(pps.holdover_age_ms.eq(0)))
    left, right, direct, optical = _coordinates(pps, pairs)
    sequence = pps.seq.to_numpy(dtype=np.int64)[right]
    config = timescale.TimescaleConfig(nominal_hz, window_seconds)
    scale = timescale.build_timescale(pps, config)
    fit, ir_fit, valid = _calibrate(scale, direct, optical, sequence)
    selection = pps._elapsed_s.to_numpy()[left] >= warmup_seconds
    selection &= scale.observations.calibration_interval_valid.to_numpy()[right]
    if after_seq is not None:
        since_cut = (sequence - int(after_seq)) % timescale.U32
        selection &= (0 < since_cut) & (since_cut < timescale.U32 / 2)
    intervals = _interval_table(pps, left, right, direct, optical, fit, ir_fit,
                                valid & selection, nominal_hz)
    gate_table, gate_stats = _gates(intervals, gates, nominal_hz)
    width_summary = {}
    for level in ("high", "low"):
        nominal = intervals[f"{level}_nominal_us"]
        width_summary[level] = {
            "ticks": _stats(intervals[f"{level}_ticks"]),
            **{method: {
                "duration_us": _stats(intervals[f"{level}_{method}_us"]),
                "change_from_nominal_counter_ns": _stats((intervals[f"{level}_{method}_us"] - nominal) * 1000),
            } for method in ("nominal", "local_pps", "production")},
        }
    comparison, window_table, phase_table = None, pd.DataFrame(), pd.DataFrame()
    if windows:
        comparison, window_table, phase_table = _compare(
            pps, scale, left, right, direct, optical, selection, nominal_hz, window_seconds, windows, gates,
        )
    summary = {
        "timescale": {
            **scale.metadata,
            "module": "pendulum_analysis/pps/timescale.py",
            "source_sha256": hashlib.sha256(Path(timescale.__file__).read_bytes()).hexdigest(),
        },
        "intervals": len(intervals),
        "candidate_paired_intervals": len(left),
        "selected_before_alignment": int(selection.sum()),
        "excluded_by_calibration_support": int((selection & ~valid).sum()),
        "continuity_segments": int(intervals.segment.nunique()),
        "first_pps_seq_start": int(intervals.pps_seq_start.iloc[0]) if len(intervals) else None,
        "last_pps_seq_end": int(intervals.pps_seq_end.iloc[-1]) if len(intervals) else None,
        "warmup_seconds": warmup_seconds,
        "after_seq": int(after_seq) if after_seq is not None else None,
        "channels": {
            ch: {f"{label}_residual_{unit}": _stats(intervals[f"{ch}_{column}_residual_{unit}"])
                 for label, column in (("nominal", "nominal"), ("production", "corrected"))
                 for unit in ("ns", "cycles")}
            for ch in CHANNELS
        },
        "corrected_ir_minus_direct_residual_ns": _stats(
            intervals.ir_corrected_residual_ns - intervals.direct_corrected_residual_ns),
        "pulse_widths": width_summary,
        "gate_statistics": gate_stats,
        "window_comparison": comparison,
        "limitations": [
            "The centered offline fit uses future observations and the same direct PPS pulses scored here.",
            "Observed holdover rows are excluded from fit support. Absolute UTC labels are "
            "separate from PPS duration calibration.",
            "Both paths share the same GNSS PPS source and Nano counter, so these residuals "
            "do not establish absolute timing accuracy or causal tracking accuracy.",
            "One second is not imposed on any individual measured interval. Disjoint gates "
            "sum complete consecutive supported intervals within each continuity segment.",
            "RMS includes bias. Sample standard deviation measures scatter around the mean.",
            "Pulse widths describe measured edge separations. The local PPS conversion "
            "normalizes by one observed direct interval and is separate from production correction.",
            "Allan averaging time and centered fit width describe different operations.",
        ],
    }
    return {
        "summary": summary,
        "tables": {
            "interval_residuals": intervals,
            "gate_residuals": gate_table,
            "gate_statistics": pd.DataFrame(gate_stats),
            "window_comparison": window_table,
            "held_out_phase_predictions": phase_table,
        },
    }
