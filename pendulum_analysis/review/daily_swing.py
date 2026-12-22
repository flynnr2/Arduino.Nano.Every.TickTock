"""Daily midpoint clock performance from sealed, independently calibrated recordings."""
import json
import math
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from pendulum_analysis.profile import load_profile

from .daily_history import DAY, build_daily_history, render_daily_history
from .inputs import load_panel, read_json, timing_parts, verified
from .time_windows import TimeWindow, _epoch, clip_parts


def _window(audit, start_epoch, end_epoch):
    first = _epoch(audit["requested_start_utc"])
    cutoff = _epoch(audit["requested_end_utc_exclusive"])
    end = math.floor(cutoff / DAY) * DAY if end_epoch is None else _epoch(end_epoch)
    start = (end - 7 * DAY) if start_epoch is None else _epoch(start_epoch)
    if start % DAY or end % DAY or start >= end or start >= cutoff or end <= first:
        raise ValueError("Swing summary requires complete GMT days overlapping the audited interval")
    return start, end


def _load(run, audit, start, end):
    records = [r for r in read_json(run / "analysis-reuse.json")["reports"] if r["package"] == "swing"]
    seals = {r["panel"]: r for r in records}
    panels = audit["panels"]
    ids = {p["id"] for p in panels}
    if (ids != set(seals) or len(ids) != len(records) or len(ids) != len(panels)
            or sum(p["counts"]["CSW"] for p in panels) != audit["counts"]["CSW"]):
        raise ValueError("Native swing seals disagree with the selection")
    parts, evidence = [], []
    shared = None
    for panel in panels:
        pid = panel["id"]
        if not pid or Path(pid).name != pid or pid in (".", ".."):
            raise ValueError("Invalid swing recording identifier")
        folder = run / "swing_analysis" / pid
        seal_sha = seals[pid]["seal_sha256"]
        seal = read_json(verified(folder / "report-reuse.json", {"sha256": seal_sha}))
        request = seal["request"]
        if request["package"] != "swing" or any(request["identity"][k] != panel[k] for k in
                                                  ("session", "segments", "coverage", "counts")):
            raise ValueError(f"{pid}: sealed receiver selection differs from audit")
        settings = request["settings"]["config"]
        overlap = panel["coverage"]["CSW"]
        if shared is None:
            shared = settings
        if not panel["counts"]["CSW"]:
            continue
        if _epoch(overlap["last_receipt_utc"]) < start or _epoch(overlap["first_receipt_utc"]) >= end:
            continue
        if evidence and settings != shared:
            raise ValueError("Incompatible native swing settings in the requested dates")
        shared = settings
        outputs = seal["outputs"]
        verified(folder / "summary.json", outputs["summary.json"])
        checks = dict(intervals=outputs["csv/swing_intervals.csv.gz"],
                      receipt=request["inputs"]["PCSW_provenance.csv"])
        if settings["profile"] == "synchronome":
            checks["acquisition_intervals"] = outputs["csv/swing_source_intervals.csv.gz"]
        part = load_panel(run, panel, checks, settings)
        stamps = part["frame"].receipt_utc
        selected = stamps.ge(start) & stamps.lt(end)
        window_parts = clip_parts([part], TimeWindow("custom", start, end))
        parts.extend(timing_parts(window_parts))
        daily_counts = {datetime.fromtimestamp(bucket * DAY, timezone.utc).date().isoformat(): int(count)
                        for bucket, count in (stamps[selected] // DAY).value_counts().items()}
        evidence.append(dict(id=pid, session=panel["session"], segments=panel["segments"],
                             seal_sha256=seal_sha, inputs=checks, recorded_rows=int(selected.sum()),
                             recorded_rows_by_day=daily_counts))
    if shared is None:
        raise ValueError("The selection contains no sealed swing settings")
    return parts, evidence, shared


def _number(value, digits=2):
    return "Unavailable" if value is None else f"{value:,.{digits}f}"


def _measurement(value, unit, digits=2):
    return "Unavailable" if value is None else f"{_number(value, digits)} {unit}"


def _write_report(out, history, *, explicit):
    latest = history["latest"]
    days = history["days"]
    rows = []
    for day in reversed(days):
        rows.append(f'<tr><th scope="row">{day["day"]}</th>'
                    f'<td>{_number(day["rate_s_day"], 3)}</td><td>{_number(day["arc_deg"], 3)}</td>'
                    f'<td>{_number(day["temperature_C"])}</td><td>{day["periods"]:,}</td>'
                    f'<td>{day["eligible_rows"]:,} / {day["recorded_rows"]:,}</td></tr>')
    settings = "".join(f'<li>{escape(key)} · {m["periods"]:,} periods · '
                       f'{_measurement(m["rate_s_day"], "s/day", 3)}</li>' for key, m in latest["by_regime"].items())
    title = "Seven-day trend" if len(days) == 7 else f'{len(days)}-day trend'
    heading = "Last GMT day in this report" if explicit else "Latest completed GMT day"
    text = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Daily swing report</title>
<style>body{{font:16px/1.5 system-ui;color:#1d3034;max-width:64rem;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:.5em;border-bottom:1px solid #ccd8da;text-align:right}}
th:first-child{{text-align:left}}img{{max-width:100%}}.table{{overflow-x:auto}}h2{{margin-top:2rem}}</style>
<main><h1>Daily swing report</h1>
<section id="latest-day"><h2>{heading}</h2><p>{latest['day']} GMT</p>
<p><strong>Clock rate</strong> {_measurement(latest['rate_s_day'], 's/day', 3)} ·
<strong>Semi-amplitude</strong> {_measurement(latest['arc_deg'], '°', 3)} ·
<strong>Temperature</strong> {_measurement(latest['temperature_C'], '°C')}</p>
<p>{latest['periods']:,} periods contribute {latest['measured_seconds']/3600:,.2f} measured hours.
{latest['eligible_rows']:,} of {latest['recorded_rows']:,} recorded rows are eligible.</p>
{('<h3>Rate by operating setting</h3><ul>' + settings + '</ul>') if settings else ''}</section>
<h2>{title}</h2><img src="assets/daily-history.png" alt="Daily clock rate, semi-amplitude and temperature">
<div class="table"><table><thead><tr><th>GMT day</th><th>Rate (s/day)</th><th>Semi-amplitude (°)</th>
<th>Temperature (°C)</th><th>Periods</th><th>Eligible / recorded</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p>GMT days follow audited receipt times. Rate uses optical midpoint timing and measured duration.
For the Synchronome, only complete, contiguous mechanical cycles contribute to rate.
Dashed chart markers identify recorded rating changes. Missing means indicate insufficient support.</p>
<a href="assets/daily-history.json">Daily values, settings, support and recording fingerprints</a></main></html>"""
    (out / "report.html").write_text(text, encoding="utf-8")


def build_swing_daily(run, out, *, previous=None, start_epoch=None, end_epoch=None):
    """Publish daily summaries; previous is an already authenticated daily-history object."""
    run, out = Path(run), Path(out)
    audit = read_json(run / "selection-audit.json")
    start, end = _window(audit, start_epoch, end_epoch)
    parts, panels, settings = _load(run, audit, start, end)
    regimes = [dict(r, start_utc=_epoch(r["start_utc"]), end_utc=_epoch(r["end_utc"]) if r.get("end_utc") else end)
               for r in read_json(run / "operating-regimes.json")["regimes"]]
    history = build_daily_history(parts, load_profile(settings["profile"]), regimes, start, end,
                                  previous=previous, target=settings["swing_period_s"])
    for day in history["days"]:
        expected = sum(p["recorded_rows_by_day"].get(day["day"], 0) for p in panels)
        if day["recorded_rows"] != expected:
            raise ValueError(f"Daily swing coverage differs from audited receipts on {day['day']}")
    history.update(audited_start_utc=audit["requested_start_utc"],
                   audited_end_utc_exclusive=audit["requested_end_utc_exclusive"], panels=panels, timing_reference="midpoint", native_settings=settings,
                   regimes=[r for r in regimes if r["start_utc"] < end and r["end_utc"] > start])
    assets = out / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "daily-history.json").write_text(json.dumps(history, allow_nan=False, indent=2) + "\n")
    render_daily_history(history, read_json(run / "operator-context.json")["events"], assets / "daily-history.png")
    _write_report(out, history, explicit=start_epoch is not None or end_epoch is not None)
    return dict(start_utc=start, end_utc=end, latest_day=history["latest"]["day"],
                recorded_rows=sum(d["recorded_rows"] for d in history["days"]),
                periods=sum(d["periods"] for d in history["days"]), panels=panels,
                reused_days=history["reused_days"], computed_days=history["computed_days"])
