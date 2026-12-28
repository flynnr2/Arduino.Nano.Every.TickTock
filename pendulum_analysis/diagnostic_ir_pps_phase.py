"""Render IR arrival phase relative to the preceding PPS for eligible captures."""

from datetime import timezone
from pathlib import Path

from .diagnostic_plots import INK, MUTED, PLOT_STYLE, _empty, _save_figure

import matplotlib.dates as mdates
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


SIDES = (("IR tick", "#1c697f", "o"), ("IR tock", "#ad4e2e", "D"))
GRID = "#dfe8ed"
PALE = "#f2f6f8"
BIN_WIDTH_MS = 50
OVERFLOW_START_MS = 1_000
RECEIPT_GAP_SECONDS = 10
MIN_CENTRAL_CAPTURES = 200
OVERFLOW_MARKER = "#813655"


def _style_axes(axis):
    axis.spines[["top", "right"]].set_visible(False)
    axis.spines[["left", "bottom"]].set(color=GRID, linewidth=.8)
    axis.set_axisbelow(True)
    axis.tick_params(colors=MUTED, labelsize=9, length=3)
    axis.yaxis.label.set_color(INK)
    axis.xaxis.label.set_color(INK)


def _plot_timeline(axis, eligible, timeline_basis="Host receipt UTC"):
    receipt = eligible.get("timeline_epoch", eligible.get("receipt_epoch")).to_numpy(dtype=float, na_value=np.nan)
    utc = pd.to_datetime(receipt, unit="s", errors="coerce", utc=True)
    phase_ms = eligible.preceding_pps_elapsed_us.to_numpy(dtype=float) / 1_000
    timeline = eligible[["channel", "clock_run", "analysis_spike"]].assign(utc=utc, phase_ms=phase_ms)
    receipt_step = timeline.utc.diff().dt.total_seconds()
    # A gap of this size far exceeds the normal cadence of the two optical streams.
    clock_break = timeline.clock_run.ne(timeline.clock_run.shift())
    regular_receipt = receipt_step.between(0, RECEIPT_GAP_SECONDS)
    timeline["receipt_segment"] = (clock_break | ~regular_receipt).cumsum()
    timeline = timeline.loc[timeline.utc.notna()]
    if timeline.empty:
        axis.set(xticks=[], yticks=[])
        _empty(axis, f"{timeline_basis} is unavailable for these captures")
        return 0, "", ""

    # Keep extended waits visible without letting them set a within-second scale.
    overflow = timeline.phase_ms.ge(OVERFLOW_START_MS)
    ordinary = timeline.loc[~overflow, "phase_ms"]
    scale = "Full observed range"
    scale_note = ""
    use_subsecond_scale = not ordinary.empty
    if use_subsecond_scale:
        if len(ordinary) >= MIN_CENTRAL_CAPTURES:
            low, high = ordinary.quantile([.005, .995])
            scale = "Central 99% of sub-second captures"
        else:
            low, high = ordinary.min(), ordinary.max()
            scale = "Full sub-second range"
        pad = max((high - low) * .045, 1)
        bottom, top = max(0, low - pad), high + pad
        axis.set_ylim(bottom, top)
        timeline["off_scale"] = np.select([timeline.phase_ms.lt(low), timeline.phase_ms.gt(high)],
                                          [-1, 1], default=0)
        below = int(timeline.off_scale.lt(0).sum())
        above = int(timeline.off_scale.gt(0).sum())
        if below or above:
            scale += f"  ·  Off-scale triangles: {below:,} below, {above:,} above"
            scale_note = (
                f"The timeline scale uses {low:,.1f}–{high:,.1f} ms before padding. "
                f"Triangles show {below:,} captures below and {above:,} above at their recorded times."
            )
        if overflow.any():
            long_waits = timeline.loc[overflow]
            maximum = long_waits.phase_ms.max() / 1_000
            scale += f"  ·  {len(long_waits):,} ≥1 s (max {maximum:.2f} s)"
            scale_note += (
                f" Purple triangles denote {len(long_waits):,} captures at least one second after the "
                f"preceding recorded PPS. The longest wait was {maximum:.2f} seconds."
            )

    legend = []
    for channel, color, marker in SIDES:
        side = timeline.loc[timeline.channel.eq(channel)].copy()
        # Split before taking the median so a minute straddling a wrap or step
        # cannot average across the discontinuity.
        phase_wrap = side.phase_ms.diff().abs().gt(OVERFLOW_START_MS / 2)
        side_gap = side.utc.diff().dt.total_seconds().gt(RECEIPT_GAP_SECONDS)
        receipt_break = side.receipt_segment.ne(side.receipt_segment.shift())
        side["segment"] = (receipt_break | side_gap | phase_wrap).cumsum()
        side["minute"] = side.utc.dt.floor("min")
        medians = side.groupby(["segment", "minute"], sort=False, as_index=False).agg(
            utc=("utc", "median"), phase_ms=("phase_ms", "median"),
        )
        breaks = np.flatnonzero(np.diff(medians.segment.to_numpy())) + 1
        minutes = mdates.date2num(medians.utc)
        phases = medians.phase_ms.to_numpy()
        if use_subsecond_scale:
            phases = np.where(medians.phase_ms.between(low, high), phases, np.nan)
        axis.plot(np.insert(minutes, breaks, np.nan), np.insert(phases, breaks, np.nan),
                  color=color, alpha=.34, lw=1.15, zorder=2)
        isolated = ~medians.segment.duplicated(keep=False)
        axis.scatter(minutes[isolated], phases[isolated], s=7, color=color, alpha=.34, zorder=2)
        visible = side.loc[side.off_scale.eq(0)] if use_subsecond_scale else side
        flagged = visible.loc[visible.analysis_spike]
        axis.scatter(flagged.utc, flagged.phase_ms, s=16, marker=marker, facecolors="none",
                     edgecolors=color, linewidths=.65, alpha=.8, zorder=3)
        if use_subsecond_scale:
            for sign, triangle, edge in ((-1, "v", (bottom + low) / 2), (1, "^", high + pad / 2)):
                tail = side.loc[side.off_scale.eq(sign) & side.phase_ms.lt(OVERFLOW_START_MS)]
                _edge_markers(axis, tail, edge, triangle, color)
        legend.append(Line2D([], [], marker=marker, linestyle="none", markerfacecolor="none",
                             markeredgecolor=color, markersize=5, label=channel))
    if use_subsecond_scale and overflow.any():
        _edge_markers(axis, timeline.loc[overflow], high + pad / 2, "^", OVERFLOW_MARKER)

    # Include all dated captures in the UTC extent, including incomplete minutes.
    start, stop = timeline.utc.min(), timeline.utc.max()
    span = stop - start
    padding = max(pd.Timedelta(seconds=1), span * .005)
    axis.set(xlim=(start - padding, stop + padding), ylabel="Time after preceding PPS (ms)")
    locator = mdates.AutoDateLocator(tz=timezone.utc, minticks=4, maxticks=8)
    formatter = mdates.ConciseDateFormatter(locator, tz=timezone.utc)
    if pd.Timedelta(hours=2) <= span < pd.Timedelta(days=7):
        formatter = mdates.DateFormatter("%d %b %H:%M", tz=timezone.utc)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(formatter)
    axis.yaxis.set_major_locator(MaxNLocator(5))
    axis.grid(axis="y", color=GRID, linewidth=.75)
    axis.legend(handles=legend, loc="lower right", bbox_to_anchor=(1, 1), borderaxespad=0,
                frameon=False, ncols=2, fontsize=9)
    return len(timeline), scale, scale_note.strip()


