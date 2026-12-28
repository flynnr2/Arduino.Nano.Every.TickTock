"""Render standard diagnostic views from receipt-bounded acquisition products."""
import base64
import hashlib
from html import escape
import json
import re

import numpy as np
import pandas as pd

from .. import diagnostic_presentation as presentation
from ..diagnostic_evidence import _source_files, load_evidence
from ..diagnostic_presentation import CSS, JS, TITLE
from ..diagnostic_plots import PLOT_STYLE, make_capture_phase_plots
from ..pooled_pps import _collect, pooled_allan
from .inputs import read_json, verified


DAILY_CSS = """
.coverage{margin:22px 0;border:1px solid var(--line);border-radius:8px;padding:16px 20px;background:#fbfcfd}
.coverage h2{margin:0 0 12px;font-size:20px}.coverage h3{margin:14px 0 6px;font-size:15px}
.coverage p{margin:8px 0}.coverage details{margin:10px 0 0;background:white}
.coverage td,.coverage th{padding:6px 10px}.coverage table{background:white}
@media(max-width:760px){.coverage{padding:12px}.coverage td,.coverage th{padding:6px}}
"""


def _evidence(run, result, *, build_identity="assume"):
    start = pd.Timestamp(result["start_utc"])
    end = pd.Timestamp(result["end_utc_exclusive"])
    run = run.resolve()

    def local(name):
        path = (run / name).resolve()
        if not path.is_relative_to(run):
            raise ValueError("Diagnostic inventory path escapes run")
        return path

    def overlaps(lo, hi):
        return not ((hi and pd.Timestamp(hi) < start) or (lo and pd.Timestamp(lo) >= end))

    inventory_path = run / "trace-cohort-inventory.json"
    inventory = read_json(inventory_path) if inventory_path.is_file() else {}
    paths = ([local(name) for name in inventory["diagnostic_sources"]]
             if "diagnostic_sources" in inventory else presentation.discover_sources(run, {}, run))
    paths = [p.resolve() for p in paths]
    paths.extend(sorted(run.glob("*health.jsonl")))
    fingerprints = {}
    view_bounds = {}
    for view in inventory.get("stitched_views", []):
        directory = local(view["path"])
        proof = read_json(verified(directory / "trace-proof.json", {"sha256": view["proof_sha256"]}))
        view_bounds[directory] = proof["first_receipt_utc"], proof["last_receipt_utc"]
        for name, digest in proof["view_sha256"].items():
            fingerprints[local(directory / name)] = digest

    pi_inventory = run / "pi-snapshot-inventory.json"
    if pi_inventory.is_file():
        for row in read_json(pi_inventory)["files"]:
            fingerprints[local(row["path"])] = row["sha256"]
            fingerprints[local(row["manifest_path"])] = row["manifest_sha256"]
            paths.extend((local(row["path"]), local(row["manifest_path"])))
        # The report-view PI.CSV is a projection of the preserved snapshot sources.
        paths = [p for p in paths if "pi-report-views" not in p.relative_to(run).parts]

    notices = []
    groups = {}
    for path in _source_files(paths, notices):
        if not path.is_relative_to(run):
            raise ValueError("Diagnostic source escapes run")
        groups.setdefault(path.parent, []).append(path)
    sources = []
    download_path = run / "download-audit.json"
    if download_path.is_file():
        downloads = {row["path"]: row["sha256"] for row in read_json(download_path).get("verified", [])
                     if "sha256" in row and "path" in row}
        for files in groups.values():
            for path in files:
                relative = path.relative_to(run).as_posix()
                if relative in downloads:
                    fingerprints[path] = downloads[relative]
    for directory, files in groups.items():
        manifest = directory / "manifest.json"
        if directory in view_bounds:
            lo, hi = view_bounds[directory]
        else:
            if manifest in fingerprints:
                verified(manifest, {"sha256": fingerprints[manifest]})
            metadata = read_json(manifest) if manifest in files else {}
            lo, hi = metadata.get("min_record_utc"), metadata.get("max_record_utc")
        if overlaps(lo, hi):
            sources.extend(files)
        else:
            sources.extend(p for p in files if p.name.endswith("health.jsonl"))
    evidence = load_evidence(sources, start_utc=start.isoformat(), end_utc=end.isoformat(),
                             pool_traces=True, build_identity=build_identity)
    observed = {row["path"]: row.get("sha256") for row in evidence["sources"]}
    for path in sources:
        if path in fingerprints and observed.get(str(path)) != fingerprints[path]:
            raise ValueError(f"Diagnostic source fingerprint mismatch: {path.name}")
    # Build/reset markers and parser totals describe the source file as a whole.
    # Retain only the identities and counts attached to in-window populations.
    cohorts = [{k: v for k, v in row.items() if k != "invalid_field_records"}
               for row in evidence["nano"]["cohorts"] if row["records"] or row["summaries"]]
    evidence["nano"] = dict(cohorts=cohorts)
    evidence["notices"] = [msg for msg in evidence["notices"] if not msg.startswith(
        ("Excluded ", "Observed ", "LT records differ"))] + notices
    return evidence


