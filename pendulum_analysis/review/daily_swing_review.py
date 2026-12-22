"""Render the detailed review for one bounded, verified receipt population."""
import json
from pathlib import Path
import re
import shutil

from pendulum_analysis.suite.common import ENV

from .__main__ import _compact_observations, write_js
from .daily_acquisition import _panel
from .inputs import read_json, verified
from .sections import initial_html
from .selection import SelectionContext
from .time_windows import TimeWindow
from .trends import opening_swing_history


def _with_window_clocks(run, audit, parts, start, end):
    """Match optical panels to independently sealed PPS intervals by receiver identity."""
    panels = {p["id"]: p for p in audit.get("pps_panels", audit["panels"])}
    records = {r["panel"]: r for r in read_json(run / "analysis-reuse.json")["reports"]
               if r["package"] == "pps"}
    bounded, sources = [], []
    for part in parts:
        pid = part["id"]
        panel = panels.get(pid)
        clock = None
        if panel and panel["counts"].get("CPS", 0):
            if panel["session"] != part["session"] or pid not in records:
                raise ValueError(f"{pid}: no corresponding sealed PPS population")
            result = _panel(run, panel, records[pid], start, end,
                            extra_columns=("segment", "sequence_extended", "elapsed_cycles", *ENV))
            if result is not None:
                frame, evidence = result
                summary = run / "pps_analysis" / pid / "report-reuse.json"
                seal = read_json(verified(summary, {"sha256": evidence["seal_sha256"]}))
                if seal["request"]["settings"]["config"]["nominal_hz"] != part["settings"]["nominal_hz"]:
                    raise ValueError(f"{pid}: incompatible nominal PPS frequency")
                sources.append(evidence)
                if {"segment", "elapsed_cycles"} <= set(frame):
                    clock = frame.rename(columns={"selection_epoch": "receipt_utc", "segment": "epoch"})
        bounded.append(dict(part, clock_frame=clock))
    return bounded, sources


def render_review(run, out, audit, parts, settings, start, end, summary):
    templates = Path(__file__).parent
    assets = out / "assets"
    shutil.copyfile(templates / "style.css", assets / "style.css")
    if not parts:
        (out / "report.html").write_text(
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>Daily swing report</title>'
            '<link rel="stylesheet" href="assets/style.css"><main><h1>Daily swing report</h1>'
            + summary + '<p>No optical readings are available for the selected GMT dates.</p></main></html>')
        return
    palette = ("#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2",
               "#7f7f7f", "#bcbd22", "#17becf")
    colours = {p["id"]: palette[i % len(palette)] for i, p in enumerate(parts)}
    labels = {p["id"]: p["id"] for p in parts}
    shared = dict(labels=labels, sessionColours=colours, observations=dict(parts=[]))
    bounded, clocks = _with_window_clocks(run, audit, parts, start, end)
    (assets / "clock-sources.json").write_text(json.dumps(clocks, indent=2, allow_nan=False) + "\n")
    calculator = SelectionContext(run, out, loaded=(audit, dict(shared_settings=settings), bounded),
                                  shared_manifest=shared, native_window=True)
    shell = calculator.build(list(labels), out, window=TimeWindow("custom", start, end))
    shell["scopes"]["all"]["pps"] += '<p><a href="assets/clock-sources.json">PPS counts and source fingerprints</a></p>'
    observations = shell.pop("observations")
    history = observations.pop("phase_history")
    _compact_observations(observations)
    opening = opening_swing_history(observations["parts"], colours, out, "all", history)
    write_js(assets / "scopes.js", "window.REVIEW=", shell)
    write_js(assets / "observations.js", "window.REVIEW.observations=", observations)
    write_js(assets / "phase_history.js", "window.REVIEW.observations.phase_history=", history)
    for name in ("report.js", "explorer.js", "explorer.css", "variation.js"):
        shutil.copyfile(templates / name, assets / name)
    template = (templates / "report.html").read_text()
    template = re.sub(r'<section id="latest-day".*?</section>', lambda _: summary, template, count=1,
                      flags=re.DOTALL)
    (out / "report.html").write_text(initial_html(template, shell, "all", "", opening))