def _edge_markers(axis, captures, edge, marker, color):
    if captures.empty:
        return
    unflagged = captures.loc[~captures.analysis_spike]
    flagged = captures.loc[captures.analysis_spike]
    axis.scatter(unflagged.utc, np.full(len(unflagged), edge), marker=marker, s=14,
                 facecolors=color, edgecolors="none", alpha=.55, clip_on=False, zorder=4)
    axis.scatter(flagged.utc, np.full(len(flagged), edge), marker=marker, s=22,
                 facecolors="none", edgecolors=color, linewidths=.85, clip_on=False, zorder=5)


def _plot_rate_and_counts(rate, counts, bins):
    exposure = bins.groupby("bin_start_ms").captures.sum()
    last_occupied = int(exposure.loc[exposure.gt(0)].index.max())
    stop = min(OVERFLOW_START_MS, max(150, last_occupied + BIN_WIDTH_MS))
    if last_occupied < OVERFLOW_START_MS:
        stop = min(stop, OVERFLOW_START_MS - BIN_WIDTH_MS)
    starts = np.arange(0, stop + 1, BIN_WIDTH_MS)
    centers = starts + BIN_WIDTH_MS / 2
    right = stop + BIN_WIDTH_MS

    for row, (channel, color, marker) in enumerate(SIDES):
        side = bins.loc[bins.channel.eq(channel)].set_index("bin_start_ms").loc[starts]
        positions = centers + (-10.5 if row == 0 else 10.5)
        positive = side.captures.gt(0) & side.analysis_flags.gt(0)
        zero = side.captures.gt(0) & side.analysis_flags.eq(0)
        rate.bar(positions[positive], side.loc[positive, "flags_per_1000"], width=17.5,
                 color=color, zorder=3)
        rate.scatter(positions[zero], np.zeros(int(zero.sum())), marker=marker,
                     s=20, color=color, zorder=4)
        for center, population in zip(centers, side.captures):
            counts.text(center, row, f"{population:,}" if population else "—",
                        ha="center", va="center", fontsize=8.2 if len(starts) > 16 else 9,
                        color=color if population else MUTED)

    for left in starts[exposure.loc[starts].eq(0)]:
        rate.axvspan(left, left + BIN_WIDTH_MS, color=PALE, zorder=0)
    for boundary in np.append(starts, right):
        rate.axvline(boundary, color=GRID, linewidth=.6, zorder=1)
        counts.axvline(boundary, color=GRID, linewidth=.6, zorder=1)

    maximum = bins.flags_per_1000.max()
    upper = 1.08 * maximum if maximum > 0 else 1
    rate.set(xlim=(0, right), ylim=(-.06 * upper, upper), ylabel="Flags per 1,000 captures")
    rate.yaxis.set_major_locator(MaxNLocator(5, prune="lower"))
    rate.grid(axis="y", color=GRID, linewidth=.75)
    rate.axhline(0, color=GRID, lw=.8, zorder=2)
    rate.tick_params(axis="x", labelbottom=False, length=0)

    ticks = np.append(starts, right)
    labels = [str(value) for value in ticks]
    if stop == OVERFLOW_START_MS:
        ticks = np.append(starts[:-1], centers[-1])
        labels = [str(value) for value in starts[:-1]] + [f"≥{OVERFLOW_START_MS}"]
    counts.set_xticks(ticks, labels)
    counts.set(ylim=(1.5, -.5), xlabel="Time after preceding PPS (ms)")
    counts.set_yticks([0, 1], [side[0] for side in SIDES])
    counts.tick_params(axis="y", length=0, pad=7)


