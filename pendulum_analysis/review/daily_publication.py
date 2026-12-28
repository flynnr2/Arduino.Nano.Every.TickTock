"""Publish the compact daily reports from verified native measurements."""
import argparse
from datetime import date, datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import unquote, urlsplit

import numpy as np
import pandas as pd

from .daily_acquisition import build_acquisition_daily
from .daily_history import DAY
from .daily_swing import build_swing_daily
from .inputs import read_json, sha256


def _stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = []
        self.ids = []
        self.tabs = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("role") == "tab":
            self.tabs.append((attributes.get("id"), attributes.get("aria-selected")))
        for name, value in attrs:
            if name == "id":
                self.ids.append(value)
            if name in ("href", "src") and value:
                url = urlsplit(value)
                if url.path:
                    if url.scheme or url.netloc:
                        raise ValueError("A daily report asset must be local")
                    self.files.append(unquote(url.path))


def _local_asset(root, directory, relative):
    path = (directory / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f"Missing or non-local daily report asset: {relative}")


def _check_page(root, page):
    links = _Links()
    if not page.is_file():
        raise ValueError(f"Missing daily report page: {page.name}")
    links.feed(page.read_text())
    for relative in links.files:
        _local_asset(root, page.parent, relative)
    return links


def _read_assignment(path, assignment):
    content = path.read_text().strip()
    if not content.startswith(assignment) or not content.endswith(";"):
        raise ValueError(f"Invalid report metadata in {path.name}")
    return json.loads(content[len(assignment):-1])


def _verify_swing_details(out, start, end, count):
    if not count:
        return
    review = _read_assignment(out / "assets/scopes.js", "window.REVIEW=")
    window = review["selection"]["time_window"]
    if window["start"] != start or window["end"] != end or set(review["scopes"]) != {"all"}:
        raise ValueError("Detailed Swing Analysis has the wrong measurement window")
    observations = _read_assignment(out / "assets/observations.js", "window.REVIEW.observations=")
    parts = observations["parts"]
    if len({part["id"] for part in parts}) != len(parts) or sum(part["rows"] for part in parts) != count:
        raise ValueError("Detailed Swing Analysis rows disagree with audited receipts")
    for part in parts:
        chunks = part["chunks"]
        if (not start <= part["start_utc"] <= part["end_utc"] < end
                or sum(chunk["rows"] for chunk in chunks) != part["rows"]):
            raise ValueError("Swing observation records do not fit the report window")
        for chunk in chunks:
            if not part["start_utc"] <= chunk["start_utc"] <= chunk["end_utc"] <= part["end_utc"]:
                raise ValueError("Swing observation chunk contains an out-of-window receipt")
            _local_asset(out, out, chunk["url"])


def _verify_acquisition_details(out, start, end, panel_counts, *, build_identity=None):
    page = _check_page(out, out / "report.html")
    timing_tabs = [("tab-tcb0-wraps", "true"), ("tab-ir-pps", "false"),
                   ("tab-pps", "false"), ("tab-ir-oscillator", "false")]
    shared = {"diagnostic-overview", "trace-builds"}
    tab_ids = [anchor for anchor, _ in timing_tabs]
    order = [anchor for anchor in page.ids if anchor in shared or anchor in tab_ids]
    if (page.tabs != timing_tabs or set(order[:2]) != shared or order[2:] != tab_ids
            or not {"nano-health", "pi-health"} <= set(page.ids)):
        raise ValueError("Acquisition report has an invalid standard diagnostic layout")
    coverage = read_json(out / "diagnostics/evidence.json")["coverage"]
    if (_stamp(coverage["request_start_utc"]) != start or _stamp(coverage["request_end_utc"]) != end
            or any(not start <= _stamp(coverage[key]) < end
                   for key in ("first_receipt_utc", "last_receipt_utc") if coverage.get(key))):
        raise ValueError("Acquisition trace evidence does not fit the report window")
    if build_identity is not None:
        segments = coverage["segments"]
        count = coverage["trace_records"]
        if (coverage["build_identity_policy"] != build_identity or not coverage["pooled"]
                or sum(coverage["channels"].values()) != count
                or sum(row["selected_trace_records"] for row in segments) != count):
            raise ValueError("Pooled acquisition trace counts or build policy disagree with the report")
        if any(not start <= _stamp(row[key]) < end for row in segments
               for key in ("first_receipt_utc", "last_receipt_utc") if row.get(key)):
            raise ValueError("An acquisition trace recording extends outside the report window")
    if (any(row["eligible"] for row in panel_counts)
            and "diagnostics/plots/pps_frequency.png" not in page.files):
        raise ValueError("Acquisition report is missing the PPS diagnostic charts")


