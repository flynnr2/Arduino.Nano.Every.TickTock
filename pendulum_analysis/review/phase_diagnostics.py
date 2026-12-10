"""Mechanical period-position diagnostics from the review's shared native products.

The caller supplies the active selection, already filtered to this display scope.
Spot statistics use every eligible observation, never equally weighted recording
medians. Cycles are the native, locally constructed complete cycles: this module
does not concatenate sources and then reconstruct timing products.
"""
from collections import Counter
import json
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from pendulum_analysis.phase_colors import PHASE_COLORS
from .chart_views import chart_switcher


PROFILE_GROUPS = ((0,), (1,), tuple(range(2, 15)))
DISTRIBUTION_GROUPS = {"0": (0,), "1": (1,), "2–4": (2, 3, 4), "5–14": tuple(range(5, 15))}


def eligible_spots(products):
    """Keep only finite, anchored observations with a real mechanical phase."""
    spots = products.get("spots", pd.DataFrame()).copy()
    if spots.empty:
        return spots
    phase = pd.to_numeric(spots.phase15, errors="coerce")
    valid = (spots.eligible.eq(True) & spots.accepted_alignment.eq(True)
             & phase.between(0, 14) & phase.eq(np.floor(phase))
             & np.isfinite(spots.full_error_us))
    spots = spots.loc[valid].copy()
    spots["phase15"] = phase.loc[valid].astype(int)
    return spots


def phase_statistics(spots):
    """All 15 positions, with explicit zero support for absent phases."""
    columns = ["phase", "count", "median_us", "q25_us", "q75_us", "min_us", "max_us", "recordings"]
    rows = []
    for phase in range(15):
        selected = spots.loc[spots.phase15.eq(phase)] if not spots.empty else spots
        values = selected.full_error_us.to_numpy(float) if len(selected) else np.array([])
        quantiles = np.quantile(values, [.5, .25, .75, 0, 1]) if len(values) else [np.nan]*5
        rows.append([phase, len(values), *quantiles, selected.report_id.nunique() if len(values) else 0])
    return pd.DataFrame(rows, columns=columns)


def _phase_central_ranges(spots):
    if spots.empty:
        return {}
    quantiles = spots.groupby("phase15").full_error_us.quantile([.005, .995]).unstack()
    margin = np.maximum((quantiles[.995]-quantiles[.005])*.025, .01)
    return dict(zip(quantiles.index, zip(quantiles[.005]-margin, quantiles[.995]+margin)))


def full_phase_distribution_ranges(spots):
    """Enclose each phase's pooled central 99% in its group's shared range."""
    ranges = _phase_central_ranges(spots)
    grouped = {}
    for name, phases in DISTRIBUTION_GROUPS.items():
        available = [ranges[phase] for phase in phases if phase in ranges]
        if available:
            grouped[name] = (min(low for low, _ in available), max(high for _, high in available))
    return grouped


def full_phase_distribution_data(spots, bins=60, *, ranges=None):
    """Use grouped pooled limits and retain tails in each phase's denominator."""
    if spots.empty:
        return None
    ranges = full_phase_distribution_ranges(spots) if ranges is None else ranges
    panels = []
    for name, phases in DISTRIBUTION_GROUPS.items():
        xlim = ranges.get(name)
        edges = np.linspace(*xlim, bins+1) if xlim is not None else np.array([])
        group = []
        peak = 0.
        for phase in phases:
            values = spots.loc[spots.phase15.eq(phase), "full_error_us"].to_numpy(float)
            if len(values):
                counts, _ = np.histogram(values, edges)
                below, above = int((values < edges[0]).sum()), int((values > edges[-1]).sum())
                if int(counts.sum())+below+above != len(values):
                    raise ValueError("Period histogram lost observations")
                peak = max(peak, int(counts.max())/len(values)*100)
                median = float(np.median(values))
            else:
                counts, below, above, median = np.zeros(max(len(edges)-1, 0), dtype=int), 0, 0, None
            group.append(dict(phase=phase, count=len(values), counts=counts.tolist(),
                              below_count=below, above_count=above, median_us=median,
                              edges_us=edges.tolist(), xlim_us=xlim))
        for panel in group:
            panel["ylim_percent"] = [0., max(1., 1.14*peak)]
        panels.extend(group)
    return dict(count=len(spots), quantile_probabilities=[.005, .995],
                scale_rule="Envelope of the pooled central 99% at each phase within its group, with a 2.5% phase margin (minimum 0.01 µs)",
                normalization="Counts divided by all eligible observations at the phase, including tails",
                x_groups_us=ranges, panels=panels)


