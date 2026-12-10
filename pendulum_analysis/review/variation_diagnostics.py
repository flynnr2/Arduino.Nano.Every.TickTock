"""Local variation views of the selection's native rolling products.

No means, ranges or deviations are reconstructed here. The native engine owns
support, complete 15-period windows and fresh two-minute trailing windows.
"""
import hashlib
import json
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd


FIELDS = ["receipt_end_utc", "elapsed_end_s", "end_seq", "mean_period_minus_nominal_us",
          "mean_period_s", "frequency_offset_ppm", "trailing_range_us", "trailing_sd_us",
          "range_available", "points_in_range_window"]
METRICS = [("mean_period_minus_nominal_us", "15-period mean minus nominal (µs)"),
           ("trailing_range_us", "Trailing two-minute range (µs)"),
           ("trailing_sd_us", "Trailing two-minute standard deviation (µs)")]


def variation_data(products):
    """Group every original native point without inventing gap support."""
    rolling = products.get("rolling", pd.DataFrame()).copy()
    if rolling.empty:
        return rolling, dict(schema="pooled-local-variation.v1", fields=FIELDS, groups=[])
    required = {"report_id", "analysis_epoch", "sampling", "valid_run", *FIELDS}
    missing = required.difference(rolling)
    if missing:
        raise ValueError("Native rolling products missing: "+", ".join(sorted(missing)))
    groups = []
    for (pid, epoch, cadence, run), frame in rolling.groupby(
            ["report_id", "analysis_epoch", "sampling", "valid_run"], sort=False):
        frame = frame.sort_values("elapsed_end_s", kind="stable")
        # Receipt UTC is a coordinate for inspection, not an optical event time.
        # Rows without it remain in the CSV, but cannot appear in a UTC window.
        rows = frame[FIELDS].astype(object).where(pd.notna(frame[FIELDS]), None)
        groups.append(dict(report_id=str(pid), analysis_epoch=str(epoch), sampling=str(cadence),
                           run=int(run), rows=rows.values.tolist()))
    return rolling, dict(schema="pooled-local-variation.v1", fields=FIELDS, groups=groups,
        mean_support="Exactly 15 consecutive eligible periods; dense endpoints overlap by 14 periods",
        cadence="Dense: every eligible period endpoint. Cycle: phase-14 endpoints of complete phase-0..14 supports",
        local_support="Native trailing (t-120s,t] window within one valid run; unavailable until 120 uninterrupted seconds of endpoint support",
        utc_basis="Source receipt UTC for the last contributing record, not optical-edge UTC")


def variation_summary(rolling):
    """Support and spread for every real cadence and metric, including missingness."""
    rows = []
    if rolling.empty:
        return pd.DataFrame()
    for cadence in ("dense", "cycle"):
        frame = rolling.loc[rolling.sampling.eq(cadence)]
        for metric, label in METRICS:
            values = pd.to_numeric(frame[metric], errors="coerce").to_numpy(float)
            values = values[np.isfinite(values)]
            rows.append(dict(sampling=cadence, metric=metric, native_points=len(frame),
                available_points=len(values), unavailable_points=len(frame)-len(values),
                recordings=frame.report_id.nunique(), segments=frame.analysis_epoch.nunique(),
                valid_runs=frame.groupby(["report_id", "analysis_epoch", "valid_run"]).ngroups,
                median=float(np.median(values)) if len(values) else np.nan,
                q01=float(np.quantile(values, .01)) if len(values) else np.nan,
                q99=float(np.quantile(values, .99)) if len(values) else np.nan,
                minimum=float(values.min()) if len(values) else np.nan,
                maximum=float(values.max()) if len(values) else np.nan))
    return pd.DataFrame(rows)


