"""Synthetic command routing and portable local calculator launch checks."""
from pathlib import Path
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from pendulum_analysis import cli
from pendulum_analysis.review import __main__ as builder
from pendulum_analysis.review import entry, server


def fake_builder(monkeypatch):
    calls = []

    def build(run, out, **options):
        calls.append((run, out, options))
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.html").write_text("Synthetic complete report")

    monkeypatch.setattr(builder, "build_report", build, raising=False)
    return calls


def test_audited_run_dispatches_to_review_without_changing_arguments(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    (run / "selection-audit.json").write_text("{}")
    calls = []
    monkeypatch.setattr(entry, "main", lambda argv: calls.append(argv) or 17)
    arguments = ["--out", str(tmp_path / "report"), str(run), "--timing-reference", "exit"]
    assert cli.main(arguments) == 17
    assert calls == [arguments]


@pytest.mark.parametrize("source", ["raw", "collection", "PCPS.CSV"])
def test_other_inputs_keep_the_science_suite(tmp_path, monkeypatch, source):
    from pendulum_analysis.suite import __main__ as suite
    calls = []
    monkeypatch.setattr(suite, "main", lambda argv: calls.append(argv) or 23)
    arguments = [str(tmp_path / source), "--diagnostics"]
    assert cli.main(arguments) == 23
    assert calls == [arguments]


def test_default_entry_finishes_with_static_report_and_reopen_launcher(tmp_path, monkeypatch):
    calls = fake_builder(monkeypatch)
    monkeypatch.setattr(server, "main", lambda _: pytest.fail("Default build must finish without serving"))
    run = tmp_path / "audited run"
    run.mkdir()
    assert entry.main([str(run)]) == 0
    out = run / "analysis_report"
    assert calls == [(run, out, {"timing_reference": "midpoint"})]
    launcher = out / "Open report.command"
    command = launcher.read_text()
    assert "pendulum_analysis.review.entry" in command
    assert "--serve --open-browser" in command
    assert sys.executable in command
    assert ".venv/bin/python" not in command.replace(sys.executable, "")
    assert launcher.stat().st_mode & 0o111
    assert (out / "report.html").read_text() == "Synthetic complete report"


def test_entry_serves_static_base_with_separate_live_output(tmp_path, monkeypatch):
    calls = fake_builder(monkeypatch)
    served = []
    monkeypatch.setattr(server, "main", lambda argv: served.append(argv))
    assert entry.main([str(tmp_path / "run"), "--out", str(tmp_path / "report"),
                       "--timing-reference", "exit", "--serve", "--open-browser"]) == 0
    run, out, _ = calls[0]
    assert served == [["--run", str(run), "--base", str(out), "--out", str(out / ".calculator"),
                       "--timing-reference", "exit", "--open-browser"]]
    assert (out / "report.html").read_text() == "Synthetic complete report"


def test_static_open_browser_uses_report_uri(tmp_path, monkeypatch):
    fake_builder(monkeypatch)
    opened = []
    monkeypatch.setattr(entry.webbrowser, "open", lambda url: opened.append(url))
    entry.main([str(tmp_path / "run"), "--open-browser"])
    assert opened == [(tmp_path / "run/analysis_report/report.html").as_uri()]


def test_launcher_imports_package_from_an_unrelated_working_directory(tmp_path):
    launcher = tmp_path / "Open report.command"
    entry.write_command_launcher(launcher, "pendulum_analysis.review.entry", ["--help"])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    result = subprocess.run([str(launcher)], cwd=elsewhere, env=environment,
                            capture_output=True, text=True, check=True)
    assert "--serve" in result.stdout


def test_calculation_revision_hashes_installed_package_without_repository(tmp_path, monkeypatch):
    package = tmp_path / "site-packages/pendulum_analysis"
    (package / "review").mkdir(parents=True)
    (package / "suite").mkdir()
    (package / "tests").mkdir()
    for name in ("__init__.py", "review/server.py", "suite/timing.py", "tests/test_fake.py"):
        (package / name).write_text("# synthetic installed module\n")
    monkeypatch.setattr(server, "__file__", str(package / "review/server.py"))
    first = server.calculation_revision()
    assert set(first) == {"__init__.py", "review/server.py", "suite/timing.py"}
    (package / "suite/timing.py").write_text("# changed timing implementation\n")
    assert first != server.calculation_revision()
    changed = server.calculation_revision()
    (package / "review/report.html").write_text('<h1>Synthetic changed presentation</h1>')
    assert changed != server.calculation_revision()


@pytest.mark.parametrize("nested", [False, True])
def test_server_builds_its_base_when_not_supplied(tmp_path, monkeypatch, nested):
    builds = fake_builder(monkeypatch)
    calculators = []

    class Calculator:
        def __init__(self, run, base, out):
            self.run, self.base, self.out = run, base, out
            out.mkdir(parents=True, exist_ok=True)
            self.context = SimpleNamespace(parts=[{"id": "part-0001"}])
            self.jobs = {"synthetic": {"status": "ready"}}
            self.worker = SimpleNamespace(shutdown=lambda **_: None)
            calculators.append(self)

        def submit(self, ids, compare, timing_reference):
            return {"key": "synthetic"}

    class HTTPServer:
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 0)
            self.server_address = ("127.0.0.1", 12345)

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(server, "ReviewCalculator", Calculator)
    monkeypatch.setattr(server, "ThreadingHTTPServer", HTTPServer)
    run = tmp_path / "run"
    out = run / "analysis_report/.calculator" if nested else tmp_path / "live"
    server.main(["--run", str(run), "--out", str(out)])
    base = run / "analysis_report" if nested else out / ".source"
    assert builds == [(run, base, {"timing_reference": "midpoint"})]
    assert calculators[0].base == base
    assert (out / "runtime.json").is_file()


