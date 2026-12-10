"""Shared A4 layout for the offline report editions."""
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Sequence


@dataclass(frozen=True)
class Page:
    title: str
    body: str
    kicker: str = ""


@dataclass(frozen=True)
class Report:
    title: str
    pages: Sequence[Page]
    inputs: Sequence[Path] = ()


def figure(path, caption, *, size="full"):
    if size not in {"full", "medium", "small", "tall"}:
        raise ValueError(f"Unknown print figure size: {size}")
    url = escape(Path(path).resolve().as_uri(), quote=True)
    return (f'<figure class="figure-{size}"><img src="{url}" alt="{escape(caption, quote=True)}">'
            f'<figcaption>{escape(caption)}</figcaption></figure>')


def table(headers, rows):
    def row(cells, tag):
        return "<tr>" + "".join(f"<{tag}>{escape(str(cell))}</{tag}>" for cell in cells) + "</tr>"

    return ("<table><thead>" + row(headers, "th") + "</thead><tbody>"
            + "".join(row(cells, "td") for cells in rows) + "</tbody></table>")


PRINT_CSS = """
@page {
  size: A4;
  margin: 14mm 14mm 16mm;
  @bottom-left { content: "Pendulum Timer"; font: 8pt sans-serif; color: #52666f; }
  @bottom-right { content: "Page " counter(page); font: 8pt sans-serif; color: #52666f; }
}
* { box-sizing: border-box; }
html { color: #173039; background: white; print-color-adjust: exact; }
body { margin: 0; font: 10pt/1.4 Arial, "Liberation Sans", sans-serif; }
.sheet + .sheet { break-before: page; }
.masthead { border-top: 1.6mm solid #237169; padding-top: 4mm; margin-bottom: 5mm; }
.report-name { margin: 0; font-size: 25pt; font-weight: bold; line-height: 1.13; letter-spacing: -.25pt; }
.running-title { margin: 0; font-size: 9pt; font-weight: bold; }
.coverage { margin: 1.5mm 0 0; color: #4a626a; font-size: 8.5pt; }
.kicker { margin: 0 0 1.5mm; color: #246860; font-size: 8pt; font-weight: bold; letter-spacing: .45pt; }
.page-title { font-size: 19pt; line-height: 1.18; margin: 0 0 3.5mm; }
h3 { font-size: 12pt; line-height: 1.2; margin: 4mm 0 1.8mm; }
h2, h3, h4 { break-after: avoid; }
p { margin: 0 0 2.5mm; orphans: 2; widows: 2; }
ul, ol { margin: 1.5mm 0 3mm; padding-left: 5mm; }
li { margin-bottom: 1mm; }
table { width: 100%; border-collapse: collapse; margin: 3mm 0; font-size: 8.8pt; overflow-wrap: anywhere; }
thead { display: table-header-group; }
th, td { padding: 1.5mm 2mm; text-align: left; vertical-align: top; border-bottom: .2mm solid #dce6e8; }
th { background: #eaf3f2; color: #173a40; font-weight: bold; }
tr { break-inside: avoid; }
figure { margin: 3mm 0; break-inside: avoid; }
figure img { display: block; width: auto; height: auto; max-width: 100%; max-height: 150mm; margin: 0 auto; }
.figure-medium img { max-height: 100mm; }
.figure-small img { max-height: 65mm; }
.figure-tall img { max-height: 190mm; }
figcaption, .note { font-size: 8.5pt; color: #47616a; margin-top: 1.5mm; }
code { font: 8.2pt "Liberation Mono", Menlo, monospace; overflow-wrap: anywhere; }
a { color: #18594e; }
"""


def document(report, coverage):
    """Render a static document with local chart assets and no executable content."""
    sheets = []
    for index, page in enumerate(report.pages):
        header_class = "report-name" if index == 0 else "running-title"
        header_tag = "h1" if index == 0 else "p"
        kicker = f'<p class="kicker">{escape(page.kicker)}</p>' if page.kicker else ""
        sheets.append(
            f'<section class="sheet"><header class="masthead"><{header_tag} class="{header_class}">'
            f'{escape(report.title)}</{header_tag}><p class="coverage">{escape(coverage)}</p></header>'
            f'{kicker}<h2 class="page-title">{escape(page.title)}</h2>{page.body}</section>'
        )
    return ('<!doctype html><html lang="en-GB"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" '
            'content="default-src \'none\'; img-src file: data:; style-src \'unsafe-inline\'">'
            f'<title>{escape(report.title)}</title><style>{PRINT_CSS}</style></head>'
            f'<body>{"".join(sheets)}</body></html>')
