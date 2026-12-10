"""Full observed distributions at all 30 verified mechanical swing positions."""
import json
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from .half_phase_chart import _validate_phases


def _selected_observations(halves, scope):
    if {"part", "phase", "error", "reference"}.difference(halves.columns):
        raise ValueError("Distribution source is missing required columns")
    _validate_phases(halves)
    if not np.isfinite(halves.error).all():
        raise ValueError("Non-finite half-period error")
    references = halves.loc[halves.reference.astype(bool)]
    baselines = references.groupby(references.phase.mod(2)).error.median().to_dict()
    selected = (halves if scope == "all" else halves.loc[halves.part.eq(scope)]).copy()
    if selected.empty or any(int(p) not in baselines for p in selected.phase.mod(2).unique()):
        return selected, baselines, False
    selected["aligned_direction"] = np.where(selected.phase.mod(2).eq(0), "tick", "tock")
    selected["direction_reference_median_us"] = selected.phase.mod(2).map(baselines)
    selected["deviation_us"] = selected.error - selected.direction_reference_median_us
    return selected, baselines, True


def _lattice_limits(values, width):
    return [float(np.floor(values.min() / width) * width),
            float((np.floor(values.max() / width) + 1) * width)]


def distribution_data(halves, scope, shared=None):
    """Use pooled central-99% x limits and a common y scale within each view."""
    selected, baselines, valid = _selected_observations(halves, scope)
    if not valid:
        return selected, None
    if shared is None:
        shared = shared_distribution_spec(halves)
    if shared is None:
        return selected, None
    if scope in shared.get("summaries", {}):
        return selected, shared["summaries"][scope]
    width = shared["bin_width_us"]
    panels = []
    iqrs = []
    for phase in range(30):
        v = selected.loc[selected.phase.eq(phase), "deviation_us"].to_numpy(float)
        if len(v):
            iqrs.append(float(np.subtract(*np.quantile(v, [.75, .25]))))
        group = "0–1" if phase < 2 else "2–29"
        lo, hi = _lattice_limits(v, width) if len(v) else shared["x_groups_us"][group]
        edges = np.arange(round(lo/width), round(hi/width)+1) * width
        counts, edges = np.histogram(v, edges)
        assert int(counts.sum()) == len(v)
        views = {}
        for name, label, limits in (
                ("default", f"Phases {group} x scale", shared["x_groups_us"][group]),
                ("all_common", "All phases x scale", shared["xlim_us"])):
            below, above = int((v < limits[0]).sum()), int((v > limits[1]).sum())
            visible = v[(v >= limits[0]) & (v <= limits[1])]
            visible_edges = np.arange(round(limits[0]/width), round(limits[1]/width)+1) * width
            visible_counts, _ = np.histogram(visible, visible_edges)
            assert int(visible_counts.sum()) + below + above == len(v)
            views[name] = dict(scale=label, xlim_us=limits, edges_us=visible_edges.tolist(),
                               counts=visible_counts.tolist(), below_count=below,
                               above_count=above, visible_count=len(visible))
        panels.append(dict(phase=phase, aligned_direction="tick" if phase % 2 == 0 else "tock",
                           count=len(v), median_us=float(np.median(v)) if len(v) else None,
                           mean_us=float(np.mean(v)) if len(v) else None,
                           edges_us=edges.tolist(), counts=counts.tolist(),
                           x_group=group, views=views))
    for name in ("default", "all_common"):
        peak = max((max(p["views"][name]["counts"]) / p["count"] * 108
                    for p in panels if p["count"]), default=0.)
        limits = [0., peak or 1.]
        for p in panels:
            p["views"][name]["ylim_percent"] = limits
    return selected, dict(
        metric="Half-period minus nominal half-period, minus pooled aligned-direction reference median (µs)",
        baseline_us={"tick": float(baselines[0]) if 0 in baselines else None,
                     "tock": float(baselines[1]) if 1 in baselines else None},
        bin_width_us=width, typical_phase_iqr_us=float(np.median(iqrs)),
        scale_rule="pooled_phase_central_99_groups_0_1_and_2_29",
        quantile_probabilities=[.005, .995],
        pooled_phase_quantiles_us=shared["pooled_phase_quantiles_us"],
        normalization="Bin counts divided by every observation at that phase, including readings outside the displayed x range",
        x_groups_us=shared["x_groups_us"], ylim_percent=panels[0]["views"]["default"]["ylim_percent"],
        count=len(selected), panels=panels)


