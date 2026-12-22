"""Export a verified local run as two static PDFs using installed Chromium."""
from datetime import datetime, timezone
import hashlib
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .layout import document


FILENAMES = ("swing-analysis.pdf", "acquisition-system-diagnostics.pdf")


class ExportError(RuntimeError):
    """A verified offline export could not be produced."""


def _digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class _VerifiedRun:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.hashes = {}
        self.checked = set()
        try:
            final = _read(self.path / "final-verification.json")
            swing = final["default_analysis_report"]
            if not (final["complete"] and swing["complete"]
                    and swing["validation"]["status"] == "verified"):
                raise ExportError("Both analyses must pass verification before PDF export.")
            self._add_hashes({
                "analysis_report/build.json": swing["build_sha256"],
                "pps_analysis/presentation.json": final["acquisition_diagnostics"]["presentation_sha256"],
            })
            build = _read(self.check("analysis_report/build.json"))
            presentation = _read(self.check("pps_analysis/presentation.json"))
            self.compact = build.get("schema") == "pendulum-compact-daily-report.v1"
            if self.compact:
                self._add_hashes(build["input_hashes"])
                self._add_hashes(build["output_hashes"], "analysis_report")
                self._add_hashes(presentation["report_sha256"], "pps_analysis")
                self._add_hashes({
                    "analysis_report/acquisition/report.html": presentation["daily_report_sha256"],
                    "analysis_report/acquisition/acquisition-daily.json": presentation["daily_summary_sha256"],
                })
                selection = _read(self.check("selection-audit.json"))
                if (not build["complete"] or not presentation["complete"]
                        or presentation["report_kind"] != "acquisition_hardware_daily"
                        or selection["counts"] != final["selected_records"]
                        or build["selected_end"] != selection["requested_end_utc_exclusive"]
                        or build["timing_reference"] != swing["timing_reference"]):
                    raise ExportError("The compact reports and verification do not describe the same run.")
                self.timing_reference = build["timing_reference"]
                return
            self._add_hashes({
                "pps_analysis/summary.json": final["combined_reports"]["pps"]["summary_sha256"],
                "swing_analysis/summary.json": final["combined_reports"]["swing"]["summary_sha256"],
                "additional-integrity.json": final["source_verification_sha256"],
            })
            self._add_hashes(build["fingerprint"]["sources"])
            self._add_hashes(build["output_hashes"], "analysis_report")
            self._add_hashes(presentation["assets_sha256"], "pps_analysis/diagnostics")
            self._add_hashes(presentation["report_sha256"], "pps_analysis")
            selection = _read(self.check("selection-audit.json"))
            self.check("pps_analysis/summary.json")
            expected = final["selected_records"]
            if not (build["complete"] and presentation["complete"]
                    and presentation["report_kind"] == "acquisition_system_diagnostics"
                    and presentation["analysis_summary_sha256"] == self.hashes[self.path / "pps_analysis/summary.json"]
                    and selection["counts"] == expected
                    and build["swing_rows"] == expected["CSW"] == swing["validation"]["rows"]
                    and build["selected_pps"] == expected["CPS"]
                    and build["timing_reference"] == swing["timing_reference"]
                    and build["selected_start"] == selection["requested_start_utc"]
                    and build["selected_end"] == selection["requested_end_utc_exclusive"]):
                raise ExportError("The saved reports and verification do not describe the same run.")
            self.timing_reference = build["timing_reference"]
            start = _utc_date(build["selected_start"])
            end = _utc_date(build["selected_end"])
            self.coverage = f"Recording window · {start} to {end} UTC (end exclusive)"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise ExportError(f"Expected a completed, verified run with both reports at {self.path}: {error}") from error

    def _add_hashes(self, entries, prefix=""):
        for name, sha in entries.items():
            path = self._inside(Path(prefix) / name)
            if path in self.hashes and self.hashes[path] != sha:
                raise ExportError(f"Conflicting verified checksums: {path.relative_to(self.path)}")
            self.hashes[path] = sha

    def _inside(self, path):
        path = (self.path / path).resolve()
        if not path.is_relative_to(self.path):
            raise ExportError(f"Report input is outside the verified run: {path}")
        return path

    def check(self, path):
        path = self._inside(path)
        if path not in self.checked:
            expected = self.hashes.get(path)
            label = path.relative_to(self.path)
            if expected is None:
                raise ExportError(f"Missing verified checksum for {label}")
            if not path.is_file() or _digest(path) != expected:
                raise ExportError(f"Missing or changed verified input: {label}")
            self.checked.add(path)
        return path


