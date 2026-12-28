"""Shared capture-service diagnostic plots over caller-selected evidence.

The input columns are channel, x (TCB0 edge timestamp), l (latency16),
and c (local cap16). The caller selects the evidence cohort before rendering.
"""
from html import escape
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.cm import ScalarMappable
from matplotlib.colors import LogNorm
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator
import numpy as np
import pandas as pd

from .report_assets import png_data_uri


# Match the historical PPS report palette.
BLUE = "#245a78"
RED = "#bb4f32"
INK = "#172b3d"
MUTED = "#526573"
GUIDE = "#526573"
IR_CHANNELS = (
    ("IR tick", "TCB1", 4),
    ("IR tock", "TCB1", 4),
)
PPS_CHANNELS = (("PPS trace", "TCB2", 0),)
CHANNELS = (*IR_CHANNELS, *PPS_CHANNELS)
WRAP_LEFT, WRAP_RIGHT = -150, 180
MINIMUM_RUN_LENGTH = 5
LOCAL_PHASE_BINS = 256
CAPTURE_COUNTER_PERIOD = 65536
EDGE_COUNTER_PERIOD = 2 ** 32
CHANNEL_VIEWS = {"pps": PPS_CHANNELS, "ir": IR_CHANNELS, "comparison": CHANNELS}
PLOT_STYLE = {"figure.facecolor": "white", "axes.facecolor": "white",
              "font.family": "DejaVu Sans", "axes.labelsize": 11}

# Fixed dimensions in inches preserve the panel and annotation sizes across figures.
FIGURE_WIDTH = 12
BOTTOM_MARGIN = .74
TOP_MARGIN = 1.16
PANEL_HEIGHT = 2.025
PANEL_GAP = .465
LEFT_MARGIN = .214
PHASE_RIGHT_MARGIN = .900


def _save_figure(fig, root, name, caption, embedded):
    relative = Path("plots") / f"{name}.png"
    path = root / relative
    try:
        fig.savefig(path, dpi=155)
    finally:
        plt.close(fig)
    source = png_data_uri(path) if embedded else relative.as_posix()
    return (
        f'<figure><img src="{source}" alt="{escape(caption, quote=True)}">'
        f"<figcaption>{escape(caption)}</figcaption></figure>"
    )


def _capture_records(traces, channel_specs, phase_column, *, require_latency=True):
    """Validate the counters used by a view before signed phase arithmetic."""
    channels = [channel for channel, _, _ in channel_specs]
    phase_period = EDGE_COUNTER_PERIOD if phase_column == "x" else CAPTURE_COUNTER_PERIOD
    coordinates = {phase_column: phase_period}
    if require_latency:
        coordinates["l"] = CAPTURE_COUNTER_PERIOD
    records = traces.reindex(columns=["channel", *coordinates])
    records = records.loc[records.channel.isin(channels)].copy()
    input_counts = records.channel.value_counts()
    valid = np.ones(len(records), dtype=bool)
    for column, period in coordinates.items():
        source = records[column]
        if source.dtype.kind not in "iuf":
            source = source.map(lambda value: value if isinstance(
                value, (str, int, float, np.integer, np.floating)
            ) and not isinstance(value, (bool, np.bool_)) else np.nan)
        numeric = pd.to_numeric(source, errors="coerce")
        values = numeric.to_numpy(dtype=np.float64, na_value=np.nan)
        valid &= (values >= 0) & (values < period) & (values == np.floor(values))
        records[column] = values
    records = records.loc[valid].astype({column: "int64" for column in coordinates})
    return records, input_counts


def _channel_name(channel):
    return "PPS ISR" if channel == "PPS trace" else channel


def _display_number(value):
    if value is None or pd.isna(value):
        return "Unavailable"
    if isinstance(value, (np.floating, float)):
        return f"{value:,.6g}"
    if isinstance(value, (np.integer, int)):
        return f"{value:,}"
    return str(value)


def _html_table(rows, css_class="table-scroll"):
    if not rows:
        return "<p>No capture records are available.</p>"
    table = pd.DataFrame(rows).to_html(index=False, border=0, escape=True)
    return f'<div class="{css_class}">{table}</div>'


def capture_statistics_rows(rows):
    """Format the same capture latency columns for HTML and Markdown."""
    return [{
        "Capture path": _channel_name(row["channel"]),
        "Captures": _display_number(row["records"]),
        "Median latency (cycles)": _display_number(row["median_cycles"]),
        "Median latency (µs)": _display_number(row["median_us"]),
        "99th percentile (cycles)": _display_number(row["p99_cycles"]),
        "Maximum (cycles)": _display_number(row["max_cycles"]),
        "Spikes ≥160 cycles": _display_number(row["firmware_spikes_ge160"]),
    } for row in rows]


