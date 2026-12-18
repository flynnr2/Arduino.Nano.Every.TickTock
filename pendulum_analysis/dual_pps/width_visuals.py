"""Expose integer sensor-width counts before local-PPS normalisation."""
from pathlib import Path
from numbers import Real

from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator
import numpy as np
import pandas as pd


def _numbers(frame, column):
    if column not in frame:
        return pd.Series(np.nan, index=frame.index, dtype=float)
    return pd.to_numeric(frame[column], errors="coerce")


def prepare_width_data(tables, nominal_hz):
    """Return plot populations and observed ratio combinations without mutation.

    Raw populations include every finite integer width count. Normalised
    populations require a finite supplied calibrated width. Pair explanations
    additionally require an unambiguous local PPS denominator; absent or
    duplicated join keys do not invent a denominator.
    """
    if nominal_hz is not None and (isinstance(nominal_hz, bool) or not isinstance(nominal_hz, Real)
                                   or not np.isfinite(nominal_hz) or nominal_hz <= 0):
        raise ValueError("nominal_hz must be finite and positive")
    source = tables.get("core_pulse_widths", pd.DataFrame()).copy()
    elapsed = _numbers(source, "elapsed_seconds")
    denominator = pd.Series(np.nan, index=source.index, dtype=float)
    intervals = tables.get("core_pps_intervals", pd.DataFrame())
    if ("pps_index" in source and {"pps_index", "interval_ticks"} <= set(intervals)
            and not source.pps_index.duplicated().any() and not intervals.pps_index.duplicated().any()):
        mapped = intervals.set_index("pps_index")["interval_ticks"]
        denominator = pd.to_numeric(source.pps_index.map(mapped), errors="coerce")
    denominator = denominator.where(np.isfinite(denominator) & denominator.gt(0)
                                    & denominator.mod(1).eq(0))
    levels, combinations = {}, []
    for level in ("high", "low"):
        counts = _numbers(source, f"{level}_ticks")
        raw_valid = np.isfinite(counts) & counts.ge(0) & counts.mod(1).eq(0)
        raw = pd.DataFrame({"elapsed_seconds": elapsed[raw_valid],
                            "width_counts": counts[raw_valid].astype(np.int64)})
        distribution = raw.width_counts.value_counts().sort_index()
        reference = int(distribution.idxmax()) if not distribution.empty else None
        if reference is not None:
            raw["relative_counts"] = raw.width_counts - reference
        normalized = _numbers(source, f"{level}_calibrated_ns")
        valid = np.isfinite(normalized)
        median = float(normalized[valid].median()) if valid.any() else None
        derived = pd.DataFrame({"elapsed_seconds": elapsed[valid],
                                "relative_ns": normalized[valid] - median if median is not None else []})
        derived["equivalent_nominal_cycles"] = (derived.relative_ns * nominal_hz / 1e9
                                                 if nominal_hz is not None else np.nan)
        levels[level] = dict(raw=raw, distribution=distribution, reference_count=reference,
                             normalized=derived, normalized_median_ns=median)
        explain = valid & raw_valid & denominator.notna()
        pairs = pd.DataFrame({"width_count": counts[explain], "pps_count": denominator[explain],
                              "normalized_ns": normalized[explain]})
        for (width_count, pps_count), group in pairs.groupby(["width_count", "pps_count"], sort=True):
            offset_ns = float(group.normalized_ns.median() - median)
            combinations.append(dict(level=level.upper(), width_count=int(width_count),
                pps_count=int(pps_count), count=len(group),
                share_percent=100 * len(group) / int(valid.sum()),
                relative_nominal_cycles=offset_ns * nominal_hz / 1e9 if nominal_hz is not None else None,
                relative_ns=offset_ns))
    return dict(levels=levels, combinations=pd.DataFrame(combinations))


def _raw_widths(output, levels):
    from .report import _figure, _style
    available = [(level, data) for level, data in levels.items() if not data["raw"].empty]
    if not available:
        return ""
    fig = Figure(figsize=(9.1, 3.3 * len(available)), constrained_layout=True)
    axes = fig.subplots(len(available), 2, squeeze=False, gridspec_kw={"width_ratios": [3.3, 1.5]})
    for (level, data), row in zip(available, axes):
        color = "#176686" if level == "high" else "#15705c"
        raw, counts, reference = data["raw"], data["distribution"], data["reference_count"]
        plot = raw.loc[np.isfinite(raw.elapsed_seconds)]
        row[0].scatter(plot.elapsed_seconds / 3600, plot.relative_counts,
                       s=5, alpha=.22, color=color, edgecolors="none", rasterized=True)
        if plot.empty:
            row[0].text(.5, .5, "Elapsed timing unavailable", transform=row[0].transAxes,
                        ha="center", va="center")
        row[0].set(title=f"{level.upper()}: offset from most frequent width\nReference = {reference:,} cycles",
                   xlabel="Hours from first captured PPS", ylabel="Width − reference\n(cycles)")
        shares = counts / counts.sum() * 100
        row[1].barh(counts.index - reference, shares, height=.55, color=color)
        row[1].set(title=f"{level.upper()}: {len(raw):,} raw widths\n0 = {reference:,} cycles\n(most frequent {level.upper()} count)",
                   xlabel="Share (%)", xlim=(0, 100), xticks=[0, 50, 100])
        for count, n in counts.items():
            share = float(shares.loc[count])
            inside = share > 75
            row[1].text(share - 2 if inside else share + 2, count - reference,
                        f"{n:,}\n{share:.3g}%", va="center", fontsize=8,
                        ha="right" if inside else "left", color="white" if inside else "#172e3b")
        for axis in row:
            axis.yaxis.set_major_locator(MaxNLocator(integer=True))
        lo, hi = counts.index.min() - reference, counts.index.max() - reference
        for axis in row:
            axis.set_ylim(lo - .5, hi + .5)
        row[1].set_ylabel("Width − reference (cycles)")
    _style(axes.flat)
    return _figure(output, "raw-pulse-widths.png", fig,
        "Raw sensor width counts before conversion or local-PPS normalisation. Every finite integer "
        "width is retained in the distribution; timelines show every width with finite elapsed timing. "
        "Scatter points are neither averaged nor displaced. Each level uses its "
        "own most frequent observed integer count as zero. Zero denotes that measured width count, "
        "not zero timing error or agreement between paths. HIGH and LOW have separate references and "
        "need not have equal zero-bar populations: their sum is the quantised rise-to-rise interval. "
        "Distribution labels retain rare counts. "
        "The raw population can include an endpoint without a complete local-PPS-normalised cycle.")