def plot_ir_pps_phase(eligible, bins, root, *, embedded, timeline_basis="Host receipt UTC"):
    """Save the UTC timeline and exposure-adjusted phase rates as one figure."""
    root = Path(root)
    (root / "plots").mkdir(parents=True, exist_ok=True)
    with plt.rc_context(PLOT_STYLE):
        fig = plt.figure(figsize=(12.4, 7.15))
        timeline = fig.add_axes([.12, .532, .85, .234])
        rate = fig.add_axes([.12, .188, .85, .215])
        counts = fig.add_axes([.12, .078, .85, .066], sharex=rate)
        for axis in (timeline, rate, counts):
            _style_axes(axis)

        fig.text(.12, .949, "Separation between IR and PPS arrivals", size=19, weight="bold", color=INK)
        flags = int(eligible.analysis_spike.sum())
        fig.text(.12, .906, f"{len(eligible):,} bracketed IR captures away from TCB0 wrap  ·  {flags:,} flags",
                 size=10.5, color=MUTED)
        fig.text(.12, .853, f"IR arrival phase over time · {timeline_basis}", size=13, weight="bold", color=INK)
        fig.text(.12, .820, "Faint lines show one-minute medians. Outlined markers show latency flags.",
                 size=9.5, color=MUTED)
        fig.text(.12, .463, "Flag rate by PPS phase", size=13, weight="bold", color=INK)
        fig.text(.12, .429, "Bars show rates in 50 ms bins. Baseline markers indicate captures with zero flags.",
                 size=9.5, color=MUTED)
        fig.text(.12, .156, "Captures per bin  ·  — no exposure", size=9.5, color=MUTED)

        dated, scale, scale_note = _plot_timeline(timeline, eligible, timeline_basis)
        if scale:
            fig.text(.12, .786, scale, size=9.5, color=MUTED)
        _plot_rate_and_counts(rate, counts, bins)
        caption = (
            f"Time from the preceding PPS to each eligible IR capture. The timeline uses {timeline_basis}. "
            "Minute medians are drawn separately within each continuous run. "
            "The lower panel shows flags per 1,000 captures and the capture count in each phase bin. "
            "The exact pair CSV retains every capture at its original value."
        )
        if scale_note:
            caption += " " + scale_note
        if dated < len(eligible):
            caption += f" Timeline timestamps are available for {dated:,} of {len(eligible):,} eligible captures."
        return _save_figure(fig, root, "ir_pps_phase", caption, embedded)
