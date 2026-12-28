"""Review optical motion from native, independently constructed local products.

No pair, cycle, rolling window or density is constructed from concatenated
recordings here. Shared profiles summarize individual accepted local observations.
"""
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from .chart_views import chart_switcher
from .half_phase_chart import motion_phase_charts

PAIR_METRICS = (("pair_speed_mm_s", "Pair average A (mm/s)"),
                ("speed_difference_mm_s", "Difference D (mm/s)"),
                ("pair_speed_pct", "100 × (A / cycle mean − 1) (%)"),
                ("speed_difference_pct", "100 × D / cycle mean (%)"))
IDENTITY = ["report_id", "analysis_epoch", "cycle", "source_row"]


def _product(products, name):
    """Accept the native collector names and the review's short aliases."""
    aliases = [name]
    if name.startswith("motion_pair_"):
        aliases.append(name.removeprefix("motion_"))
    if name == "motion_evolution":
        aliases.append("evolution")
    for key in aliases:
        if key in products:
            return products[key]
    return pd.DataFrame()


def _selected(products, scope):
    result = {}
    names = ("motion_observations", "motion_cycles", "motion_summary", "motion_phase",
             "motion_evolution", "motion_hourly", "motion_pairs", "motion_pair_runs",
             "motion_pair_phase", "motion_pair_evolution", "motion_pair_cycles",
             "motion_pair_timeline", "motion_pair_splits", "motion_pair_distributions", "support")
    for name in names:
        table = _product(products, name)
        if scope != "all" and "report_id" in table:
            table = table.loc[table.report_id.eq(scope)].copy()
        result[name] = table
    return result


def _aligned(table):
    if table.empty or "accepted_alignment" not in table:
        return table.iloc[:0]
    return table.loc[table.accepted_alignment.eq(True)]


def _profile(rows, metrics, keys=("phase",)):
    """Observation-weighted summaries, including actual within-phase spread."""
    pieces = []
    for metric in metrics:
        group = rows.loc[np.isfinite(rows[metric])].groupby(list(keys))[metric]
        values = group.agg(["count", "mean", "median", "std", "min", "max"])
        values["p05"], values["p95"] = group.quantile(.05), group.quantile(.95)
        values["p25"], values["p75"] = group.quantile(.25), group.quantile(.75)
        values["metric"] = metric
        pieces.append(values.reset_index())
    return pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()


def optical_complete_passages(observations, pairs):
    """Recover each native complete-cycle passage with its own source identity.

    A validated join never matches equal local cycle numbers across recordings.
    The base is the original shared mean of the cycle's 30 optical speeds.
    """
    if observations.empty or pairs.empty:
        return pd.DataFrame()
    pairs = _aligned(pairs)
    if pairs.empty:
        return pd.DataFrame()
    columns = [*IDENTITY, "cycle_speed_mm_s"]
    used = observations.merge(pairs[columns], on=IDENTITY, how="inner", validate="one_to_one")
    used = used.loc[used.available.eq(True)]
    pieces = []
    for side in ("tick", "tock"):
        rows = used[IDENTITY].copy()
        for suffix in ("source_row", "source_sequence"):
            name = side + "_" + suffix
            if name in used:
                rows["passage_" + suffix] = used[name]
        rows["phase"] = used[side + "_phase30"]
        rows["aligned_direction"] = side
        rows["velocity_mm_s"] = used[side + "_velocity_mm_s"]
        rows["amplitude_deg"] = used[side + "_amplitude_deg"]
        rows["speed_pct"] = 100 * (rows.velocity_mm_s / used.cycle_speed_mm_s - 1)
        pieces.append(rows)
    return pd.concat(pieces, ignore_index=True)


def split_coverage(splits):
    """Describe actual midpoint coverage separately from the scheduled window."""
    result = splits.copy()
    if result.empty:
        return result
    result["observed_midpoint_span_s"] = result.last_cycle_s - result.first_cycle_s
    result["window_hours"] = result.bin_seconds / 3600
    # The midpoint span is not a duration estimate for a one-cycle interval.
    result["coverage_description"] = [
        f"{r.first_cycle_s / 86400:.5f}–{r.last_cycle_s / 86400:.5f} elapsed days; "
        f"{int(r.cycles):,} cycles; {r.bin_seconds / 3600:g} h window"
        for r in result.itertuples()]
    return result


