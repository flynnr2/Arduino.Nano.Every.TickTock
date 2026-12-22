"""Portable PPS and evidence sections for the pooled clock report.

Consumes completed native results; does not recalibrate, filter, or rewrite them.
All generated links refer to copies below the supplied output directory.
"""
from __future__ import annotations

import csv
import html
import json
import shutil
from pathlib import Path

import pandas as pd


EXCLUSION_LABELS = {
    'window_boundary_half': 'A constituent swing falls outside the selected time range',
    'midpoint_boundary_unavailable': 'The starting optical passage has no continuous midpoint support',
    'outside_calibration_support': 'PPS calibration does not cover this capture',
    'partner_without_calibration': 'The adjacent swing has no PPS calibration',
    'unpaired_boundary_half': 'A neighbouring swing is unavailable at a recording boundary',
    'source_timing_invalid': 'The acquisition timing checks rejected the source capture',
    'paired_timing_unavailable': 'The reconstructed pair is ineligible in the saved analysis',
    'calibrated_timing_unavailable': 'Calibrated timing is unavailable in the saved analysis',
}
EXCLUSION_COLUMNS = [
    'dataset', 'session', 'source_row', 'sequence', 'epoch', 'receipt_utc',
    'tick_source_row', 'tock_source_row', 'source_raw_valid', 'source_calibrated_valid',
    'analysis_raw_valid', 'analysis_calibrated_valid', 'source_calibration_reason',
    'source_event_reasons', 'reason', 'explanation',
]


def _true(value):
    return str(value).lower() in ('true', '1', '1.0')


def exclusion_evidence(part, *, sealed_only=False):
    """Explain each excluded analysis row from its acquisition and half ownership."""
    frame = part.get('frame')
    if frame is None or 'calibrated_valid' not in frame:
        return pd.DataFrame(columns=EXCLUSION_COLUMNS)
    excluded = frame.loc[~frame.calibrated_valid.map(_true)]
    if excluded.empty:
        return pd.DataFrame(columns=EXCLUSION_COLUMNS)
    csv_dir = Path(part['folder']) / 'csv'
    source_path = csv_dir / 'swing_source_intervals.csv.gz'
    columns = {'source_row', 'raw_valid', 'calibrated_valid', 'calibration_alignment_reason'}
    source = part.get("source_frame", frame) if sealed_only else (
        pd.read_csv(source_path, usecols=lambda name: name in columns) if source_path.is_file() else frame)
    source = source.set_index('source_row')
    events_path = csv_dir / 'swing_events.csv'
    events = pd.read_csv(events_path) if not sealed_only and events_path.is_file() else pd.DataFrame()
    event_reasons = (events.set_index('source_row').reasons.to_dict()
                     if {'source_row', 'reasons'}.issubset(events.columns) else {})
    rows = []
    for _, capture in excluded.iterrows():
        original = source.loc[capture.source_row]
        calibration_reason = original.get('calibration_alignment_reason', '')
        if _true(capture.get('window_owner_excluded')):
            reason = 'window_boundary_half'
        elif (part.get('settings', {}).get('timing_reference') == 'midpoint'
                and _true(capture.get('exit_calibrated_valid'))
                and not _true(capture.get('midpoint_calibrated_valid'))):
            reason = 'midpoint_boundary_unavailable'
        elif not _true(original.get('raw_valid')):
            reason = 'source_timing_invalid'
        elif not _true(original.calibrated_valid):
            reason = ('outside_calibration_support' if calibration_reason == 'outside_calibration_support'
                      else 'calibrated_timing_unavailable')
        else:
            owners = [capture.get(side + '_source_row') for side in ('tick', 'tock')]
            if any(owner not in source.index for owner in owners):
                reason = 'unpaired_boundary_half'
            elif any(not _true(source.at[owner, 'calibrated_valid']) for owner in owners):
                reason = 'partner_without_calibration'
            else:
                reason = 'paired_timing_unavailable'
        rows.append(dict(dataset=part['id'], session=part.get('session', part['id']),
                         source_row=capture.source_row,
                         sequence=capture.get('sequence_extended', capture.get('seq')),
                         epoch=capture.get('epoch'), receipt_utc=capture.get('receipt_utc'),
                         tick_source_row=capture.get('tick_source_row'),
                         tock_source_row=capture.get('tock_source_row'),
                         source_raw_valid=original.get('raw_valid'),
                         source_calibrated_valid=original.calibrated_valid,
                         analysis_raw_valid=capture.get('raw_valid'),
                         analysis_calibrated_valid=capture.calibrated_valid,
                         source_calibration_reason=calibration_reason,
                         source_event_reasons=event_reasons.get(capture.source_row, ''),
                         reason=reason, explanation=EXCLUSION_LABELS[reason]))
    return pd.DataFrame(rows, columns=EXCLUSION_COLUMNS)