def phase_coverage_rows(rows):
    """Present local capture-counter coverage with circular gaps."""
    return [{
        "Capture path": _channel_name(row["channel"]),
        "Captures with cap16": _display_number(row["records"]),
        "Captures with cap16 and latency": _display_number(row["phase_latency_records"]),
        "Distinct cap16 values": _display_number(row.get("unique_cap16", row.get("distinct_cap16"))),
        "Occupied 256-cycle bins": f"{row['occupied_phase_bins']} / {LOCAL_PHASE_BINS}",
        "Largest unvisited circular gap (cycles)": _display_number(row["largest_unvisited_phase_gap"]),
    } for row in rows]


def phase_coverage_table(rows):
    return _html_table(phase_coverage_rows(rows), "table-scroll phase-summary")


def _csv_links(files):
    links = " · ".join(f'<a href="{name}">{label}</a>' for name, label in files)
    return f"<p>{links}</p>"


def _export_coordinates(frames, path):
    pd.concat(frames, ignore_index=True).to_csv(
        path, index=False, compression={"method": "gzip", "mtime": 0},
    )


def _axes(left_title, right_title, rows, *, phase=False, row_subtitles=None):
    row_count = len(rows)
    height = BOTTOM_MARGIN + TOP_MARGIN + row_count * PANEL_HEIGHT + (row_count - 1) * PANEL_GAP
    column_count = 1 if right_title is None else 2
    fig, axes = plt.subplots(row_count, column_count, squeeze=False, sharex="col", sharey="col",
                             figsize=(FIGURE_WIDTH, height))
    fig.subplots_adjust(
        left=LEFT_MARGIN, right=PHASE_RIGHT_MARGIN if phase else .977,
        bottom=BOTTOM_MARGIN / height, top=1 - TOP_MARGIN / height,
        hspace=PANEL_GAP / PANEL_HEIGHT, wspace=.30 if phase else .26,
    )
    for axis in axes.flat:
        axis.spines[["top", "right"]].set_visible(False)
        for spine in axis.spines.values():
            spine.set(color="#a5b6bf", linewidth=.7)
        axis.set_axisbelow(True)
        axis.grid(False)
        axis.grid(axis="y", color="#dce5e8", linewidth=.65, alpha=.8)
        axis.tick_params(axis="both", labelsize=10, colors=MUTED, length=3, width=.65)
        axis.xaxis.label.set_color(INK)
        axis.yaxis.label.set_color(INK)
    for axis, title in zip(axes[0], (left_title, right_title)):
        axis.set_title(title, loc="left", fontsize=15, fontweight="bold", color=INK, pad=13)
    if row_subtitles is None:
        row_subtitles = [f"{row['near_wrap_records']:,} near wrap" for row in rows]
    for axis, row, subtitle in zip(axes[:, 0], rows, row_subtitles):
        position = axis.get_position()
        y = (position.y0 + position.y1) / 2
        channel = _channel_name(row["channel"])
        fig.text(.023, y + .285 / height, f"{channel} · {row['timer']}",
                 fontsize=11.5, fontweight="bold", color=INK)
        fig.text(.023, y - .24 / height,
                 f"{row['records']:,} captures\n{subtitle}",
                 fontsize=10.5, color=MUTED, linespacing=1.4)
    return fig, axes