def phase_history_table(history, scope, *, weekly=False):
    """Project the explorer bins onto the established export shape."""
    columns = ["report_id", "analysis_epoch", "run", "phase15", "bin_utc", "count",
               "median_us", "q25_us", "q75_us", "min_us", "max_us"]
    for label in ("median", "min", "max"):
        columns += [f"{label}_source_row", f"{label}_seq", f"{label}_receipt_utc", f"{label}_observed_us"]
    fields = history["weekly"]["columns"] if weekly else history["columns"]
    key = "weekly_points" if weekly else "points"
    frames = []
    for part in history["parts"]:
        if (scope != "all" and part["id"] != scope) or not part[key]:
            continue
        bins = pd.DataFrame(part[key], columns=fields)
        bins["report_id"] = part["id"]
        bins["analysis_epoch"] = part["id"] + ":e" + bins.epoch.astype(str)
        bins["min_observed_us"] = bins.min_us
        bins["max_observed_us"] = bins.max_us
        names = {f"{kind}_utc": f"{kind}_receipt_utc" for kind in ("median", "min", "max")}
        frames.append(bins.rename(columns={"phase": "phase15", **names}))
    return pd.concat(frames, ignore_index=True)[columns] if frames else pd.DataFrame(columns=columns)


def complete_cycle_data(products):
    """Native anchored cycles, with exact phase-sum and baseline checks."""
    cycles = products.get("cycles", pd.DataFrame()).copy()
    if cycles.empty:
        return cycles
    cycles = cycles.loc[cycles.accepted_alignment.eq(True)].copy()
    phases = [f"phase{phase}_us" for phase in range(15)]
    departures = [f"phase{phase}_departure_us" for phase in range(15)]
    if cycles.empty:
        return cycles
    values = cycles[phases].to_numpy(float)
    changes = cycles[departures].to_numpy(float)
    if not np.isfinite(values).all() or not np.isfinite(changes).all():
        raise ValueError("Non-finite complete-cycle contribution")
    if not np.allclose(values.sum(axis=1), cycles.cycle_error_us, rtol=0, atol=1e-7):
        raise ValueError("Signed complete-cycle nominal contributions do not sum")
    if not np.allclose(changes.sum(axis=1), cycles.comparison_error_us, rtol=0, atol=1e-7):
        raise ValueError("Signed complete-cycle departures do not sum")
    if not np.allclose(values.sum(axis=1)-changes.sum(axis=1),
                       cycles.reference_sum_phase_medians_us, rtol=0, atol=1e-7):
        raise ValueError("Signed complete-cycle phase baseline is inconsistent")
    return cycles


def _figure(relative, title, caption=""):
    url = escape(relative.as_posix(), quote=True)
    return (f'<figure><a href="{url}"><img loading="lazy" src="{url}" '
            f'alt="{escape(title, quote=True)}"></a><figcaption><strong>{escape(title)}.</strong> '
            f'{caption}</figcaption></figure>')


def _save(fig, path):
    from matplotlib import pyplot as plt
    fig.savefig(path, dpi=125)
    plt.close(fig)


