"""Adjacent-pair report views; keep continuous sections and raw references explicit."""
import json
from html import escape

import numpy as np
import matplotlib.pyplot as plt

from .plots import BLUE, ORANGE, save
from .rendering import fragment, image, safe_json, CONTROL_STYLE
from ..phase_colors import phase_colors, phase_ticks
from ..suite.common import finite_json

METRICS = (("pair_speed_mm_s", "Pair average (mm/s)"),
           ("speed_difference_mm_s", "Tick − tock (mm/s)"),
           ("pair_speed_pct", "Pair average − cycle mean (%)"),
           ("speed_difference_pct", "(Tick − tock) / cycle mean (%)"))
RESIDUALS = (("pair_speed_residual_pct", "Pair average residual (percentage points)"),
             ("speed_difference_residual_pct", "Difference residual (percentage points)"))
EXPLANATION = ("Adjacent-pair average A = (tick speed + tock speed)/2; difference D = tick speed − tock speed. "
    "Each speed is calculated before pairing. Normalized values use the same mean of all 30 speeds in that cycle: "
    "100(A/base − 1) and 100D/base. Complete valid cycles only; continuous sections are never pooled here. "
    "Adjacent passages occur at different times, so the difference also contains within-period evolution.")


def profile(ax, data, metric, label):
    g = data.loc[data.metric.eq(metric)].sort_values("phase")
    ax.vlines(g.phase, g.p05, g.p95, color=phase_colors(g.phase), alpha=.45, lw=3)
    ax.plot(g.phase, g["mean"], color=BLUE, marker="o", ms=3, lw=1, label="Mean")
    ax.scatter(g.phase, g["median"], marker="_", color="#252525", s=45, label="Median", zorder=4)
    ax.set(ylabel=label, xticks=range(15), xlim=(-.5, 14.5))
    ax.grid(axis="y", alpha=.18)
    phase_ticks(ax)


def boxes(ax, data, metric, violin=False):
    g = data.loc[data.metric.eq(metric)].sort_values("phase")
    if g.empty:
        ax.text(.5, .5, "No observations", ha="center", transform=ax.transAxes)
        return
    stats = [dict(med=r.median, q1=r.q1, q3=r.q3, whislo=r.whisker_low, whishi=r.whisker_high)
             for r in g.itertuples()]
    if violin:
        for r in g.itertuples():
            grid, density = np.array(json.loads(r.density_grid)), np.array(json.loads(r.density))
            if len(density) and density.max() > 0:
                half_width = .4*density/density.max()
                ax.fill_betweenx(grid, r.phase-half_width, r.phase+half_width,
                                 color=phase_colors([r.phase])[0], alpha=.55)
    artists = ax.bxp(stats, positions=g.phase.to_numpy(), widths=.16 if violin else .5,
                     showfliers=False, manage_ticks=False, patch_artist=True)
    for patch, color in zip(artists["boxes"], phase_colors(g.phase)):
        patch.set(facecolor=color, alpha=.5)
    ax.set(xticks=range(15), xlim=(-.6, 14.6))
    ax.grid(axis="y", alpha=.18)
    phase_ticks(ax)