def _column_ylabels(axes, left, right):
    for column, label in zip(axes.T, (left, right)):
        axis = column[len(column) // 2]
        axis.set_ylabel(label)
        if len(column) % 2 == 0:
            center = (column[0].get_position().y1 + column[-1].get_position().y0) / 2
            bounds = axis.get_position()
            axis.yaxis.label.set_y((center - bounds.y0) / bounds.height)


def _empty(axis, message):
    axis.text(.5, .50, message, transform=axis.transAxes, ha="center", va="center",
              color=MUTED, fontsize=11, linespacing=1.45,
              bbox=dict(facecolor="white", edgecolor="none", alpha=.96, pad=4))


def _minima_runs(counts):
    minima = counts.groupby("phase", sort=True)["l"].min()
    phases = minima.index.to_numpy()
    breaks = np.flatnonzero(np.diff(phases) != 1) + 1
    runs = np.split(np.arange(len(minima)), breaks)
    return [(phases[run], minima.to_numpy()[run]) for run in runs
            if len(run) >= MINIMUM_RUN_LENGTH]


def _plot_histograms(histograms, rows, root, prefix, low, high, max_latency, ceiling, embedded):
    subtitles = [f"{row['near_wrap_records']:,} near wrap\n{row['shoulder_records']:,} in shoulder" for row in rows]
    fig, axes = _axes("Full latency distribution", "Away-from-wrap shoulder", rows, row_subtitles=subtitles)
    maximum_count = 1
    shoulder_maximum = 1
    xmin = min((int(counts.index.min()) for counts in histograms if len(counts)), default=0)
    wide_tail = max_latency > 3 * ceiling
    for (histogram, shoulder), counts, row in zip(axes, histograms, rows):
        if counts.empty:
            _empty(histogram, "No retained captures")
            _empty(shoulder, "No retained captures")
            continue
        away, near = counts["away_from_wrap_captures"], counts["near_wrap_captures"]
        histogram.bar(counts.index[away.gt(0)], away[away.gt(0)], width=.86, color=BLUE)
        histogram.bar(counts.index[near.gt(0)], near[near.gt(0)], bottom=away[near.gt(0)],
                      width=.86, color=RED)
        if wide_tail:
            # Single-cycle bars can be subpixel in the compressed tail.
            far_tail = counts.index > ceiling
            for values, tops, color in ((away, away, BLUE), (near, away + near, RED)):
                visible = far_tail & values.gt(0)
                histogram.scatter(counts.index[visible], tops[visible], s=8, color=color,
                                  linewidths=0, zorder=3)
        maximum_count = max(maximum_count, int((away + near).max()))
        shoulder_count = away.loc[row["shoulder_low_cycles"]:row["shoulder_high_cycles"]]
        shoulder_count = shoulder_count[shoulder_count.gt(0)]
        if shoulder_count.empty:
            _empty(shoulder, "No away-from-wrap captures\nin this channel’s shoulder")
        else:
            shoulder.bar(shoulder_count.index, shoulder_count, width=.86, color=BLUE)
            shoulder_maximum = max(shoulder_maximum, int(shoulder_count.max()))
    histogram_axis, shoulder_axis = axes[-1]
    histogram_axis.set(yscale="log", ylim=(.72, maximum_count * 1.38),
                       xlabel="Capture-service latency (cycles)")
    shoulder_axis.set(xlim=(low - .7, high + .7), ylim=(0, shoulder_maximum * 1.12),
                      xlabel="Capture-service latency (cycles)")
    shoulder_axis.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    shoulder_axis.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=7))
    if wide_tail:
        histogram_axis.set_xscale("symlog", linthresh=ceiling, linscale=1)
    else:
        histogram_axis.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=8))
    span = max(10, max_latency - xmin)
    left, right = max(0, xmin - 3), max_latency + max(3, span * .04)
    histogram_axis.set_xlim(left, right)
    ticks = histogram_axis.get_xticks()
    scale = histogram_axis.xaxis.get_transform()
    left_scaled, right_scaled = scale.transform([left, right])
    # Leave room for the boundary label on both linear and symlog axes.
    label_gap = .10 * (right_scaled - left_scaled)
    ticks = [left, *ticks[(scale.transform(ticks) >= left_scaled + label_gap) & (ticks <= right)]]
    histogram_axis.set_xticks(ticks, labels=[f"{tick:,.0f}" for tick in ticks])
    _column_ylabels(axes, "Captures per cycle (log scale)", "Captures per cycle")
    fig.legend(
        handles=[Patch(facecolor=BLUE, label="Away from TCB0 wrap"),
                 Patch(facecolor=RED, label="Near TCB0 wrap (−150 through +180 cycles)")],
        loc="upper left", bbox_to_anchor=(LEFT_MARGIN - .007, 1 - .18 / fig.get_figheight()),
        ncol=2, frameon=False, fontsize=11,
    )
    caption = (
        "Stacked one-cycle bins include every retained capture. Each away-from-wrap shoulder starts "
        "five cycles above that channel’s most common away-from-wrap latency and extends up to "
        "95 cycles beyond that cutoff. The shoulder panels share both axes."
        if any(row["records"] for row in rows)
        else "No retained captures were available for this comparison."
    )
    if wide_tail:
        caption += (
            f" Above {ceiling:,} cycles, the full histogram uses logarithmic spacing "
            "and dots mark the tops of the narrow bars."
        )
    return _save_figure(fig, root, f"{prefix}_latency", caption, embedded), wide_tail


def _limits(minima, maxima):
    low, high = min(minima), max(maxima)
    pad = max(3, (high - low) * .065)
    return low - pad, high + pad