def _save_figure(out, base, filename, fig):
    from matplotlib import pyplot as plt
    path = base / filename
    fig.savefig(out / path, dpi=125, bbox_inches="tight")
    plt.close(fig)
    return path


def _figure(out, base, filename, fig, caption):
    path = _save_figure(out, base, filename, fig)
    return (f'<figure><a href="{path.as_posix()}"><img loading="lazy" src="{path.as_posix()}" '
            f'alt="{escape(caption, quote=True)}"></a><figcaption>{escape(caption)}</figcaption></figure>')


def _phase_panel(ax, data, metric, label, phases):
    selected = data.loc[data.metric.eq(metric)].set_index("phase").reindex(range(phases))
    if phases == 30:
        for parity, colour, style, direction_label in ((0, '#17667f', '-', 'Aligned tick · median'),
                                             (1, '#bd6730', '--', 'Aligned tock · median')):
            rows = selected.loc[range(parity, 30, 2)]
            median = rows['median']
            ax.vlines(rows.index, rows.p05, rows.p95, color=colour, alpha=.18, lw=1)
            ax.errorbar(rows.index, median, yerr=[median-rows.p25, rows.p75-median],
                        fmt='o', ms=3, linestyle=style, color=colour, lw=1,
                        elinewidth=.8, capsize=2, label=direction_label)
    else:
        ax.vlines(selected.index, selected.p05, selected.p95, color="#3b7d9b", alpha=.5, lw=3)
        ax.plot(selected.index, selected["mean"], ".-", color="#17667f", ms=3, lw=1, label="Mean")
        ax.scatter(selected.index, selected["median"], marker="_", color="#252525", s=25, label="Median")
    ax.set(xlabel="Mechanical swing position" if phases == 30 else "Adjacent pair phase", ylabel=label,
           xlim=(-.5, phases-.5), xticks=range(0, phases, 2 if phases == 30 else 1))
    ax.grid(axis="y", alpha=.18)


def _export(table, out, base, name, links):
    path = base / (name + ".csv.gz")
    table.to_csv(out / path, index=False, compression={"method": "gzip", "compresslevel": 1})
    links.append(f'<li><a href="{path.as_posix()}">{escape(name)}: {len(table):,} rows</a></li>')


def _profiles(tables, out, base, links):
    from matplotlib import pyplot as plt
    pairs = _aligned(tables["motion_pairs"])
    if pairs.empty:
        return '<p>No accepted aligned complete cycles for the paired phase profile.</p>', pd.DataFrame()
    stats = _profile(pairs, [m for m, _ in PAIR_METRICS])
    _export(stats, out, base, "paired_profile", links)
    fig, axes = plt.subplots(2, 2, figsize=(11, 7), layout="constrained")
    for ax, (metric, label) in zip(axes.flat, PAIR_METRICS):
        _phase_panel(ax, stats, metric, label, 15)
    axes[0, 0].legend(frameon=False, fontsize=8)
    html = _figure(out, base, "paired_profile.png", fig,
        "Adjacent pairs in accepted aligned cycles. Mean lines, median marks and 5th–95th percentiles describe the "
        "observed spread at each phase. The export provides observation counts.")
    passages = optical_complete_passages(tables["motion_observations"], pairs)
    if passages.empty:
        return html, pd.DataFrame()
    _export(passages, out, base, "complete_passages", links)
    stats = _profile(passages, ["velocity_mm_s", "amplitude_deg", "speed_pct"])
    _export(stats, out, base, "optical_profile", links)
    fig, axes = plt.subplots(3, 1, figsize=(11, 8), layout="constrained")
    for ax, metric, label in zip(axes, ["velocity_mm_s", "amplitude_deg", "speed_pct"],
                               ["Passage speed (mm/s)", "Estimated semi-amplitude (°)", "Speed / cycle mean − 1 (%)"]):
        _phase_panel(ax, stats, metric, label, 30)
    axes[0].legend(frameon=False, fontsize=8, ncol=2)
    legacy = _save_figure(out, base, "optical_profile.png", fig)
    fig, ax = plt.subplots(figsize=(11, 3.7), layout="constrained")
    _phase_panel(ax, stats, "speed_pct", "Speed / cycle mean − 1 (%)", 30)
    ax.legend(frameon=False, fontsize=8, ncol=2)
    html += _figure(out, base, "normalized_speed_profile.png", fig,
        "Passage speed relative to the mean of the same 30 passages used for A and D. "
        "Whiskers show the middle 50%. Faint bars show the 5th–95th percentiles.")
    html += f'<p><a href="{legacy.as_posix()}">Complete-cycle profiles for speed, semi-amplitude and normalized speed (PNG)</a></p>'
    return html, stats


