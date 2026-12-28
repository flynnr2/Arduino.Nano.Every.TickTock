"""Full-window IR/PPS diagnostic charts with explicit clock provenance."""
from datetime import timezone
from math import ceil
from pathlib import Path

import matplotlib.dates as mdates
from matplotlib import colors, pyplot as plt
import numpy as np
import pandas as pd

from .diagnostic_ir_pps_phase import SIDES, _style_axes
from .diagnostic_plots import PLOT_STYLE, _save_figure
from .measurement_csv import normalize_capture_frame
from .pps.timescale import U32, TimescaleConfig, build_timescale

CAPTURE_UTC = "PPS-derived capture UTC"
RECEIPT_UTC = "Host receipt UTC"
ELAPSED = "Elapsed time within the trace run (hours)"
NAT = np.iinfo(np.int64).min


def _alignment(pairs, pps, scale):
    """Tie exact PPS identities in each traced run to one canonical counter epoch."""
    traces = pairs.loc[pairs.channel.eq("PPS trace") & pairs.clock_run.notna(),
                       ["clock_run", "sequence", "edge_timestamp32", "trigger_cycles"]]
    anchors = pps[["seq", "edge_tcb0"]].rename(columns={"seq": "sequence", "edge_tcb0": "edge_timestamp32"})
    anchors = anchors.join(scale.observations[["ticks", "counter_segment", "row_valid", "seq_step"]])
    anchors["pps_elapsed"] = anchors.seq_step.fillna(0).groupby(anchors.counter_segment).cumsum()
    keys = ["sequence", "edge_timestamp32"]
    anchors = anchors.loc[anchors.row_valid & ~anchors.duplicated(keys, keep=False)]
    witnesses = traces.merge(anchors, on=keys)
    witnesses["offset"] = witnesses.ticks.astype("int64") - witnesses.trigger_cycles
    for run, group in witnesses.groupby("clock_run", sort=False):
        if (len(group) >= 2 and group.sequence.nunique() >= 2
                and group.counter_segment.nunique() == group.offset.nunique() == 1):
            offset = int(group.offset.iloc[0])
            if offset % U32 == 0:
                yield (run, int(group.counter_segment.iloc[0]), offset,
                       float(group.pps_elapsed.min()), float(group.pps_elapsed.max()))


def _plot_time(epoch):
    utc = pd.to_datetime(epoch, unit="s", errors="coerce", utc=True)
    return mdates.date2num(utc.to_numpy(dtype="datetime64[ns]"))


def _timestamps(pairs, scale, alignment):
    mapped = pd.Series(np.nan, index=pairs.index)
    if scale is not None and scale.observations.utc_label_valid.any():
        for run, segment, offset, _, _ in alignment:
            use = pairs.clock_run.eq(run)
            # The trace pairs use hardware trigger ticks, including the
            # four-cycle IR filter delay. Recover the recorded IR edge ticks.
            ticks = pairs.loc[use, "trigger_cycles"].to_numpy(dtype="int64") + offset - 4
            stamp = scale._edge_utc(ticks, segment)
            mapped.loc[use] = np.where(stamp != NAT, stamp / 1e9, np.nan)
    return mapped


def _axis_labels(axis, basis, extent):
    if basis != ELAPSED:
        locator = mdates.AutoDateLocator(tz=timezone.utc, minticks=5, maxticks=9)
        axis.xaxis.set_major_locator(locator)
        axis.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator, tz=timezone.utc))
    axis.set(xlabel=basis, xlim=extent)


def _extent(values, basis):
    low, high = float(values.min()), float(values.max())
    slack = max((high - low) * .01, 1 / (3600 if basis == ELAPSED else 86400))
    return (low - slack, high + slack)


def _density(rows, basis, extent, root, embedded):
    eligible = rows.loc[rows.coverage.eq("matched") & rows.target_tcb0_wrap_flag.eq(False)
                        & rows.preceding_pps_elapsed_us.ge(0) & rows.preceding_pps_elapsed_us.lt(1e6)]
    if eligible.empty:
        return None, 0
    units = 60 if basis == ELAPSED else 1440
    first, last = eligible.plot_time.min(), eligible.plot_time.max()
    width = max(1, ceil((last - first) * units / 2400))
    start = np.floor(first * units / width) * width / units
    n_bins = max(1, ceil((last - start) * units / width))
    time_bins = start + np.arange(n_bins + 1) * width / units
    time_bins[-1] = max(time_bins[-1], last)
    phase_bins = np.arange(0, 1020, 20)
    grids = []
    for channel, _, _ in SIDES:
        part = eligible.loc[eligible.channel.eq(channel)]
        grids.append(np.histogram2d(part.plot_time, part.preceding_pps_elapsed_us / 1000,
                                   bins=(time_bins, phase_bins))[0])
    fig, axes = plt.subplots(2, 1, sharex=True, figsize=(12.5, 6.2), layout="constrained")
    fig.suptitle("IR arrival phase density", fontsize=17, weight="bold")
    norm = colors.Normalize(vmin=1, vmax=max(2, max(grid.max() for grid in grids)))
    cmap = plt.get_cmap("viridis").with_extremes(under="#f4f7fa")
    for axis, grid, (channel, _, _) in zip(axes, grids, SIDES):
        _style_axes(axis)
        axis.grid(False)
        image = axis.pcolormesh(time_bins, phase_bins, grid.T, cmap=cmap, norm=norm)
        axis.set(title=channel, ylabel="After preceding PPS (ms)", yticks=[0, 250, 500, 750, 1000])
    _axis_labels(axes[-1], basis, extent)
    fig.colorbar(image, ax=axes, label=f"Captures per {width} min × 20 ms cell", shrink=.86)
    caption = (f"Phase density for {len(eligible):,} bracketed IR captures away from target counter wrap. "
               "This view covers phase offsets within the first second after the preceding PPS.")
    return _save_figure(fig, root, "ir_pps_phase_density", caption, embedded), len(eligible)