def _exclusions_section(key, selected, evidence, supplied, out):
    frames = [evidence[p['id']] for p in selected if p['id'] in evidence]
    captures = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=EXCLUSION_COLUMNS)
    section = '<details id="exclusion-reasons"><summary>Why observations were excluded</summary>'
    if captures.empty:
        section += '<p>No period records in this view were excluded from calibrated timing.</p>'
    else:
        grouped = captures.groupby(['dataset', 'reason'], sort=False).size()
        labels = {ident: f'Recording {i}' for i, ident in enumerate(supplied, 1)}
        rows = [[labels.get(dataset, dataset), EXCLUSION_LABELS[reason], f'{count:,}']
                for (dataset, reason), count in grouped.items()]
        section += (f'<p>{len(captures):,} recorded periods are excluded from calibrated timing. '
                    'Each appears once in this breakdown.</p>'
                    + _table(['Recording', 'Why excluded', 'Periods'], rows))
        relative = Path('assets/quality/excluded-swings') / f'{key}.csv.gz'
        (out / relative.parent).mkdir(parents=True, exist_ok=True)
        captures.to_csv(out / relative, index=False, compression={'method': 'gzip', 'compresslevel': 1})
        section += ('<p><a href="' + relative.as_posix()
                    + '">Download every excluded period with its reason and source identities (compressed CSV)</a>.</p>'
                    '<p>PPS calibration requires valid reference coverage for all the optical edges that define a period. '
                    'Captures outside that coverage retain their source records but cannot supply calibrated periods. '
                    'For reconstructed pairs, both neighbouring source swings must pass these checks. '
                    'At a recording boundary the last swing can lack a partner for an aligned period. '
                    'Midpoint timing also requires the preceding blocked passage on a continuous, eligible source run; '
                    'a missing boundary passage is excluded.</p>')
    def unanchored_count(part):
        alignment = part.get('alignment')
        frame = part.get('frame')
        if alignment and frame is not None and '_review_row_index' in frame:
            return int((frame.calibrated_valid & ~frame.impulse_aligned).sum())
        return (alignment or {}).get('unanchored', 0)

    unanchored = sum(unanchored_count(supplied.get(p['id'], {})) for p in selected)
    if unanchored:
        section += (f'<p>{unanchored:,} additional calibrated periods have no accepted impulse anchor. '
                    'They contribute to ordinary timing and the raw time history. '
                    'They cannot contribute to aligned mechanical-phase pooling. '
                    'The impulse phase must repeat consistently across multiple time windows before it is accepted.</p>')
        alignment_rows = []
        for panel in selected:
            part = supplied.get(panel['id'], {})
            count = unanchored_count(part)
            if count:
                alignment = part.get('summary', {}).get('swings', {}).get('impulse_alignment', {})
                reasons = [epoch.get('reason', 'Reason unavailable')
                           for epoch in alignment.get('epochs', []) if epoch.get('status') != 'aligned']
                alignment_rows.append([panel['id'], f'{count:,}', '; '.join(dict.fromkeys(reasons)) or 'Reason unavailable'])
        section += _table(['Dataset', 'Calibrated periods without anchor', 'Saved reason'], alignment_rows)
    section += ('<p>Continuity boundaries and inferred receipt labels describe recording context. '
                'Their warning counts can overlap. The exclusion table counts calibrated timing decisions for individual periods.</p>')
    return section + '</details>'