def _section(table, identity, run):
    if table.empty:
        return table
    return table.loc[table.analysis_epoch.eq(identity) & table.pair_run.eq(run)]


def _local_profile(phase, out, base, stem):
    """Source-labelled fallback profiles are never added to mechanical pools."""
    from matplotlib import pyplot as plt
    if phase.empty:
        return ""
    fig, axes = plt.subplots(2, 2, figsize=(11, 7), layout="constrained")
    for ax, (metric, label) in zip(axes.flat, PAIR_METRICS):
        _phase_panel(ax, phase, metric, label, 15)
        ax.set_xlabel("Local sequence pair phase (mechanical phase unassigned)")
    return _figure(out, base, stem + "_source_profile.png", fig,
        "Unanchored local sequence profile only: recorded tick/tock labels, mean, median and observed "
        "5th–95th percentiles. This section does not enter shared mechanical profiles.")


def _timeline(timeline, out, base, stem):
    from matplotlib import pyplot as plt
    if timeline.empty:
        return ""
    fig, axes = plt.subplots(3, 1, figsize=(10, 6.5), sharex=True, layout="constrained")
    for ax, metric, scale, label in zip(axes,
            ["blocked_difference_s", "blocked_difference_fraction", "blocked_mean_s"],
            [1e6, 100, 1e3], ["Tick − tock blocked (µs)", "Difference / mean blocked (%)", "Mean blocked (ms)"]):
        data = timeline.sort_values("time_bin")
        for _, group in data.groupby(data.time_bin.diff().ne(1).cumsum()):
            ax.plot(group.time_s / 86400, group[metric] * scale, ".-", lw=1, color="#17667f")
        ax.set_ylabel(label)
        ax.grid(axis="y", alpha=.18)
    axes[-1].set_xlabel("Observed elapsed days in this recording")
    widths = ", ".join(f"{x:g}" for x in sorted(timeline.bin_seconds.unique()))
    return _figure(out, base, stem + "_asymmetry.png", fig,
        f"Blocked-duration asymmetry, {widths} s bins. Each bin averages existing complete-cycle means; "
        "fractional values average each cycle's difference / mean. Missing bins break lines. "
        "The two passages occur at different times: directional response and variation within the period both contribute.")


def _evolution(evolution, out, base, stem):
    from matplotlib import pyplot as plt
    if evolution.empty:
        return ""
    fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
    for ax, (metric, label) in zip(axes, PAIR_METRICS[2:]):
        rows = evolution.loc[evolution.metric.eq(metric)]
        if rows.empty:
            ax.set_visible(False)
            continue
        lo, hi = int(rows.time_bin.min()), int(rows.time_bin.max())
        matrix = rows.pivot(index="phase", columns="time_bin", values="mean").reindex(
            index=range(15), columns=range(lo, hi+1))
        width = float(rows.bin_seconds.iloc[0]) / 86400
        limit = max(float(np.nanmax(abs(matrix.to_numpy()))), 1e-8)
        mesh = ax.imshow(np.ma.masked_invalid(matrix.to_numpy()), origin="lower", aspect="auto",
            cmap="RdBu_r", vmin=-limit, vmax=limit, extent=(lo*width, (hi+1)*width, -.5, 14.5))
        ax.set(title=label, ylabel="Pair phase", yticks=range(15))
        fig.colorbar(mesh, ax=ax, label="Percent")
    axes[-1].set_xlabel("Observed elapsed days in this recording")
    return _figure(out, base, stem + "_evolution.png", fig,
        "Phase evolution of individually cycle-normalized A and D, with native bin widths and actual counts in the CSV. "
        "Colour limits stay fixed across time within a panel; blank cells have no observations. No phase centring or fitted reference.")


