"""Build the reviewed pendulum report or export both verified reports as PDFs."""
import argparse
from pathlib import Path
import shlex
import sys
import webbrowser


def write_command_launcher(path, module, arguments):
    """Keep the selected interpreter and package available from any working folder."""
    package_parent = Path(__file__).resolve().parents[2]
    command = shlex.join([sys.executable, "-m", module, *map(str, arguments)])
    path = Path(path)
    path.write_text("#!/bin/sh\nexport PYTHONPATH=" + shlex.quote(str(package_parent))
                    + '${PYTHONPATH:+:"$PYTHONPATH"}\nexec ' + command + "\n", encoding="utf-8")
    path.chmod(0o755)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Completed audited daily run")
    parser.add_argument("--out", type=Path, help="Default: RUN/analysis_report for HTML or RUN/pdf for PDF")
    parser.add_argument("--format", choices=("html", "pdf"), default="html", help="Output format (default: html)")
    parser.add_argument("--timing-reference", choices=("midpoint", "exit"), help="Default for HTML: midpoint")
    parser.add_argument("--scope", default=None, help="PDF timing report scope: all or a recording ID such as part-0001")
    parser.add_argument("--chromium", help="Installed Chromium or Chrome executable for PDF export")
    parser.add_argument("--serve", action="store_true", help="Run the local recording calculator until stopped")
    parser.add_argument("--open-browser", action="store_true", help="Open the report in your browser")
    args = parser.parse_args(argv)
    run = args.run.resolve()
    if args.format == "pdf":
        if args.serve or args.open_browser:
            parser.error("PDF export cannot be combined with --serve or --open-browser")
        from .pdf_export.export import ExportError, export_reports

        try:
            paths = export_reports(run, args.out, chromium=args.chromium, scope=args.scope or "all",
                                   timing_reference=args.timing_reference)
        except ExportError as error:
            parser.exit(1, f"{parser.prog}: {error}\n")
        for path in paths:
            print(path)
        return 0
    if args.scope is not None or args.chromium is not None:
        parser.error("--scope and --chromium apply to PDF export")
    timing_reference = args.timing_reference or "midpoint"
    out = (args.out or run / "analysis_report").resolve()
    from .__main__ import build_report
    build_report(run, out, timing_reference=timing_reference)
    write_command_launcher(out / "Open report.command", "pendulum_analysis.review.entry", [
        str(run), "--out", str(out), "--timing-reference", timing_reference,
        "--serve", "--open-browser"])
    if args.serve:
        from .server import main as serve
        arguments = ["--run", str(run), "--base", str(out), "--out", str(out / ".calculator"),
                     "--timing-reference", timing_reference]
        if args.open_browser:
            arguments.append("--open-browser")
        serve(arguments)
    else:
        print(out / "report.html")
        if args.open_browser:
            webbrowser.open((out / "report.html").as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
