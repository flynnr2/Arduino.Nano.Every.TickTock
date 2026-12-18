"""Same-cohort IR and PPS edge proximity observed on the shared TCB0 counter."""
from bisect import bisect_right
from collections import Counter
from math import isfinite
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
import numpy as np
import pandas as pd

from .diagnostic_evidence import SPIKE_CYCLES
from .diagnostic_ir_pps_phase import plot_ir_pps_phase
from .diagnostic_plots import (
    BLUE, RED, INK, MUTED, LEFT_MARGIN, PLOT_STYLE, CHANNELS, CAPTURE_COUNTER_PERIOD,
    EDGE_COUNTER_PERIOD, WRAP_LEFT, WRAP_RIGHT, _axes, _channel_name, _column_ylabels,
    _csv_links, _empty, _html_table, _save_figure,
)

CLOSE_US = 100
CLOSE_BIN_EDGES_US = (-100, -50, -20, -10, -5, 0, 5, 10, 20, 50, 100)
IR_PPS_BIN_STARTS_MS = np.arange(0, 1001, 50)
ANALYSIS_THRESHOLD_AWAY_CYCLES = 90
ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES = 150
HALF_EDGE_PERIOD = EDGE_COUNTER_PERIOD // 2
CHANNEL_INFO = {name: (timer, delay) for name, timer, delay in CHANNELS}
WINDOW_ISSUES = {
    "reported_trace_drops", "nonzero_initial_drop_counter", "drop_counter_reset_or_reorder",
    "unexpected_summary_interval", "invalid_or_out_of_window_rows",
}
PAIR_FIELDS = (
    "record", "cohort", "source_row", "channel", "sequence", "edge_timestamp32", "latency_cycles",
    "clock_run", "trigger_cycles", "sample_cycles", "edge_phase_cycles", "trigger_phase_cycles",
    "sample_phase_cycles", "sample_window_crosses_tcb0_wrap", "target_tcb0_wrap_flag",
    "coverage", "other_before_source_row", "other_after_source_row", "other_record",
    "other_source_row", "other_channel", "other_sequence", "other_trigger_cycles",
    "other_sample_cycles", "other_latency_cycles", "other_tcb0_wrap_flag",
    "delta_other_minus_target_cycles", "delta_other_minus_target_us", "tcb0_wrap_flag",
    "close_exposure", "observed_presample_windows_intersect", "spike_ge160",
    "analysis_threshold_cycles", "analysis_spike",
    "receipt_epoch", "preceding_pps_elapsed_cycles", "preceding_pps_elapsed_us",
)


def _integer_field(value, upper):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer, float, np.floating)):
        return None
    if not 0 <= value < upper or value != int(value):
        return None
    return int(value)


def _phase(cycles):
    half = CAPTURE_COUNTER_PERIOD // 2
    return (cycles + half) % CAPTURE_COUNTER_PERIOD - half