def shared_distribution_spec(halves, scopes=None):
    """Envelope each phase's pooled 0.5th–99.5th percentiles within its group."""
    pooled, _, valid = _selected_observations(halves, "all")
    if not valid:
        return None
    iqrs = [float(np.subtract(*np.quantile(group.deviation_us, [.75, .25])))
            for _, group in pooled.groupby("phase")]
    full = pooled.deviation_us.to_numpy(float)
    width = max(float(np.median(iqrs)) / 8, float(np.ptp(full)) / 2048, .001)
    full_limits = _lattice_limits(full, width)
    quantiles = pooled.groupby("phase").deviation_us.quantile([.005, .995]).unstack()
    groups = {}
    for name, mask in (("0–1", quantiles.index < 2), ("2–29", quantiles.index >= 2)):
        subset = quantiles.loc[mask]
        if subset.empty:
            groups[name] = full_limits[:]
            continue
        low = np.floor(subset.iloc[:, 0].min() / width)
        high = np.ceil(subset.iloc[:, 1].max() / width)
        groups[name] = [float(low * width), float(max(low + 1, high) * width)]
    shared = dict(bin_width_us=width, xlim_us=full_limits, x_groups_us=groups,
                  pooled_phase_quantiles_us={str(p): row.tolist() for p, row in quantiles.iterrows()},
                  summaries={})
    requested = list(dict.fromkeys(["all", *(halves.part.unique() if scopes is None else scopes)]))
    for scope in requested:
        _, data = distribution_data(halves, scope, shared)
        if data is not None:
            shared["summaries"][scope] = data
    return shared


