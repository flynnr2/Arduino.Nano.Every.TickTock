"""Compact publication only needs validated native inputs and receipt witnesses."""
from datetime import datetime, timezone
import json

import pytest

from pendulum_analysis import daily
from pendulum_analysis.review import daily_publication as publication


def timestamp(label):
    return datetime.fromisoformat(label).timestamp()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def compact_run(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    binding = {"commit": "test-native", "path": str(tmp_path / "source")}
    checkin = "2026-07-02T01:00:00+00:00"
    panel = dict(id="part-0001", counts=dict(CSW=2, CPS=2), coverage={
        channel: dict(first_receipt_utc=checkin, last_receipt_utc="2026-07-03T01:00:00+00:00")
        for channel in ("CSW", "CPS")
    })
    audit = dict(requested_start_utc="2026-07-01T00:00:00+00:00",
                 requested_end_utc_exclusive="2026-07-03T23:00:00+00:00", panels=[panel],
                 pps_panels=[panel], counts=panel["counts"], source_sha256={"synthetic": "digest"},
                 all_canonical_fields_match_raw_receipt_log=True,
                 validated_recorded_pps_utc_against_raw_firmware_labels=True, unmatched_rows=[])
    write(run / "production-checkout.json", binding)
    write(run / "selection-audit.json", audit)
    write(run / "native-verification.json", dict(complete=True, panels={
        panel["id"]: {package: dict(records=2, eligible=2) for package in ("pps", "swing")}
    }))
    write(run / "source-read-verification.json", {"synthetic": True})
    write(run / "additional-integrity.json", dict(
        source_checkout_revision=binding["commit"], source_hashes_verified=1,
        source_read_verification_sha256=daily._sha(run / "source-read-verification.json")))
    write(run / "analysis-reuse.json", {"reports": []})
    (run / "recording-audit.html").write_text("<h1>Verified source recording index</h1>")
    for relative in ("swing_input/PCSW_provenance.csv", "window/PCPS_provenance.csv"):
        path = run / "parts" / panel["id"] / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"selection_epoch\n{timestamp(checkin)}\n{timestamp(checkin) + publication.DAY}\n")
    (run / "pps_analysis").mkdir()
    monkeypatch.setattr(daily, "verify_checkout", lambda binding: None)
    monkeypatch.setattr(daily, "validate_run", lambda *args, **kwargs: {"reports": [{}, {}]})

    def swing(source, out, *, previous):
        end = timestamp("2026-07-03T00:00:00+00:00")
        start = end - 7 * publication.DAY
        days = [dict(start_utc=start + i * publication.DAY, end_utc=start + (i + 1) * publication.DAY,
                     recorded_rows=int(i == 6), periods=0, eligible_rows=0) for i in range(7)]
        write(out / "assets/daily-history.json", dict(days=days, latest=days[-1], timing_reference="midpoint"))
        window = {"start": start, "end": end}
        scopes = {"scopes": {"all": {}}, "selection": {"time_window": window}}
        (out / "assets/scopes.js").write_text("window.REVIEW=" + json.dumps(scopes) + ";")
        stamp = timestamp(checkin)
        chunk = dict(url="observation.js", start_utc=stamp, end_utc=stamp, rows=1)
        part = dict(id="part-0001", start_utc=stamp, end_utc=stamp, rows=1, chunks=[chunk])
        (out / "assets/observations.js").write_text(
            "window.REVIEW.observations=" + json.dumps({"parts": [part]}) + ";")
        (out / "observation.js").write_text("// Synthetic observation")
        (out / "report.html").write_text(
            '<section id="latest-day">Latest day</section><section id="assessment"></section>'
            '<section id="general"></section><section id="quality"></section>'
            '<a href="assets/daily-history.json">Seven days</a>')
        return dict(start_utc=start, end_utc=end, recorded_rows=1, periods=0)

    def acquisition(source, out, *, build_identity):
        result = dict(start_utc="2026-07-02T00:00:00+00:00", end_utc_exclusive="2026-07-03T00:00:00+00:00",
                      complete=True, captures=1, panels=[dict(captures=1, eligible=0)],
                      trace_build_identity_policy=build_identity)
        write(out / "acquisition-daily.json", result)
        write(out / "diagnostics/evidence.json", dict(coverage=dict(
            request_start_utc=result["start_utc"], request_end_utc=result["end_utc_exclusive"],
            pooled=True, build_identity_policy=build_identity, trace_records=0, channels={}, segments=[])))
        (out / "report.html").write_text(
            '<div id="diagnostic-overview"></div><div id="trace-builds"></div>'
            '<button role="tab" id="tab-tcb0-wraps" aria-selected="true"></button>'
            '<button role="tab" id="tab-ir-pps" aria-selected="false"></button>'
            '<button role="tab" id="tab-pps" aria-selected="false"></button>'
            '<button role="tab" id="tab-ir-oscillator" aria-selected="false"></button>'
            '<div id="nano-health"></div><div id="pi-health"></div>'
            '<a href="acquisition-daily.json">Latest day</a>')
        return result

    monkeypatch.setattr(publication, "build_swing_daily", swing)
    monkeypatch.setattr(publication, "build_acquisition_daily", acquisition)
    return run