def _frequency_statistics(doc, assets, frames, panels):
    import matplotlib.pyplot as plt

    parts = [dict(id=panel["panel"], package="pps", settings={"nominal_hz": hz},
                  frame=frame.assign(receipt_utc=frame.selection_epoch))
             for panel, frame in zip(panels, frames, strict=True)
             if (hz := panel.get("nominal_hz")) is not None and np.isfinite(hz) and hz > 0]
    intervals, _ = _collect(parts)
    if intervals.empty or not intervals.raw_eligible.any():
        doc.paragraph("A verified nominal oscillator frequency and eligible PPS intervals are required for these plots.")
        return
    doc.heading("Frequency distribution and stability", 3)
    eligible = intervals.loc[intervals.raw_eligible]
    with plt.rc_context(PLOT_STYLE):
        fig, axis = plt.subplots(figsize=(9, 3.6), layout="constrained")
        for source, rows in eligible.groupby("source_report", sort=False):
            axis.hist(1e6 * rows.raw_frequency_cycles / rows.nominal_hz,
                      bins=48, alpha=.6, label=source)
        axis.set(title="Raw PPS frequency distribution", xlabel="Oscillator offset (ppm)", ylabel="Intervals")
        axis.legend(loc="best")
        fig.savefig(assets / "plots/pps_frequency_distribution.png", dpi=140)
        plt.close(fig)
    doc.figure("diagnostics/plots/pps_frequency_distribution.png",
               "Eligible intervals grouped by their source recording.", relative_to_plots=False)
    contributions, allan = pooled_allan(intervals, "raw")
    if allan.empty:
        doc.paragraph("Allan deviation requires adjacent eligible intervals from a continuous PPS run.")
        return
    allan.to_csv(assets / "pps_allan.csv", index=False)
    contributions.to_csv(assets / "pps_allan_contributions.csv", index=False)
    positive = allan.loc[allan.adev_fractional.gt(0)]
    if len(positive):
        with plt.rc_context(PLOT_STYLE):
            fig, axis = plt.subplots(figsize=(9, 3.6), layout="constrained")
            axis.loglog(positive.tau_s, positive.adev_fractional, "o-")
            axis.set(title="Gap-aware PPS Allan deviation", xlabel="Averaging time (s)",
                     ylabel="Fractional Allan deviation")
            axis.grid(True, which="both", alpha=.25)
            fig.savefig(assets / "plots/pps_allan.png", dpi=140)
            plt.close(fig)
        doc.figure("diagnostics/plots/pps_allan.png", "Adjacent PPS frequency averages stay within a continuous run.",
                   relative_to_plots=False)
    doc.link("diagnostics/pps_allan.csv", "Allan deviation and averaging support (CSV)")
    doc.link("diagnostics/pps_allan_contributions.csv", "Within-run contributions (CSV)")