def _render(data, path, view):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    fig = plt.figure(figsize=(16, 25), layout="constrained")
    grid = fig.add_gridspec(10, 4, height_ratios=[.16, 1, .16, 1, 1, 1, 1, 1, 1, 1])
    axes = [fig.add_subplot(grid[1, 0]), fig.add_subplot(grid[1, 1])]
    for row, group, phase in ((0, "0–1", 0), (2, "2–29", 2)):
        heading = fig.add_subplot(grid[row, :])
        heading.set_axis_off()
        limits = data["panels"][phase]["views"][view]["xlim_us"]
        heading.text(0, .5, f"Phases {group} · pooled x range {limits[0]:,.2f} to {limits[1]:,.2f} µs",
                     fontsize=14, weight="bold", va="center")
    axes.extend(fig.add_subplot(grid[3 + i // 4, i % 4]) for i in range(28))
    for p, ax in zip(data["panels"], axes):
        limits = p["views"][view]
        if p["count"]:
            heights = np.asarray(limits["counts"]) / p["count"] * 100
            ax.stairs(heights, limits["edges_us"], fill=True,
                      color="#147b92" if p["phase"] % 2 == 0 else "#bd6730", alpha=.8)
            ax.axvline(p["median_us"], color="#26343d", lw=1)
            ax.axvline(p["mean_us"], color="#8c566e", lw=1, ls="--")
            for count, x, alignment, arrow in ((limits["below_count"], 0., "left", "◀"),
                                               (limits["above_count"], 1., "right", "▶")):
                if count:
                    text = f'{count:,} · {100*count/p["count"]:.3g}%'
                    text = arrow + " " + text if x == 0 else text + " " + arrow
                    ax.text(x, .97, text, transform=ax.transAxes, ha=alignment, va="top",
                            fontsize=8, color="#8a4219",
                            bbox=dict(facecolor="white", edgecolor="none", alpha=.9, pad=1.))
        else:
            ax.text(.5, .5, "No verified observations", transform=ax.transAxes, ha="center")
        ax.set_title(f'Phase {p["phase"]} · {p["aligned_direction"]}\nn = {p["count"]:,}',
                     fontsize=10, loc="left")
        ax.set(xlim=limits["xlim_us"], ylim=limits["ylim_percent"],
               xlabel="Half-period deviation (µs)", ylabel="Observations / bin (%)")
        ax.grid(axis="y", alpha=.16)
        ax.tick_params(labelsize=8)
        ax.spines[["top", "right"]].set_visible(False)
    scale_label = "pooled central 99% ranges" if view == "default" else "full observed range"
    fig.suptitle("Aligned swing-duration distributions · " + scale_label, fontsize=15)
    fig.savefig(path, dpi=115)
    plt.close(fig)


def scale_caption(data):
    ranges = " ".join(f"Phases {group} span {limits[0]:,.1f} to {limits[1]:,.1f} µs."
                      for group, limits in data["x_groups_us"].items())
    return (f'<p><strong>Two pooled x scales.</strong> {ranges} Each group covers its phases’ '
            'pooled 0.5th–99.5th percentiles, rounded outwards to bin edges. These x limits apply across recordings. '
            f'The 30 panels in this view share a y scale of 0 to {data["ylim_percent"][1]:.1f}% per bin.</p>')


def half_phase_distributions(halves, out, scope, shared=None):
    """Write static default/full-common figures and auditable data."""
    if not scope or Path(scope).name != scope or scope in {".", ".."}:
        raise ValueError("Invalid chart scope")
    selected, data = distribution_data(halves, scope, shared)
    if data is None:
        return "<p>Aligned swing position distribution unavailable: no verified aligned observations or matching direction reference.</p>"
    relative = Path("assets/charts") / scope
    directory = Path(out) / relative
    directory.mkdir(parents=True, exist_ok=True)
    stem = "mechanical_half_phase_distributions"
    columns = [name for name in ("part", "source_row", "side", "utc", "epoch", "phase", "aligned_direction", "error", "deviation_us")
               if name in selected.columns]
    selected[columns].to_csv(directory / f"{stem}_observations.csv.gz", index=False,
                             compression={"method": "gzip", "compresslevel": 1})
    bounds = selected.phase.map(lambda phase: data["x_groups_us"]["0–1" if phase < 2 else "2–29"])
    below = selected.deviation_us.lt(bounds.str[0])
    above = selected.deviation_us.gt(bounds.str[1])
    outside = selected.loc[below | above, columns].copy()
    outside["outside"] = np.where(below.loc[outside.index], "below", "above")
    outside.to_csv(directory / f"{stem}_outside.csv.gz", index=False,
                   compression={"method": "gzip", "compresslevel": 1})
    (directory / f"{stem}.json").write_text(json.dumps(data, allow_nan=False, indent=2) + "\n")
    default_image = relative / f"{stem}.png"
    common_image = relative / f"{stem}_all_common.png"
    _render(data, Path(out) / default_image, "default")
    _render(data, Path(out) / common_image, "all_common")
    url = escape(default_image.as_posix(), quote=True)
    figure = (f'<figure><a href="{url}"><img loading="lazy" src="{url}" '
              'alt="Distributions of all 30 aligned swing positions"></a>'
              '<figcaption>Arrows show the counts and percentages beyond each edge. '
              'Bar percentages include all readings in their denominator. The solid median and dashed mean '
              'use all readings at that phase.</figcaption></figure>')
    baseline = ", ".join(f"{side} {value:.2f} µs" for side, value in data["baseline_us"].items() if value is not None)
    return (f'<p>Half-period minus nominal half-period, then minus the pooled reference median for its '
            f'aligned direction ({baseline}). These baseline constants apply across all phases and sessions. '
            f'Bin width {data["bin_width_us"]:.3g} µs across {data["count"]:,} observations.</p>'
            + scale_caption(data)
            + f'<p>{len(outside):,} of {len(selected):,} readings ({100*len(outside)/len(selected):.3g}%) lie beyond the displayed x ranges. '
            f'<a href="{relative.as_posix()}/{stem}_outside.csv.gz">Readings outside the ranges with source identities (compressed CSV)</a></p>'
            + figure + f'<p><a href="{common_image.as_posix()}">Full observed range · all phases on one pooled x scale</a> · '
            + f'<a href="{relative.as_posix()}/{stem}.json">Histogram counts, edges and exact axis limits (JSON)</a> · '
            f'<a href="{relative.as_posix()}/{stem}_observations.csv.gz">All individual observations (compressed CSV)</a></p>')
