"""Complete-cycle trends retain local support and actual source receipt bounds."""
from datetime import timezone
from html import escape
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np
import pandas as pd

from .sections import table


def local_trends(part, profile, regimes):
    frame = part["frame"]
    if profile.cycle_events:
        # Rebuild complete cycles from the selected timing frame. Saved motion
        # cycles in legacy archives use exit timing and cannot supply midpoint rates.
        pieces = []
        for epoch, raw in frame.groupby("epoch", sort=False):
            raw = raw.reset_index(drop=True)
            starts = np.flatnonzero(raw.phase15.to_numpy() == 0)
            starts = starts[starts + profile.cycle_events <= len(raw)]
            positions = starts[:, None] + np.arange(profile.cycle_events)
            if not len(positions):
                continue
            good = (raw.calibrated_valid.to_numpy(bool)[positions].all(axis=1)
                    & np.isfinite(raw.full_pps_s.to_numpy()[positions]).all(axis=1)
                    & (raw.phase15.to_numpy()[positions] == np.arange(profile.cycle_events)).all(axis=1)
                    & (np.diff(raw.sequence_extended.to_numpy()[positions], axis=1) == 1).all(axis=1)
                    & (np.diff(raw.source_row.to_numpy()[positions], axis=1) == 1).all(axis=1))
            if "boundary" in raw:
                good &= ~raw.boundary.fillna(False).to_numpy(bool)[positions[:, 1:]].any(axis=1)
            for segment in ("calibration_counter_segment",):
                if segment in raw:
                    values = raw[segment].to_numpy()
                    good &= (values[positions] == values[starts, None]).all(axis=1)
            positions = positions[good]
            if not len(positions):
                continue
            receipts = raw.set_index("source_row").receipt_utc
            first, last = raw.receipt_utc.copy(), raw.receipt_utc.copy()
            if {"tick_source_row", "tock_source_row"}.issubset(raw):
                tick = raw.tick_source_row.map(receipts)
                tock = raw.tock_source_row.map(receipts)
                first, last = np.minimum(tick, tock), np.maximum(tick, tock)
            full = raw.full_pps_s.to_numpy()
            arc = np.full(len(raw), np.nan)
            if {"tick_blocked_pps_s", "tock_blocked_pps_s"}.issubset(raw):
                cfg = part["settings"]
                speed = (cfg.get("optical_path_mm", 3.79) / raw.tick_blocked_pps_s
                         + cfg.get("optical_path_mm", 3.79) / raw.tock_blocked_pps_s) / 2
                arc = np.rad2deg(speed * full / (2 * np.pi * cfg.get("pivot_to_beam_mm", 1242.))).to_numpy()
            begin = positions[:, 0]
            breaks = (np.r_[True, np.diff(raw.source_row.to_numpy()[begin]) != profile.cycle_events]
                      | np.r_[True, np.diff(raw.sequence_extended.to_numpy()[begin]) != profile.cycle_events])
            if "boundary" in raw:
                breaks |= raw.boundary.fillna(False).to_numpy(bool)[begin]
            if "calibration_counter_segment" in raw:
                segments = raw.calibration_counter_segment.to_numpy()[begin]
                breaks |= np.r_[True, segments[1:] != segments[:-1]]
            runs = np.cumsum(breaks)
            pieces.append(pd.DataFrame(dict(first=first.to_numpy()[positions].min(axis=1),
                last=last.to_numpy()[positions].max(axis=1), period=full[positions].mean(axis=1),
                epoch=epoch, series_run=runs, arc=arc[positions].mean(axis=1), n=profile.cycle_events)))
        cycles = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame(
            columns=["first", "last", "period", "epoch", "series_run", "arc", "n"])
    else:
        # The generic accumulated rate uses every eligible period directly.
        raw = frame.loc[frame.calibrated_valid].copy()
        breaks = raw.epoch.ne(raw.epoch.shift()) | raw.sequence_extended.diff().ne(1) | raw.source_row.diff().ne(1)
        cycles = pd.DataFrame({"first":raw.receipt_utc, "last":raw.receipt_utc, "period":raw.full_pps_s,
                               "epoch":raw.epoch, "series_run":breaks.cumsum(), "arc":np.nan,"n":1})
    cycles["part"] = part["id"]
    cycles["regime"] = "unclassified"
    for regime in regimes:
        mask = cycles["first"].ge(regime["start_utc"]) & cycles["last"].lt(regime["end_utc"])
        cycles.loc[mask,"regime"] = regime["id"]
    cycles["duration"] = cycles.period * cycles.n
    return cycles[["first","last","epoch","series_run","period","duration","part","regime","arc","n"]]