def _profile_charts(stats, by_recording, directory, colours, labels):
    from matplotlib.lines import Line2D
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    pooled_style = dict(color="#172a38", marker="D", markersize=4.5, linestyle="none")
    recording_styles = {}
    colour_uses = Counter()
    markers = ("o", "s", "^", "v")
    for index, pid in enumerate(by_recording.report_id.unique()):
        colour = colours.get(pid, f"C{index % 10}")
        marker = markers[colour_uses[colour] % len(markers)]
        colour_uses[colour] += 1
        recording_styles[pid] = dict(color=colour, marker=marker, markersize=4.5,
                                     linestyle="none", alpha=.8)
    columns = min(5, len(recording_styles)+1)
    legend_rows = (len(recording_styles)+columns)//columns
    valid = stats.loc[stats["count"].gt(0)]
    view_names = ("Phase 0", "Phase 1", "Phases 2–14")
    for comparison, filename, title in (
            (False, "full_phase_profile", "Median period error and 25–75% interval by cycle position"),
            (True, "full_phase_recording_comparison", "Median period error by cycle position and recording")):
        fig = plt.figure(figsize=(12.5, 3.4+.33*legend_rows if comparison else 3.4),
                         layout="constrained")
        heights = [3.4, .33*legend_rows] if comparison else [3.4]
        grid = fig.add_gridspec(len(heights), 3, width_ratios=[1.4, 1.4, 6.2],
                               height_ratios=heights)
        for col, (phases, name) in enumerate(zip(PROFILE_GROUPS, view_names)):
            ax = fig.add_subplot(grid[0, col])
            selected = valid.loc[valid.phase.isin(phases)]
            recordings = by_recording.loc[by_recording.phase.isin(phases) & by_recording["count"].gt(0)]
            if not selected.empty:
                bounds = pd.concat([selected.q25_us, selected.q75_us, recordings.median_us])
                low, high = float(bounds.min()), float(bounds.max())
                pad = max((high-low)*.13, .01)
                ax.set_ylim(low-pad, high+pad)
                if comparison:
                    for pid, group in recordings.groupby("report_id", sort=False):
                        ax.plot(group.phase, group.median_us, **recording_styles[pid])
                ax.errorbar(selected.phase, selected.median_us,
                            yerr=np.vstack([selected.median_us-selected.q25_us,
                                            selected.q75_us-selected.median_us]),
                            capsize=4, lw=1.5, zorder=3, **pooled_style)
            else:
                ax.text(.5, .5, "No eligible observations", ha="center", transform=ax.transAxes, fontsize=8)
                ax.set_yticks([])
            ax.set(title=name, xticks=phases, xlim=(phases[0]-.6, phases[-1]+.6))
            if not selected.empty:
                ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
                ax.ticklabel_format(axis="y", useOffset=False)
            ax.grid(axis="y", alpha=.18)
            ax.spines[["top", "right"]].set_visible(False)
        if comparison:
            key = fig.add_subplot(grid[1, :])
            key.set_axis_off()
            handles = [Line2D([], [], label=labels.get(pid, str(pid)).split(" · ")[0], **style)
                       for pid, style in recording_styles.items()]
            handles.append(Line2D([], [], label="Pooled median", **pooled_style))
            key.legend(handles=handles, ncol=columns, loc="center", frameon=False, fontsize=9)
        fig.suptitle(title)
        fig.supylabel("Full period minus nominal (µs)", fontsize=10)
        fig.supxlabel("Mechanical period position from the accepted impulse", fontsize=10)
        _save(fig, directory/f"{filename}.png")