def _trace_runs(traces, hz):
    """Unwrap reconstructed sample order, then backdate to hardware trigger time."""
    rows = []
    grouped = {}
    for index, source in enumerate(traces.to_dict("records"), start=1):
        cohort = source.get("cohort", "selected")
        source_row = _integer_field(source.get("source_row", index), 2 ** 63)
        row = dict(record=index, cohort=cohort, source_row=source_row,
                   channel=source.get("channel"), source=source.get("source"),
                   receipt_epoch=source.get("receipt_epoch"))
        rows.append(row)
        grouped.setdefault(cohort, []).append((source, row))

    runs = []
    for cohort, group in grouped.items():
        previous = None
        by_timer = {}
        for source, row in group:
            channel = row["channel"]
            edge = _integer_field(source.get("x"), EDGE_COUNTER_PERIOD)
            l = _integer_field(source.get("l"), CAPTURE_COUNTER_PERIOD)
            sequence = _integer_field(source.get("s"), EDGE_COUNTER_PERIOD)
            m = _integer_field(source.get("m"), EDGE_COUNTER_PERIOD)
            counter_ok = source.get("counter_consistent", True)
            mode = source.get("mode", "every_event")
            row.update(edge_timestamp32=edge, latency_cycles=l, sequence=sequence)
            if (pd.isna(cohort) or channel not in CHANNEL_INFO or None in (edge, l, sequence, m)
                    or not isinstance(mode, str) or mode != "every_event"
                    or not isinstance(counter_ok, (bool, np.bool_)) or not counter_ok):
                row["coverage"] = "invalid_trace"
                previous = None
                by_timer.clear()
                continue

            timer, filter_cycles = CHANNEL_INFO[channel]
            raw_sample = (edge + filter_cycles + l) % EDGE_COUNTER_PERIOD
            new_run = previous is None
            if previous is not None:
                sample_step = (raw_sample - previous[0]) % EDGE_COUNTER_PERIOD
                emit_step_ms = (m - previous[1]) % EDGE_COUNTER_PERIOD
                elapsed_ambiguous = emit_step_ms * hz >= HALF_EDGE_PERIOD * 1000
                # m is Nano emission uptime and only bounds ambiguity; it never pairs edges.
                new_run = sample_step >= HALF_EDGE_PERIOD or elapsed_ambiguous
                if timer in by_timer:
                    last_sequence, last_trigger = by_timer[timer]
                    sequence_step = (sequence - last_sequence) % EDGE_COUNTER_PERIOD
                    if sequence_step == 0:
                        row["coverage"] = "duplicate_trace_sequence"
                        previous = None
                        by_timer.clear()
                        continue
                    new_run = (new_run or sequence_step >= HALF_EDGE_PERIOD
                               or previous[2] + sample_step - l <= last_trigger)

            if new_run:
                runs.append([])
                sample = raw_sample
                by_timer.clear()
            else:
                sample = previous[2] + sample_step
            trigger = sample - l
            edge_phase, trigger_phase, sample_phase = (
                _phase(trigger - filter_cycles), _phase(trigger), _phase(sample),
            )
            crosses = trigger // CAPTURE_COUNTER_PERIOD != sample // CAPTURE_COUNTER_PERIOD
            wrap_flag = crosses or any(
                WRAP_LEFT <= phase <= WRAP_RIGHT for phase in (edge_phase, trigger_phase, sample_phase)
            )
            analysis_threshold = (ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES if wrap_flag
                                  else ANALYSIS_THRESHOLD_AWAY_CYCLES)
            row.update(timer=timer, clock_run=len(runs), trigger_cycles=trigger, sample_cycles=sample,
                       edge_phase_cycles=edge_phase, trigger_phase_cycles=trigger_phase,
                       sample_phase_cycles=sample_phase, sample_window_crosses_tcb0_wrap=crosses,
                       target_tcb0_wrap_flag=bool(wrap_flag), spike_ge160=l >= SPIKE_CYCLES,
                       analysis_threshold_cycles=analysis_threshold, analysis_spike=l >= analysis_threshold)
            runs[-1].append(row)
            previous = raw_sample, m, sample
            by_timer[timer] = sequence, trigger
    return rows, runs


def _blocked_summary_intervals(summaries):
    """Identify source-order spans with an observed trace drop or reconciliation issue."""
    if not summaries:
        return {}
    issues = {
        window["source_row"] for window in summaries.get("windows", [])
        if window.get("status") == "mismatch" or WINDOW_ISSUES.intersection(window.get("reasons", []))
    }
    grouped = {}
    previous = {}
    for record in sorted(summaries.get("records", []), key=lambda row: row["source_row"]):
        source, end = record.get("source"), record["source_row"]
        start = previous.get(source, 0)
        if end in issues:
            grouped.setdefault(source, []).append((start, end))
        previous[source] = end
    return grouped


def _covered_by_issue(target, before, after, intervals):
    selected = [target, before, after]
    active = intervals.get(target["source"], [])
    if not active:
        return False
    if any(row["source"] != target["source"] or row["source_row"] is None for row in selected):
        return True
    low = min(row["source_row"] for row in selected)
    high = max(row["source_row"] for row in selected)
    # Windows are ordered, disjoint spans between summary records in the source.
    i = bisect_right(active, (low, float("inf"))) - 1
    return ((i >= 0 and active[i][1] >= low)
            or (i + 1 < len(active) and active[i + 1][0] <= high))


