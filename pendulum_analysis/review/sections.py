"""Scoped report sections built from eligible local products in the saved run."""
from html import escape
from pathlib import Path
import re
import shutil

import numpy as np
import pandas as pd


def table(headers, rows):
    def cells(tag, values):
        return "<tr>" + "".join(f"<{tag}>{escape(str(value))}</{tag}>" for value in values) + "</tr>"
    return '<div class="scroll-table"><table><thead>' + cells("th", headers) + "</thead><tbody>" + "".join(
        cells("td", row) for row in rows) + "</tbody></table></div>"


def available_figures(root, scope, folder, specs):
    figures = []
    for pattern, title in specs:
        for image in sorted((folder / "plots").glob(pattern)):
            destination = Path("assets") / "charts" / scope / image.name
            (root / destination.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(image, root / destination)
            url, label = escape(destination.as_posix(), quote=True), escape(title)
            figures.append(f'<figure><figcaption>{label}</figcaption><a href="{url}"><img loading="lazy" src="{url}" alt="{label}"></a></figure>')
    return "".join(figures)


def held_out_sessions(hourly, sessions):
    """Predict whole later recordings using only earlier observations under the same rating."""
    h = hourly.loc[(hourly.response_kind == "swing_period_us") & (hourly.channel == "temperature_density")
                   & hourly.eligible.eq(True)].dropna(subset=["temperature_C","density_kg_m3","response","receipt_utc"]).copy()
    h["session"] = h.analysis_epoch.str.split(":").str[0].map(sessions)
    results = []
    for (session, regime), test in h.dropna(subset=["session"]).groupby(["session","regime"]):
        if regime == "unclassified" or len(test) < 12:
            continue
        # Only fully earlier recordings, including when one receiver identity spans multiple parts.
        last = h.groupby("session").receipt_utc.max()
        train = h[(h.regime == regime) & h.session.isin(last[last < test.receipt_utc.min()].index)]
        if len(train) < 24:
            continue
        fields = ["temperature_C","density_kg_m3"]
        x = train[fields].to_numpy()
        weights = train.samples.to_numpy(dtype=float)
        mean = np.average(x, axis=0, weights=weights)
        sd = np.sqrt(np.average((x-mean)**2, axis=0, weights=weights))
        if np.any(sd <= 0):
            continue
        design = np.column_stack([np.ones(len(train)), (x-mean)/sd])
        weighted = design*np.sqrt(weights[:,None])
        if np.linalg.matrix_rank(weighted) < 3 or np.linalg.cond(weighted)>30:
            continue
        coef = np.linalg.lstsq(weighted, train.response * np.sqrt(weights), rcond=None)[0]
        pred = coef[0] + ((test[fields].to_numpy()-mean)/sd) @ coef[1:]
        base = np.average(train.response, weights=weights)
        errors = [(test.response-pred)**2,(test.response-base)**2]
        results.append(dict(session=session, regime=regime, train_hours=len(train), hours=len(test),
                            model=np.sqrt(np.average(errors[0], weights=test.samples)),
                            baseline=np.sqrt(np.average(errors[1], weights=test.samples))))
    return results


def environmental(run, part, transfers, chart=""):
    pooled = part is None
    if pooled:
        path = run / "swing_analysis/csv/pooled_environment_models.csv"
    else:
        path = part["folder"] / "csv/swing_environment_all_validation.csv"
    if not path.is_file() or path.stat().st_size < 3:
        return "<p>Insufficient matched hours for a later-hour comparison.</p>"
    frame = pd.read_csv(path)
    if pooled:
        frame = frame[(frame.response_kind == "swing_period_us") & frame.validation_status.eq("available")]
        fields = ("test_rmse","test_baseline_rmse")
    else:
        frame = frame[frame.status.eq("available")]
        fields = ("model_rmse","constant_rmse")
    labels = {"temperature_density":"Temperature and air density", "temperature_C":"Temperature",
              "humidity_pct":"Humidity", "pressure_hPa":"Pressure", "joint_sensors":"Three sensors", "all_three":"Three sensors"}
    rows = []
    lead = ""
    for _, row in frame.iterrows():
        if row.channel not in labels:
            continue
        error, baseline = (float(row[k]) for k in fields)
        if not (np.isfinite(error) and np.isfinite(baseline)):
            continue
        label = labels[row.channel]
        if not pooled and frame.epoch.nunique() > 1:
            label += f" · continuous segment {int(row.epoch)+1}"
        rows.append([label,int(row.test_hours),f"{error:.2f}",f"{baseline:.2f}"])
        if row.channel == "temperature_density" and baseline > 0 and not lead:
            change = 100*(error/baseline-1)
            lead = (f"<p>Temperature and air density gave <strong>{abs(change):.0f}% "
                    f"{'higher' if change>0 else 'lower'} prediction error</strong> than a constant rate "
                    f"over {int(row.test_hours)} later hourly observations.</p>")
    if not rows:
        return "<p>Insufficient matched hours for a later-hour comparison.</p>"
    label = 'Later-hour prediction checks · model plot and equation' if chart else 'Later-hour prediction checks'
    html = ('<p>These checks ask whether temperature and air density explain enough of the rate variation to predict later measurements. '
            'Lower prediction error than the constant-rate comparison supports that use.</p>'
            + lead + f'<details><summary>{label}</summary>' + chart + table(
        ["Model","Test hours","Model error (µs)","Constant error (µs)"],rows)
            )
    html += "<p>Errors are root mean square differences in full period. Training uses earlier hours. Compare each model with its own matched constant.</p></details>"
    available = [x for x in transfers if pooled or x["session"] == part["session"]]
    if available:
        html += '<details><summary>Prediction on whole later recordings</summary><p>Fit temperature and air density using earlier recordings at the same rating setting. The constant uses those same training hours. At least 24 training and 12 test hours are required.</p>'
        html += table(["Held-out recording", "Setting", "Train hours", "Test hours", "Model error (µs)", "Constant error (µs)"],
                      [[r["session"],r["regime"],r["train_hours"],r["hours"],f'{r["model"]:.2f}', f'{r["baseline"]:.2f}'] for r in available]) + '</details>'
    return html


def half_phase_profiles(passages, profile):
    """Pool the actual contributing halves at their verified mechanical position."""
    from .half_phase_distributions import shared_distribution_spec

    if profile.name != 'synchronome' or passages.empty:
        return {}, pd.DataFrame(), None
    halves = passages.loc[passages.phase.notna(),['part','source_row','side','phase','error','reference',
                                                 'utc','epoch','run','setting','speed_mm_s','amplitude_deg']].copy()
    halves['phase'] = halves.phase.astype(int)
    if halves.empty:
        return {}, halves, None
    baseline = halves.loc[halves.reference].groupby('phase').error.median()
    profiles = {}
    for pid, h in [('all', halves), *halves.groupby('part')]:
        g = h.groupby('phase')
        frame = g.error.agg(count='size', median_us='median')
        frame['aligned_side'] = np.where(frame.index%2==0, 'tick', 'tock')
        frame['reference_us'] = baseline
        frame['change_us'] = frame.median_us - frame.reference_us
        frame['tick'] = h.loc[h.side.eq('tick')].groupby('phase').size().reindex(frame.index,fill_value=0)
        frame['tock'] = frame['count'] - frame.tick
        frame['sessions'] = g.part.nunique()
        profiles[pid] = frame
    return profiles, halves, shared_distribution_spec(halves, list(profiles))


def aligned_profile_section(parts, phase_data, out, scope, colours, *, include_motion=True):
    from matplotlib import pyplot as plt
    from .half_phase_chart import half_phase_chart, motion_phase_charts, reference_history_chart
    from .half_phase_distributions import half_phase_distributions

    profiles, halves, distribution_scales = phase_data

    audits = [p['alignment'] for p in parts if scope in ('all', p['id'])]
    def total(key):
        return sum(a[key] for a in audits)
    coverage = (f'<p><strong>{total("halves"):,} swings from {total("aligned"):,} verified pairs.</strong> '
                f'{total("adjacent_rows"):,} pairs use the tock from one record and the tick from the next. '
                f'{total("lost_to_pairing"):,} otherwise usable source pairs could not be re-paired across an edge or boundary. '
                f'{total("unanchored"):,} usable periods have no accepted impulse anchor.</p>')
    evidence = '<details><summary>Source pairing and coverage by recording</summary>' + table(
        ['Recording','Recorded periods','Source timing ineligible','Lost to re-pairing','Valid, no anchor','Same-row pairs','Adjacent-row pairs','Aligned swings'],
        [[a[k] for k in ('dataset','recorded','uncalibrated','lost_to_pairing','unanchored','same_row','adjacent_rows','halves')] for a in audits]) + '</details>'
    if scope not in profiles:
        return (coverage + '<p>Aligned motion profiles and distributions at all 30 swing positions require an accepted impulse anchor. '
                'The time series in General horology combines both directions for this session.</p>' + evidence)
    stats = profiles[scope]
    base = Path('assets/charts') / scope
    (out/base).mkdir(exist_ok=True,parents=True)
    stats.to_csv(out/base/'mechanical_half_phases.csv')
    primary = ('<h3>Half-period change from the reference</h3>'
               '<p>Compare the same position in the impulse cycle to see where timing has shifted. '
               'Opposing tick and tock changes can cancel in the full period.</p>' + half_phase_chart(halves, out, scope))
    if include_motion:
        primary += ('<h3>Motion through the impulse cycle</h3>'
                    '<p>Passage speed and swing arc show how motion varies around the impulse and between recordings.</p>'
                    + motion_phase_charts(halves, out, scope))
    else:
        primary += '<p><a href="#motion-by-phase">Explore optical motion by phase</a>.</p>'
    distributions = ('<h3>Individual swing-duration distributions</h3>'
                     '<p>Check whether each median represents one tight cluster, a broad spread or several distinct timing levels.</p>'
                     + half_phase_distributions(halves,out,scope,distribution_scales))
    comparison = ''
    if scope == 'all':
        fig, ax = plt.subplots(figsize=(10,3.6),layout='constrained')
        for pid, part in profiles.items():
            if pid != 'all':
                ax.plot(part.index,part.change_us,ls='',marker='.',ms=5,alpha=.8,color=colours[pid],label='Recording '+str(int(pid.split('-')[-1])))
        ax.axhline(0, color='#688087',lw=.8)
        ax.plot(stats.index,stats.change_us,ls='',marker='D',ms=4.2,color='#172a38',label='Pooled')
        ax.set(xlabel='Mechanical swing position from the inferred impulse',ylabel='Median change vs.\nreference (µs)',xticks=np.arange(0,stats.index.max()+1,2))
        ax.spines[['right','top']].set_visible(False)
        ax.grid(axis='y',alpha=.15)
        ax.legend(ncol=4,fontsize=8)
        chart = base/'half_phase_session_comparison.png'
        fig.savefig(out/chart,dpi=125);plt.close(fig)
        counts = halves.loc[halves.reference].groupby('part').size()
        shares = ', '.join(f'Recording {int(pid.split("-")[-1])} ({n/counts.sum():.1%})'
                           for pid, n in counts.items())
        comparison = (f'<details><summary>Compare recording medians at each swing position</summary><figure>'
                      f'<img loading="lazy" src="{chart.as_posix()}" alt="Median timing change by swing position and recording">'
                      '<figcaption>Zero is the reference-window median at each swing position. '
                      f'The reference halves come from {shares}. Each coloured dot uses a whole recording. '
                      'Each diamond pools all verified halves at that position. Positive values mean a longer half-period '
                      'than the reference.</figcaption></figure>')
        history = reference_history_chart(halves, stats.reference_us, out/base)
        if history:
            comparison += (f'<figure><img loading="lazy" src="{history.relative_to(out).as_posix()}" '
                           'alt="Aligned tick and tock changes through the reference window">'
                           '<figcaption>Each dot is a three-hour median for one swing position. '
                           'The solid tick and dashed tock lines show the median of the 15 phase medians in each direction. '
                           'Separate runs and sessions have separate traces.</figcaption></figure>')
        comparison += '</details>'
    return (coverage + primary + distributions + comparison + evidence
            + f'<details><summary>Measurements for each mechanical swing position</summary><p><a href="{(base/"mechanical_half_phases.csv").as_posix()}">Download swing position measurements (CSV)</a></p>'
            + table(['Swing position','Aligned swing','Recorded ticks','Recorded tocks','Sessions','Median error (µs)','Reference (µs)','Change (µs)'],
                    [[i,r.aligned_side,int(r.tick),int(r.tock),int(r.sessions),f'{r.median_us:+.1f}',f'{r.reference_us:+.1f}',f'{r.change_us:+.1f}'] for i,r in stats.iterrows()]) + '</details>')


def mechanical(parts, profile, reference, out, scope, folder, profiles, colours):
    if profile.name != "synchronome":
        return ""
    n = profile.cycle_events
    bins = np.arange(n)
    base = []
    current = []
    anchor_rows = []
    for part in parts:
        f = part["frame"]
        aligned = f.calibrated_valid & f.impulse_aligned.fillna(False)
        # An odd anchor can straddle two original source records.
        upper = f["receipt_utc"]
        if "tick_source_row" in f and "tock_source_row" in f:
            receipts = f.set_index("source_row").receipt_utc
            lower = np.minimum(f.tick_source_row.map(receipts), f.tock_source_row.map(receipts))
            upper = np.maximum(f.tick_source_row.map(receipts), f.tock_source_row.map(receipts))
        else:
            lower = upper
        selected = f.loc[aligned, ["phase15","full_pps_s"]].copy()
        nominal = part["settings"]["swing_period_s"]
        selected["error"] = (selected.full_pps_s - nominal)*1e6
        in_ref = (lower >= reference[0]) & (upper < reference[1])
        base.append(selected.loc[in_ref.loc[selected.index], ["phase15","error"]])
        if scope == "all" or scope == part["id"]:
            current.append(selected[["phase15","error"]])
            for a in part["summary"]["swings"]["impulse_alignment"].get("epochs",[]):
                anchor_rows.append([part["id"], int(a["epoch"])+1, a["status"], a.get("pairing",""), a.get("matching_windows",0),a.get("stability_windows",0)])
    now = pd.concat(current) if current else pd.DataFrame(columns=["phase15","error"])
    halves = aligned_profile_section(parts,profiles,out,scope,colours)
    if not len(now):
        return '<p>This selection has no accepted mechanical phase anchor. Individual timings remain available under General horology.</p>' + halves
    ref = pd.concat(base).groupby("phase15").error.median().reindex(bins)
    phase = now.groupby("phase15").error.agg(["count","mean","median","std"]).reindex(bins)
    delta = phase["median"] - ref
    available = delta.dropna()
    explanation = ""
    if not available.empty:
        pos = available.abs().idxmax()
        explanation = f'<p>The largest shift in median full period relative to the reference at the same phase is <strong>{available[pos]:+.1f} µs at phase {pos}</strong>.</p>'
    fmt = lambda v: f"{v:+.1f}" if pd.notna(v) else "—"
    rows = [[int(i), int(r["count"]) if pd.notna(r["count"]) else 0, fmt(r["median"]), fmt(ref[i]), fmt(delta[i])] for i,r in phase.iterrows()]
    main_specs = [("phase.png","Period timing through the impulse cycle")] if scope == "all" else [("swing_e*_phase_evolution.png","Change in the phase pattern through this recording")]
    detail_specs = ([("shared_swing_phase_profiles.png","Periods, swings and beam passages by phase · recorded tick/tock labels"),("shared_swing_phase_contributions.png","Signed contributions to each complete cycle"),("shared_swing_motion_pairs.png","Paired passage response · differences use recorded tick minus recorded tock")] if scope=="all" else [
        ("swing_e*_motion_pairs_evolution.png","Change in paired response along the run")])
    return (f'<p>Each impulse cycle spans {n} periods, or {2*n} swings. Phase zero marks an inferred impulse signature.</p>' + halves
            + explanation + available_figures(out,scope,folder,main_specs)
            + '<details><summary>Phase estimates and alignment evidence</summary>'
            + table(["Period position","Periods","Median error (µs)","Reference (µs)","Change (µs)"],rows)
            + table(["Recording identifier","Continuous segment","Alignment","Swing pairing","Matching windows","Windows"],anchor_rows) + '</details>'
            + '<details><summary>Swing position and cycle detail</summary>' + available_figures(out,scope,folder,detail_specs) + '</details>')


def initial_html(template, shell, start_scope, brief, opening_plot):
    """Populate the initial view so previewers can read the report before JS loads."""
    view = shell["scopes"][start_scope]
    html = template.replace("Review · Pendulum timing", escape(shell["title"]))
    html = html.replace('id="title">Pendulum timing report', 'id="title">'+escape(shell["title"]))
    for node, value in {"coverage":escape(shell["coverage"]), "metrics":view["metrics"], "trend":view["trend"],
                        "assessment-content":brief, "context":view["context"], "profile-content":view["mechanical"],
                        "general-evidence":view["general"], "environment":view["environment"], "scope-range":escape(view["span"]),
                        "session-key":shell["legend"], "reference-note":view["referenceNote"]}.items():
        # Every id is unique. Inserts are escaped by the producing section.
        html = re.sub(r'(id="'+node+r'"[^>]*>)(?=<)', lambda match:match[0]+value, html,count=1)
    html = html.replace('<select id="scope"></select>', '<select id="scope"><option>'+escape(shell["labels"][start_scope])+'</option></select>')
    html = html.replace('<div id="general-content"></div>', '<div id="general-content">'+opening_plot+'</div>')
    for key, label in [("pps","PPS · capture clock"),("quality","Data quality and source evidence")]:
        html = html.replace(f'<summary>{label}</summary><div></div>',f'<summary>{label}</summary><div>'+view[key]+'</div>')
    if view["exceptions"]:
        exceptions=''.join('<li>'+escape(e)+'</li>' for e in view["exceptions"])
        html=html.replace('id="exceptions" hidden><summary></summary><ul></ul>',
                          'id="exceptions"><summary>'+escape(view["exceptionTitle"])+'</summary><ul>'+exceptions+'</ul>')
    if not view["mechanical"]:
        html=html.replace('section id="mechanism"', 'section hidden id="mechanism"').replace('a id="profile-link"', 'a hidden id="profile-link"')
    return html