def _split_boxes(distribution, coverage, out, base, stem):
    from matplotlib import pyplot as plt
    if distribution.empty or coverage.empty:
        return '<p>No native interval distributions were requested or supported for this section.</p>'
    bins = sorted(coverage.split_bin.astype(int).unique())
    # One compact phase-by-interval matrix per continuous section, with every
    # native split shown; no permutation gallery or representative-interval pick.
    fig, axes = plt.subplots(15, 2, figsize=(max(10, min(24, len(bins)*.4)), 17),
                             sharex=True, sharey="col", layout="constrained")
    for column, (metric, label) in enumerate(PAIR_METRICS[2:]):
        for phase in range(15):
            ax = axes[phase, column]
            rows = distribution.loc[distribution.metric.eq(metric) & distribution.phase.eq(phase)
                                    & distribution.split_bin.isin(bins)].sort_values("split_bin")
            stats = [dict(med=r.median, q1=r.q1, q3=r.q3,
                          whislo=r.whisker_low, whishi=r.whisker_high) for r in rows.itertuples()]
            if stats:
                ax.bxp(stats, positions=[bins.index(int(x)) for x in rows.split_bin], widths=.6,
                       showfliers=False, manage_ticks=False, patch_artist=True,
                       boxprops=dict(facecolor="#77adbf", alpha=.65), medianprops=dict(color="#282828"))
            ax.set_ylabel(f"p{phase}", rotation=0, labelpad=15)
            ax.grid(axis="y", alpha=.15)
            ax.tick_params(axis="y", labelsize=6)
        axes[0, column].set_title(label, fontsize=10)
        axes[-1, column].set(xticks=range(len(bins)), xticklabels=[str(x) for x in bins], xlabel="Elapsed interval number")
        axes[-1, column].tick_params(axis="x", labelrotation=90, labelsize=6)
    return _figure(out, base, stem + "_interval_boxes.png", fig,
        "Every elapsed interval in this continuous section, by pair phase. Boxes show median and quartiles; "
        "whiskers are actual observations within 1.5 IQR. Outlier and sample counts, 5th–95th spread in profile exports, "
        "and native density bandwidths remain downloadable. Vertical scales are shared across phases and intervals within each metric. "
        "Intervals use whole-cycle midpoints and may have partial coverage; interval support is listed below.")


def _coverage_table(coverage):
    if coverage.empty:
        return ""
    rows = "".join(f'<tr><td>{int(r.split_bin)}</td><td>{r.window_hours:g} h</td>'
                   f'<td>{r.start_s / 86400:.5f}–{r.end_s / 86400:.5f}</td>'
                   f'<td>{r.first_cycle_s / 86400:.5f}–{r.last_cycle_s / 86400:.5f}</td>'
                   f'<td>{int(r.cycles):,}</td></tr>' for r in coverage.itertuples())
    return ('<p>Windows begin at the section\'s first cycle midpoint, not calendar midnight. '
            'Observed midpoint spans describe actual partial coverage, including shorter final intervals; '
            'a single-cycle interval has zero midpoint span.</p><table><thead><tr><th>Interval</th><th>Bin width</th>'
            '<th>Scheduled elapsed days</th><th>Observed cycle-midpoint days</th><th>Cycles</th>'
            '</tr></thead><tbody>' + rows + '</tbody></table>')