def _density_colorbar(fig, axes, norm, max_count):
    top = axes[0, 1].get_position().y1
    bottom = axes[-1, 1].get_position().y0
    height = max(PANEL_HEIGHT / fig.get_figheight(), (top - bottom) * .63)
    bar_axis = fig.add_axes([.919, (top + bottom - height) / 2, .015, height])
    # Skip a decade label if it would overlap the exact maximum label.
    log_maximum = np.log10(max_count)
    decades = [10**power for power in range(1, len(str(max_count))) if power < .87 * log_maximum]
    ticks = [1, *decades, max_count]
    bar = fig.colorbar(ScalarMappable(norm=norm, cmap="viridis"), cax=bar_axis, ticks=ticks,
                       format="%d")
    bar.minorticks_off()
    bar.ax.tick_params(labelsize=10, width=.65, colors=MUTED)
    bar.outline.set_linewidth(.65)
    bar.outline.set_edgecolor("#a5b6bf")
    bar.set_label("Captures at exact coordinate", color=INK, labelpad=10)


def _plot_wrap(point_counts, rows, root, prefix, ceiling, embedded):
    fig, axes = _axes("ISR latency near wrap", "Derived counter-sample time", rows, phase=True)
    max_count = max((int(counts.captures.max()) for counts in point_counts if len(counts)), default=0)
    norm = LogNorm(vmin=1, vmax=max(2, max_count))
    has_minima = False
    latency_low, latency_high, sample_low, sample_high = [], [], [0], [0]
    for axes_row, counts, row in zip(axes, point_counts, rows):
        minima = _minima_runs(counts)
        has_minima |= bool(minima)
        for axis in axes_row:
            axis.axvline(0, color="#83929b", linewidth=.85, zorder=1)
        axes_row[1].axhline(0, color="#83929b", linewidth=.85, zorder=1)
        if counts.empty:
            message = ("No captures in the near-wrap phase window" if row["near_wrap_records"] == 0
                       else "All near-wrap captures exceed the latency ceiling")
            for axis in axes_row:
                _empty(axis, message)
            continue
        delay = row["sample_filter_adjustment_cycles"]
        sample_time = counts.sample_time_cycles
        latency_low.append(int(counts.l.min()))
        latency_high.append(int(counts.l.max()))
        sample_low.append(int(sample_time.min()))
        sample_high.append(int(sample_time.max()))
        for axis, y in zip(axes_row, (counts.l, sample_time)):
            # Fill colour represents multiplicity at each exact integer coordinate.
            axis.scatter(counts.phase, y, c=counts.captures, cmap="viridis", norm=norm,
                         s=20, linewidths=0, zorder=3)
        for phase, latency in minima:
            axes_row[0].plot(phase, latency, "--", color=GUIDE, linewidth=.9, zorder=2)
            axes_row[1].plot(phase, phase + latency + delay, "--", color=GUIDE,
                             linewidth=.9, zorder=2)

    for axis in axes[-1]:
        # Margins keep points on the inclusive phase boundaries visible.
        axis.set(xlim=(WRAP_LEFT - 3, WRAP_RIGHT + 3),
                 xticks=[-150, -100, -50, 0, 50, 100, 150, 180])
        axis.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    fig.supxlabel("Corrected edge phase relative to TCB0 wrap (cycles)",
                  x=(LEFT_MARGIN + PHASE_RIGHT_MARGIN) / 2, y=.294 / fig.get_figheight(),
                  fontsize=11, color=INK)
    axes[-1, 0].set_ylim(_limits(latency_low, latency_high) if latency_low else (0, ceiling))
    axes[-1, 1].set_ylim(_limits(sample_low, sample_high) if latency_low else (WRAP_LEFT, WRAP_RIGHT))
    _column_ylabels(axes, "Capture-service latency (cycles)",
                    "Time relative to wrap (cycles)")
    legend = []
    if has_minima:
        legend.append(Line2D([], [], color=GUIDE, linewidth=.9, linestyle="--",
                             label="Observed minima on consecutive edge phases"))
    if max_count == 1:
        legend.append(Line2D([], [], color=plt.get_cmap("viridis")(0.), marker="o",
                             linestyle="none", label="1 capture at each exact coordinate"))
    if legend:
        fig.legend(handles=legend, loc="upper left",
                   bbox_to_anchor=(LEFT_MARGIN - .007, 1 - .18 / fig.get_figheight()),
                   ncol=len(legend), frameon=False, fontsize=11)
    if max_count > 1:
        _density_colorbar(fig, axes, norm, max_count)
    adjustments = {row["sample_filter_adjustment_cycles"] for row in rows}
    if adjustments == {0}:
        sample_formula = "edge phase + latency16"
    elif 0 in adjustments:
        sample_formula = "edge phase + latency16 + 4 cycles for IR, and edge phase + latency16 for PPS"
    else:
        sample_formula = "edge phase + latency16 + the 4-cycle IR input-filter correction"
    caption = (
        "Near wrap includes corrected TCB0 edge phases −150 through +180 cycles. "
        f"Both panels apply the same {ceiling:,}-cycle latency ceiling. "
        f"Sample time is derived from {sample_formula}, using the firmware timestamp reconstruction. "
        "Both panels show the same captures. TCB0 supplies the phase reference. "
        "Dashed lines, where present, connect "
        f"observed minima over runs of at least {MINIMUM_RUN_LENGTH} consecutive integer phases."
    )
    return _save_figure(fig, root, f"{prefix}_wrap_phase", caption, embedded), max_count


