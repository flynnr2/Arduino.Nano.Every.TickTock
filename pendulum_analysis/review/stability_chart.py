"""A compact, support-aware view of the saved complete-cycle Allan results."""
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd


SOURCE = Path("swing_analysis/csv/shared_swing_stability_pooled.csv")
MIN_DISJOINT_SPANS = 20
MIN_EPOCHS = 2


def supported_points(table):
    """Keep measured, independently supported pooled Allan points only.

    The upstream analysis forms differences within continuous complete-cycle runs,
    then pools squared differences by their actual pair counts. This view does not
    recompute differences or join adjacent source sessions.
    """
    required = ("tau_s", "adev_ppm", "epochs", "disjoint_allan_spans", "status")
    missing = set(required).difference(table.columns)
    if missing:
        raise ValueError(f"Pooled stability export lacks {', '.join(sorted(missing))}")
    values = table.copy()
    for column in required[:-1]:
        values[column] = pd.to_numeric(values[column], errors="coerce")
    good = (values.status.eq("available") & np.isfinite(values.tau_s)
            & np.isfinite(values.adev_ppm) & values.tau_s.gt(0)
            & values.adev_ppm.ge(0) & values.epochs.ge(MIN_EPOCHS)
            & values.disjoint_allan_spans.ge(MIN_DISJOINT_SPANS))
    return values.loc[good].sort_values("tau_s").reset_index(drop=True)


def pooled_stability_chart(run, out):
    """Write the default pooled chart and return its self-contained report HTML.

    ``run`` is the completed analysis directory; ``out`` is the report root.
    The native detailed figure should be included by the caller in folded evidence.
    """
    source = Path(run) / SOURCE
    if not source.is_file():
        return "<p>Pooled complete-cycle stability is unavailable in the saved analysis.</p>"
    points = supported_points(pd.read_csv(source))
    if points.empty:
        return "<p>No averaging time has both two contributing segments and 20 disjoint Allan spans.</p>"

    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.ticker import FixedFormatter, FixedLocator

    destination = Path("assets/charts/all")
    (Path(out) / destination).mkdir(parents=True, exist_ok=True)
    chart = destination / "complete_cycle_stability.png"
    export = destination / "complete_cycle_stability_points.csv"
    columns = [name for name in ("averaging_cycles", "tau_s", "adev_ppm", "epochs",
                                 "allan_pairs", "disjoint_allan_spans") if name in points]
    points[columns].to_csv(Path(out) / export, index=False)

    fig, ax = plt.subplots(figsize=(9.6, 4.1), layout="constrained")
    for mask, label, colour in ((points.epochs.ge(3), "3+ segments", "#126b87"),
                                (points.epochs.eq(2), "2 segments", "#b16428")):
        subset = points.loc[mask]
        if len(subset):
            ax.scatter(subset.tau_s, subset.adev_ppm, s=35, color=colour, label=label,
                       alpha=.88, zorder=3)
    ax.set_xscale("log")
    ticks = [30, 60, 120, 300, 600, 1200, 2400, 4800]
    labels = ["30 s", "1 min", "2 min", "5 min", "10 min", "20 min", "40 min", "80 min"]
    ax.xaxis.set_major_locator(FixedLocator(ticks))
    ax.xaxis.set_major_formatter(FixedFormatter(labels))
    ax.set_xlim(max(25, points.tau_s.min()*.85), points.tau_s.max()*1.12)
    ax.set_ylim(bottom=0)
    ax.set(xlabel="Averaging time within a continuous run", ylabel="Allan frequency deviation (ppm)")
    ax.grid(axis="y", color="#d5dfe3", linewidth=.8)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, loc="upper right")
    fig.savefig(Path(out) / chart, dpi=150)
    plt.close(fig)

    first = points.iloc[0]
    last = points.iloc[-1]
    return ('<p>This shows how much averaging reduces short-term rate variation, helping you judge the time span needed for a repeatable rate estimate.</p>'
            f'<p>At {first.tau_s:.0f} seconds, complete-cycle frequency has an Allan deviation '
            f'of <strong>{first.adev_ppm:.2f} ppm</strong>. Each dot is calculated within continuous '
            'runs, then pooled by the number of measured Allan pairs; no difference crosses a '
            'recording or gap. The contributing segments change with averaging time.</p>'
            f'<figure><img loading="lazy" src="{escape(chart.as_posix(), quote=True)}" '
            'alt="Pooled complete-cycle Allan frequency deviation at supported averaging times; '
            'dots distinguish two contributing segments from three or more">'
            '<figcaption>Complete 15-period cycles. Only scales with at least two contributing segments '
            f'and {MIN_DISJOINT_SPANS} disjoint Allan spans are shown (through '
            f'{last.tau_s/60:.0f} min). Dots are unconnected because the contributing runs change. '
            'Lower values mean less variation between adjacent averages at that time scale; '
            'this is not a measure of absolute rate or long-term drift. '
            f'<a href="{escape(export.as_posix(), quote=True)}">Chart values (CSV)</a>.'
            '</figcaption></figure>')