def _static_charts(rolling, directory, colours=None):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import dates as mdates, pyplot as plt
    from matplotlib.lines import Line2D

    colours = {pid: (colours or {}).get(pid, f"C{index % 10}")
               for index, pid in enumerate(rolling.report_id.unique())}
    for view in ("central98", "full"):
        fig, axes = plt.subplots(3, 2, figsize=(15, 10), sharex=True, layout="constrained")
        for row, (metric, label) in enumerate(METRICS):
            all_values = rolling[metric].to_numpy(float)
            all_values = all_values[np.isfinite(all_values)]
            if len(all_values):
                lo, hi = np.quantile(all_values, [.01, .99]) if view == "central98" else [all_values.min(), all_values.max()]
                pad = max((hi-lo)*.05, .001)
                limits = [float(lo-pad), float(hi+pad)]
            else:
                limits = [0, 1]
            for col, cadence in enumerate(("dense", "cycle")):
                ax = axes[row, col]
                selected = rolling.loc[rolling.sampling.eq(cadence)]
                below = above = available = 0
                for (pid, epoch, run), group in selected.groupby(["report_id", "analysis_epoch", "valid_run"], sort=False):
                    group = group.sort_values("elapsed_end_s", kind="stable")
                    x = pd.to_datetime(group.receipt_end_utc, unit="s", utc=True)
                    values = group[metric].to_numpy(float)
                    colour = colours[pid]
                    ax.plot(x, values, ".-", color=colour, lw=.55, ms=1.2, rasterized=True)
                    low, high = values < limits[0], values > limits[1]
                    below += int(low.sum()); above += int(high.sum())
                    available += int(np.isfinite(values).sum())
                    if view == "central98":
                        ax.scatter(x[low], np.full(int(low.sum()), limits[0]), marker="v", s=10, color="#9b372e", clip_on=False)
                        ax.scatter(x[high], np.full(int(high.sum()), limits[1]), marker="^", s=10, color="#9b372e", clip_on=False)
                ax.set(ylim=limits, ylabel=label,
                       title=f'{"Dense · every period" if cadence == "dense" else "Cycle · every 15 periods"} · {available:,} supported points')
                if not available:
                    ax.text(.5, .5, "No supported values", ha="center", transform=ax.transAxes)
                if view == "central98":
                    ax.text(.01, .97, f"Off scale: {below:,} below / {above:,} above", va="top", transform=ax.transAxes, fontsize=8)
                ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(ax.xaxis.get_major_locator(), tz="UTC"))
                ax.grid(alpha=.16)
                if row == 2:
                    ax.set_xlabel("Last contributing source receipt UTC")
        times = rolling.receipt_end_utc.to_numpy(float)
        times = times[np.isfinite(times)]
        if len(times):
            low, high = times.min(), times.max()
            pad = max(60, (high-low)*.02)
            axes[0, 0].set_xlim(pd.to_datetime([low-pad, high+pad], unit="s", utc=True))
        fig.suptitle("Local variation · "+("central 98% view with off-scale markers" if view == "central98" else "full observed range"))
        axes[0, 0].legend(handles=[Line2D([], [], color=colour, label=(f'Recording {int(str(pid).split("-")[-1])}'
                          if str(pid).split('-')[-1].isdigit() else str(pid))) for pid, colour in colours.items()],
                          loc="lower left", fontsize=7, ncol=3, framealpha=.85)
        fig.savefig(directory/f"local_variation_{view}.png", dpi=125)
        plt.close(fig)


def variation_diagnostics(parts, products, out, scope, colours=None):
    """Return static evidence and a deferred, instance-local interval inspector."""
    if not scope or Path(scope).name != scope or scope in {".", ".."}:
        raise ValueError("Invalid variation scope")
    rolling, payload = variation_data(products)
    if rolling.empty:
        return '<h3>Local variation</h3><p>No consecutive eligible 15-period means in this selection.</p>'
    relative = Path("assets/charts")/scope
    directory = Path(out)/relative
    directory.mkdir(parents=True, exist_ok=True)
    rolling.to_csv(directory/"local_variation_values.csv.gz", index=False,
                   compression={"method": "gzip", "compresslevel": 1})
    summary = variation_summary(rolling)
    summary.to_csv(directory/"local_variation_summary.csv", index=False)
    encoded = json.dumps(payload, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    key = "variation-"+hashlib.sha256(encoded.encode()).hexdigest()[:20]
    data_file = relative/f"{key}.js"
    (Path(out)/data_file).write_text("window.VARIATION_DATA=window.VARIATION_DATA||{};window.VARIATION_DATA["
                                   +json.dumps(key)+"]="+encoded+";\n")
    _static_charts(rolling, directory, colours)
    counts = "; ".join(f'{cadence}: {len(group):,} means, {int(np.isfinite(group.trailing_range_us).sum()):,} supported two-minute ranges/SDs'
                       for cadence, group in rolling.groupby("sampling", sort=False))
    prefix = escape(relative.as_posix(), quote=True)
    return (f'<h3>Local variation</h3><p>{escape(counts)}. Each mean uses exactly 15 consecutive eligible periods. '
            'Dense means update every period and overlap by 14 periods; cycle means update only at complete phase-14 endpoints. '
            'Range and population standard deviation describe the native trailing two-minute window, without removing drift. '
            'They remain unavailable until a fresh uninterrupted two minutes exists in that cadence and run.</p>'
            f'<figure><a href="{prefix}/local_variation_central98.png"><img loading="lazy" '
            f'src="{prefix}/local_variation_central98.png" alt="15-period mean, trailing two-minute range and standard deviation at dense and cycle cadence"></a>'
            '<figcaption>The central 98% display uses the selected values’ 1st–99th percentiles plus a small margin; triangles mark off-scale observations. '
            'The two cadence columns share each metric’s y limits. Recordings, segments and valid runs have separate traces.</figcaption></figure>'
            f'<p><a href="{prefix}/local_variation_full.png">Full observed range</a> · '
            f'<a href="{prefix}/local_variation_summary.csv">Counts, missing support and spread by cadence (CSV)</a> · '
            f'<a href="{prefix}/local_variation_values.csv.gz">Every native rolling value with recording, segment, run and endpoint sequence (compressed CSV)</a></p>'
            f'<details class="variation-diagnostics" data-key="{key}"><summary>Inspect a time interval</summary>'
            f'<a class="variation-data" href="{escape(data_file.as_posix(), quote=True)}" hidden>Load interval values</a>'
            '<p class="variation-status" role="status">Open this panel to load every native rolling value for this selection.</p>'
            '<div class="variation-controls"></div><canvas class="variation-canvas" height="430" style="width:100%" '
            'aria-label="Local variation in the selected UTC interval"></canvas><div class="variation-stats"></div>'
            '<p>UTC is the receipt time of the last contributing source record, not an optical-edge timestamp. '
            'Interval statistics use every value before display reduction. The drawing preserves first/minimum/maximum/last per screen column and valid run. '
            'Unsupported gaps remain empty. This tool does not identify or choose a quiet interval automatically.</p></details>')