def _normalized_widths(output, levels, nominal_hz):
    from .report import _figure, _style
    available = [(level, data) for level, data in levels.items() if not data["normalized"].empty]
    if not available:
        return ""
    fig = Figure(figsize=(9.1, 2.8 * len(available)), constrained_layout=True)
    axes = np.atleast_1d(fig.subplots(len(available), 1, sharex=True))
    ns_per_cycle = 1e9 / nominal_hz if nominal_hz is not None else None
    for (level, data), axis in zip(available, axes):
        rows = data["normalized"]
        plot = rows.loc[np.isfinite(rows.elapsed_seconds)]
        axis.scatter(plot.elapsed_seconds / 3600,
                     plot.equivalent_nominal_cycles if ns_per_cycle is not None else plot.relative_ns,
                     s=5, alpha=.24, color="#176686" if level == "high" else "#15705c",
                     edgecolors="none", rasterized=True)
        if plot.empty:
            axis.text(.5, .5, "Elapsed timing unavailable", transform=axis.transAxes,
                      ha="center", va="center")
        axis.set(ylabel=f"{level.upper()} − median\n" + ("(equivalent cycles)" if ns_per_cycle is not None else "(ns)"),
                 title=f"{level.upper()}: local-PPS-normalised width · {len(rows):,} complete cycles")
        if ns_per_cycle is not None:
            right = axis.secondary_yaxis("right", functions=(lambda value: value * ns_per_cycle,
                                                            lambda value: value / ns_per_cycle))
            right.set_ylabel("Relative width (ns)")
    axes[-1].set_xlabel("Hours from first captured PPS")
    _style(axes)
    scale_caption = (f"Derived widths are shown relative to each level's median, in equivalent nominal cycles "
                     f"with a nanosecond scale alongside (one nominal cycle = {ns_per_cycle:.6g} ns). "
                     if ns_per_cycle is not None else
                     "Derived widths are shown relative to each level's median in nanoseconds. "
                     "Nominal counter frequency is unavailable, so no equivalent-cycle scale is inferred. ")
    return _figure(output, "pulse-widths.png", fig, scale_caption +
        "Normalisation divides the integer width count by the local direct PPS count. Fractional-cycle "
        "rails are arithmetic from that ratio; they do not imply finer hardware capture resolution.")


def write_width_figures(output, tables, nominal_hz):
    """Write raw and derived width figures, followed by observed count pairs."""
    from .report import _table
    output = Path(output)
    prepared = prepare_width_data(tables, nominal_hz)
    raw = _raw_widths(output, prepared["levels"])
    normalized = _normalized_widths(output, prepared["levels"], nominal_hz)
    if not raw and not normalized:
        return ""
    html = "<h3>Raw sensor width counts</h3>" + raw if raw else ""
    if normalized:
        html += ("<h3>Local PPS-normalised widths</h3><p>Normalised width = width count ÷ local PPS count × "
                 "one GNSS second. One numerator count changes a width by approximately one timer cycle; "
                 "one denominator count changes it by approximately its duty fraction of a cycle. "
                 "Numerator and denominator counts share capture timing and are correlated, so not every "
                 "possible combination must occur. Observed numerator/PPS count combinations explain the rails.</p>" + normalized)
    combos = prepared["combinations"]
    if not combos.empty:
        html += "<h3>Observed normalisation count combinations</h3>"
        html += _table(["Level", "Width count", "Local PPS count", "Widths", "Share of normalised level (%)",
                        "Median relative equivalent cycles", "Median relative width (ns)"],
            ((row.level, row.width_count, row.pps_count, row.count, row.share_percent,
              row.relative_nominal_cycles, row.relative_ns) for row in combos.itertuples(index=False)),
            "Observed width and local PPS count combinations")
        html += ("<p>Each combination's median uses the same level reference as the derived-width plot. Only finite normalised widths "
                 "with an unambiguous recorded PPS denominator enter this table; percentages use the full "
                 "normalised population for that level. A missing denominator is left unavailable.</p>")
    elif normalized:
        html += "<p>No unambiguous recorded width/PPS count pairs are available for this population.</p>"
    return html