def _distribution_chart(data, path):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    fig = plt.figure(figsize=(15, 17.5), layout="constrained")
    grid = fig.add_gridspec(8, 3, height_ratios=[1, .13, 1, .13, 1, 1, 1, 1])
    cells = [(0, 0), (0, 1), (2, 0), (2, 1), (2, 2)]
    cells.extend((row, col) for row in range(4, 8) for col in range(3))
    for row, name in ((1, "2–4"), (3, "5–14")):
        heading = fig.add_subplot(grid[row, :])
        heading.set_axis_off()
        heading.text(0, .5, "Phases "+name+" · shared scale", va="center", weight="bold", fontsize=12)
    for cell, panel in zip(cells, data["panels"]):
        ax = fig.add_subplot(grid[cell])
        if panel["count"]:
            ax.stairs(np.asarray(panel["counts"])/panel["count"]*100, panel["edges_us"],
                      fill=True, color=PHASE_COLORS[panel["phase"]], alpha=.8)
            if panel["xlim_us"][0] <= panel["median_us"] <= panel["xlim_us"][1]:
                ax.axvline(panel["median_us"], color="#172a38", lw=1)
            for name, x, align, arrow in (("below_count", .01, "left", "◀"),
                                          ("above_count", .99, "right", "▶")):
                count = panel[name]
                if not count:
                    continue
                tail = f'{count:,} · {100*count/panel["count"]:.3g}%'
                ax.text(x, .97, f"{arrow} {tail}" if align == "left" else f"{tail} {arrow}",
                        transform=ax.transAxes, ha=align, va="top", fontsize=8, color="#8a4219",
                        bbox=dict(facecolor="white", edgecolor="none", alpha=.94, pad=1.))
        else:
            ax.text(.5, .5, "No eligible observations", ha="center", transform=ax.transAxes)
        ax.set_title(f'Phase {panel["phase"]} · n={panel["count"]:,}', loc="left", fontsize=10)
        if panel["xlim_us"] is not None:
            ax.set(xlim=panel["xlim_us"], ylim=panel["ylim_percent"],
                   xlabel="Full period minus nominal (µs)", ylabel="Observations / bin (%)")
            ax.xaxis.set_major_locator(MaxNLocator(nbins=4))
            ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
            ax.grid(axis="y", alpha=.15)
        else:
            ax.set(xticks=[], yticks=[])
        ax.spines[["top", "right"]].set_visible(False)
        ax.tick_params(labelsize=8)
    fig.suptitle("Full-period distributions by mechanical phase · pooled central 99% ranges")
    _save(fig, path)


def _history_chart(history, seconds, path, colours, ranges):
    from matplotlib import dates as mdates, pyplot as plt
    from matplotlib.ticker import MaxNLocator

    fig, axes = plt.subplots(5, 3, figsize=(15, 15), sharex=True, layout="constrained")
    low, high = float(history.bin_utc.min()), float(history.bin_utc.max())
    margin = max(seconds/2, (high-low)*.025)
    date_format = "%d %b" if seconds >= 86400 or high-low+2*margin >= 86400*2 else "%d %b\n%H:%M"
    locator = mdates.AutoDateLocator(tz="UTC", minticks=4, maxticks=7)
    axes.flat[0].xaxis.set_major_locator(locator)
    axes.flat[0].xaxis.set_major_formatter(mdates.DateFormatter(date_format, tz="UTC"))
    axes.flat[0].set_xlim(pd.to_datetime([low-margin, high+margin], unit="s", utc=True))
    for phase, ax in enumerate(axes.flat):
        selected = history.loc[history.phase15.eq(phase)]
        for (pid, epoch, run), group in selected.groupby(["report_id", "analysis_epoch", "run"], sort=False):
            group = group.sort_values("bin_utc")
            colour = colours.get(pid, "#147b92")
            # Even within a valid run, empty clock buckets interrupt the trace.
            sections = group.bin_utc.diff().ne(seconds).cumsum()
            for _, section in group.groupby(sections):
                x = pd.to_datetime(section.bin_utc, unit="s", utc=True)
                ax.vlines(x, section.min_us, section.max_us, color=colour, lw=.6, alpha=.25)
                ax.plot(x, section.median_us, ".-", color=colour, lw=.8, ms=3)
        ax.set_title(f"Phase {phase}", loc="left", fontsize=10)
        ax.tick_params(axis="both", labelsize=8, labelbottom=True)
        ax.grid(axis="y", alpha=.15)
        ax.spines[["top", "right"]].set_visible(False)
        if selected.empty:
            ax.text(.5, .5, "No eligible observations", ha="center", transform=ax.transAxes)
            ax.set_yticks([])
            continue
        low, high = ranges[phase]
        ax.set_ylim(low, high)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.ticklabel_format(axis="y", useOffset=False)
        pad = (high-low)*.035
        for outside, y, marker in ((selected.min_us.lt(low), low+pad, "v"),
                                   (selected.max_us.gt(high), high-pad, "^")):
            times = pd.to_datetime(selected.loc[outside, "bin_utc"], unit="s", utc=True)
            if len(times):
                ax.plot(times, np.full(len(times), y), ls="none", marker=marker,
                        color="#8a4219", ms=3, alpha=.65, zorder=4)
    label = "Weekly (Monday UTC)" if seconds == 604800 else "Five-minute UTC"
    fig.suptitle(f"{label} phase evolution · median and observed range")
    fig.supxlabel("Source receipt UTC", fontsize=10)
    fig.supylabel("Full period minus nominal (µs)", fontsize=10)
    _save(fig, path)