def _receipt_counts(run, panels, channel, start, end):
    days = np.zeros(round((end - start) / DAY), dtype=np.int64)
    for panel in panels:
        coverage = panel["coverage"].get(channel, {})
        first, last = coverage.get("first_receipt_utc"), coverage.get("last_receipt_utc")
        if first and last and (_stamp(last) < start or _stamp(first) >= end):
            continue
        if panel["counts"][channel] == 0:
            continue
        pid = panel["id"]
        if not pid or Path(pid).name != pid or pid in (".", ".."):
            raise ValueError("Invalid recording identifier")
        folder, kind = ("swing_input", "PCSW") if channel == "CSW" else ("window", "PCPS")
        path = run / "parts" / pid / folder / f"{kind}_provenance.csv"
        times = pd.read_csv(path, usecols=["selection_epoch"]).selection_epoch
        selected = times[times.ge(start) & times.lt(end)]
        offsets = np.floor((selected.to_numpy() - start) / DAY).astype(int)
        days += np.bincount(offsets, minlength=len(days))
    return days.tolist()


def verify_daily_reports(run, out, audit, swing, acquisition):
    """Check counts against audited receipt rows and ensure both pages are portable."""
    end = int(_stamp(audit["requested_end_utc_exclusive"]) // DAY) * DAY
    start = end - 7 * DAY
    history = read_json(out / "assets/daily-history.json")
    hardware = read_json(out / "acquisition/acquisition-daily.json")
    if (swing["start_utc"] != start or swing["end_utc"] != end or len(history["days"]) != 7
            or history["latest"] != history["days"][-1] or history["timing_reference"] != "midpoint"):
        raise ValueError("Swing report does not cover the expected seven complete GMT days")
    counts = _receipt_counts(run, audit["panels"], "CSW", start, end)
    for i, (day, count) in enumerate(zip(history["days"], counts, strict=True)):
        if (day["start_utc"] != start + i * DAY or day["end_utc"] != start + (i + 1) * DAY
                or not 0 <= day["periods"] <= day["eligible_rows"] <= day["recorded_rows"] == count):
            raise ValueError("Daily swing coverage disagrees with the source receipts")
    if (swing["recorded_rows"] != sum(counts)
            or swing["periods"] != sum(day["periods"] for day in history["days"])):
        raise ValueError("Swing manifest totals disagree with daily measurements")
    pps_counts = _receipt_counts(run, audit.get("pps_panels", audit["panels"]), "CPS", end - DAY, end)
    if (hardware != acquisition or acquisition.get("complete") is not True
            or _stamp(acquisition["start_utc"]) != end - DAY
            or _stamp(acquisition["end_utc_exclusive"]) != end
            or acquisition["captures"] != pps_counts[0]
            or sum(row["captures"] for row in acquisition["panels"]) != pps_counts[0]):
        raise ValueError("Acquisition report coverage disagrees with the source receipts")
    swing_page = _check_page(out, out / "report.html")
    if "latest-day" not in swing_page.ids or (sum(counts) and not {
        "assessment", "general", "quality",
    } <= set(swing_page.ids)):
        raise ValueError("Swing Analysis is missing the daily summary or detailed layout")
    _verify_swing_details(out, start, end, sum(counts))
    _verify_acquisition_details(out / "acquisition", end - DAY, end, acquisition["panels"],
                                build_identity=acquisition.get("trace_build_identity_policy"))
    return dict(status="verified", start_utc=start, end_utc=end,
                days=7, rows=sum(counts), acquisition_captures=pps_counts[0])


def _native_evidence(run, audit, binding):
    native = read_json(run / "native-verification.json")
    integrity = read_json(run / "additional-integrity.json")
    expected = {}
    for package, channel, panels in (
        ("swing", "CSW", audit["panels"]), ("pps", "CPS", audit.get("pps_panels", audit["panels"])),
    ):
        for panel in panels:
            expected.setdefault(panel["id"], {})[package] = panel["counts"][channel]
    actual = {ident: {package: result["records"] for package, result in panel.items()}
              for ident, panel in native["panels"].items()}
    if (native.get("complete") is not True or expected != actual
            or integrity["source_checkout_revision"] != binding["commit"]
            or integrity["source_hashes_verified"] != len(audit["source_sha256"])
            or integrity["source_read_verification_sha256"] != sha256(run / "source-read-verification.json")
            or not audit["all_canonical_fields_match_raw_receipt_log"]
            or not audit["validated_recorded_pps_utc_against_raw_firmware_labels"] or audit["unmatched_rows"]):
        raise ValueError("Complete matching native and source verification is required")
    return native["panels"]


def _redirect(title, dest):
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            f'<title>{escape(title)}</title><meta http-equiv="refresh" content="0;url={escape(dest)}">'
            f'<p><a href="{escape(dest)}">{escape(title)}</a></p></html>\n')


