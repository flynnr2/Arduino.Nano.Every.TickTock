"""Synthetic checks for the verified offline PDF command."""
import hashlib
import json

import pytest

from pendulum_analysis import cli
from pendulum_analysis.review.pdf_export import acquisition, export, swing
from pendulum_analysis.review.pdf_export.layout import Page, Report, figure


@pytest.fixture
def verified_run(tmp_path):
    run = tmp_path / "verified run"

    def write(name, data):
        path = run / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        return hashlib.sha256(path.read_bytes()).hexdigest()

    counts = {"CSW": 30, "CPS": 60}
    start, end = "2026-01-01T00:00:00+00:00", "2026-01-01T00:01:00+00:00"
    selection = write("selection-audit.json", dict(counts=counts, requested_start_utc=start,
                                                   requested_end_utc_exclusive=end))
    figure_hash = write("analysis_report/assets/plot.png", b"synthetic chart input")
    pps_summary = write("pps_analysis/summary.json", {"complete": True})
    swing_summary = write("swing_analysis/summary.json", {"complete": True})
    integrity = write("additional-integrity.json", {"checked": True})
    build = write("analysis_report/build.json", dict(
        complete=True, fingerprint={"sources": {"selection-audit.json": selection}},
        output_hashes={"assets/plot.png": figure_hash}, timing_reference="midpoint",
        swing_rows=30, selected_pps=60, selected_start=start, selected_end=end,
    ))
    presentation = write("pps_analysis/presentation.json", dict(
        complete=True, report_kind="acquisition_system_diagnostics",
        analysis_summary_sha256=pps_summary, assets_sha256={}, report_sha256={},
    ))
    write("final-verification.json", dict(
        complete=True, selected_records=counts, source_verification_sha256=integrity,
        default_analysis_report=dict(complete=True, build_sha256=build, timing_reference="midpoint",
                                     validation={"status": "verified", "rows": 30}),
        acquisition_diagnostics={"presentation_sha256": presentation},
        combined_reports={"pps": {"summary_sha256": pps_summary}, "swing": {"summary_sha256": swing_summary}},
    ))
    return run


@pytest.fixture
def fake_reports(monkeypatch):
    calls = []

    def swing_report(run, scope):
        calls.append(scope)
        return Report("Swing analysis", [Page("Timing", figure(run / "analysis_report/assets/plot.png", "Trace"))])

    monkeypatch.setattr(swing, "build", swing_report)
    monkeypatch.setattr(acquisition, "build", lambda run: Report("Acquisition", [Page("PPS", "<p>Trace</p>")]))
    monkeypatch.setattr(export, "_find_chromium", lambda path: "synthetic-browser")

    def render(browser, html, destination):
        assert browser == "synthetic-browser"
        assert "<script" not in html and "@page" in html
        assert "01 Jan 2026 00:01 UTC" in html
        destination.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(export, "_print_pdf", render)
    return calls


def test_pdf_command_builds_both_static_reports(verified_run, fake_reports, capsys):
    assert cli.main(["--format", "pdf", str(verified_run), "--scope", "part-0001"]) == 0
    paths = [verified_run / "pdf" / name for name in export.FILENAMES]
    assert fake_reports == ["part-0001"]
    assert capsys.readouterr().out.splitlines() == list(map(str, paths))
    assert all(path.read_bytes().startswith(b"%PDF-") for path in paths)
    with pytest.raises(export.ExportError, match="already exists"):
        export.export_reports(verified_run)


def test_pdf_detects_a_changed_verified_figure(verified_run, fake_reports):
    (verified_run / "analysis_report/assets/plot.png").write_bytes(b"changed chart")
    with pytest.raises(export.ExportError, match="Missing or changed verified input: analysis_report/assets/plot.png"):
        export.export_reports(verified_run)
    assert not (verified_run / "pdf").exists()


def test_failed_second_render_leaves_no_partial_pair(verified_run, fake_reports, monkeypatch):
    def render(_browser, _html, destination):
        if destination.name == export.FILENAMES[1]:
            raise export.ExportError("Second render failed")
        destination.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(export, "_print_pdf", render)
    with pytest.raises(export.ExportError, match="Second render failed"):
        export.export_reports(verified_run)
    assert not list((verified_run / "pdf").iterdir())


def test_pdf_command_requires_a_verified_run(tmp_path, capsys):
    with pytest.raises(SystemExit) as result:
        cli.main([str(tmp_path), "--format", "pdf"])
    assert result.value.code == 1
    assert "completed, verified run with both reports" in capsys.readouterr().err


def test_acquisition_pdf_adds_only_available_full_trace_figures(verified_run):
    base = verified_run / "pps_analysis"
    diagnostics = base / "diagnostics"
    diagnostics.mkdir()
    (diagnostics / "evidence.json").write_text("{}")
    presentation_path = base / "presentation.json"
    presentation = json.loads(presentation_path.read_text())
    presentation["coverage"] = {"status": "available", "trace_records": 1}
    names = ["ir_pps_unwrapped_phase", "ir_pps_phase_density", "ir_pps_close_arrivals"]

    def figure_path(name):
        return diagnostics / "plots" / f"{name}.png"

    def pages_with_figures():
        presentation_path.write_text(json.dumps(presentation))
        return [name for name in names if any(
            f"/plots/{name}.png" in page.body for page in acquisition.build(verified_run).pages
        )]

    assert pages_with_figures() == []
    figure_path(names[0]).parent.mkdir()
    for name in names[1:]:
        figure_path(name).write_bytes(b"synthetic chart input")
    for name in names[:2]:
        presentation["assets_sha256"][f"plots/{name}.png"] = "synthetic hash"
    assert pages_with_figures() == [names[1]]
    figure_path(names[0]).write_bytes(b"synthetic chart input")
    presentation["assets_sha256"][f"plots/{names[2]}.png"] = "synthetic hash"
    assert pages_with_figures() == names


def test_swing_pdf_uses_the_selected_thermal_residual_scope(verified_run):
    source = verified_run / "analysis_report"
    audit = verified_run / "selection-audit.json"
    selection = json.loads(audit.read_text())
    selection["operator_context"] = {"events": []}
    audit.write_text(json.dumps(selection))

    scope = "part-0001"
    folder = f"assets/charts/{scope}"
    manifest = source / "build.json"
    metadata = json.loads(manifest.read_text())
    metadata["eligible"] = 30
    names = ["selected_thermal_residuals.png", "selected_thermal_residuals.csv",
             "selected_thermal_models.json"]
    metadata["output_hashes"].update({f"{folder}/{name}": "synthetic" for name in names})
    manifest.write_text(json.dumps(metadata))
    view = {"metrics": "", "exceptionTitle": "", "environment": ""}
    document = dict(title="Synthetic pendulum report", scopes={"all": view, scope: view},
                    availableRecordings=[dict(id=scope, label="Recording 1", rows=30, valid_rows=30,
                                              start_utc=1767225600, end_utc=1767225660)])
    (source / "assets/scopes.js").write_text("window.REVIEW=" + json.dumps(document) + ";\n")

    pages = swing.build(verified_run, scope).pages
    thermal, = [page for page in pages if page.kicker == "Environmental residuals"]
    assert f"{folder}/selected_thermal_residuals.png" in thermal.body
    assert all(f"{folder}/{name}" in pages[-1].body for name in names[1:])
    assert all(page.kicker != "Environmental residuals" for page in swing.build(verified_run).pages)