def phase_history_exports(history, out, scope, colours):
    """Preserve printable charts and source-linked downloads from the explorer bins."""
    relative = Path("assets/charts")/scope
    directory = Path(out)/relative
    parts = [p for p in history["parts"] if scope == "all" or p["id"] == scope]
    phase_column = history["columns"].index("phase")
    values_column = history["columns"].index("values_us")
    samples = [(row[phase_column], row[values_column]) for part in parts for row in part["points"]]
    if not samples:
        return ""
    phases, values = zip(*samples)
    ranges = _phase_central_ranges(pd.DataFrame({"phase15": np.repeat(phases, [len(rows) for rows in values]),
                                               "full_error_us": np.concatenate(values)}))
    directory.mkdir(parents=True, exist_ok=True)
    links = []
    for weekly, name, title in ((False, "five_minute", "Five-minute"), (True, "weekly", "Weekly")):
        seconds = history["weekly"]["bin_seconds"] if weekly else history["bin_seconds"]
        table = phase_history_table(history, scope, weekly=weekly)
        stem = f"full_phase_{name}_history"
        table.to_csv(directory/f"{stem}.csv.gz", index=False, compression={"method": "gzip", "compresslevel": 1})
        _history_chart(table, seconds, directory/f"{stem}.png", colours, ranges)
        links.append(f'<li>{title} phase history · <a href="{relative.as_posix()}/{stem}.csv.gz">'
                     f'Counts, quartiles, extrema and source rows (CSV)</a> · '
                     f'<a href="{relative.as_posix()}/{stem}.png">Printable chart (PNG)</a></li>')
    return '<details><summary>Phase history exports</summary><ul>' + ''.join(links) + '</ul></details>'