def static_figures(tables, epoch, run, cfg, directory):
    used, captions = [], []
    def section(name):
        d = tables["swing_motion_pair_"+name]
        return d.loc[d.epoch.eq(epoch) & d.pair_run.eq(run)]
    def finish(fig, suffix, title, caption):
        filename = f"swing_e{epoch}_motion_pairs_{suffix}.png"
        save(fig, directory/filename)
        used.append(filename)
        captions.append((filename, title, caption))
    phase = section("phase")
    fig, axes = plt.subplots(2, 2, figsize=(15, 8), sharex=True)
    for ax, (metric, label) in zip(axes.T.flat, METRICS):
        profile(ax, phase, metric, label)
    axes[0, 0].legend(frameon=False, fontsize=9)
    for ax in axes[-1]:
        ax.set_xlabel("Adjacent pair phase (0–14)")
    fig.suptitle(f"Epoch {epoch} · continuous section {run} · adjacent passage pairs")
    finish(fig, "phase", "Adjacent-pair response", "Mean, median and observed 5th–95th percentiles, not confidence intervals. "+EXPLANATION)

    evolution = section("evolution")
    fig, axes = plt.subplots(2, 1, figsize=(14, 7), sharex=True)
    for ax, (metric, label) in zip(axes, METRICS[2:]):
        g = evolution.loc[evolution.metric.eq(metric)]
        lo, hi = int(g.time_bin.min()), int(g.time_bin.max())
        matrix = g.pivot(index="phase", columns="time_bin", values="mean").reindex(index=range(15), columns=range(lo, hi+1))
        limit = max(float(np.nanmax(abs(matrix.to_numpy()))), 1e-6)
        width = float(g.bin_seconds.iloc[0])/86400
        mesh = ax.imshow(np.ma.masked_invalid(matrix), origin="lower", aspect="auto", cmap="RdBu_r",
                         vmin=-limit, vmax=limit, extent=(lo*width, (hi+1)*width, -.5, 14.5))
        fig.colorbar(mesh, ax=ax, label="Percent")
        ax.set(title=label, ylabel="Pair phase", yticks=range(15))
        phase_ticks(ax, axis="y")
    axes[-1].set_xlabel("Observed elapsed days")
    finish(fig, "evolution", "Paired response over time", "Mean of individually cycle-normalized pairs in each time bin; each row has equal cycle exposure. Blank cells have no data. Colour ranges are fixed across time within each panel. No per-phase centring or fitted reference.")

    timeline = section("timeline")
    fig, axes = plt.subplots(3, 1, figsize=(14, 8), sharex=True)
    for ax, metric, scale, label in zip(axes,
            ("blocked_difference_s", "blocked_difference_fraction", "blocked_mean_s"),
            (1e6, 100, 1e3), ("Tick − tock blocked (µs)", "Difference / mean blocked (%)", "Mean blocked duration (ms)")):
        ax.plot(timeline.time_s/86400, timeline[metric]*scale, color=BLUE, marker=".", lw=1)
        ax.set_ylabel(label)
        ax.grid(axis="y", alpha=.18)
    axes[0].set_title(f"Epoch {epoch} · continuous section {run} · blocked-duration asymmetry")
    axes[-1].set_xlabel("Observed elapsed days")
    finish(fig, "asymmetry", "Blocked-duration asymmetry", "Time bins average complete-cycle means. Raw difference is calibrated tick minus tock duration. Fractional difference divides each cycle's mean difference by its mean blocked duration before time averaging; this cancels a common multiplicative duration scale. Mean blocked duration supplies speed context. Direction-dependent optical response and evolution between passages remain; this is not a sensor-displacement estimate.")

    if cfg.motion_tail_pairs is not None:
        fig, axes = plt.subplots(2, 2, figsize=(15, 8), sharex=True)
        for row, (raw, residual) in enumerate(zip(METRICS[2:], RESIDUALS)):
            profile(axes[row, 0], phase, *raw)
            profile(axes[row, 1], phase, *residual)
            for ax in axes[row]:
                ax.axvspan(cfg.motion_tail_pairs[0]-.4, cfg.motion_tail_pairs[1]+.4, color="#999999", alpha=.1)
        for ax in axes[-1]:
            ax.set_xlabel("Adjacent pair phase")
        finish(fig, "reference", "Optional later-pair reference", f"Shading marks user-selected inclusive pairs {cfg.motion_tail_pairs[0]}–{cfg.motion_tail_pairs[1]}. Each cycle has its own straight-line reference on those pairs, extrapolated over the cycle; right panels subtract that line. Unadjusted normalized profiles remain at left. Residuals depend on the selected range and do not identify ringing or free decay.")

    if cfg.motion_distributions:
        distribution = section("distributions")
        intervals = sorted(b for b in distribution.split_bin.unique() if b >= 0)
        # Whole section plus up to three representative elapsed intervals.
        split_ids = [-1]+[intervals[i] for i in np.linspace(0, len(intervals)-1, min(3, len(intervals)), dtype=int)]
        limits = {}
        for metric, _ in METRICS[2:]:
            g = distribution.loc[distribution.metric.eq(metric)]
            grids = [json.loads(s) for s in g.density_grid]
            values = [*g.minimum, *g.maximum, *[v for grid in grids if grid for v in (grid[0], grid[-1])]]
            lo, hi = min(values), max(values)
            pad = (hi-lo)*.05 or max(abs(lo)*.01, 1e-6)
            limits[metric] = (lo-pad, hi+pad)
        for violin, suffix in ((False, "boxes"), (True, "violins")):
            fig, axes = plt.subplots(2, len(split_ids), figsize=(5*len(split_ids), 8), squeeze=False, sharey="row")
            for column, split in enumerate(split_ids):
                g = distribution.loc[distribution.split_bin.eq(split)]
                for row, (metric, label) in enumerate(METRICS[2:]):
                    boxes(axes[row, column], g, metric, violin)
                    axes[row, column].set_ylim(*limits[metric])
                    axes[row, column].set_xlabel("Adjacent pair phase")
                    if column == 0:
                        axes[row, column].set_ylabel(label)
                count = int(g.loc[g.metric.eq(METRICS[2][0]) & g.phase.eq(0), "count"].iloc[0])
                axes[0, column].set_title(("Whole section" if split == -1 else f"Elapsed interval {split}")+f" · {count:,} cycles")
            finish(fig, suffix, "Optional paired "+("violin distributions" if violin else "box distributions"),
                "Whole section and representative elapsed intervals, sharing vertical axes. Interactive controls include every interval and individual-phase comparisons. Boxes use median, quartiles and actual observations inside 1.5 IQR; outliers are counted in exports and interactive labels. Violin bandwidth is 0.22 × whole-section sample SD, fixed in absolute units per phase across intervals. Densities require five nonconstant values; density width is normalized separately, not proportional to exposure. No mode counts are inferred.")

    if cfg.motion_pairing_checks:
        shifted = section("shifted_phase")
        fig, axes = plt.subplots(2, 1, figsize=(13, 7), sharex=True)
        for ax, (metric, label) in zip(axes, METRICS[2:]):
            for data, offset, color, name in ((phase, .5, BLUE, "Ordinary pair"), (shifted, 1.5, ORANGE, "Shifted one passage")):
                g = data.loc[data.metric.eq(metric)].sort_values("phase")
                ax.plot(2*g.phase+offset, g["mean"], marker=".", color=color, label=name)
            ax.set_ylabel(label)
            ax.grid(axis="y", alpha=.18)
        axes[0].legend(frameon=False)
        axes[-1].set_xlabel("Analysis swing-phase midpoint")
        finish(fig, "shifted", "Optional shifted pairing check", "Ordinary pairs combine swing phases 2p and 2p+1; shifted pairs combine 2p+1 and 2p+2. Pair 14 cannot be shifted across the cycle boundary. Source tick minus source tock retains its sign when chronological order reverses. Both use the original complete-cycle 30-speed baseline; shifted curves are evaluated at different passage midpoints.")

    if cfg.motion_decay_pairs is not None:
        decay = section("decay_cycles")
        decay = decay.loc[decay.complete].copy()
        decay["time_bin"] = np.floor(decay.time_s/float(timeline.bin_seconds.iloc[0])).astype(int)
        binned = decay.groupby("time_bin").mean(numeric_only=True)
        fig, axes = plt.subplots(2, 1, figsize=(14, 7), sharex=True)
        for ax, metrics, scale, label in ((axes[0], ("blocked_difference_s", "corrected_difference_s"), 1e6, "Tick − tock blocked (µs)"),
                (axes[1], ("blocked_difference_fraction", "corrected_fraction"), 100, "Difference / mean blocked (%)")):
            for metric, color, name in zip(metrics, (BLUE, ORANGE), ("Adjacent pair", "Interpolated to common time")):
                ax.plot(binned.time_s/86400, binned[metric]*scale, color=color, marker=".", label=name)
            ax.set_ylabel(label)
            ax.grid(axis="y", alpha=.18)
        axes[0].legend(frameon=False)
        axes[-1].set_xlabel("Observed elapsed days")
        finish(fig, "decay", "Optional smooth-evolution check", f"User-selected inclusive pairs {cfg.motion_decay_pairs[0]}–{cfg.motion_decay_pairs[1]}. The first-direction duration is linearly interpolated between bracketing passages to the second passage's time, within the same cycle. Only complete selected ranges with valid time brackets enter both curves. This assumes locally smooth duration evolution; it does not prove these phases are quiet or separate sensor movement from pendulum dynamics.")
    return used, captions