def _close_arrivals(rows, basis, extent, root, embedded):
    close = rows.loc[rows.close_exposure.eq(True)].copy()
    if close.empty:
        return None, 0
    close["ir_minus_pps_us"] = -close.delta_other_minus_target_us
    fig, axis = plt.subplots(figsize=(12.5, 4.2), layout="constrained")
    fig.suptitle("IR arrivals within ±100 µs of PPS", fontsize=17, weight="bold")
    _style_axes(axis)
    axis.axhline(0, color="#566677", lw=1)
    for channel, color, marker in SIDES:
        captures = close.loc[close.channel.eq(channel)]
        flags = captures.loc[captures.spike_ge160.eq(True)]
        axis.scatter(captures.plot_time, captures.ir_minus_pps_us, s=21, marker=marker, color=color,
                     alpha=.72, edgecolors="none", label=channel)
        axis.scatter(flags.plot_time, flags.ir_minus_pps_us, s=60, marker=marker, facecolors="none",
                     edgecolors=color, linewidths=1.1)
    _axis_labels(axis, basis, extent)
    axis.set(ylim=(-106, 106), ylabel="IR trigger − nearest PPS (µs)")
    axis.legend(loc="upper right", ncols=2)
    caption = (f"{len(close):,} IR triggers within ±100 µs of the nearest bracketed PPS. "
               "Negative values precede PPS. Larger outlines mark firmware latency spikes of at least 160 cycles.")
    return _save_figure(fig, root, "ir_pps_close_arrivals", caption, embedded), len(close)


def _unwrapped(scale, alignment, inputs, root, embedded):
    swing = normalize_capture_frame(pd.read_csv(inputs["pcsw"][0]))
    edges = [f"edge{i}_tcb0" for i in range(5)]
    if not set(edges + ["seq"]).issubset(swing.columns):
        return None, 0, None
    period = inputs["swing_period_s"]
    mapped = scale.calibrate_ticks(swing[edges].to_numpy(), swing.seq, period, include_pps_elapsed=True)
    receipts = swing.get("receipt_utc")
    if receipts is None and inputs.get("pcsw_receipt"):
        observed = pd.read_csv(inputs["pcsw_receipt"][0], usecols=["seq", "host_receipt_epoch"])
        if len(observed) == len(swing) and observed.seq.eq(swing.seq).all():
            receipts = observed.host_receipt_epoch
    windows = {}
    for _, segment, _, low, high in alignment:
        windows.setdefault(segment, []).append((low, high))

    series = []
    for edge, (channel, color, _) in zip((2, 4), SIDES):
        for segment, spans in windows.items():
            elapsed = mapped[f"edge{edge}_pps_elapsed_s"]
            covered = pd.Series(False, index=swing.index)
            for low, high in spans:
                covered |= elapsed.between(low, high)
            use = mapped.counter_segment.eq(segment) & covered
            if use.sum() < 2:
                continue
            taken = mapped.loc[use]
            utc = taken[f"edge{edge}_utc"]
            seconds = elapsed.loc[use].to_numpy()
            seq = swing.loc[use, "seq"].to_numpy(dtype="int64")
            advance = np.r_[0, np.cumsum(np.diff(seq) % U32)] * period - (seconds - seconds[0])
            series.append((segment, channel, color, utc, receipts.loc[use] if receipts is not None else None,
                           seconds, seq, advance))
    if not series:
        return None, 0, None

    capture_times = any(utc.notna().any() for _, _, _, utc, *_ in series)
    has_receipts = any(entry[4] is not None and entry[4].notna().any() for entry in series)
    basis = CAPTURE_UTC if capture_times else RECEIPT_UTC if has_receipts else ELAPSED
    if basis == ELAPSED:
        segment = max(series, key=lambda entry: len(entry[5]))[0]
        series = [entry for entry in series if entry[0] == segment]
    fig, axes = plt.subplots(2, 1, sharex=True, figsize=(12.5, 5.5), layout="constrained")
    fig.suptitle("Unwrapped IR phase", fontsize=17, weight="bold")
    for axis in axes:
        _style_axes(axis)
    extent_points = []
    for _, channel, color, utc, receipt, elapsed, seq, advance in series:
        if capture_times:
            x = mdates.date2num(utc.to_numpy(dtype="datetime64[ns]"))
        elif has_receipts:
            x = _plot_time(receipt) if receipt is not None else np.full(len(seq), np.nan)
        else:
            x = elapsed / 3600
        known = np.isfinite(x)
        if known.sum() < 2:
            continue
        extent_points.append(x[known])
        residual = advance - np.polyval(np.polyfit(elapsed, advance, 1), elapsed)
        breaks = np.flatnonzero(np.diff(seq) % U32 != 1) + 1
        for axis, data in zip(axes, (advance, residual)):
            axis.plot(np.insert(x, breaks, np.nan), np.insert(data, breaks, np.nan),
                      color=color, lw=1, alpha=.8, label=channel)
    if not extent_points:
        plt.close(fig)
        return None, 0, None
    points = np.concatenate(extent_points)
    _axis_labels(axes[-1], basis, _extent(points, basis))
    axes[0].set_ylabel("Cumulative lead (s)")
    axes[1].set_ylabel("Lead minus linear fit (s)")
    handles, labels = axes[0].get_legend_handles_labels()
    by_label = dict(zip(labels, handles))
    axes[0].legend(by_label.values(), by_label.keys(), ncols=2)
    caption = (f"Unwrapped IR phase for optical exits relative to a nominal {period:g}-second period. "
               "The lower panel subtracts the linear trend within each counter epoch. "
               "PPS and swing gaps are left open.")
    return _save_figure(fig, root, "ir_pps_unwrapped_phase", caption, embedded), len(points), basis