def _pps(out, assets, frames, result, traces):
    import matplotlib.pyplot as plt
    doc = presentation._doc(out)
    doc.heading("PPS ISR & oscillator", anchor="pps")
    if not frames:
        doc.paragraph("No PPS captures have ending receipts in this window.")
    data = pd.concat([frame.assign(nominal_hz=panel["nominal_hz"])
                      for frame, panel in zip(frames, result["panels"], strict=True)],
                     ignore_index=True) if frames else pd.DataFrame()
    frequency = data.loc[data.frequency_valid] if len(data) else data
    if len(frequency):
        with plt.rc_context(PLOT_STYLE):
            fig, axis = plt.subplots(figsize=(12, 3.8), layout="constrained")
            dates = pd.to_datetime(frequency.selection_epoch, unit="s", utc=True)
            axis.plot(dates, frequency.frequency_offset_cycles, ".", markersize=2)
            axis.set(title="Oscillator offset against GPS PPS", xlabel="Ending receipt (GMT)",
                     ylabel="Offset (cycles per GPS second)")
            fig.autofmt_xdate()
            fig.savefig(assets / "plots/pps_frequency.png", dpi=140)
            plt.close(fig)
        doc.figure("diagnostics/plots/pps_frequency.png", "One point per eligible PPS interval.",
                   relative_to_plots=False)
    elif len(data):
        doc.paragraph("Oscillator offset is unavailable for this window.")

    if frames:
        _frequency_statistics(doc, assets, frames, result["panels"])

    columns = {"edge_tcb0": "x", "latency16": "l", "cap16": "c"}
    captures = pd.DataFrame(columns=[*columns.values(), "channel"])
    if columns.keys() <= set(data) and "latency_valid" in data:
        captures = (data.loc[data.latency_valid.eq(True), [*columns, "nominal_hz"]].dropna(subset=list(columns))
                    .rename(columns=columns).assign(channel="PPS trace"))
    phase_input = traces.loc[traces.channel.eq("PPS trace")] if captures.empty else captures
    if not phase_input.empty:
        phase = make_capture_phase_plots(phase_input, assets, channels="pps")
        presentation._local_phase(doc, assets, phase, "pps")
    else:
        doc.paragraph("PPS local capture-counter coordinates are unavailable.")
    if result["panels"]:
        with doc.details("PPS populations and capture health"):
            doc.table([{"Panel": r["panel"], "Captures": r["captures"], "Eligible intervals": r["eligible"],
                        "GPS locked / observed": f'{r["gps_locked"]} / {r["gps_status_observed"]}'
                        } for r in result["panels"]])
    return doc, captures


def diagnostic_document(panels, overview, nano, pi, sources, window_html):
    buttons = ''.join(
        f'<button role="tab" id="tab-{name}" aria-controls="panel-{name}" data-panel="{name}" '
        f'aria-selected="{str(i == 0).lower()}" tabindex="{0 if i == 0 else -1}">{escape(label)}</button>'
        for i, (name, label, _) in enumerate(panels))
    body = "".join(
        f'<section class="panel" id="panel-{name}" role="tabpanel" aria-labelledby="tab-{name}"'
        + ("" if i == 0 else " hidden") + ">" + "".join(doc.html) + "</section>"
        for i, (name, _, doc) in enumerate(panels))
    sections = [('nano-health', 'Nano firmware and receiver health', nano),
                ('pi-health', 'Raspberry Pi health', pi),
                ('diagnostic-sources', 'Sources and reproducibility', sources)]
    supporting = '<div class="support">' + ''.join(
        f'<details id="{anchor}"><summary>{label}</summary>{"".join(doc.html)}</details>'
        for anchor, label, doc in sections) + '</div>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{TITLE}</title><style>{CSS}{DAILY_CSS}</style></head><body><main><h1>{TITLE}</h1>{window_html}