CONTROLS = '''<details><summary>Inspect paired profiles, evolution and distributions</summary><div class="controls">
<label>Continuous section<select id="section"></select></label>
<label>View<select id="view"><option value="profile">Paired phase profile</option><option value="evolution">Phase evolution</option><option value="asymmetry">Blocked-duration asymmetry</option></select></label>
<label>Values<select id="basis"><option value="normalized">Shared cycle mean (%)</option><option value="absolute">Speed (mm/s)</option></select></label>
<label id="interval-label">Interval<select id="interval"></select></label>
<label id="compare-label">Compare with<select id="compare"><option value="none">No overlay</option></select></label>
<label id="shape-label" hidden>Distribution<select id="shape"><option value="box">Box and whiskers</option><option value="violin">Violin and box</option></select></label>
<label id="phase-label" hidden>Compare<select id="focus"><option value="all">All pair phases in one interval</option></select></label></div>
<p id="status" role="status" class="status"></p><div id="chart" class="pair-chart"></div>
<p class="meta">Profile: mean line, median marks, observed 5th–95th percentile bars. Distributions: Tukey boxes, outlier counts and sample sizes in hover labels. Every split uses the same absolute bandwidth and vertical scale for that phase and section. Densities have equal maximum width; they do not represent sample counts. Elapsed intervals start at each section's first cycle midpoint and can include a shorter final interval. No calendar-day alignment is inferred.</p></details>'''


