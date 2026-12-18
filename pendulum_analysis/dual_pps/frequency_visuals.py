"""Show integer one-second capture counts alongside GNSS gate averages."""
from pathlib import Path

from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator, MultipleLocator
import numpy as np
import pandas as pd

_BLUE = "#176686"
_GATE_COLORS = ("#15705c", "#a55220", "#68568f", "#176686")


def _qualified(values):
    """CSV and in-memory boolean values share the same explicit interpretation."""
    return values.fillna(False).map(lambda value: value in (True, 1, "True", "true", "1"))


def prepare_frequency_data(tables):
    """Return unchanged-support plotting populations and exact count frequencies.

    Every finite, qualified one-second point is retained. No display jitter,
    fitting, averaging, or sampling is applied to the raw population.
    """
    source = tables.get("core_pps_intervals", pd.DataFrame())
    required = {"qualified", "elapsed_midpoint_seconds", "interval_error_hz"}
    raw = pd.DataFrame(columns=["elapsed_midpoint_seconds", "interval_error_hz"])
    if required <= set(source.columns):
        raw = source.loc[_qualified(source["qualified"])].copy()
        for key in ("elapsed_midpoint_seconds", "interval_error_hz"):
            raw[key] = pd.to_numeric(raw[key], errors="coerce")
        keep = np.isfinite(raw.elapsed_midpoint_seconds) & np.isfinite(raw.interval_error_hz)
        if "sequence_step" in raw:
            keep &= pd.to_numeric(raw.sequence_step, errors="coerce").eq(1)
        raw = raw.loc[keep].copy()
    distribution = raw.interval_error_hz.value_counts().sort_index().rename_axis("error_hz").reset_index(name="count")
    distribution["percent"] = 100 * distribution["count"] / len(raw) if len(raw) else pd.Series(dtype=float)

    source = tables.get("core_gnss_gates", pd.DataFrame())
    required = {"gate_seconds", "elapsed_midpoint_seconds", "direct_error_hz"}
    gates = pd.DataFrame(columns=[*sorted(required), "ir_minus_direct_hz"])
    if required <= set(source.columns):
        gates = source.copy()
        for key in required | {"ir_minus_direct_hz"}:
            gates[key] = pd.to_numeric(gates[key], errors="coerce") if key in gates else np.nan
        keep = (np.isfinite(gates.gate_seconds) & gates.gate_seconds.gt(1)
                & np.isfinite(gates.elapsed_midpoint_seconds)
                & (np.isfinite(gates.direct_error_hz) | np.isfinite(gates.ir_minus_direct_hz)))
        gates = gates.loc[keep].copy()
    available = sorted(gates.gate_seconds.unique())
    durations = [seconds for seconds in (60, 300, 1000) if seconds in available] or available
    gates = gates.loc[gates.gate_seconds.isin(durations)].copy()
    return dict(raw=raw, distribution=distribution, gates=gates, gate_durations=durations)


def _raw_axes(fig, grid, data):
    raw, distribution = data["raw"], data["distribution"]
    timeline = fig.add_subplot(grid[0, 0])
    counts = fig.add_subplot(grid[0, 1], sharey=timeline)
    timeline.scatter(raw.elapsed_midpoint_seconds / 3600, raw.interval_error_hz,
                     s=4, alpha=.23, color=_BLUE, edgecolors="none", rasterized=True)
    timeline.set(title=f"Every qualified one-second point · {len(raw):,}",
                 ylabel="Count error (cycles per 1 s = Hz)", xlabel="Hours from first captured PPS")
    if np.allclose(raw.interval_error_hz, np.round(raw.interval_error_hz), atol=1e-9, rtol=0):
        timeline.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=8))
    limits = [raw.interval_error_hz.min(), raw.interval_error_hz.max()]
    margin = max(.28, (limits[1] - limits[0]) * .12)
    timeline.set_ylim(limits[0] - margin, limits[1] + margin)
    levels = distribution.error_hz.to_numpy()
    spacing = np.diff(levels)
    height = float(spacing.min() * .24) if len(spacing) else .24
    counts.barh(levels, distribution.percent, height=height, color=_BLUE)
    label_rows = distribution if len(distribution) <= 20 else distribution.nlargest(12, "count")
    for row in label_rows.itertuples(index=False):
        counts.annotate(f"{row.count:,}\n({row.percent:.2f}%)", (row.percent, row.error_hz),
                        xytext=(4, 0), textcoords="offset points", va="center", fontsize=8)
    counts.set(title="Count distribution", xlabel="Measurements (%)",
               xlim=(0, max(115, distribution.percent.max() + 30)))
    counts.tick_params(axis="y", labelleft=False)
    counts.xaxis.set_major_locator(MultipleLocator(50))
    return [timeline, counts]


