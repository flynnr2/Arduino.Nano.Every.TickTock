"""Render standard diagnostic views from receipt-bounded acquisition products."""
import base64
import hashlib
from html import escape
import json
import re

import numpy as np
import pandas as pd

from .. import diagnostic_presentation as presentation
from .inputs import read_json, verified
from ..diagnostic_evidence import _source_files, load_evidence
from ..diagnostic_presentation import CSS, JS, TITLE
from ..diagnostic_plots import (PLOT_STYLE, make_capture_phase_plots,
                                make_pps_oscillator_plots)
from ..pooled_pps import _collect, pooled_allan


def _evidence(run, result):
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
    evidence = load_evidence(sources, start_utc=start.isoformat(), end_utc=end.isoformat())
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


def _pps(out, assets, frames, result):
    import matplotlib.pyplot as plt
    doc = presentation._doc(out)
    if not frames:
        doc.paragraph("No PPS captures have ending receipts in this window.")
        return doc
    data = pd.concat(frames, ignore_index=True)
    frequency = data.loc[data.frequency_valid]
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
    else:
        doc.paragraph("Oscillator offset is unavailable for this window.")
    columns = {"edge_tcb0": "x", "latency16": "l", "cap16": "c"}
    if columns.keys() <= set(data) and "latency_valid" in data:
        captures = data.loc[data.latency_valid.eq(True), list(columns)].rename(columns=columns).assign(channel="PPS trace")
        if len(captures):
            paired = make_pps_oscillator_plots(captures, assets)
            presentation._append_plots(doc, paired, assets)
            phase = make_capture_phase_plots(captures, assets, channels="pps")
            presentation._local_phase(doc, assets, phase, "pps")
            presentation._plot_populations(doc, paired, "pps")
    else:
        doc.paragraph("Validated PPS wrap and local-counter coordinates are unavailable.")
    _frequency_statistics(doc, assets, frames, result["panels"])
    with doc.details("PPS populations and capture health"):
        doc.table([{"Panel": r["panel"], "Captures": r["captures"], "Eligible intervals": r["eligible"],
                    "GPS locked / observed": f'{r["gps_locked"]} / {r["gps_status_observed"]}',
                    "Maximum latency (cycles)": r["max_latency_cycles"]} for r in result["panels"]])
    return doc


def diagnostic_document(pps_html, ir, comparison, overview, nano, pi, sources, window_html=''):
    panels = [('pps','PPS ISR & oscillator','<h2 id="pps">PPS ISR &amp; oscillator</h2>'+pps_html),
              ('ir-oscillator','IR ISR & oscillator','\n'.join(ir.html)),
              ('ir-pps','IR ISR & PPS ISR','\n'.join(comparison.html))]
    buttons = ''.join(
        f'<button role="tab" id="tab-{name}" aria-controls="panel-{name}" data-panel="{name}" '
        f'aria-selected="{str(i == 0).lower()}" tabindex="{0 if i == 0 else -1}">{escape(label)}</button>'
        for i, (name, label, _) in enumerate(panels))
    body = "".join(
        f'<section class="panel" id="panel-{name}" role="tabpanel" aria-labelledby="tab-{name}"'
        + ("" if i == 0 else " hidden") + ">" + html + "</section>"
        for i, (name, _, html) in enumerate(panels))
    sections = [('nano-health', 'Nano firmware and receiver health', nano),
                ('pi-health', 'Raspberry Pi health', pi),
                ('diagnostic-sources', 'Sources and reproducibility', sources)]
    supporting = '<div class="support">' + ''.join(
        f'<details id="{anchor}"><summary>{label}</summary>{"".join(doc.html)}</details>'
        for anchor, label, doc in sections) + '</div>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{TITLE}</title><style>{CSS}</style></head><body><main><h1>{TITLE}</h1>{window_html}
<p class="subtitle">Nano capture, PPS timebase and Raspberry Pi recording health.</p>
<details id="diagnostic-overview"><summary>Overview and evidence windows</summary>{"".join(overview.html)}</details>
<p class="meta">Supporting: <a href="#nano-health">Nano health</a> · <a href="#pi-health">Pi health</a> ·
<a href="#diagnostic-sources">Sources</a></p>
<nav class="tabs" role="tablist" aria-label="Timing diagnostics">{buttons}</nav>
{body}{supporting}</main><script>{JS}</script></body></html>"""


def render_window(run, out, result, frames):
    assets = out / presentation.ASSETS
    (assets / "plots").mkdir(parents=True, exist_ok=True)
    evidence = _evidence(run, result)
    pps = _pps(out, assets, frames, result)
    ir, comparison, _ = presentation._capture_views(out, assets, evidence)
    summary = dict(requested_start_utc=result["start_utc"],
                   requested_end_utc_exclusive=result["end_utc_exclusive"],
                   shared_panels={"pps": {"spot_latency_records": result["captures"]}})
    _, nano, pi, _ = presentation._support(out, assets, summary, evidence, {})
    overview = presentation._doc(out)
    overview.paragraph("PPS measurements use all sealed intervals ending in the requested receipt window. "
                       "IR and comparison charts use the latest qualifying recording-local every-event cohort in that window.")
    coverage = evidence["coverage"]
    overview.table([{"Selected trace captures": coverage["trace_records"],
                     "First receipt (UTC)": coverage["first_receipt_utc"],
                     "Last receipt (UTC)": coverage["last_receipt_utc"]}])
    for message in evidence["notices"]:
        overview.paragraph(message)
    sources = presentation._doc(out)
    sources.table(evidence["sources"])
    sources.link("acquisition-daily.json", "Window statistics and sealed PPS fingerprints")
    sources.link("diagnostics/evidence.json", "Selected trace and receiver evidence")
    support = overview, nano, pi, sources
    bounds = (f'<p>{result["start_utc"]} to {result["end_utc_exclusive"]} (exclusive), GMT. '
              f'{result["captures"]:,} PPS captures selected by ending receipt time.</p>')
    html = diagnostic_document("".join(pps.html), ir, comparison, *support, window_html=bounds)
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