def capture_history(pairs, root, *, inputs, nominal_hz, embedded, use_receipt_utc=False):
    """Keep host receipt, hardware-relative time and derived event UTC distinct."""
    root = Path(root)
    rows = pairs.loc[pairs.channel.isin([channel for channel, _, _ in SIDES]) & pairs.trigger_cycles.notna()].copy()
    scale, alignment = None, []
    # A verified native input belongs to one recording. A sequence and counter
    # value can repeat in an independent recording even if both match exactly.
    if inputs.get("pcps") and nominal_hz is not None and len(pairs[["cohort", "source"]].drop_duplicates()) == 1:
        pps = normalize_capture_frame(pd.read_csv(inputs["pcps"][0], keep_default_na=False, na_values=[""]))
        required = {"seq", "edge_tcb0", "drop_pps", "gps_status"}
        if not pps.empty and required.issubset(pps.columns):
            scale = build_timescale(pps, TimescaleConfig(nominal_hz=nominal_hz), fit_frequency=False)
            alignment = list(_alignment(pairs, pps, scale))
    capture_epoch = _timestamps(rows, scale, alignment)
    has_capture_utc = not use_receipt_utc and capture_epoch.notna().any()
    epoch = capture_epoch if has_capture_utc else rows.receipt_epoch
    basis = CAPTURE_UTC if has_capture_utc else RECEIPT_UTC
    if epoch.notna().any():
        rows["plot_time"] = _plot_time(epoch)
    elif use_receipt_utc:
        rows["plot_time"] = np.nan
    else:
        basis = ELAPSED
        if not rows.empty:
            selected = rows.clock_run.value_counts().index[0]
            rows = rows.loc[rows.clock_run.eq(selected)].copy()
        elapsed_cycles = rows.trigger_cycles.astype(float) - rows.trigger_cycles.min()
        rows["plot_time"] = elapsed_cycles / rows.nominal_hz / 3600
    dated = rows.loc[rows.plot_time.notna()]
    figures, names = [], []
    metadata = dict(time_basis=basis, capture_utc_rows=int(capture_epoch.notna().sum()),
                    receipt_utc_rows=int(rows.receipt_epoch.notna().sum()),
                    density_rows=0, close_rows=0, unwrapped_exits=0)
    with plt.rc_context(PLOT_STYLE):
        if not dated.empty:
            extent = _extent(dated.plot_time, basis)
            for metric, name, plot in (("density_rows", "ir_pps_phase_density", _density),
                                       ("close_rows", "ir_pps_close_arrivals", _close_arrivals)):
                figure, metadata[metric] = plot(dated, basis, extent, root, embedded)
                if figure:
                    figures.append(figure)
                    names.append(name)
        if alignment and inputs.get("pcsw") and inputs.get("swing_period_s"):
            figure, metadata["unwrapped_exits"], unwrapped_basis = _unwrapped(scale, alignment, inputs, root, embedded)
            if figure:
                figures.insert(0, figure)
                names.insert(0, "ir_pps_unwrapped_phase")
                metadata["unwrapped_time_basis"] = unwrapped_basis
    return dict(figures=figures, figure_names=names, metadata=metadata,
                timeline_epoch=epoch, timeline_basis=basis if basis != ELAPSED else RECEIPT_UTC)