@pytest.mark.parametrize('relative', ['', 'swing_analysis', 'pps_analysis', 'parts/p', 'sources/s', 'analysis_report'])
def test_server_rejects_source_directory_as_live_output_before_building(tmp_path, monkeypatch, relative):
    builds = fake_builder(monkeypatch)
    with pytest.raises(SystemExit):
        server.main(["--run", str(tmp_path), "--out", str(tmp_path / relative)])
    assert not builds


def test_calculator_accepts_separate_live_folder_under_default_report(tmp_path, monkeypatch):
    run = tmp_path / "run"
    base = run / "analysis_report"
    base.mkdir(parents=True)
    (base / "build.json").write_text(json.dumps(dict(source="run", source_hashes={}, acquisition_hashes={})))
    monkeypatch.setattr(server, "load_run", lambda _: ({}, {}, []))
    context = SimpleNamespace(reference_label="Synthetic reference", shared_chunks={})
    monkeypatch.setattr(server, "SelectionContext", lambda *a, **kw: context)
    monkeypatch.setattr(server, "calculation_revision", lambda: {})
    calculator = server.ReviewCalculator(run, base, base / ".calculator")
    try:
        assert calculator.reference_label == "Synthetic reference"
        assert calculator.out == base / ".calculator"
    finally:
        calculator.worker.shutdown()


def test_catalog_exposes_unavailable_historical_reference():
    handler = server.ReviewHandler.__new__(server.ReviewHandler)
    handler.path = "/api/catalog"
    handler.calculator = SimpleNamespace(
        initial_key="synthetic", jobs={"synthetic": dict(recordings=["part-0001"], compare_reference=False)},
        reference_label="Unavailable for this recording span",
        context=SimpleNamespace(available_recordings=[dict(id="part-0001")],
                                colours={"part-0001": "blue"}, reference_available=False))
    sent = []
    handler.send_data = lambda value: sent.append(value)
    handler.do_GET()
    assert sent[0]["reference_available"] is False
    assert sent[0]["reference_label"] == "Unavailable for this recording span"