def rate(data, target):
    return 86400 * (target * data.n.sum()/data.duration.sum()-1) if len(data) and data.duration.sum() > 0 else np.nan


def _metric(title, value, detail):
    return f'<div><span>{escape(title)}</span><strong>{escape(value)}</strong><small>{escape(detail)}</small></div>'


def opening_swing_history(parts, colours, stage, scope, history):
    """Keep a readable time history in the report for static previewers."""
    selected = [p for p in parts if scope == "all" or p["id"] == scope]
    if not selected:
        return '<p>This selection has no period observations.</p>'
    fig, ax = plt.subplots(figsize=(10.8,3.2),layout="constrained")
    aligned = [p for p in history["parts"] if p["points"] and (scope == "all" or p["id"] == scope)]
    if aligned:
        for part in aligned:
            points = pd.DataFrame(part["points"], columns=history["columns"])
            ax.scatter(pd.to_datetime(points.median_utc,unit="s",utc=True),points.median_us,
                       s=2,color=colours[part["id"]],alpha=.7,linewidths=0)
        count = sum(p["eligible_rows"] for p in aligned)
        caption = (f'Each dot is a five-minute median for one mechanical phase. {count:,} aligned periods '
                   f'contribute across {len(aligned)} of {len(selected)} recordings. '
                   'In a browser, select a phase to see its measured range and inspect individual periods.')
        alt = "Five-minute full-period error medians for the 15 mechanical phases, coloured by recording"
    else:
        for part in selected:
            overview = pd.DataFrame(part["overviewRows"], columns=part["overviewFields"])
            usable = overview.loc[overview.valid & overview.period_error_us.notna()]
            ax.scatter(pd.to_datetime(usable.utc,unit="s",utc=True),usable.period_error_us,
                       s=3,color=colours[part["id"]],alpha=.75,linewidths=0)
        caption = ('Up to 2,500 evenly spaced source rows per recording, including the ends. Each dot is one eligible period. '
                   'Open in a browser to inspect a point or see every period around an event.')
        alt = "Individual full periods sampled over the complete selected time span"
    first = min(p["start_utc"] for p in selected)
    last = max(p["end_utc"] for p in selected)
    if last > first:
        ax.set_xlim(*pd.to_datetime([first,last],unit="s",utc=True))
    ticks = mdates.AutoDateLocator(minticks=3, maxticks=9)
    ax.xaxis.set_major_locator(ticks)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(ticks,tz=timezone.utc))
    ax.set(ylabel="Full period minus target (µs)",xlabel="Source receipt time (GMT)")
    ax.spines[["top","right"]].set_visible(False)
    ax.grid(axis="y",alpha=.15)
    path = Path("assets/charts")/scope/"opening_swing_history.png"
    (stage/path.parent).mkdir(parents=True,exist_ok=True)
    fig.savefig(stage/path,dpi=125);plt.close(fig)
    return f'<figure><img src="{path.as_posix()}" alt="{alt}"><figcaption>{caption}</figcaption></figure>'