def make_comparison_plots(traces: pd.DataFrame, root: Path, *, embedded: bool = True) -> dict:
    """Render the IR and PPS figures and return their HTML and scope metadata."""
    return _make_plots(traces, root, CHANNELS, "capture", embedded)


def make_ir_oscillator_plots(traces: pd.DataFrame, root: Path, *, embedded: bool = True) -> dict:
    """Render IR tick and tock figures with a common TCB0 edge-phase reference."""
    return _make_plots(traces, root, IR_CHANNELS, "ir_oscillator", embedded)


def make_pps_oscillator_plots(traces: pd.DataFrame, root: Path, *, embedded: bool = True) -> dict:
    """Render the PPS trace figures with TCB0 edge phase and a TCB2 capture."""
    return _make_plots(traces, root, PPS_CHANNELS, "pps_oscillator", embedded)


def _make_plots(traces, root, channel_specs, prefix, embedded):
    root = Path(root)
    (root / "plots").mkdir(parents=True, exist_ok=True)
    counts_file = f"{prefix}_plot_counts.csv"
    histogram_file = f"{prefix}_histogram.csv"
    coordinates_file = f"{prefix}_wrap_coordinates.csv.gz"
    records, input_counts = _capture_records(traces, channel_specs, "x")
    half_period = CAPTURE_COUNTER_PERIOD // 2
    records["phase"] = (records.x + half_period) % CAPTURE_COUNTER_PERIOD - half_period
    records["near_wrap"] = records.phase.between(WRAP_LEFT, WRAP_RIGHT)
    baseline = int(records.l.mode().iloc[0]) if len(records) else None
    ceiling = max(250, (baseline or 0) + 100)
    max_latency = int(records.l.max()) if len(records) else 0

    rows, histograms, point_counts, wrap_coordinates = [], [], [], []
    for channel, timer, delay in channel_specs:
        frame = records.loc[records.channel.eq(channel)]
        near = frame.loc[frame.near_wrap]
        away = frame.loc[~frame.near_wrap, "l"]
        shoulder_baseline = int(away.mode().iloc[0]) if len(away) else None
        low = shoulder_baseline + 5 if shoulder_baseline is not None else None
        high = max(low, min(int(away.max()), low + 95)) if low is not None else None
        histogram = frame.groupby(["l", "near_wrap"]).size().unstack(fill_value=0)
        histogram = histogram.reindex(columns=[False, True], fill_value=0).rename(columns={
            False: "away_from_wrap_captures", True: "near_wrap_captures",
        })
        histogram.columns.name = None
        histogram.insert(0, "channel", channel)
        histograms.append(histogram)

        counts = near.groupby(["phase", "l"]).size().reset_index(name="captures")
        counts.insert(0, "channel", channel)
        counts["sample_time_cycles"] = counts.phase + counts.l + delay
        counts["within_plot_latency_ceiling"] = counts.l.le(ceiling)
        wrap_coordinates.append(counts)
        plotted_counts = counts.loc[counts.within_plot_latency_ceiling]
        point_counts.append(plotted_counts)
        input_records = int(input_counts.get(channel, 0))
        plotted = int(plotted_counts.captures.sum())
        rows.append({
            "channel": channel,
            "timer": timer,
            "input_records": input_records,
            "invalid_coordinate_records": input_records - len(frame),
            "records": len(frame),
            "full_histogram_records": len(frame),
            "away_wrap_records": len(away),
            "near_wrap_records": len(near),
            "shoulder_records": int(away.between(low, high).sum()) if low is not None else 0,
            "away_below_shoulder": int(away.lt(low).sum()) if low is not None else 0,
            "away_above_shoulder": int(away.gt(high).sum()) if high is not None else 0,
            "near_wrap_plotted": plotted,
            "near_wrap_above_latency_ceiling": len(near) - plotted,
            "wrap_distinct_phases": int(plotted_counts.phase.nunique()),
            "wrap_exact_coordinates": len(plotted_counts),
            "wrap_max_exact_coordinate_captures": int(plotted_counts.captures.max()) if plotted else 0,
            "wrap_minimum_runs": len(_minima_runs(plotted_counts)),
            "wrap_first_phase_cycles": WRAP_LEFT,
            "wrap_last_phase_cycles": WRAP_RIGHT,
            "shoulder_baseline_cycles": shoulder_baseline,
            "shoulder_low_cycles": low,
            "shoulder_high_cycles": high,
            "wrap_latency_ceiling_cycles": ceiling,
            "sample_filter_adjustment_cycles": delay,
        })

    shoulder_rows = [row for row in rows if row["shoulder_baseline_cycles"] is not None]
    low = min((row["shoulder_low_cycles"] for row in shoulder_rows), default=5)
    high = max((row["shoulder_high_cycles"] for row in shoulder_rows), default=5)
    with plt.rc_context(PLOT_STYLE):
        histogram, wide_tail = _plot_histograms(
            histograms, rows, root, prefix, low, high, max_latency, ceiling, embedded,
        )
        wrap, max_count = _plot_wrap(point_counts, rows, root, prefix, ceiling, embedded)
    pd.DataFrame(rows).to_csv(root / counts_file, index=False)
    pd.concat(histograms).to_csv(root / histogram_file, index_label="latency_cycles")
    _export_coordinates([
        counts.rename(columns={"phase": "edge_phase_cycles", "l": "latency_cycles"})
        for counts in wrap_coordinates
    ], root / coordinates_file)
    html_rows = [{
        "Channel": _channel_name(row["channel"]),
        "Full histogram": f"{row['full_histogram_records']:,}",
        "Shoulder range (cycles)": (f"{row['shoulder_low_cycles']:,}–{row['shoulder_high_cycles']:,}"
                                    if row["shoulder_baseline_cycles"] is not None else "Unavailable"),
        "Shoulder shown": f"{row['shoulder_records']:,}",
        "Away below shoulder": f"{row['away_below_shoulder']:,}",
        "Away above shoulder": f"{row['away_above_shoulder']:,}",
        "Near-wrap shown": f"{row['near_wrap_plotted']:,}",
        "Near-wrap above ceiling": f"{row['near_wrap_above_latency_ceiling']:,}",
        "Distinct wrap phases shown": f"{row['wrap_distinct_phases']:,}",
        "Invalid coordinates": f"{row['invalid_coordinate_records']:,}",
    } for row in rows]
    exports = [
        (counts_file, "Plot counts and exclusions CSV"),
        (histogram_file, "Full latency histogram CSV"),
        (coordinates_file, "Near-wrap coordinate counts CSV (gzip)"),
    ]
    return {
        "figures": [histogram, wrap],
        "figure_names": [f"{prefix}_latency", f"{prefix}_wrap_phase"],
        "population_rows": html_rows,
        "exports": exports,
        "metadata": {
            "baseline_mode_cycles": baseline,
            "shoulder_cycles": [low, high],
            "near_wrap_phase_cycles": [WRAP_LEFT, WRAP_RIGHT],
            "wrap_latency_ceiling_cycles": ceiling,
            "shared_max_exact_coordinate_captures": max_count,
            "minimum_consecutive_wrap_phases_for_guide": MINIMUM_RUN_LENGTH,
            "full_histogram_logarithmic_tail": wide_tail,
            "counts_csv": counts_file,
            "histogram_csv": histogram_file,
            "wrap_coordinates_csv": coordinates_file,
            "channels": rows,
        },
        "exclusion_table": _html_table(html_rows) + _csv_links(exports),
    }