def render(tables, epoch, cfg, directory):
    runs = tables["swing_motion_pair_runs"]
    runs = runs.loc[runs.epoch.eq(epoch)]
    if runs.empty:
        return dict(html="<p>No complete valid cycles for adjacent-pair analysis.</p>", markdown="\n\nNo complete valid cycles for adjacent-pair analysis.", plots=[])
    longest = runs.sort_values(["cycles", "pair_run"], ascending=[False, True]).iloc[0]
    run = int(longest.pair_run)
    choice = (f"Static paired figures show continuous section {run}: {int(longest.cycles):,} complete cycles, "
              f"observed elapsed days {longest.start_s/86400:.5f}–{longest.end_s/86400:.5f}. "
              "This is the longest eligible section in this epoch; use the selector to inspect other sections.")
    alignment = ("Phase zero follows accepted impulse alignment; no exact contact instant is measured."
                 if longest.impulse_aligned else "Phase zero is sequence-based; mechanical impulse position is unassigned.")
    used, captions = static_figures(tables, epoch, run, cfg, directory)
    data = dict(default_run=run, tail=cfg.motion_tail_pairs)
    for name in ("runs", "phase", "evolution", "timeline", "splits", "distributions"):
        table = tables.get("swing_motion_pair_"+name)
        if table is not None:
            # Keep floating-point values; missing sample SDs become JSON null.
            data[name] = finite_json(table.loc[table.epoch.eq(epoch)].to_dict("records"))
    body = "<h3>Adjacent pairs and directional asymmetry</h3><p>"+escape(EXPLANATION)+"</p><p>"+escape(choice+" "+alignment)+"</p>"
    body += CONTROLS+'<script id="plot-data" type="application/json">'+safe_json(data)+'</script>'
    markdown = "\n\n### Adjacent pairs and directional asymmetry\n\n"+EXPLANATION+"\n\n"+choice+" "+alignment
    for filename, title, caption in captions:
        body += image(directory/filename, title, caption)
        markdown += f"\n\n![{title}](plots/{filename})\n\n{caption}"
    return dict(html=fragment(f"motion-pairs-e{epoch}", body, "motion_pairs.js",
                CONTROL_STYLE+".pair-chart svg{width:100%;height:auto;display:block}.pair-chart{overflow:auto} [hidden]{display:none}"),
                markdown=markdown, plots=used)
