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
        (out / "report.html").write_text('<a href="assets/daily-history.json">Seven days</a>')
        return dict(start_utc=start, end_utc=end, recorded_rows=1, periods=0)

    def acquisition(source, out):
        result = dict(start_utc="2026-07-02T00:00:00+00:00", end_utc_exclusive="2026-07-03T00:00:00+00:00",
                      complete=True, captures=1, panels=[dict(captures=1)])
        write(out / "acquisition-daily.json", result)
        (out / "report.html").write_text('<a href="acquisition-daily.json">Latest day</a>')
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