def _cycle_charts(cycles, directory):
    from matplotlib import pyplot as plt
    from matplotlib.patches import Patch
    from .contributions import _draw

    groups = list(cycles.groupby(["report_id", "analysis_epoch"], sort=False))
    for mode, suffix, title in (("nominal", "_us", "Signed cycle contributions vs nominal"),
                                ("comparison", "_departure_us", "Signed cycle contributions vs own segment phase medians")):
        # Full-width facets preserve each recording's own elapsed origin, and do
        # not imply that unrelated starts or receipt clocks are simultaneous.
        fig = plt.figure(figsize=(14, 1.2+3.7*len(groups)), layout="constrained")
        grid = fig.add_gridspec(len(groups)+1, 1, height_ratios=[.25]+[1]*len(groups))
        legend = fig.add_subplot(grid[0])
        legend.set_axis_off()
        legend.legend(handles=[Patch(facecolor=colour, label=f"Phase {p}") for p, colour in enumerate(PHASE_COLORS)],
                      ncol=8, loc="center", fontsize=8, frameon=False)
        for index, ((pid, epoch), group) in enumerate(groups):
            ax = fig.add_subplot(grid[index+1])
            group = group.sort_values("elapsed_mid_s", kind="stable")
            run_break = (group.run.ne(group.run.shift()) | group.start_seq.diff().ne(15)
                         | group.source_first.diff().ne(15))
            indices = np.arange(len(group))
            runs = [indices[run_break.cumsum().to_numpy() == rid] for rid in run_break.cumsum().unique()]
            native = dict(t=group.elapsed_mid_s.to_numpy(float), runs=runs,
                          nominal_s=float(group.nominal_s.iloc[0]))
            values = group[[f"phase{phase}{suffix}" for phase in range(15)]].to_numpy(float)
            _draw(ax, native, values, PHASE_COLORS)
            number, segment = str(pid).split('-')[-1], str(epoch).rsplit(':e', 1)[-1]
            recording = f"Recording {int(number)}" if number.isdigit() else str(pid)
            section = str(int(segment) + 1) if segment.isdigit() else segment
            ax.set_title(f"{recording} · segment {section} · {len(group):,} complete cycles", loc="left", fontsize=10)
        fig.suptitle(title, fontsize=14)
        _save(fig, directory/f"pooled_signed_cycle_{mode}.png")