def make_capture_phase_plots(
    traces: pd.DataFrame, root: Path, channels: str, *, embedded: bool = True,
    phase_traces: Optional[pd.DataFrame] = None,
) -> dict:
    """Render local cap16 coverage and latency for the selected capture paths.

    Supply the full cap16 coverage population as phase_traces when it includes
    captures without valid latency. The eligible pairs in traces must also
    belong to that population. Without phase_traces, both panels use the pairs.
    """
    if channels not in CHANNEL_VIEWS:
        raise ValueError(f"Unknown capture-phase view {channels!r}. Choose pps, ir, or comparison.")
    channel_specs = CHANNEL_VIEWS[channels]
    root = Path(root)
    counts_file = f"{channels}_local_phase_counts.csv"
    bins_file = f"{channels}_local_phase_bins.csv"
    coordinates_file = f"{channels}_local_phase_coordinates.csv.gz"
    records, input_counts = _capture_records(traces, channel_specs, "c")
    coverage_records, coverage_input_counts = (records, input_counts)
    if phase_traces is not None:
        coverage_records, coverage_input_counts = _capture_records(
            phase_traces, channel_specs, "c", require_latency=False,
        )
    rows, phase_counts, point_counts, phase_guides, bin_tables = [], [], [], [], []
    bin_width = CAPTURE_COUNTER_PERIOD // LOCAL_PHASE_BINS
    bins = np.arange(LOCAL_PHASE_BINS)
    centers = bins * bin_width + (bin_width - 1) / 2
    for channel, timer, _ in channel_specs:
        frame = records.loc[records.channel.eq(channel), ["c", "l"]]
        coverage_phase = coverage_records.loc[coverage_records.channel.eq(channel), "c"]
        phase_bins = frame.c.to_numpy() // bin_width
        latency_coverage = np.bincount(phase_bins, minlength=LOCAL_PHASE_BINS)
        coverage = latency_coverage
        if phase_traces is not None:
            per_phase_coverage = np.bincount(coverage_phase.to_numpy(), minlength=CAPTURE_COUNTER_PERIOD)
            per_phase_pairs = np.bincount(frame.c.to_numpy(), minlength=CAPTURE_COUNTER_PERIOD)
            if np.any(per_phase_pairs > per_phase_coverage):
                raise ValueError(f"Phase and latency pairs exceed cap16 coverage for {channel}.")
            coverage = per_phase_coverage.reshape(LOCAL_PHASE_BINS, bin_width).sum(axis=1)
        counts = frame.groupby(["c", "l"]).size().reset_index(name="captures")
        counts.insert(0, "channel", channel)
        guides = frame.groupby(phase_bins)["l"].agg(["median", "max"]).reindex(bins)
        distinct = coverage_phase.unique()
        distinct.sort()
        largest_gap = (int(np.diff(np.r_[distinct, distinct[0] + CAPTURE_COUNTER_PERIOD]).max() - 1)
                       if len(distinct) else CAPTURE_COUNTER_PERIOD)
        input_records = int(input_counts.get(channel, 0))
        coverage_input_records = int(coverage_input_counts.get(channel, 0))
        rows.append({
            "channel": channel,
            "timer": timer,
            "input_records": input_records,
            "invalid_coordinate_records": input_records - len(frame),
            "records": len(coverage_phase),
            "phase_coverage_input_records": coverage_input_records,
            "phase_coverage_invalid_records": coverage_input_records - len(coverage_phase),
            "phase_latency_records": len(frame),
            "phase_only_records": len(coverage_phase) - len(frame),
            "distinct_cap16": len(distinct),
            "occupied_phase_bins": int(np.count_nonzero(coverage)),
            "largest_unvisited_phase_gap": largest_gap,
            "exact_coordinates": len(counts),
            "max_exact_coordinate_captures": int(counts.captures.max()) if len(counts) else 0,
            "binned_median_points": int(guides["median"].count()),
            "binned_maximum_points": int(guides["max"].count()),
        })
        phase_counts.append(coverage)
        point_counts.append(counts)
        phase_guides.append(guides)
        bin_tables.append(pd.DataFrame({
            "channel": channel,
            "bin": bins,
            "cap16_first": bins * bin_width,
            "cap16_last": (bins + 1) * bin_width - 1,
            "captures": coverage,
            "latency_captures": latency_coverage,
            "median_latency_cycles": guides["median"].astype("Float64"),
            "maximum_latency_cycles": guides["max"].astype("Int64"),
        }))

    max_count = max((int(counts.captures.max()) for counts in point_counts if len(counts)), default=0)
    max_latency = max((int(counts.l.max()) for counts in point_counts if len(counts)), default=0)
    linear_limit = 250
    wide_tail = max_latency > 3 * linear_limit
    subtitles = []
    for row in rows:
        subtitle = f"{row['occupied_phase_bins']:,} / {LOCAL_PHASE_BINS} bins"
        if row["phase_only_records"]:
            subtitle += f"\n{row['phase_latency_records']:,} with latency"
        subtitles.append(subtitle)
    (root / "plots").mkdir(parents=True, exist_ok=True)
    with plt.rc_context(PLOT_STYLE):
        fig, axes = _axes("Local capture-phase coverage", "Latency versus local phase", rows,
                         phase=True, row_subtitles=subtitles)
        norm = LogNorm(vmin=1, vmax=max(2, max_count))
        guide_styles = {
            "median": {"color": INK, "linestyle": "-", "label": "Bin median latency"},
            "max": {"color": "#83929b", "linestyle": "--", "label": "Bin maximum latency"},
        }
        line_style = {"linewidth": .8, "marker": ".", "markersize": 1.8}
        for (coverage_axis, latency_axis), coverage, counts, guides in zip(
            axes, phase_counts, point_counts, phase_guides,
        ):
            if coverage.any():
                coverage_axis.bar(bins * bin_width + bin_width / 2, coverage, width=bin_width, color=MUTED)
            else:
                _empty(coverage_axis, "No retained captures")
            if counts.empty:
                message = "No valid phase and latency pairs" if coverage.any() else "No retained captures"
                _empty(latency_axis, message)
                continue
            counts = counts.sort_values("captures", kind="stable")
            latency_axis.scatter(counts.c, counts.l, c=counts.captures, cmap="viridis",
                                 norm=norm, s=5, linewidths=0, zorder=3)
            for statistic, style in guide_styles.items():
                latency_axis.plot(centers, guides[statistic], **style, **line_style, zorder=4)
        for axis in axes[-1]:
            axis.set(xlim=(0, CAPTURE_COUNTER_PERIOD), xticks=[0, 16384, 32768, 49152, 65536])
            axis.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        if wide_tail:
            for axis in axes[:, 1]:
                axis.set_yscale("symlog", linthresh=linear_limit, linscale=1)
            # Keep ticks readable in the linear region as well as the compressed tail.
            ticks = [0, 100, 200, *(10**power for power in range(3, len(str(max_latency))))]
            axes[-1, 1].set_yticks(ticks, [f"{tick:,}" for tick in ticks])
        axes[-1, 0].set_ylim(bottom=0)
        axes[-1, 1].set_ylim(0, max(10, max_latency * 1.15))
        _column_ylabels(axes, "Captures per bin", "Capture-service latency (cycles)")
        fig.supxlabel("Local cap16 (cycles)", x=(LEFT_MARGIN + PHASE_RIGHT_MARGIN) / 2,
                      y=.294 / fig.get_figheight(),
                      fontsize=11, color=INK)
        if max_count:
            fig.legend(handles=[Line2D([], [], **style, **line_style) for style in guide_styles.values()],
                       loc="upper left",
                       bbox_to_anchor=(LEFT_MARGIN - .007, 1 - .18 / fig.get_figheight()),
                       ncol=2, frameon=False, fontsize=11)
        if max_count > 1:
            _density_colorbar(fig, axes, norm, max_count)
        caption = (
            f"Coverage counts captures in {bin_width}-cycle bins over the full 16-bit counter period. "
            "Each dot represents an exact local cap16 and latency16 coordinate. "
            "Read phase within each capture timer independently."
        )
        if max_count > 1:
            caption += " Colour shows the number of captures at each coordinate."
        if any(row["phase_only_records"] for row in rows):
            caption += (
                " Coverage includes every valid cap16 in the selected population. "
                "Dots and guides use captures with both valid cap16 and valid latency."
            )
        caption += " Lines trace the observed median and maximum latency where valid pairs are available."
        if wide_tail:
            caption += f" Above {linear_limit:,} cycles, the latency axis uses logarithmic spacing."
        figure = _save_figure(fig, root, f"{channels}_local_phase", caption, embedded)
    pd.DataFrame(rows).to_csv(root / counts_file, index=False)
    pd.concat(bin_tables, ignore_index=True).to_csv(root / bins_file, index=False)
    _export_coordinates([
        counts.rename(columns={"c": "cap16", "l": "latency_cycles"}) for counts in point_counts
    ], root / coordinates_file)
    exports = [
        (counts_file, "Local phase population CSV"),
        (bins_file, "Local phase coverage and guides CSV"),
        (coordinates_file, "Local phase coordinate counts CSV (gzip)"),
    ]
    return {
        "figures": [figure],
        "figure_names": [f"{channels}_local_phase"],
        "figure": figure,
        "exports": exports,
        "support_links": _csv_links(exports),
        "metadata": {
            "phase_bin_width_cycles": bin_width,
            "phase_bins": LOCAL_PHASE_BINS,
            "max_exact_coordinate_captures": max_count,
            "latency_logarithmic_tail": wide_tail,
            "counts_csv": counts_file,
            "bins_csv": bins_file,
            "coordinates_csv": coordinates_file,
            "channels": rows,
        },
    }