def _promote(replacements, backup, last_check):
    """Restore every original if any replacement or final source check fails."""
    backups, installed = {}, []
    try:
        for position, (staged, destination) in enumerate(replacements):
            if destination.is_symlink():
                raise ValueError(f"Report output is unexpectedly a symlink: {destination.name}")
            if destination.exists():
                original = backup / str(position)
                os.replace(destination, original)
                backups[destination] = original
            os.replace(staged, destination)
            installed.append(destination)
        last_check()
    except BaseException:
        for destination in reversed(installed):
            if destination.is_dir():
                shutil.rmtree(destination)
            else:
                destination.unlink()
        for destination, original in backups.items():
            os.replace(original, destination)
        raise


def install_daily_reports(run, *, presentation_source=None, build_identity="assume"):
    """Install both verified daily views without requiring full-history combined products."""
    from pendulum_analysis import daily
    from .__main__ import _previous_daily_history

    run = Path(run).resolve(strict=True)
    binding = read_json(run / "production-checkout.json")
    active = presentation_source if presentation_source is not None else binding
    check = daily._presentation_checkout if presentation_source is not None else daily.verify_checkout
    check(active)
    paths = ("selection-audit.json", "native-verification.json", "additional-integrity.json",
             "source-read-verification.json", "analysis-reuse.json")
    evidence = {name: sha256(run / name) for name in paths}
    audit = read_json(run / "selection-audit.json")
    native = _native_evidence(run, audit, binding)
    sealed = daily.validate_run(run, presentation_source=presentation_source)
    final_path = run / "final-verification.json"
    previous = read_json(final_path) if final_path.exists() else {}
    if previous and (previous.get("production_source") != binding
                     or previous.get("selected_records") != audit["counts"]):
        raise ValueError("Previous final verification does not describe this run")

    def check_evidence():
        check(active)
        if any(sha256(run / name) != digest for name, digest in evidence.items()):
            raise ValueError("Verified native evidence changed during report generation")

    with tempfile.TemporaryDirectory(prefix=".daily-presentation-", dir=run) as directory:
        stage = Path(directory)
        out = stage / "analysis_report"
        swing = build_swing_daily(run, out, previous=_previous_daily_history(run))
        acquisition = build_acquisition_daily(run, out / "acquisition", build_identity=build_identity)
        checked = verify_daily_reports(run, out, audit, swing, acquisition)
        inventory = {p.relative_to(out).as_posix(): sha256(p) for p in sorted(out.rglob("*")) if p.is_file()}
        daily._write(out / "build.json", dict(
            schema="pendulum-compact-daily-report.v1", complete=True, source=run.name,
            selected_start=audit["requested_start_utc"], selected_end=audit["requested_end_utc_exclusive"],
            timing_reference="midpoint", swing=swing, acquisition=acquisition,
            production_source=binding, presentation_source=active,
            input_hashes=evidence, output_hashes=inventory))
        (stage / "report.html").write_text(_redirect("Daily swing report", "analysis_report/report.html"))
        (stage / "acquisition.html").write_text(_redirect(
            "Daily acquisition hardware report", "../analysis_report/acquisition/report.html"))
        daily._write(stage / "presentation.json", dict(
            schema="pendulum-compact-acquisition-report.v1", complete=True,
            report_kind="acquisition_hardware_daily",
            report_sha256={"report.html": sha256(stage / "acquisition.html")},
            daily_report_sha256=inventory["acquisition/report.html"],
            daily_summary_sha256=inventory["acquisition/acquisition-daily.json"], coverage=acquisition,
            production_source=binding, presentation_source=active))
        report = dict(schema="pendulum-default-report.v1", complete=True, timing_reference="midpoint",
                      historical_comparison_default=False, report="analysis_report/report.html",
                      production_source=binding, presentation_source=active, validation=checked,
                      build_sha256=sha256(out / "build.json"), report_sha256=sha256(stage / "report.html"))
        daily._write(stage / "analysis-report.json", report)
        daily._write(stage / "final-verification.json", dict(
            previous, complete=True, verified_utc=datetime.now(timezone.utc).isoformat(),
            production_source=binding, selected_records=audit["counts"], native_results=native,
            physical_receiver_groups=len(audit.get("pps_panels", audit["panels"])),
            sealed_native_reports=len(sealed["reports"]), native_verification_sha256=evidence["native-verification.json"],
            source_verification_sha256=evidence["additional-integrity.json"],
            report_sha256=report["report_sha256"], default_analysis_report=report,
            acquisition_diagnostics=dict(presentation_sha256=sha256(stage / "presentation.json"),
                                         coverage=acquisition)))
        if not (run / "recording-audit.html").is_file():
            raise ValueError("The original audited recording index is required before publishing")
        backup = stage / "previous"
        backup.mkdir()
        check_evidence()
        _promote([
            (out, run / "analysis_report"),
            (stage / "acquisition.html", run / "pps_analysis/report.html"),
            (stage / "presentation.json", run / "pps_analysis/presentation.json"),
            (stage / "report.html", run / "report.html"),
            (stage / "analysis-report.json", run / "analysis-report.json"),
            (stage / "final-verification.json", final_path),
        ], backup, check_evidence)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a swing or acquisition report for requested GMT dates.")
    parser.add_argument("run", type=Path)
    parser.add_argument("report", choices=("swing", "acquisition"))
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--assert-same-build", action="store_true",
                        help="Fail if recorded Nano build identities disagree in the acquisition window")
    args = parser.parse_args(argv)
    if args.assert_same_build and args.report != "acquisition":
        parser.error("--assert-same-build applies to acquisition diagnostics")
    run, out = args.run.resolve(), args.out.resolve()
    if out.exists() or out.is_relative_to(run) or run.is_relative_to(out):
        parser.error("Use a new output directory outside the audited run.")
    if args.through < args.start:
        parser.error("The through date must be on or after the from date.")
    start = datetime.combine(args.start, datetime.min.time(), timezone.utc).timestamp()
    end = datetime.combine(args.through + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".requested-report-", dir=out.parent) as temporary:
        stage = Path(temporary)
        if args.report == "swing":
            build_swing_daily(run, stage, start_epoch=start, end_epoch=end)
        else:
            build_acquisition_daily(run, stage, start_epoch=start, end_epoch=end,
                                    build_identity="assert" if args.assert_same_build else "assume")
        _check_page(stage, stage / "report.html")
        stage.rename(out)
    print(out / "report.html")


if __name__ == "__main__":
    main()