def _read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def _escape(value):
    return html.escape(str(value), quote=True)


def _table(headers, rows):
    rows = list(rows)
    if not rows:
        return '<p>No rows in the completed source export.</p>'
    return ('<div class="table-wrap"><table><thead><tr>' + ''.join(
        '<th>' + _escape(x) + '</th>' for x in headers) + '</tr></thead><tbody>'
        + ''.join('<tr>' + ''.join('<td>' + _escape(x if x is not None else 'Unavailable')
                                  + '</td>' for x in row) + '</tr>' for row in rows)
        + '</tbody></table></div>')


def _copy(source, run, out):
    """Preserve source-relative identity so repeated references share one copy."""
    if not source.is_file():
        return None
    relative = source.resolve().relative_to(run.resolve())
    target = out / 'assets' / 'quality' / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    # Replace previous hardlinks too: review exports may be edited independently.
    if (not target.exists() or target.samefile(source)
            or target.stat().st_size != source.stat().st_size
            or target.stat().st_mtime_ns != source.stat().st_mtime_ns):
        if target.exists():
            target.unlink()
        shutil.copy2(source, target)
    return target.relative_to(out).as_posix()


def _link(source, run, out, label=None):
    href = _copy(source, run, out)
    return ('<a href="' + _escape(href) + '">' + _escape(label or source.name) + '</a>') if href else ''


def _export(base, name, title, run, out, columns=None):
    source = base / 'csv' / name
    if not source.is_file():
        return '<p>' + _escape(title) + ': export unavailable.</p>'
    with source.open(newline='') as stream:
        reader = csv.DictReader(stream)
        fields = columns or reader.fieldnames or []
        rows = [[row.get(k, '') for k in fields] for row in reader]
    return ('<details><summary>' + _escape(title) + ' (' + str(len(rows)) + ' rows)</summary>'
            + _table(fields, rows) + '<p>' + _link(source, run, out, 'Download ' + name)
            + '</p></details>')


def _plots(base, names, run, out):
    result = []
    for name, caption in names:
        href = _copy(base / 'plots' / name, run, out)
        if href:
            result.append('<figure><img loading="lazy" src="' + _escape(href)
                          + '" alt="' + _escape(caption) + '"><figcaption>'
                          + _escape(caption) + '</figcaption></figure>')
    return ''.join(result)