def _match_run(run, hz, intervals):
    streams = {timer: [row for row in run if row["timer"] == timer] for timer in ("TCB1", "TCB2")}
    for timer, targets in streams.items():
        other = streams["TCB2" if timer == "TCB1" else "TCB1"]
        if not other:
            for target in targets:
                target["coverage"] = "no_other_stream_in_run"
            continue
        times = np.array([row["trigger_cycles"] for row in other], dtype=np.int64)
        target_times = [row["trigger_cycles"] for row in targets]
        left = np.searchsorted(times, target_times, side="left") - 1
        right = np.searchsorted(times, target_times, side="right")
        for target, i, j in zip(targets, left, right):
            if i < 0 or j == len(other):
                target["coverage"] = "unbracketed_recording_or_run_edge"
                continue
            before, after = other[i], other[j]
            target.update(other_before_source_row=before["source_row"],
                          other_after_source_row=after["source_row"])
            if (after["sequence"] - before["sequence"]) % EDGE_COUNTER_PERIOD != j - i:
                target["coverage"] = "other_stream_sequence_gap"
                continue
            if _covered_by_issue(target, before, after, intervals):
                target["coverage"] = "affected_trace_summary_window"
                continue
            trigger = target["trigger_cycles"]
            if j - i == 2:
                nearest = other[i + 1]  # Same hardware trigger cycle, with both sides checked.
            else:
                before_distance = trigger - before["trigger_cycles"]
                after_distance = after["trigger_cycles"] - trigger
                if before_distance == after_distance:
                    target["coverage"] = "equidistant_other_edges"
                    continue
                nearest = before if before_distance < after_distance else after
            delta = nearest["trigger_cycles"] - trigger
            delta_us = delta * 1_000_000 / hz
            overlap = max(trigger, nearest["trigger_cycles"]) <= min(
                target["sample_cycles"], nearest["sample_cycles"],
            )
            target.update(
                coverage="matched", other_record=nearest["record"], other_source_row=nearest["source_row"],
                other_channel=nearest["channel"], other_sequence=nearest["sequence"],
                other_trigger_cycles=nearest["trigger_cycles"],
                other_sample_cycles=nearest["sample_cycles"], other_latency_cycles=nearest["latency_cycles"],
                other_tcb0_wrap_flag=nearest["target_tcb0_wrap_flag"],
                delta_other_minus_target_cycles=delta, delta_other_minus_target_us=delta_us,
                tcb0_wrap_flag=target["target_tcb0_wrap_flag"] or nearest["target_tcb0_wrap_flag"],
                close_exposure=abs(delta_us) <= CLOSE_US, observed_presample_windows_intersect=overlap,
            )
            if timer == "TCB1":
                preceding_pps = nearest if delta == 0 else before
                elapsed = trigger - preceding_pps["trigger_cycles"]
                target.update(preceding_pps_elapsed_cycles=elapsed,
                              preceding_pps_elapsed_us=elapsed * 1_000_000 / hz)