def write_frequency_figure(output, tables):
    """Embed all raw one-second points, their distribution, and gate averages."""
    # The caller is report.py; defer importing shared report helpers to avoid
    # a top-level report/renderer import cycle.
    from .report import _figure, _style

    data = prepare_frequency_data(tables)
    raw, gates = data["raw"], data["gates"]
    if raw.empty and gates.empty:
        return ""
    row_count = int(not raw.empty) + 2 * int(not gates.empty)
    fig = Figure(figsize=(9.1, 3.0 if row_count == 1 else 3.1 * row_count), constrained_layout=True)
    grid = fig.add_gridspec(row_count, 2, width_ratios=[3.5, 1.5])
    axes = _raw_axes(fig, grid, data) if not raw.empty else []
    if not gates.empty:
        first_row = int(not raw.empty)
        direct = fig.add_subplot(grid[first_row, :])
        difference = fig.add_subplot(grid[first_row + 1, :], sharex=direct)
        for index, seconds in enumerate(data["gate_durations"]):
            rows = gates.loc[gates.gate_seconds.eq(seconds)]
            color = _GATE_COLORS[index % len(_GATE_COLORS)]
            hours = rows.elapsed_midpoint_seconds / 3600
            direct.scatter(hours, rows.direct_error_hz, s=9, alpha=.65,
                           label=f"{seconds:g} s", color=color)
            difference.scatter(hours, rows.ir_minus_direct_hz * 1000, s=9, alpha=.65,
                               label=f"{seconds:g} s", color=color)
        direct.set(title="GNSS gate averages", ylabel="Direct error vs nominal (Hz)")
        direct.legend(ncol=min(4, len(data["gate_durations"])), fontsize=8)
        difference.set(title="Difference over matched gate endpoints",
                       ylabel="Sensor − direct (millihertz)", xlabel="Hours from first captured PPS")
        if not np.isfinite(gates.ir_minus_direct_hz).any():
            difference.text(.5, .5, 'Matched sensor gate data unavailable',
                            transform=difference.transAxes, ha='center', va='center')
        axes += [direct, difference]
    _style(axes)
    caption = (
        "Raw points and their distribution use every finite, qualified one-second interval, with no "
        "averaging, downsampling or artificial point jitter. For a one-second GNSS gate, one cycle "
        "of count error equals 1 Hz. Dense bands can overlap completely; the distribution reports "
        "their exact counts and shares. These observations include counter quantisation and GNSS "
        "reference effects, rather than independently measuring intrinsic oscillator noise. "
        "Gate averages divide endpoint count differences by complete elapsed GNSS seconds; changing "
        "integer-band occupancy produces fractional-Hz averages. Rail spacing is set by counter quantisation, "
        "but changes in averaged rate can still reflect relative clock-rate variation; a count histogram "
        "alone does not test longer-timescale stability or identify its source. All gate horizons remain in the "
        "tables and CSV exports. Sensor − direct is in millihertz (0.001 Hz); a one-count endpoint "
        "change gives 16.67 millihertz over 60 seconds, 3.33 over 300 seconds, or 1 over 1,000 seconds."
    )
    return _figure(Path(output), "gnss-gates.png", fig, caption)