def build_quality(run: Path, parts: list[dict], out: Path) -> dict:
    """Return ``all`` and receiver-id PPS/quality fragments and exceptions.

    PPS-only receivers are discovered from selection-audit.pps_panels. Callers may
    also supply them as parts without a frame/folder; ids remain audit panel ids.
    """
    run, out = Path(run).resolve(), Path(out).resolve()
    audit = _read(run / 'selection-audit.json')
    supplied = {part['id']: part for part in parts}
    panels = {p['id']: p for p in audit.get('pps_panels', audit.get('panels', []))}
    panels.update({p['id']: p for p in audit.get('panels', []) if p['id'] not in panels})
    for key, part in supplied.items():
        panels.setdefault(key, {'id': key, 'session': part.get('session', key)})
    pps_all = _read(run / 'pps_analysis' / 'summary.json')
    swing_all = _read(run / 'swing_analysis' / 'summary.json')
    evidence = {ident: exclusion_evidence(part) for ident, part in supplied.items()}
    result = {}
    for key in ['all', *panels]:
        selected = list(panels.values()) if key == 'all' else [panels[key]]
        base = run / 'pps_analysis' / ('' if key == 'all' else key)
        pps = pps_all if key == 'all' else _read(base / 'summary.json')
        swing_base = run / 'swing_analysis' / ('' if key == 'all' else key)
        period = swing_all if key == 'all' else supplied.get(key, {}).get('summary') or _read(swing_base / 'summary.json')
        exceptions = []
        coverage = []
        for panel in selected:
            counts = panel.get('counts', {})
            cps = panel.get('coverage', {}).get('CPS', {})
            native = _read(run / 'pps_analysis' / panel['id'] / 'summary.json')
            support = _read(run / 'swing_analysis' / panel['id'] / 'summary.json').get('clock', {}).get('records')
            coverage.append([panel.get('label', panel['id']), panel.get('session', ''),
                             counts.get('CPS', native.get('records', 'Unavailable')),
                             native.get('frequency_valid_intervals', 'Unavailable'),
                             support if support is not None else 'No period calibration data',
                             cps.get('first_receipt_utc', 'Unavailable'), cps.get('last_receipt_utc', 'Unavailable')])
        pps_intro = ('<p>Can the acquisition timebase support the pendulum measurements? '
                    'These are PPS capture diagnostics, separate from pendulum rate and Pi UTC health.</p>')
        pps_tables = ('<details><summary>Selected acquisition coverage and calibration support</summary>'
                    + _table(['Recording', 'Capture identifier', 'Selected PPS captures', 'Eligible frequency intervals',
                              'PPS rows in period calibration input', 'First receipt UTC', 'Last receipt UTC'], coverage)
                    + '<p>Selected PPS captures belong to the requested acquisition window. The period calibration input can '
                    'include up to ' + _escape(audit.get('pps_context_seconds_for_swing_calibration', 'an unspecified number of'))
                    + ' seconds of additional PPS context at each edge; this is calibration support, not extra '
                    'selected pendulum or PPS observations. Frequency intervals and spot captures are different populations.</p></details>')
        if key == 'all':
            figures = [('combined_pps_capture_overview.png', 'Selected PPS capture coverage and discrete timing structure'),
                       ('combined_pps_frequency.png', 'Raw acquisition oscillator frequency offset; recording boundaries retained'),
                       ('combined_pps_latency.png', 'Capture and ISR latency across selected captures'),
                       ('combined_pps_states.png', 'GPS/PPS acquisition states'),
                       ('combined_pps_cap16.png', 'Timer capture phase coverage and wrap diagnostics'),
                       ('combined_pps_diagnostics.png', 'Capture timer diagnostics'),
                       ('combined_pps_allan.png', 'PPS frequency stability within independently continuous runs'),
                       ('combined_pps_swing_association.png', 'PPS capture latency and contemporaneous pendulum periods')]
            for name, title in [('combined_pps_quality.csv', 'PPS populations'),
                                ('combined_pps_health.csv', 'Acquisition lock and continuity'),
                                ('combined_pps_gps_states.csv', 'Recorded GPS/PPS states'),
                                ('combined_pps_cap16_coverage.csv', 'Timer capture coverage'),
                                ('combined_pps_characteristics.csv', 'Raw and diagnostic characteristics'),
                                ('combined_pps_swing_association_coverage.csv', 'Pendulum period association coverage')]:
                pps_tables += _export(base, name, title, run, out)
        else:
            figures = [('01_capture_overview.png', 'Recording PPS capture coverage and discrete timing structure'),
                       ('02_latency_and_swings.png', 'Recording capture latency and associated pendulum periods'),
                       ('03_frequency_and_integrity.png', 'Recording frequency and acquisition integrity')]
            for name, title in [('pps_data_quality.csv', 'PPS populations and exclusions'),
                                ('pps_timebase_health.csv', 'Acquisition lock and holdover'),
                                ('pps_gps_states.csv', 'Recorded GPS/PPS states'),
                                ('pps_latency_summary.csv', 'Capture latency'),
                                ('pps_cap16_coverage.csv', 'Timer capture coverage'),
                                ('pps_characteristics.csv', 'PPS characteristics')]:
                pps_tables += _export(base, name, title, run, out)
        selected_count = sum(row[2] for row in coverage if isinstance(row[2], (int, float)))
        eligible_count = sum(row[3] for row in coverage if isinstance(row[3], (int, float)))
        pps_html = (pps_intro + '<p><strong>' + format(selected_count, ',') + ' selected PPS captures; '
                    + format(eligible_count, ',') + ' eligible frequency intervals; '
                    + str(len(selected)) + ' recordings.</strong></p>'
                    + _plots(base, figures, run, out) + pps_tables)
        pps_html += ('<p>Raw frequency is primary; projection normalization and offline residuals are diagnostics. '
                     'A zero robust spread in discrete data does not imply zero noise. Recorded GPS/PPS state '
                     'is acquisition evidence, not independent receiver validation. Host receipt UTC is not '
                     'verified Nano event UTC, and capture latency is not network or serial receipt delay.</p>')
        quality_rows = []
        event_rows = []
        for panel in selected:
            folder = run / 'swing_analysis' / panel['id']
            native = supplied.get(panel['id'], {}).get('summary') or _read(folder / 'summary.json')
            sw = native.get('swings', {})
            if not sw:
                exceptions.append(panel['id'] + ': PPS-only evidence; no period measurements.')
                quality_rows.append([panel['id'], 'PPS only', 'Unavailable', 'Unavailable', 'Unavailable'])
                continue
            records, eligible = sw.get('records', 0), sw.get('pps_calibrated_eligible', 0)
            alignment_info = sw.get('impulse_alignment', {})
            settings = supplied.get(panel['id'], {}).get('settings') or native.get('settings') or {}
            requested = (alignment_info.get('requested') is True
                         and (sw.get('profile') or settings.get('profile')) == 'synchronome')
            alignment = alignment_info.get('status', 'Unavailable') if requested else 'Not requested'
            quality_rows.append([panel['id'], records, eligible, records - eligible, alignment])
            for channel, events in [('Period', sw.get('event_counts', {})),
                                    ('PPS calibration', native.get('clock', {}).get('event_counts', {}))]:
                for event, count in events.items():
                    if count:
                        event_rows.append([panel['id'], channel, event, count])
            runs = sw.get('timescale', {}).get('calibration_runs')
            if runs and runs > 1:
                exceptions.append(f"{panel['id']}: {runs} independent PPS calibration runs.")
            if records != eligible:
                exceptions.append(f"{panel['id']}: {records - eligible:,} period records excluded from PPS-calibrated population.")
            if requested and alignment != 'aligned':
                exceptions.append(panel['id'] + ': impulse alignment ' + str(alignment) + '.')
            for warning in [*native.get('warnings', []), *(alignment_info.get('warnings', []) if requested else [])]:
                exceptions.append(panel['id'] + ': ' + str(warning))
        quality_html = ('<p>Which observations are usable, and what evidence constrains their interpretation?</p>'
                        + _table(['Recording', 'Recorded periods', 'PPS-calibrated eligible', 'Excluded', 'Impulse alignment'], quality_rows))
        quality_html += _exclusions_section(key, selected, evidence, supplied, out)
        if event_rows:
            quality_html += '<h4>Nonzero recorded event counts</h4>' + _table(
                ['Recording', 'Channel', 'Event', 'Count'], event_rows)
        quality_html += ('<p>Event counts can overlap and must not be added to infer a lost-record total. '
                         'Per-capture filter decisions and source intervals are available below.</p>')
        gaps = period.get('gaps', []) if key == 'all' else []
        if gaps:
            quality_html += '<h4>Recording boundaries</h4>' + _table(
                ['Before', 'After', 'Receipt separation (s)', 'Filled'],
                [[g.get('before'), g.get('after'), g.get('receipt_separation_s'), g.get('filled')] for g in gaps])
            exceptions.append(f'{len(gaps)} recording boundaries remain separate; receipt separations are not measured capture gaps.')
        repairs = [x for x in audit.get('clock_repairs', []) if key == 'all' or any(p.get('session', '') in x.get('path', '') for p in selected)]
        if repairs:
            quality_html += '<h4>Inferred startup receipt labels</h4>' + _table(
                ['Source', 'Affected records', 'PPS records', 'First inferred receipt UTC', 'Method'],
                [[x.get('path'), x.get('records'), x.get('pps_records'), x.get('first_inferred_receipt_utc'), x.get('method')] for x in repairs])
            exceptions.append(f'{len(repairs)} startup source segments contain explicitly inferred receipt labels; original labels retained.')
        for panel in selected:
            cps = panel.get('coverage', {}).get('CPS', {})
            if cps.get('inferred_receipt_labels'):
                exceptions.append(f"{panel['id']}: {cps['inferred_receipt_labels']} PPS receipt labels inferred.")
        for warning in pps.get('warnings', []):
            exceptions.append('PPS: ' + str(warning))
        if not pps:
            exceptions.append('PPS analysis unavailable for this scope.')
        quality_html += ('<p>Excluded counts describe the saved calibrated population, not necessarily lost captures. '
                         'No period, half pairing, phase template, rolling statistic or complete cycle is joined '
                         'across an unverified boundary. Operator door openings and rating changes are annotations, '
                         'not invented exclusions. Later interventions mean the full selection is not one unchanged operating regime.</p>')
        quality_html += '<details><summary>Source exports, archived documentation and provenance</summary><ul>'
        files = [base / 'summary.json', swing_base / 'summary.json']
        if key == 'all':
            files += [run / n for n in ['selection-audit.json', 'source-read-verification.json',
                      'final-verification.json', 'analysis-reuse.json', 'run-context.json',
                      'analysis-source.zip', 'analysis-head.txt', 'analysis-working-copy.patch',
                      'production-preservation.json', 'production-checkout-verification.json',
                      'additional-integrity.json', 'retrieval-reproduction.json', 'verification.json',
                      'final-checks.log', 'operator-context.json', 'operating-regimes.json']]
        else:
            files += [swing_base / 'csv' / n for n in ['swing_events.csv', 'swing_invalid_fields.csv',
                      'swing_impulse_anchors.csv', 'swing_impulse_stability.csv', 'environment_coverage.csv',
                      'clock_interval_filters.csv']]
        for panel in selected:
            files += [run / family / panel['id'] / name
                      for family in ['swing_analysis', 'pps_analysis']
                      for name in ['report.md', 'report-reuse.json']]
            for family, names in [('swing_analysis', ['swing_source_intervals.csv.gz', 'swing_intervals.csv.gz',
                                                      'clock_intervals.csv.gz']),
                                  ('pps_analysis', ['intervals.csv.gz', 'events.csv'])]:
                files += [run / family / panel['id'] / 'csv' / name for name in names]
            files += [run / 'parts' / panel['id'] / input_kind / name
                      for input_kind in ['window', 'swing_input']
                      for name in ['PCPS.CSV', 'PCPS_provenance.csv']]
        for source in files:
            link = _link(source, run, out, source.relative_to(run).as_posix())
            if link:
                quality_html += '<li>' + link + '</li>'
        quality_html += ('</ul><p>Copied native summaries retain computation origin, validation revision, source hashes '
                         'and reuse history where present. Reused frozen analyses are not claimed to have been recomputed. '
                         'These independent local evidence copies preserve the completed run; no new scientific fit is performed here.</p></details>')
        result[key] = {'pps': pps_html, 'quality': quality_html, 'exceptions': list(dict.fromkeys(exceptions))}
    return result