def phase_diagnostics(parts, products, out, scope, colours, labels=None, distribution_ranges=None):
    """Write scope-local mechanical phase/contribution figures and exports."""
    if not scope or Path(scope).name != scope or scope in {".", ".."}:
        raise ValueError("Invalid phase diagnostic scope")
    spots = eligible_spots(products)
    body = ('<h3>Full-period phase pattern</h3>'
            '<p>Mechanical phases 0–14 use each recording’s frozen accepted impulse anchor. '
            'Every eligible selected full-period observation contributes; recordings are weighted by their actual observations.</p>')
    if spots.empty:
        return body+'<p>No eligible impulse-aligned full-period observations in this selection. Missing and unanchored phases are not inferred.</p>'
    body += '<p><a href="#swing-history">Explore how these phases change over time</a></p>'
    relative = Path("assets/charts")/scope
    directory = Path(out)/relative
    directory.mkdir(parents=True, exist_ok=True)
    colours = colours if isinstance(colours, dict) else {}
    stats = phase_statistics(spots)
    stats.to_csv(directory/"full_phase_statistics.csv", index=False)
    spots.to_csv(directory/"full_phase_observations.csv.gz", index=False,
                 compression={"method": "gzip", "compresslevel": 1})
    by_recording = pd.concat([phase_statistics(group).assign(report_id=pid)
                              for pid, group in spots.groupby("report_id", sort=False)], ignore_index=True)
    by_recording.to_csv(directory/"full_phase_recording_statistics.csv", index=False)
    _profile_charts(stats, by_recording, directory, colours, labels or {})
    profile_caption = (f'{len(spots):,} observations. Dark diamonds mark the pooled medians and whiskers show '
                       'the middle 50%. Phases 0 and 1 have their own vertical scales. Phases 2–14 share a scale.')
    profile = _figure(relative/"full_phase_profile.png", "Median period error and 25–75% interval by cycle position", profile_caption)
    if by_recording.report_id.nunique() > 1:
        overlay = _figure(relative/"full_phase_recording_comparison.png", "Median period error by cycle position and recording",
                          profile_caption + ' Coloured markers show each recording’s median.')
        body += chart_switcher([("Phase profile", [("pooled", "Pooled median and spread"),
                                                   ("recordings", "Add recording medians")])],
                               [("pooled", profile), ("recordings", overlay)])
    else:
        body += profile
    distribution = full_phase_distribution_data(spots, ranges=distribution_ranges)
    (directory/"full_phase_distributions.json").write_text(json.dumps(distribution, allow_nan=False, indent=2)+"\n")
    _distribution_chart(distribution, directory/"full_phase_distributions.png")
    body += '<details><summary>Distributions at all 15 period positions</summary>'
    body += _figure(relative/"full_phase_distributions.png", "Period distributions at all 15 positions",
                    'Phases 0 and 1 have separate scales. Phases 2–4 share a scale, as do phases 5–14. '
                    'Each group’s horizontal range covers the pooled central 99% of each phase, with a small margin, '
                    'and stays fixed across recording views. Arrows give the count and percentage beyond each edge. '
                    'All eligible observations contribute to the denominator. Solid lines mark medians within the view.')
    body += f'<p><a href="{relative.as_posix()}/full_phase_distributions.json">Histogram counts, tails and exact axis limits (JSON)</a></p></details>'
    body += (f'<details><summary>Period measurements by cycle position</summary><ul>'
             f'<li><a href="{relative.as_posix()}/full_phase_statistics.csv">Pooled counts, medians, quartiles and extrema (CSV)</a></li>'
             f'<li><a href="{relative.as_posix()}/full_phase_recording_statistics.csv">Recording counts and phase statistics (CSV)</a></li>'
             f'<li><a href="{relative.as_posix()}/full_phase_observations.csv.gz">Eligible periods by cycle position and original source identities (compressed CSV)</a></li>'
             f'<li><a href="{relative.as_posix()}/full_phase_profile.png">Pooled profile (PNG)</a></li>'
             f'<li><a href="{relative.as_posix()}/full_phase_recording_comparison.png">Profile with recording medians (PNG)</a></li>'
             '</ul></details>')
    body += '<h3>Signed contributions to complete cycles</h3>'
    cycles = complete_cycle_data(products)
    if cycles.empty:
        body += '<p>No complete anchored consecutive 15-period cycles in this selection. A phase profile can remain supported without complete cycles.</p>'
    else:
        cycles.to_csv(directory/"pooled_signed_cycle_values.csv.gz", index=False,
                      compression={"method": "gzip", "compresslevel": 1})
        _cycle_charts(cycles, directory)
        body += (f'<p>{len(cycles):,} complete anchored cycles. Each panel shows one recording and continuous segment. '
                 'Coloured bars show the signed phase contributions. The black line shows their sum and breaks at missing cycles.</p>')
        nominal = _figure(relative/"pooled_signed_cycle_nominal.png", "Signed cycle contributions vs nominal",
                          'The baseline for each phase is the nominal full period. The black line shows the measured cycle duration minus 15 nominal full periods.')
        comparison = _figure(relative/"pooled_signed_cycle_comparison.png", "Signed cycle contributions vs segment phase medians",
                             'The baseline for each phase is its median from complete cycles in that segment. The black line subtracts the sum of those 15 phase medians from the measured cycle duration.')
        body += chart_switcher([("Contribution baseline", [("nominal", "Nominal full period"),
                                                           ("segment", "Continuous segment phase medians")])],
                               [("nominal", nominal), ("segment", comparison)])
        body += (f'<details><summary>Complete-cycle contribution exports and source identities</summary><ul>'
                 f'<li><a href="{relative.as_posix()}/pooled_signed_cycle_values.csv.gz">Cycle contributions, departures, source rows, sequences, runs and baseline sums (compressed CSV)</a></li>'
                 f'<li><a href="{relative.as_posix()}/pooled_signed_cycle_nominal.png">Nominal baseline chart (PNG)</a></li>'
                 f'<li><a href="{relative.as_posix()}/pooled_signed_cycle_comparison.png">Segment phase medians chart (PNG)</a></li>'
                 '</ul></details>')
    return body