def analyze_contention(traces: pd.DataFrame, *, nominal_hz: float = 16_000_000, summaries=None):
    """Return a JSON-safe population summary and one auditable row per input trace.

    Capture records must be in original trace emission order within each cohort.
    Opposite-timer sequence indices certify bracketing continuity independently.
    """
    hz = float(nominal_hz)
    if not isfinite(hz) or hz <= 0:
        raise ValueError("The nominal capture frequency must be positive and finite.")
    rows, runs = _trace_runs(traces, hz)
    intervals = _blocked_summary_intervals(summaries)
    for run in runs:
        _match_run(run, hz, intervals)
    channels = []
    for channel, timer, _ in CHANNELS:
        observed = [row for row in rows if row["channel"] == channel]
        matched = [row for row in observed if row["coverage"] == "matched"]
        away = [row for row in matched if not row["tcb0_wrap_flag"]]
        target_away = [row for row in matched if not row["target_tcb0_wrap_flag"]]
        target_near = [row for row in matched if row["target_tcb0_wrap_flag"]]
        close = [row for row in matched if row["close_exposure"]]
        close_away = [row for row in close if not row["tcb0_wrap_flag"]]
        channels.append(dict(
            channel=channel, timer=timer, records=len(observed), matched=len(matched),
            coverage_counts=dict(Counter(row["coverage"] for row in observed)),
            minimum_absolute_separation_us=min(
                (abs(row["delta_other_minus_target_us"]) for row in matched), default=None,
            ),
            minimum_away_separation_us=min(
                (abs(row["delta_other_minus_target_us"]) for row in away), default=None,
            ),
            matched_away=len(away), matched_wrap_flagged=len(matched) - len(away),
            matched_target_away=len(target_away), matched_target_near_wrap=len(target_near),
            away_from_wrap_analysis_flags=sum(row["analysis_spike"] for row in target_away),
            near_wrap_analysis_flags=sum(row["analysis_spike"] for row in target_near),
            matched_firmware_spikes=sum(row["spike_ge160"] for row in matched),
            close_matched=len(close), close_away=len(close_away),
            close_wrap_flagged=len(close) - len(close_away),
            close_away_spikes=sum(row["spike_ge160"] for row in close_away),
            close_away_presample_intersections=sum(
                row["observed_presample_windows_intersect"] for row in close_away
            ),
        ))
    summary = dict(
        records=len(rows), clock_runs=len(runs), close_window_us=CLOSE_US, nominal_hz=hz,
        spike_threshold_cycles=SPIKE_CYCLES, blocked_summary_windows=sum(map(len, intervals.values())),
        analysis_threshold_away_cycles=ANALYSIS_THRESHOLD_AWAY_CYCLES,
        analysis_threshold_near_wrap_cycles=ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES,
        coverage_counts=dict(Counter(row["coverage"] for row in rows)), channels=channels,
    )
    export = pd.DataFrame(rows, columns=PAIR_FIELDS)
    for column in (
        "record", "source_row", "sequence", "edge_timestamp32", "latency_cycles", "clock_run",
        "trigger_cycles", "sample_cycles", "edge_phase_cycles", "trigger_phase_cycles",
        "sample_phase_cycles", "other_before_source_row", "other_after_source_row", "other_record",
        "other_source_row", "other_sequence", "other_trigger_cycles", "other_sample_cycles",
        "other_latency_cycles", "delta_other_minus_target_cycles", "analysis_threshold_cycles",
        "preceding_pps_elapsed_cycles",
    ):
        export[column] = export[column].astype("Int64")
    export["analysis_spike"] = export["analysis_spike"].astype("boolean")
    for column in ("receipt_epoch", "preceding_pps_elapsed_us"):
        values = pd.to_numeric(export[column], errors="coerce")
        export[column] = values.where(np.isfinite(values)).astype("Float64")
    return summary, export


def _ir_pps_phase_bins(pairs):
    """Bin matched IR latency flags within the target's away-from-wrap population."""
    eligible = pairs.loc[pairs.coverage.eq("matched") & pairs.target_tcb0_wrap_flag.eq(False)
                         & pairs.preceding_pps_elapsed_us.notna()]
    rows = []
    ends = (*IR_PPS_BIN_STARTS_MS[1:], None)
    for channel in ("IR tick", "IR tock"):
        captures = eligible.loc[eligible.channel.eq(channel)]
        offsets = captures.preceding_pps_elapsed_us.to_numpy(dtype=float)
        indices = np.searchsorted(IR_PPS_BIN_STARTS_MS * 1000, offsets, side="right") - 1
        counts = np.bincount(indices, minlength=len(IR_PPS_BIN_STARTS_MS))
        flags = np.bincount(indices[captures.analysis_spike.to_numpy(dtype=bool)],
                            minlength=len(IR_PPS_BIN_STARTS_MS))
        for lo, hi, count, flagged in zip(IR_PPS_BIN_STARTS_MS, ends, counts, flags):
            rows.append(dict(channel=channel, bin_start_ms=lo, bin_end_ms=hi, captures=count,
                             analysis_flags=flagged, flags_per_1000=flagged * 1000 / count if count else None))
    bins = pd.DataFrame(rows).astype({"bin_end_ms": "Int64", "flags_per_1000": "Float64"})
    return eligible, bins