def _utc_date(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("Report timestamps must include a UTC offset")
    return stamp.astimezone(timezone.utc).strftime("%d %b %Y %H:%M")


class _Images(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            src = urlsplit(dict(attrs).get("src", ""))
            if src.scheme != "file" or src.netloc or not src.path or src.query or src.fragment:
                raise ExportError("PDF figures must be verified local image files.")
            self.paths.append(Path(url2pathname(src.path)))


def _find_chromium(explicit):
    if explicit:
        command = shutil.which(str(explicit))
        if command:
            return str(Path(command).resolve())
        raise ExportError(f"Chromium executable not found: {explicit}")
    candidates = ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"]
    if sys.platform == "darwin":
        candidates.extend(str(Path("/Applications") / f"{app}.app/Contents/MacOS/{app}")
                          for app in ("Chromium", "Google Chrome"))
    for candidate in candidates:
        command = shutil.which(candidate)
        if command:
            return command
    raise ExportError("Install Chromium or Chrome locally, or specify its executable with --chromium.")


def _print_pdf(chromium, html, target):
    page = target.with_suffix(".html")
    page.write_text(html, encoding="utf-8")
    profile = target.with_suffix(".profile")
    command = [chromium, "--headless", "--no-first-run", "--no-default-browser-check",
               "--disable-background-networking", "--disable-component-update", "--disable-extensions",
               "--no-pdf-header-footer", f"--user-data-dir={profile}",
               f"--print-to-pdf={target}", page.as_uri()]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ExportError(f"Chromium failed while rendering {target.name}: {error}") from error
    if result.returncode != 0 or not target.is_file():
        detail = (result.stderr or result.stdout).strip()[-900:]
        raise ExportError(f"Chromium could not render {target.name}: {detail or 'no PDF was written'}")
    with target.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ExportError(f"Chromium produced an invalid PDF: {target.name}")


def _install(staged, results):
    installed = []
    try:
        for temporary, destination in zip(staged, results):
            os.link(temporary, destination)
            installed.append((temporary, destination))
    except OSError:
        for temporary, destination in installed:
            if destination.exists() and temporary.samefile(destination):
                destination.unlink()
        raise


def _compact_documents(verified, scope):
    from ..daily_publication import _Links

    if scope != "all":
        raise ExportError("Recording scopes require a verified detailed report.")
    pages = []
    for relative in ("analysis_report/report.html", "analysis_report/acquisition/report.html"):
        page = verified.check(relative)
        text = page.read_text()
        links = _Links()
        links.feed(text)
        for value in links.files:
            verified.check(page.parent / value)
        base = escape(page.parent.as_uri() + "/", quote=True)
        text = re.sub(r"<html\b[^>]*>", lambda m: m[0] + f'<base href="{base}">'
                      '<style>@page{size:A4;margin:12mm}tr{break-inside:avoid}</style>', text, count=1)
        pages.append(text)
    return pages


def export_reports(run, out=None, *, chromium=None, scope="all", timing_reference=None):
    """Generate both PDFs from one verified snapshot and return their paths."""
    from . import acquisition, swing

    verified = _VerifiedRun(run)
    if timing_reference and timing_reference != verified.timing_reference:
        raise ExportError(f"This verified run uses {verified.timing_reference} timing. "
                          "Export with that reference or supply another verified run.")
    browser = _find_chromium(chromium)
    out = Path(out).resolve() if out else verified.path / "pdf"
    results = tuple(out / name for name in FILENAMES)
    if any(path.exists() or path.is_symlink() for path in results):
        raise ExportError(f"A report PDF already exists in {out}. Choose a new --out directory.")
    try:
        if verified.compact:
            documents = _compact_documents(verified, scope)
        else:
            reports = (swing.build(verified.path, scope), acquisition.build(verified.path))
            documents = []
            for report in reports:
                if not report.pages:
                    raise ExportError(f"No printable pages for {report.title}.")
                html = document(report, verified.coverage)
                images = _Images()
                images.feed(html)
                for path in (*report.inputs, *images.paths):
                    verified.check(path)
                documents.append(html)
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".pdf-export-", dir=out) as directory:
            staged = tuple(Path(directory) / name for name in FILENAMES)
            for html, target in zip(documents, staged):
                _print_pdf(browser, html, target)
            _install(staged, results)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ExportError(f"Could not export the verified report pair: {error}") from error
    return results