def trend_section(all_cycles, scope, target, out, events, regime_names, colours, cycle_length):
    if all_cycles.empty:
        return '<p>Insufficient observations for a sustained rate.</p>', ''
    c = all_cycles if scope == "all" else all_cycles.loc[all_cycles.part.eq(scope)]
    if c.empty:
        return '<p>Insufficient observations for a sustained rate.</p>', ''
    timed = c.dropna(subset=["first","last"]).copy()
    timed["hour"] = np.floor(timed["last"]/3600)
    if timed.empty:
        return '<p>Receipt-time trends unavailable.</p>', ''
    groups = ["part","epoch","series_run","regime","hour"]
    h = timed.groupby(groups, as_index=False).agg(first=("first","min"),last=("last","max"),duration=("duration","sum"),n=("n","sum"),arc=("arc","mean"))
    h = h.loc[h.duration >= 1800].copy()
    h["rate"] = 86400*(target*h.n/h.duration-1)
    h["time"] = pd.to_datetime((h["first"]+h["last"])/2,unit="s",utc=True)
    latest = h.sort_values("last").iloc[-1] if not h.empty else None
    rate_label = f"{latest.rate:+.3f} s/day" if latest is not None else "Insufficient coverage"
    date_label = (pd.Timestamp(int(latest.hour)*3600,unit="s",tz="UTC").strftime("%d %b, %H:00–%H:59 GMT")
                  + f" · {int(latest.n):,} periods") if latest is not None else "Needs 30 measured minutes in one clock hour"
    arc = float(latest.arc) if latest is not None else np.nan
    peers = all_cycles.iloc[:0]
    if latest is not None and latest.regime in regime_names:
        peers = all_cycles.loc[all_cycles.regime.eq(latest.regime)]
    setting_rate = rate(peers,target)
    setting_detail = ("Insufficient setting evidence" if peers.empty else
                      f"{regime_names[latest.regime]} · {peers.duration.sum()/3600:.1f} measured h across {peers.part.nunique()} recordings")
    metrics = '<div class="metric-grid">' + _metric("Latest hourly rate",rate_label,date_label) + _metric(
        "Mean at the same rating setting", f"{setting_rate:+.3f} s/day" if np.isfinite(setting_rate) else "Unavailable",
        setting_detail) + _metric("Estimated swing arc", f"{arc:.3f}°" if np.isfinite(arc) else "Unavailable",
                                     "Mean one-sided amplitude in the same hour") + '</div>'
    basis = f"complete {cycle_length}-period cycles" if cycle_length else "eligible individual periods"
    metrics += (f'<p>Hourly rate uses the mean PPS-calibrated period of {basis} in one run, with at least '
                f'30 measured minutes in a clock hour. Positive means gaining against the {target:g}-second target. '
                'The Pi dashboard uses a rolling mean of the latest 300 periods (about ten minutes for a two-second pendulum).</p>')
    rows = []
    names = {pid:f"Recording {i}" for i,pid in enumerate(colours,1)}
    rate_checks = {}
    for regime, g in c.groupby("regime", sort=False):
        if regime not in regime_names:
            continue
        by = g.groupby("part").duration.sum()
        longest = by.idxmax()
        other = g.loc[g.part.ne(longest)]
        pooled_rate = rate(g,target)
        without_rate = rate(other,target)
        first = pd.to_datetime(g["first"].min(),unit="s",utc=True).strftime("%d %b %H:%M")
        last = pd.to_datetime(g["last"].max(),unit="s",utc=True).strftime("%d %b %H:%M")
        setting = f'{regime_names[regime]} · {first} – {last}'
        spread = [rate(sample,target) for _,sample in g.groupby("part")]
        support = f'{g.duration.sum()/3600:.1f}'
        if scope == "all":
            omission = (f'{without_rate:+.3f} (change {without_rate-pooled_rate:+.3f})'
                        if len(other) else "One recording available")
            rows.append([setting,len(by),support,f"{pooled_rate:+.3f}",
                         f"{min(spread):+.3f} to {max(spread):+.3f}",
                         f'{names.get(longest,longest)} ({by.max()/by.sum():.0%})',omission])
        else:
            rows.append([setting,support,f"{pooled_rate:+.3f}"])
        rate_checks[regime] = dict(rate=pooled_rate, without=without_rate,
                                  session=names.get(longest,longest), share=by.max()/by.sum(),
                                  sessions=len(by), hours=g.duration.sum()/3600)
    main = '<h3>Rate and maintained swing</h3>'
    if len(h):
        fig,(top,bottom)=plt.subplots(2,1,figsize=(10.8,4.6),sharex=True,layout="constrained")
        for (pid, epoch, run, regime), line in h.groupby(groups[:-1]):
            line=line.sort_values("hour")
            colour=colours[pid]
            for _, seg in line.groupby(line.hour.diff().ne(1).cumsum()):
                top.plot(seg.time,seg.rate,lw=1.4,marker=".",ms=4,color=colour)
                bottom.plot(seg.time,seg.arc,lw=1.4,marker=".",ms=4,color=colour)
        for ax in (top,bottom):
            ax.spines[["top","right"]].set_visible(False)
            ax.grid(axis="y",alpha=.16)
        top.axhline(0,color="#4f6266",ls="--",lw=.8)
        for idx,event in enumerate(events,1):
            t = pd.Timestamp(event["receipt_utc"])
            if timed["first"].min() <= t.timestamp() <= timed["last"].max():
                for ax in (top,bottom): ax.axvline(t,color="#92663b",ls=":",lw=1)
                top.text(t,.97,str(idx), transform=top.get_xaxis_transform(),va="top",ha="right",color="#795123",size=8)
        top.set_ylabel("Gain (+) / loss (−)\ns/day")
        bottom.set_ylabel("Estimated arc (°)")
        bottom.set_xlabel("Host receipt time (GMT)")
        locator=mdates.AutoDateLocator(minticks=3,maxticks=9)
        bottom.xaxis.set_major_locator(locator);bottom.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator,tz=timezone.utc))
        image = Path("assets/charts") / scope / "rate_and_arc.png"
        (out/image.parent).mkdir(parents=True,exist_ok=True)
        fig.savefig(out/image,dpi=125);plt.close(fig)
        main += (f'<figure><img src="{image.as_posix()}" alt="Hourly rate and estimated swing arc by continuous run">'
                 '<figcaption>The dashed line is zero gain or loss. Numbered markers are entries in the operating log. '
                 'Each cycle belongs to the hour of its last receipt.</figcaption></figure>')
    else:
        main += '<p>This selection has less than 30 minutes in each supported hourly window.</p>'
    main += '<details><summary>How consistent is the rate across recordings?</summary>'
    main += ('<p>Each setting is a washer configuration from the operating log. '
             f'The mean uses {basis} at that setting, so longer recordings contribute more. '
             'Observed dates can span recording gaps. Positive rates mean gaining and negative rates mean losing.</p>')
    if scope == "all":
        if latest is not None and latest.regime in rate_checks:
            check = rate_checks[latest.regime]
            if check["sessions"] > 1:
                main += (f'<p>At {escape(regime_names[latest.regime])}, {check["sessions"]} recordings provide '
                         f'{check["hours"]:.1f} measured hours. The mean is {check["rate"]:+.3f} s/day. '
                         f'{escape(check["session"])} supplies {check["share"]:.0%} of that time. '
                         f'Leaving it out gives {check["without"]:+.3f} s/day, a change of '
                         f'{check["without"]-check["rate"]:+.3f} s/day.</p>')
        main += ('<p>The final column shows how much the mean depends on the recording contributing the most measured time. '
                 'The range shows how much the individual recording means differ. Use the hourly chart above to see '
                 'when those changes developed.</p>')
        main += table(["Setting and observed dates (GMT)","Recordings","Measured hours","Mean rate (s/day)",
                       "Recording mean range (s/day)","Longest contribution","Mean without it (s/day)"],rows)
    else:
        main += ('<p>This view contains one recording. The table gives its mean at each setting. '
                 'The pooled view compares the recordings made at the same setting.</p>')
        main += table(["Setting and observed dates (GMT)","Measured hours","Recording mean rate (s/day)"],rows)
    unassigned = c.loc[~c.regime.isin(regime_names)]
    if len(unassigned):
        observations = "complete cycles" if cycle_length else "periods"
        main += (f'<p>{len(unassigned):,} {observations} have no single assigned rating setting. '
                 'Setting means use observations wholly within one configuration.</p>')
    main += "</details>"
    return metrics, main
