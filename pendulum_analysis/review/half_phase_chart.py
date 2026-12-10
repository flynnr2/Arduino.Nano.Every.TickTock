"""Mechanical swing position change with observed spread after verified alignment."""
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from .chart_views import chart_switcher


def reference_history_chart(halves, baseline, directory):
    """Show within-session changes hidden by a single reference-window median."""
    import matplotlib.dates as dates
    from matplotlib import pyplot as plt
    from datetime import timezone

    reference = halves.loc[halves.reference, ['part', 'epoch', 'run', 'setting', 'utc', 'phase', 'error']].copy()
    if reference.empty:
        return None
    reference['change'] = reference.error - reference.phase.map(baseline)
    reference['bucket'] = np.floor(reference.utc / 10800) * 10800
    series_keys = ['part', 'epoch', 'run', 'setting']
    buckets = reference.groupby([*series_keys, 'bucket', 'phase']).agg(
        median_us=('change', 'median'), utc=('utc', 'median'), n=('change', 'count')).reset_index()
    image = directory / 'reference_half_phase_history.png'
    fig, ax = plt.subplots(figsize=(10, 3.8), layout='constrained')
    ax.axhline(0, color='#96a6a8', lw=.8)
    handles = {}
    for key, rows in buckets.groupby(series_keys):
        for parity, name, colour, style in ((0, 'Aligned tick', '#1b6e7a', '-'),
                                            (1, 'Aligned tock', '#aa4f21', '--')):
            side = rows.loc[rows.phase.mod(2).eq(parity)]
            ax.scatter(pd.to_datetime(side.utc, unit='s', utc=True), side.median_us,
                       color=colour, alpha=.24, s=6, linewidths=0)
            trace = side.groupby('bucket').agg(utc=('utc', 'median'), value=('median_us', 'median'),
                                               phases=('phase', 'size'))
            trace = trace.loc[trace.phases.eq(15)]
            for _, segment in trace.groupby(trace.index.to_series().diff().ne(10800).cumsum()):
                line, = ax.plot(pd.to_datetime(segment.utc, unit='s', utc=True), segment.value,
                                marker='.', ms=3, ls=style, color=colour, lw=1.8)
                handles[name] = line
    starts = reference.groupby('part').utc.min().sort_values()
    for pid, utc in starts.iloc[1:].items():
        when = pd.to_datetime(utc, unit='s', utc=True)
        ax.axvline(when, color='#5e6472', ls=':', lw=1.1)
        ax.annotate(f'Recording {int(pid.split("-")[-1])}', xy=(when, .97), xycoords=('data', 'axes fraction'),
                    xytext=(4,0), textcoords='offset points', va='top', fontsize=8)
    if handles:
        ax.legend(handles.values(), handles.keys(), loc='upper left', frameon=False, ncol=2)
    ticks = dates.AutoDateLocator(minticks=4, maxticks=9)
    ax.xaxis.set_major_locator(ticks)
    ax.xaxis.set_major_formatter(dates.ConciseDateFormatter(ticks, tz=timezone.utc))
    ax.set(title='Swing duration through the reference window', xlabel='Source receipt time (GMT)',
           ylabel='Change from phase reference (µs)')
    ax.spines[['right', 'top']].set_visible(False)
    ax.grid(axis='y', alpha=.18)
    fig.savefig(image, dpi=135)
    plt.close(fig)
    return image


def _validate_phases(halves):
    if not halves.phase.between(0, 29).all() or not (halves.phase == halves.phase.astype(int)).all():
        raise ValueError("Mechanical swing position must be an integer from 0 to 29")


