"""Present independent PPS continuity and GNSS diagnostic evidence."""
from html import escape

import pandas as pd


def _rows(value, prefix=""):
    """Keep nested counter/coverage names explicit in a compact lookup table."""
    if not isinstance(value, dict):
        return []
    result = []
    for key, item in value.items():
        name = (prefix + " / " if prefix else "") + key.replace("_", " ")
        if isinstance(item, dict):
            result.extend(_rows(item, name))
        elif isinstance(item, (str, int, float, bool)) or item is None:
            result.append((name, item))
    return result


def write_disruption_section(summary, tables, *, compact=False):
    from .report import _details, _table

    if not summary:
        return ""
    title = "PPS/GNSS continuity and diagnostic coverage"
    if compact:
        return ('<section id="disruption-overview"><h2>' + title + '</h2>'
                '<p>Physical PPS continuity, GNSS qualification and receiver-input evidence are '
                'checked separately. <a href="#tab-health" onclick="document.getElementById('
                "'tab-health').click()\">See the disruption findings and coverage</a>.</p>"
                + _overview(summary) + '</section>')
    parts = ['<section id="pps-gnss-disruptions"><h3>' + title + '</h3>', _overview(summary),
        '<p>Startup acquisition is retained separately from later findings. A present zero mask '
        'means no listed condition was observed in that mask’s window; missing telemetry does not '
        'establish health. The receiver <code>rx</code> mask is accumulated evidence: repeated '
        'periodic observations are not counts of faulty sentences or independent incidents. '
        'An RMC timestamp gap alone does not prove a missing PPS edge or transmitted sentence.</p>']
    for scope, label in (("full", "Full retained capture"), ("new", "New since baseline")):
        population = summary.get(scope)
        if not population:
            continue
        parts.append('<h3>' + label + '</h3>')
        for key, caption in (("physical", "Physical continuity and label checks"),
                             ("diagnostics", "Diagnostic mask coverage and observations"),
                             ("findings", "Findings by category")):
            rows = _rows(population.get(key))
            if rows:
                parts.append(_table(["Check", "Value"], rows, label + ': ' + caption))
    frames = {key.removeprefix("disruption_"): frame for key, frame in tables.items()}
    for key, label in (("physical", "Physical continuity and label findings"),
                        ("issues", "Disruption and diagnostic findings"),
                        ("masks", "Mask observations — record counts, not incident counts")):
        frame = frames.get(key)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        # The complete evidence remains exported. Bound the HTML for long captures.
        visible = frame.drop(columns=[name for name in ("raw", "raw_tokens") if name in frame])
        parts.append('<h3>' + label + '</h3>')
        parts.append(_table([str(name).replace('_', ' ') for name in visible.columns],
                            visible.head(100).itertuples(index=False, name=None), label))
        if len(frame) > 100:
            parts.append('<p>Showing the first 100 of ' + str(len(frame)) + ' rows. '
                         'The complete table is in <a href="csv/disruption_' + key + '.csv">'
                         'the CSV export</a>.</p>')
        else:
            parts.append('<p><a href="csv/disruption_' + key + '.csv">Complete ' + label + ' CSV</a>.</p>')
    parts.append('<p>Status positions are bounded by retained surrounding PPS records where '
        'available. Those GNSS labels locate the recorded observation; they do not establish '
        'the precise time of accumulated receiver evidence or a queued transition. Separately '
        'frozen file prefixes can extend beyond the last common PPS anchor; such wire evidence '
        'does not establish simultaneous measurement coverage. Pulse '
        'continuity cannot certify GNSS phase accuracy, and diagnostic evidence does not change '
        'timing qualification or the production correction.</p>')
    parts.append(_details("Disruption methods, boundaries and limitations", summary))
    parts.append('</section>')
    return ''.join(parts)


def _overview(summary):
    parts = []
    for scope, label in (("full", "Full retained capture"), ("new", "New since baseline")):
        population = summary.get(scope)
        if not population:
            continue
        headline = population.get('headline') or population.get('status')
        if headline:
            headline = {
                'post_startup_findings': 'Post-acquisition PPS/GNSS findings require review.',
                'coverage_limited': 'Evidence coverage is limited; a complete health conclusion is unavailable.',
                'no_post_startup_findings': 'No post-acquisition PPS/GNSS findings in the retained evidence.',
            }.get(headline, headline)
            parts.append('<p><strong>' + label + ':</strong> ' + escape(str(headline)) + '</p>')
    warnings = summary.get('warnings', [])
    if warnings:
        parts.append('<ul>' + ''.join('<li>' + escape(str(item)) + '</li>' for item in warnings) + '</ul>')
    return ''.join(parts)