def _close_bins(pairs):
    """Retain empty exposure bins and normalize flags by observed captures."""
    close = pairs.loc[pairs.close_exposure.eq(True)]
    rows = []
    for channel, _, _ in CHANNELS:
        for flagged in (False, True):
            channel_rows = close.loc[close.channel.eq(channel) & close.tcb0_wrap_flag.eq(flagged)]
            offsets = channel_rows.delta_other_minus_target_us.to_numpy(dtype=float)
            bins = np.searchsorted(CLOSE_BIN_EDGES_US, offsets, side="right") - 1
            bins = np.minimum(bins, len(CLOSE_BIN_EDGES_US) - 2)
            spike = channel_rows.spike_ge160.to_numpy(dtype=bool)
            analysis_spike = channel_rows.analysis_spike.to_numpy(dtype=bool)
            for i, (left, right) in enumerate(zip(CLOSE_BIN_EDGES_US, CLOSE_BIN_EDGES_US[1:])):
                in_bin = bins == i
                n = int(np.count_nonzero(in_bin))
                count = int(np.count_nonzero(in_bin & spike))
                analysis_count = int(np.count_nonzero(in_bin & analysis_spike))
                rows.append(dict(channel=channel, tcb0_wrap_flag=flagged,
                                 bin_start_us=left, bin_end_us=right,
                                 bin_end_inclusive=right == CLOSE_US,
                                 captures=n, spikes_ge160=count,
                                 spike_fraction=count / n if n else None,
                                 analysis_flags=analysis_count,
                                 analysis_flag_fraction=analysis_count / n if n else None))
    frame = pd.DataFrame(rows)
    frame["spike_fraction"] = frame.spike_fraction.astype("Float64")
    frame["analysis_flag_fraction"] = frame.analysis_flag_fraction.astype("Float64")
    return frame


def _plot_separation(pairs, summary, root, embedded):
    matched = pairs.loc[pairs.coverage.eq("matched")]
    close = matched.loc[matched.close_exposure.eq(True)]
    subtitles = [f"{row['matched']:,} matched" for row in summary["channels"]]
    populations = (matched, close) if not close.empty else (matched,)
    fig, axes = _axes("Full signed separation", "Close-up around the other capture" if not close.empty else None,
                      summary["channels"], row_subtitles=subtitles)
    for axes_row, row in zip(axes, summary["channels"]):
        for axis, population, scale in zip(axes_row, populations, (.001, 1)):
            subset = population.loc[population.channel.eq(row["channel"])]
            axis.axvline(0, color=MUTED, linewidth=.7, zorder=1)
            axis.axhline(SPIKE_CYCLES, color=MUTED, linewidth=.7, linestyle="--", zorder=1)
            for flagged, colour in ((False, BLUE), (True, RED)):
                points = subset.loc[subset.tcb0_wrap_flag.eq(flagged)]
                axis.scatter(points.delta_other_minus_target_us * scale, points.latency_cycles,
                             color=colour, s=13, linewidths=0, alpha=.6, zorder=2)
            flagged = subset.loc[subset.analysis_spike.eq(True)]
            axis.scatter(flagged.delta_other_minus_target_us * scale, flagged.latency_cycles,
                         facecolors="none", edgecolors=INK, s=34, linewidths=.75, zorder=3)
        if not row["matched"]:
            _empty(axes_row[0], "No bracketed matches")
        if close.empty:
            continue
        if not row["close_matched"]:
            minimum = row["minimum_absolute_separation_us"]
            status = "Nearest matched edge unavailable"
            if minimum is not None:
                status = f"Nearest matched edge: {minimum:,.3f} µs"
            message = (f"No exposure within ±{CLOSE_US} µs in bracketed matches" if row['matched']
                       else "Close exposure unavailable: no bracketed matches")
            _empty(axes_row[1], f"{message}\n{status}")
        elif not row["close_away"]:
            axes_row[1].text(.98, .96, "No exposure clear of the TCB0 wrap flag",
                            ha="right", va="top", color=MUTED, fontsize=9,
                            transform=axes_row[1].transAxes)

    maximum = max(0.1, float(matched.delta_other_minus_target_us.abs().max()) * .001) if len(matched) else .1
    axes[-1, 0].set(xlim=(-maximum * 1.065, maximum * 1.065), xlabel="Other capture minus target (ms)")
    if not close.empty:
        axes[-1, 1].set(xlim=(-CLOSE_US * 1.045, CLOSE_US * 1.045),
                        xticks=[-CLOSE_US, -50, 0, 50, CLOSE_US], xlabel="Other capture minus target (µs)")
    for axis, population in zip(axes[-1], populations):
        tail = int(population.latency_cycles.max()) if len(population) else 0
        if tail > 750:
            axis.set_yscale("symlog", linthresh=250)
        else:
            axis.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        axis.set_ylim(0, max(SPIKE_CYCLES + 20, tail * 1.12))
    _column_ylabels(axes, "Capture-service latency (cycles)", "Capture-service latency (cycles)")
    fig.legend(
        handles=[
            Line2D([], [], marker="o", color=BLUE, linestyle="none", label="Pair away from TCB0 wrap"),
            Line2D([], [], marker="o", color=RED, linestyle="none", label="Pair flagged for TCB0 wrap"),
            Line2D([], [], marker="o", markerfacecolor="none", color=INK, linestyle="none", label="Analysis flag"),
            Line2D([], [], color=MUTED, linewidth=.7, linestyle="--", label=f"Firmware threshold ({SPIKE_CYCLES} cycles)"),
        ],
        loc="upper left", bbox_to_anchor=(LEFT_MARGIN - .007, 1 - .18 / fig.get_figheight()),
        frameon=False, fontsize=10, ncol=4,
    )
    caption = (
        "Each point shows a target capture's latency and the signed time to its nearest bracketed "
        "capture on the other timer. Positive values put the other capture later. TCB1 tick and tock "
        "both seek PPS on TCB2. PPS seeks the nearest of either IR edge on TCB1. "
        "The TCB0 wrap flag applies when either record's corrected edge, hardware trigger or "
        f"counter sample falls within {WRAP_LEFT} through +{WRAP_RIGHT} cycles of wrap, "
        "or its trigger-to-sample window spans an overflow. "
        f"Rings mark target latency at or above {ANALYSIS_THRESHOLD_AWAY_CYCLES} cycles away from wrap "
        f"or {ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES} cycles near wrap. "
        "The IR trigger is four cycles after its corrected edge. The trace records the time to the "
        "counter sample inside the ISR. These plots describe observed proximity and leave ISR duration "
        "and causality unresolved."
    )
    return _save_figure(fig, root, "capture_edge_separation", caption, embedded)