def test_publish_compact_pair_before_any_combined_analysis(compact_run):
    run = compact_run
    result = publication.install_daily_reports(run)
    assert result["validation"]["rows"] == result["validation"]["acquisition_captures"] == 1
    assert "analysis_report/report.html" in (run / "report.html").read_text()
    assert "../analysis_report/acquisition/report.html" in (run / "pps_analysis/report.html").read_text()
    final = publication.read_json(run / "final-verification.json")
    assert final["default_analysis_report"] == result
    assert final["acquisition_diagnostics"]["presentation_sha256"] == daily._sha(run / "pps_analysis/presentation.json")
    assert final["selected_records"] == {"CSW": 2, "CPS": 2}
    assert not (run / "pps_analysis/summary.json").exists()


def test_receipt_count_check_leaves_published_pair_intact(compact_run):
    run = compact_run
    publication.install_daily_reports(run)
    before = {path: path.read_bytes() for path in (
        run / "analysis_report/build.json", run / "report.html", run / "pps_analysis/report.html",
        run / "final-verification.json",
    )}
    receipts = run / "parts/part-0001/window/PCPS_provenance.csv"
    receipts.write_text("selection_epoch\n")
    with pytest.raises(ValueError, match="Acquisition report coverage"):
        publication.install_daily_reports(run)
    assert {path: path.read_bytes() for path in before} == before


def test_detailed_plot_receipts_cannot_extend_past_end(compact_run):
    run = compact_run
    publication.install_daily_reports(run)
    out = run / "analysis_report"
    observations = out / "assets/observations.js"
    assignment = "window.REVIEW.observations="
    data = publication._read_assignment(observations, assignment)
    build = publication.read_json(out / "build.json")
    swing = build["swing"]
    data["parts"][0]["chunks"][0]["end_utc"] = swing["end_utc"]
    observations.write_text(assignment + json.dumps(data) + ";")
    audit = publication.read_json(run / "selection-audit.json")
    with pytest.raises(ValueError, match="Swing observation chunk"):
        publication.verify_daily_reports(run, out, audit, swing, build["acquisition"])


@pytest.mark.parametrize(("original", "replacement"), [
    ('id="tab-tcb0-wraps"', 'id="missing"'),
    ('aria-selected="true"', 'aria-selected="false"'),
    ('id="trace-builds"', 'id="missing"'),
])
def test_acquisition_requires_standard_timing_layout(compact_run, original, replacement):
    run = compact_run
    publication.install_daily_reports(run)
    out = run / "analysis_report"
    page = out / "acquisition/report.html"
    page.write_text(page.read_text().replace(original, replacement))
    build = publication.read_json(out / "build.json")
    audit = publication.read_json(run / "selection-audit.json")
    with pytest.raises(ValueError, match="standard diagnostic layout"):
        publication.verify_daily_reports(run, out, audit, build["swing"], build["acquisition"])


def test_eligible_pps_requires_its_own_chart(compact_run):
    run = compact_run
    publication.install_daily_reports(run)
    out = run / "analysis_report/acquisition"
    plots = out / "diagnostics/plots"
    plots.mkdir()
    (plots / "pi_conditions.png").write_bytes(b"synthetic")
    page = out / "report.html"
    page.write_text(page.read_text() + '<img src="diagnostics/plots/pi_conditions.png">')
    bounds = (timestamp("2026-07-02T00:00:00+00:00"), timestamp("2026-07-03T00:00:00+00:00"))
    with pytest.raises(ValueError, match="missing the PPS diagnostic charts"):
        publication._verify_acquisition_details(out, *bounds, [{"eligible": 1}])


def test_changed_checkout_after_promotion_rolls_back(compact_run, monkeypatch):
    run = compact_run
    publication.install_daily_reports(run)
    before = {path: path.read_bytes() for path in (
        run / "analysis_report/build.json", run / "analysis-report.json",
        run / "pps_analysis/presentation.json", run / "final-verification.json",
    )}
    checks = []

    def checkout(binding):
        checks.append(binding)
        if len(checks) == 3:
            raise ValueError("Synthetic checkout moved")

    monkeypatch.setattr(daily, "verify_checkout", checkout)
    with pytest.raises(ValueError, match="Synthetic checkout moved"):
        publication.install_daily_reports(run)
    assert {path: path.read_bytes() for path in before} == before


def test_compact_report_pair_can_be_exported_as_verified_pdfs(compact_run, monkeypatch):
    from pendulum_analysis.review.pdf_export import export

    run = compact_run
    publication.install_daily_reports(run)
    documents = []
    monkeypatch.setattr(export, "_find_chromium", lambda path: "test-browser")

    def print_pdf(_browser, content, path):
        documents.append(content)
        path.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(export, "_print_pdf", print_pdf)
    assert len(export.export_reports(run)) == 2
    assert "Seven days" in documents[0]
    assert "Latest day" in documents[1]
    (run / "analysis_report/acquisition/acquisition-daily.json").write_text("{}")
    with pytest.raises(export.ExportError, match="Missing or changed verified input"):
        export.export_reports(run, out=run / "second-pdf")