def motion_diagnostics(parts, products, out, scope, halves=None):
    """Render selected native optical products; leave source frames untouched."""
    out = Path(out)
    base = Path("assets/charts") / scope / "motion_diagnostics"
    (out / base).mkdir(parents=True, exist_ok=True)
    tables = _selected(products, scope)
    links = []
    for name, table in tables.items():
        if not table.empty:
            _export(table, out, base, name, links)
    observations, pairs = tables["motion_observations"], tables["motion_pairs"]
    pair_profiles, complete = _profiles(tables, out, base, links) if not observations.empty else ("", pd.DataFrame())
    phase_html = ''
    if halves is not None:
        phase_html = ('<div id="motion-by-phase"><h3>Motion by phase</h3>'
            '<p>The aligned population includes every supported passage at an accepted mechanical swing position. '
            'Complete-cycle passages includes the accepted cycles with 30 supported passages. '
            'The two populations use the same vertical scale for each measurement when both are available.</p>'
            + motion_phase_charts(halves, out, scope, complete) + '</div>')
    if observations.empty:
        return phase_html + '<details><summary>Optical motion and paired response</summary><p>No supported optical motion products.</p></details>'
    available = int(observations.available.eq(True).sum()) * 2
    aligned_pairs = len(_aligned(pairs))
    html = ('<details><summary>Optical motion and paired response</summary>'
        f'<p>{available:,} eligible individual passages; {len(pairs):,} native adjacent pairs, '
        f'including {aligned_pairs:,} accepted aligned pairs. Complete cycles and pairs are constructed locally before pooling; '
        'recording, continuous-segment, gap and invalid-cycle boundaries remain separate.</p>'
        '<p>A = (tick speed + tock speed) / 2; D = tick speed − tock speed. Each speed is calculated before pairing. '
        'The normalized profiles share the arithmetic mean of all 30 speeds in that cycle: 100(A/base − 1), 100D/base. '
        'For accepted anchors, tick swings occupy even positions and tock swings occupy odd positions. '
        'For unanchored sections, tick/tock retain their recorded labels and mechanical phase is unassigned; '
        'these sections never enter shared mechanical profiles. Physical left/right is unassigned.</p>'
        '<p>Speed is effective optical path / blocked duration. Estimated semi-amplitude is the near-bottom harmonic '
        'estimate vT / (2πL); optical geometry and impulse overlap limit its interpretation. '
        '<a href="#swing-history">Use the existing two-minute period explorer for speed and amplitude history</a>.</p>')
    html += '<details><summary>Paired phase response and cycle-normalized speed</summary>' + pair_profiles + '</details>'
    if not pairs.empty:
        keys = ["analysis_epoch", "pair_run"]
        section_numbers = {}
        options, panels = [], []
        for number, ((identity, run), rows) in enumerate(pairs.groupby(keys, sort=False)):
            stem = f"section_{number:03d}"
            aligned = rows.accepted_alignment.eq(True).all()
            direction = 'aligned tick − aligned tock' if aligned else 'recorded tick − recorded tock; mechanical phase unassigned'
            recording = str(rows.report_id.iloc[0])
            suffix = recording.rsplit('-', 1)[-1]
            recording_label = str(int(suffix)) if suffix.isdigit() else recording
            section_numbers[recording] = section_numbers.get(recording, 0) + 1
            title = f'Recording {recording_label} · segment {section_numbers[recording]} · {rows.cycle.nunique():,} cycles · {direction}'
            options.append((stem, title))
            panel = '<p>Differences use ' + escape(direction) + '.</p>'
            if not aligned:
                panel += _local_profile(_section(tables["motion_pair_phase"], identity, run), out, base, stem)
            panel += _timeline(_section(tables["motion_pair_timeline"], identity, run), out, base, stem)
            panel += _evolution(_section(tables["motion_pair_evolution"], identity, run), out, base, stem)
            coverage = split_coverage(_section(tables["motion_pair_splits"], identity, run))
            if not coverage.empty:
                _export(coverage, out, base, stem + "_coverage", links)
                panel += f'<p><a href="{(base / (stem + "_coverage.csv.gz")).as_posix()}">Interval coverage (CSV)</a></p>'
            panel += _split_boxes(_section(tables["motion_pair_distributions"], identity, run), coverage, out, base, stem)
            panel += _coverage_table(coverage)
            panels.append((stem, panel))
        if len(panels) == 1:
            segments = f'<p>{escape(options[0][1])}</p>' + panels[0][1]
        else:
            segments = chart_switcher([("Continuous segment", options)], panels)
        html += ('<details id="paired-motion-segments"><summary>Paired motion by continuous segment</summary>'
                 + segments + '</details>')
    html += '<details><summary>Optical evidence exports and row counts</summary><ul>' + ''.join(links) + '</ul></details></details>'
    return phase_html + html