def make_contention_plots(
    traces: pd.DataFrame, root: Path, *, embedded: bool = True,
    nominal_hz: float = 16_000_000, summaries=None, capture_inputs=None,
) -> dict:
    """Render full-range and close-up latency versus separation with exposure exports."""
    summary, pairs = analyze_contention(traces, nominal_hz=nominal_hz, summaries=summaries)
    eligible, phase_bins = _ir_pps_phase_bins(pairs)
    root = Path(root)
    (root / "plots").mkdir(parents=True, exist_ok=True)
    from .diagnostic_ir_pps_history import capture_history

    history = capture_history(pairs, root, inputs=capture_inputs or {},
                              nominal_hz=nominal_hz, embedded=embedded)
    eligible = eligible.assign(timeline_epoch=history.pop("timeline_epoch").reindex(eligible.index))
    timeline_basis = history.pop("timeline_basis")
    with plt.rc_context(PLOT_STYLE):
        figure = _plot_separation(pairs, summary, root, embedded)
        phase_figure = (plot_ir_pps_phase(eligible, phase_bins, root, embedded=embedded,
                                        timeline_basis=timeline_basis) if not eligible.empty else None)
    pairs_file = "capture_edge_separation_pairs.csv"
    bins_file = "capture_edge_separation_close_bins.csv"
    counts_file = "capture_edge_separation_counts.csv"
    phase_bins_file = "ir_pps_phase_bins.csv"
    pairs["delta_other_minus_target_us"] = pairs.delta_other_minus_target_us.astype("Float64")
    pairs.to_csv(root / pairs_file, index=False)
    _close_bins(pairs).to_csv(root / bins_file, index=False)
    phase_bins.to_csv(root / phase_bins_file, index=False)
    counts = pd.DataFrame([{key: value for key, value in row.items() if key != "coverage_counts"}
                           for row in summary["channels"]])
    for column in ("minimum_absolute_separation_us", "minimum_away_separation_us"):
        counts[column] = counts[column].astype("Float64")
    counts.to_csv(root / counts_file, index=False)
    rows = []
    analysis_rows = []
    for row in summary["channels"]:
        n = row["close_away"]
        nearest = row["minimum_absolute_separation_us"]
        absent = ('Unavailable: no bracketed matches' if not row['matched'] else
                  '0; close captures are wrap-flagged' if row['close_wrap_flagged'] else
                  'No exposure in bracketed matches')
        rows.append({
            "Capture path": _channel_name(row["channel"]),
            "Bracketed matches": f"{row['matched']:,} / {row['records']:,}",
            "Nearest matched separation (µs)": f"{nearest:,.6g}" if nearest is not None else "Unavailable",
            f"Away-from-wrap captures within ±{CLOSE_US} µs": f"{n:,}" if n else absent,
            "Close captures flagged for TCB0 wrap": f"{row['close_wrap_flagged']:,}",
            f"Away-from-wrap close captures ≥{SPIKE_CYCLES} cycles": (
                f"{row['close_away_spikes']:,} / {n:,}" if n else absent
            ),
        })
        analysis_rows.append({
            "Capture path": _channel_name(row["channel"]),
            f"Target away from wrap ≥{ANALYSIS_THRESHOLD_AWAY_CYCLES} cycles": (
                f"{row['away_from_wrap_analysis_flags']:,} / {row['matched_target_away']:,}"
                if row["matched_target_away"] else "No matched targets"
            ),
            f"Target near wrap ≥{ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES} cycles": (
                f"{row['near_wrap_analysis_flags']:,} / {row['matched_target_near_wrap']:,}"
                if row["matched_target_near_wrap"] else "No matched targets"
            ),
            f"Firmware spikes ≥{SPIKE_CYCLES} cycles": (
                f"{row['matched_firmware_spikes']:,} / {row['matched']:,}"
                if row["matched"] else "No matched targets"
            ),
        })
    exports = [
        (counts_file, "Capture separation population CSV"),
        (pairs_file, "Exact pair coordinates and coverage CSV"),
        (bins_file, "Close separation exposure, analysis flags and firmware spikes CSV"),
        (phase_bins_file, "IR flag rates and capture counts by PPS phase CSV"),
    ]
    closest = min((row["minimum_absolute_separation_us"] for row in summary["channels"]
                   if row["minimum_absolute_separation_us"] is not None), default=None)
    has_close = any(row["close_matched"] for row in summary["channels"])
    close_note = None
    if closest is None:
        close_note = "No bracketed IR/PPS arrivals were available to assess close-arrival exposure."
    elif not has_close:
        distance = f"{closest / 1000:,.3g} ms" if closest >= 1000 else f"{closest:,.6g} µs"
        close_note = f"No bracketed arrivals within ±{CLOSE_US} µs. Closest match {distance}."
    return {
        "figures": [figure],
        "figure_names": ["capture_edge_separation"],
        "phase_plot": {"figures": [phase_figure], "figure_names": ["ir_pps_phase"]} if phase_figure else None,
        "history_plot": history,
        "close_note": close_note,
        "summary_rows": rows,
        "analysis_rows": analysis_rows,
        "exports": exports,
        "summary": summary,
        "metadata": {
            "pairs_csv": pairs_file, "counts_csv": counts_file, "close_bins_csv": bins_file,
            "close_bin_edges_us": list(CLOSE_BIN_EDGES_US),
            "has_close_arrivals": has_close,
            "phase_bins_csv": phase_bins_file,
            "separation": "opposite_timer_trigger_minus_target_trigger",
            "wrap_flag_phase_window_cycles": [WRAP_LEFT, WRAP_RIGHT],
            "analysis_threshold_away_cycles": ANALYSIS_THRESHOLD_AWAY_CYCLES,
            "analysis_threshold_near_wrap_cycles": ANALYSIS_THRESHOLD_NEAR_WRAP_CYCLES,
            "history": history["metadata"],
        },
        "summary_table": _html_table(rows, "table-scroll capture-summary"),
        "support_links": _csv_links(exports),
    }