<section class="coverage" id="diagnostic-overview" aria-labelledby="coverage-heading">
<h2 id="coverage-heading">Coverage and firmware builds</h2>{"".join(overview.html)}</section>
<p class="meta">Supporting: <a href="#nano-health">Nano health</a> · <a href="#pi-health">Pi health</a> ·
<a href="#diagnostic-sources">Sources</a></p>
<nav class="tabs" role="tablist" aria-label="Timing diagnostics">{buttons}</nav>
{body}{supporting}</main><script>{JS}</script></body></html>"""


def _trace_coverage(doc, coverage, result):
    channels = coverage.get("channels", {})
    doc.table([{"PPS captures selected by ending receipt time": f'{result["captures"]:,}',
                "Eligible PPS frequency intervals": f'{sum(row["eligible"] for row in result["panels"]):,}',
                "PPS traces": f'{channels.get("PPS trace", 0):,}',
                "IR tick traces": f'{channels.get("IR tick", 0):,}',
                "IR tock traces": f'{channels.get("IR tock", 0):,}'}])
    minutes = coverage.get("observed_receipt_minutes")
    count = len(coverage.get("contributing_cohorts", []))
    if minutes is not None and count:
        window_minutes = (pd.Timestamp(result["end_utc_exclusive"]) - pd.Timestamp(result["start_utc"])).total_seconds() / 60
        doc.paragraph(f"Traces cover {minutes:,.1f} of {window_minutes:,.0f} minutes across {count:,} recording groups.")
    assumed = coverage.get("assumed_trace_records", 0)
    excluded = coverage.get("excluded_trace_records", 0)
    if assumed or excluded:
        doc.paragraph(f"{assumed:,} included traces rely on the same-build assumption. "
                      f"{excluded:,} candidate traces were excluded.")

    doc.html.append('<div id="trace-builds">')
    doc.heading("Recorded Nano builds", 3)
    builds = coverage.get("builds", [])
    if builds:
        doc.table([{
            "Revision": row["identity"]["git"],
            "Flags": row["identity"]["flags"],
            "Trace mode": row["identity"]["mode"].replace("_", " "),
            "Included / recorded traces": f'{row["selected_trace_records"]:,} / {row["records"]:,}',
        } for row in builds])
    else:
        doc.paragraph("Recorded Nano build identities are unavailable for this window.")
    doc.html.append('</div>')

    segments = coverage.get("segments", [])
    if segments:
        with doc.details("Trace coverage by recording and build"):
            doc.table([{
                "Trace group": number,
                "Recording": row.get("session"),
                "Segment": row.get("segment"),
                "First receipt (GMT)": row.get("first_receipt_utc"),
                "Last receipt (GMT)": row.get("last_receipt_utc"),
                "Observed minutes": row.get("observed_receipt_minutes"),
                "Included / recorded": f'{row["selected_trace_records"]:,} / {row["records"]:,}',
                "Build": (row.get("identity") or {}).get("git"),
                "Build flags": (row.get("identity") or {}).get("flags"),
                "Build evidence": row["identity_basis"].replace("_", " "),
                "Trace mode": row["mode"].replace("_", " "),
            } for number, row in enumerate(segments, 1)])
    gaps = coverage.get("receipt_gaps", [])
    if gaps:
        with doc.details("Gaps in trace coverage"):
            doc.table([{"From (GMT)": gap["start_utc"], "To (GMT)": gap["end_utc_exclusive"],
                        "Seconds": gap["duration_seconds"]} for gap in gaps])


def render_window(run, out, result, frames, *, build_identity="assume"):
    assets = out / presentation.ASSETS
    (assets / "plots").mkdir(parents=True, exist_ok=True)
    evidence = _evidence(run, result, build_identity=build_identity)
    pps, pps_captures = _pps(out, assets, frames, result, evidence["traces"])
    wraps, arrivals, ir = presentation._daily_capture_views(out, assets, evidence, pps_captures)
    summary = dict(requested_start_utc=result["start_utc"],
                   requested_end_utc_exclusive=result["end_utc_exclusive"],
                   shared_panels={"pps": {"spot_latency_records": result["captures"]}})
    _, nano, pi, _ = presentation._support(out, assets, summary, evidence, {})
    overview = presentation._doc(out)
    coverage = evidence["coverage"]
    _trace_coverage(overview, coverage, result)
    if evidence["notices"]:
        with overview.details("Evidence notes"):
            for message in evidence["notices"]:
                overview.paragraph(message)
    sources = presentation._doc(out)
    sources.table(evidence["sources"])
    sources.link("acquisition-daily.json", "Window statistics and sealed PPS fingerprints")
    sources.link("diagnostics/evidence.json", "Selected trace and receiver evidence")
    panels = [("tcb0-wraps", "TCB0 wraps", wraps), ("ir-pps", "IR/PPS arrivals", arrivals),
              ("pps", "PPS ISR & oscillator", pps), ("ir-oscillator", "IR ISR", ir)]
    start = pd.Timestamp(result["start_utc"])
    end = pd.Timestamp(result["end_utc_exclusive"])
    if start == start.normalize() and end - start == pd.Timedelta(days=1):
        window = f"{start.day} {start:%B %Y} GMT"
    else:
        window = f"{result['start_utc']} to {result['end_utc_exclusive']} (end excluded), GMT"
    bounds = f'<p class="subtitle">{escape(window)}</p>'
    html = diagnostic_document(panels, overview, nano, pi, sources, bounds)
    # Shared diagnostic renderers embed a copy of each PNG for portable reports.
    # The daily station serves these assets as ordinary relative files.
    plots = {hashlib.sha256(p.read_bytes()).digest(): p.relative_to(out).as_posix()
             for p in (assets / "plots").glob("*.png")}
    def plot_path(match):
        digest = hashlib.sha256(base64.b64decode(match[1], validate=True)).digest()
        return 'src="' + plots[digest] + '"'
    html = re.sub(r'src="data:image/png;base64,([^"]+)"', plot_path, html)
    (out / "report.html").write_text(html, encoding="utf-8")
    serial = {k: v for k, v in evidence.items() if not isinstance(v, pd.DataFrame)}
    (assets / "evidence.json").write_text(json.dumps(serial, indent=2, allow_nan=False) + "\n")