def _render_phase_points(points, path, value, ylabel, *, zero=False, limits=None):
    """Render parity-separated traces, preserving absent phases as gaps."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.lines import Line2D

    fig, ax = plt.subplots(figsize=(10, 4), layout="constrained")
    handles = []
    for direction, parity, colour, linestyle in (("tick", 0, "#147b92", "-"),
                                                 ("tock", 1, "#bd6730", "--")):
        rows = points.loc[points.phase.mod(2).eq(parity)]
        if rows.empty:
            continue
        y = rows["median_" + value].to_numpy(dtype=float)
        bottom = y - rows["p25_" + value].to_numpy(dtype=float)
        top = rows["p75_" + value].to_numpy(dtype=float) - y
        ax.errorbar(rows.phase.to_numpy(dtype=float), y, yerr=np.vstack((bottom, top)),
                    fmt="o", ms=4, elinewidth=.9, capsize=1.8, capthick=.8,
                    color=colour, zorder=3)
        phases = np.arange(parity, 30, 2)
        medians = rows.set_index("phase")["median_" + value].reindex(phases).to_numpy(dtype=float)
        ax.plot(phases, medians, linestyle=linestyle, color=colour,
                linewidth=1.35, alpha=.9, zorder=2)
        handles.append(Line2D([], [], color=colour, marker="o", markersize=4,
                              linestyle=linestyle, label="Aligned " + direction))
    if zero:
        ax.axhline(0, color="#71818a", linewidth=.8, zorder=1)
    ax.set(xlim=(-.65, 29.65), xticks=np.arange(0, 30, 2),
           xlabel="Mechanical swing position from inferred impulse", ylabel=ylabel)
    if limits is not None:
        ax.set_ylim(*limits)
    ax.grid(axis="y", alpha=.17)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(handles=handles, ncol=2, frameon=False, loc="upper right")
    fig.savefig(path, dpi=145)
    plt.close(fig)


def phase_changes(halves, scope):
    """Subtract the frozen phase reference from every individual verified half."""
    required = {"part", "phase", "error", "reference"}
    if required.difference(halves.columns):
        raise ValueError("Swing position source is missing required columns")
    _validate_phases(halves)
    if not np.isfinite(halves.error).all():
        raise ValueError("Non-finite half-period error")
    baseline = halves.loc[halves.reference].groupby("phase").error.median()
    selected = halves if scope == "all" else halves.loc[halves.part.eq(scope)]
    selected = selected.copy()
    selected["change_us"] = selected.error - selected.phase.map(baseline)
    selected = selected.dropna(subset=["change_us"])
    if selected.empty:
        return pd.DataFrame()
    grouped = selected.groupby("phase").change_us
    result = grouped.agg(count="size", median_us="median")
    result["p25_us"] = grouped.quantile(.25)
    result["p75_us"] = grouped.quantile(.75)
    result = result.reset_index()
    result["reference_median_us"] = result.phase.map(baseline)
    result["aligned_direction"] = np.where(result.phase.mod(2).eq(0), "tick", "tock")
    return result


def half_phase_chart(halves, out, scope):
    """Write a scoped PNG/CSV and return figure HTML for the mechanical section.

    ``halves`` contains individual calibrated errors at verified mechanical
    positions, including boolean membership in the common fixed reference.
    Original acquisition tick/tock ownership is intentionally irrelevant here:
    the mechanical phase has already aligned the cycle across recordings.
    """
    if Path(scope).name != scope:
        raise ValueError("Invalid chart scope")
    points = phase_changes(halves, scope)
    if points.empty:
        return "<p>No verified mechanical swing positions have a matching fixed reference.</p>"

    relative = Path("assets/charts") / scope
    (Path(out) / relative).mkdir(parents=True, exist_ok=True)
    chart = relative / "mechanical_half_phase_change.png"
    export = relative / "mechanical_half_phase_change.csv"
    points[["phase", "aligned_direction", "count", "median_us", "p25_us",
            "p75_us", "reference_median_us"]].to_csv(Path(out) / export, index=False)

    _render_phase_points(points, Path(out) / chart, "us",
                         "Median half-period change vs reference (µs)", zero=True)

    return (f'<figure><img loading="lazy" src="{escape(chart.as_posix(), quote=True)}" '
            'alt="Median half-period change from the fixed reference at each aligned mechanical '
            'swing position, with observed interquartile whiskers">'
            '<figcaption>Each position pools its individual verified halves; dots are medians and '
            'whiskers show the observed 25th–75th percentile in microseconds. Zero is the fixed '
            'reference median at that phase. Even phases (0, 2, …) are aligned tick, shown solid; '
            'odd phases (1, 3, …) are aligned tock, shown dashed. Phase 0 marks the inferred '
            'impulse signature. These are cycle labels, not permanent physical directions; '
            'missing positions break the trace. '
            f'<a href="{escape(export.as_posix(), quote=True)}">Chart values (CSV)</a>.'
            '</figcaption></figure>')


def motion_phase_summary(halves, scope, metric):
    """Summarize absolute motion from individual verified, calibrated passages.

    ``side`` preserves acquisition provenance but does not assign chart direction:
    even aligned phases are tick and odd aligned phases are tock. Missing metric
    values do not contribute to that metric's count or quantiles.
    """
    if metric not in {"speed_mm_s", "amplitude_deg"}:
        raise ValueError("Unknown motion metric")
    if {"part", "phase", "side", "speed_mm_s", "amplitude_deg"}.difference(halves.columns):
        raise ValueError("Motion source is missing required columns")
    _validate_phases(halves)
    selected = halves if scope == "all" else halves.loc[halves.part.eq(scope)]
    selected = selected.dropna(subset=[metric])
    if not np.isfinite(selected[metric]).all():
        raise ValueError("Non-finite motion value")
    grouped = selected.groupby("phase")[metric]
    result = grouped.agg(count="size", **{"median_" + metric: "median"})
    result["p25_" + metric] = grouped.quantile(.25)
    result["p75_" + metric] = grouped.quantile(.75)
    result = result.reset_index()
    result.insert(1, "aligned_direction", np.where(result.phase.mod(2).eq(0), "tick", "tock"))
    return result


def motion_phase_charts(halves, out, scope, complete=None):
    """Save motion figures and select a metric and passage population for review."""
    if not scope or Path(scope).name != scope or scope in {".", ".."}:
        raise ValueError("Invalid chart scope")
    relative = Path("assets/charts") / scope
    (Path(out) / relative).mkdir(parents=True, exist_ok=True)
    if complete is not None:
        (Path(out) / relative / "motion_diagnostics").mkdir(exist_ok=True)
    panels = []
    metrics = (("speed_mm_s", "velocity_mm_s", "speed", "Passage speed", "mm/s"),
               ("amplitude_deg", "amplitude_deg", "amplitude", "Estimated semi-amplitude", "degrees"))
    for metric, complete_metric, suffix, title, unit in metrics:
        aligned = motion_phase_summary(halves, scope, metric) if not halves.empty else pd.DataFrame()
        populations = [("aligned", aligned)]
        if complete is not None:
            cycles = (complete.loc[complete.metric.eq(complete_metric)].rename(columns={
                stat: f"{stat}_{metric}" for stat in ("median", "p25", "p75")})
                if not complete.empty else complete)
            populations.append(("cycles", cycles))
        limits = None
        if all(not points.empty for _, points in populations) and complete is not None:
            low = min(points[f"p25_{metric}"].min() for _, points in populations)
            high = max(points[f"p75_{metric}"].max() for _, points in populations)
            pad = max((high - low) * .07, 1e-6)
            limits = (low - pad, high + pad)
        for population, points in populations:
            key = f"{population}:{suffix}"
            if points.empty:
                panels.append((key, f"<p>No supported {title.lower()} for this population in this view.</p>"))
                continue
            chart = relative / f"mechanical_half_phase_{suffix}.png"
            export = chart.with_suffix(".csv")
            if population == "cycles":
                chart = relative / "motion_diagnostics" / f"complete_cycle_{suffix}.png"
                export = chart.with_name("optical_profile.csv.gz")
            else:
                points.to_csv(Path(out) / export, index=False)
            _render_phase_points(points, Path(out) / chart, metric, f"{title} ({unit})", limits=limits)
            panels.append((key,
                f'<figure><img loading="lazy" src="{escape(chart.as_posix(), quote=True)}" '
                f'alt="{title} by aligned mechanical swing position, with median dots and interquartile whiskers">'
                f'<figcaption>{title} in absolute {unit}. {int(points["count"].sum()):,} passages. '
                'Dots show medians and whiskers show the middle 50%. Even phases are aligned tick (solid) '
                'and odd phases are aligned tock (dashed). '
                f'<a href="{escape(export.as_posix(), quote=True)}">Chart values and counts (CSV)</a>.'
                '</figcaption></figure>'))
    if complete is None:
        return "".join(panel for _, panel in panels)
    return chart_switcher([
        ("Population", [("aligned", "All aligned passages"), ("cycles", "Complete-cycle passages")]),
        ("Measurement", [(suffix, title) for _, _, suffix, title, _ in metrics]),
    ], panels)
