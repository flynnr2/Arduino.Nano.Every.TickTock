"""Reading aids and optional recorded audits for the combined PPS presentation.

These annotations consume supplied evidence; they do not infer clock repairs,
change eligibility, or rerun any analysis.
"""
import json
import os
from pathlib import Path


def load_context(run, directory):
    """Read optional recorded audits and link to their unchanged source evidence.

    Both locations are explicit: no parent-directory search or capture-boundary
    inference is performed. Present but invalid audits fail instead of appearing
    to be absent evidence. Source paths are absolute strings for manifest callers.
    """
    run, directory = Path(run).resolve(strict=True), Path(directory).resolve()
    if not run.is_dir():
        raise ValueError('Recording context source must be a directory')
    source_files, links = [], {}

    def read_optional(name):
        path = run / name
        if not path.exists():
            return {}
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError(f'Recording context audit must be a JSON object: {path}')
        source_files.append(str(path))
        return value

    def relative(path):
        return Path(os.path.relpath(path, directory)).as_posix()

    integrity = read_optional('additional-integrity.json')
    reuse = read_optional('analysis-reuse.json')
    audit = read_optional('selection-audit.json')
    for key, name in (('integrity', 'additional-integrity.json'),
                      ('reuse', 'analysis-reuse.json')):
        path = run / name
        if path.is_file():
            links[key] = relative(path)
    for name in ('recording-audit.html', 'report.html'):
        path = run / name
        if path.is_file():
            links['dataset'] = relative(path)
            # This is navigation, not interpreted evidence. Daily publication
            # may move this index to recording-audit.html and install a redirect.
            break
    clock_plots = []
    for finding in (integrity.get('host_clock_audit') or {}).get('findings') or []:
        panel = finding.get('panel')
        if not isinstance(panel, str) or not panel or Path(panel).name != panel:
            continue
        path = run / 'comparison' / ('host_clock_' + panel + '.png')
        if path.is_file() and not any(plot['panel'] == panel for plot in clock_plots):
            clock_plots.append(dict(panel=panel, path=relative(path)))
            source_files.append(str(path))
    selection = {key: audit[key] for key in
                 ('requested_start_utc', 'requested_end_utc_exclusive') if key in audit}
    context = dict(integrity=integrity, reuse=reuse, links=links,
                   clock_plots=clock_plots, selection=selection, source_files=source_files)
    start, end = selection.get('requested_start_utc'), selection.get('requested_end_utc_exclusive')
    if start and end:
        note = f'Recorded selection window: {start} through {end} (end excluded).'
        basis = audit.get('selection_basis') or audit.get('semantics')
        if isinstance(basis, str) and basis.strip():
            note += ' Recorded selection basis: ' + basis.strip()
        context['recording_note'] = note
    return context


def terms(doc):
    with doc.details('How this report is organised: terms and identifiers', anchor='report-terms'):
        doc.paragraph('One session can contain several receiver groups; each group can contain '
                      'several epochs, and each epoch can contain several usable runs. '
                      'File rotation alone does not interrupt capture.')
        doc.table([
            {'Term': 'Session', 'Meaning': 'One Pi recording session, identified when recording starts. '
             'A session can span many rotated files; its ID is a label, not a verified UTC timestamp.'},
            {'Term': 'Recording segment', 'Meaning': 'One numbered set of stored files within a session. '
             'Normal file rotation starts another segment without starting another session.'},
            {'Term': 'Receiver group (group)', 'Meaning': 'Compatible consecutive recording segments '
             'analysed together. Session changes, missing segments or changed recording settings '
             'can separate groups. Grouping does not by itself prove capture continuity.'},
            {'Term': 'Part', 'Meaning': 'An independent analysis output folder. In the combined report, '
             'part-0001 is labelled group-0001; these name the same input.'},
            {'Term': 'Epoch', 'Meaning': 'A locally reconstructable hardware-counter timeline within '
             'a group. group-0001:e0 means local epoch 0 of receiver group 1.'},
            {'Term': 'Run', 'Meaning': 'Consecutive usable measurements for one calculation. '
             'Gaps and exclusions stop runs, so averages and stability windows cannot bridge them. '
             'Different channels can have different runs.'},
            {'Term': 'Environmental baseline group', 'Meaning': 'An epoch combined with an operating '
             'regime, such as a period between rating adjustments. Each combination has its own '
             'fitted baseline; it is distinct from a receiver group.'},
        ])


def quality_note(summary, pps, context):
    """A short pointer, with actual recorded issues rather than a blanket pass."""
    flags = []
    for count, label in ((len(summary.get('warnings') or []), 'input warning'),
                         (len(summary.get('excluded') or []), 'excluded source segment'),
                         (len(((context.get('integrity') or {}).get('host_clock_audit') or {}).get('findings') or []),
                          'Pi clock adjustment')):
        if count:
            flags.append(f'{count} {label}' + ('s' if count != 1 else ''))
    if flags:
        return 'Data quality: results use the retained eligible populations; ' + '; '.join(flags) + ' recorded.'
    if not pps.get('eligible_frequency_intervals'):
        return 'Data quality: eligible frequency coverage is unavailable or empty; review the details.'
    return 'Data quality: results use validated captures and intervals; coverage and exclusions are detailed below.'


def supplementary_quality(doc, summary, context):
    integrity = context.get('integrity') or {}
    links = context.get('links') or {}
    findings = (integrity.get('host_clock_audit') or {}).get('findings') or []
    if findings:
        with doc.details('Pi clock adjustments and timestamp reliability', anchor='receipt-clock-context'):
            doc.paragraph('The Pi records a calendar timestamp and an elapsed-time reading when a '
                          'message arrives. Adjusting its calendar clock changes the timestamps '
                          'and their spacing. The Nano hardware counters independently record '
                          'capture timing, so a calendar jump can occur during continuous capture.')
            for finding in findings:
                doc.heading(str(finding.get('panel', 'Receiver group')), 3)
                correction = finding.get('approximate_wall_clock_correction_s')
                if correction is not None:
                    direction = 'advanced' if correction >= 0 else 'moved backwards'
                    doc.paragraph(f'The Pi calendar clock {direction} by approximately '
                                  f'{abs(correction):.6f} seconds relative to its elapsed-time clock.')
                pps = (finding.get('streams') or {}).get('PCPS') or {}
                wall, elapsed = pps.get('wall_receipt_delta_s'), pps.get('same_session_receipt_delta_ms')
                if wall is not None and elapsed is not None:
                    doc.paragraph(f'Across the adjustment, adjacent PPS calendar receipts are '
                                  f'{wall:.6f} seconds apart, while the elapsed-time clock advances '
                                  f'{elapsed:,.3f} milliseconds.')
                evidence = pps.get('continuous_capture_evidence') or {}
                if evidence.get('interval_ticks') is not None:
                    doc.paragraph(f'The Nano counter advances {evidence["interval_ticks"]:,} hardware ticks '
                                  'between those PPS captures.')
                if (evidence.get('sequence_step') == 1 and
                        evidence.get('drop_counters_unchanged_and_zero')):
                    doc.paragraph('Consecutive PPS sequence numbers and unchanged zero drop counters '
                                  'support capture continuity across this clock adjustment.')
                if finding.get('pre_correction_receipt_utc_uncertain'):
                    doc.paragraph('The earlier calendar labels are uncertain relative to the later Pi '
                                  'clock. This is a timestamp reliability issue; no numerical absolute '
                                  'UTC error bound has been established.')
                if finding.get('labels_preserved'):
                    doc.paragraph('Original recorded receipt labels are preserved.')
                if finding.get('selection_labels_reconstructed'):
                    doc.paragraph('Selection labels were reconstructed; see the linked audit for '
                                  'the method and the distinction from original receipt labels.')
                elif finding.get('selection_labels_reconstructed') is False:
                    doc.paragraph('Earlier labels have not been retrospectively reconstructed. '
                                  'No extra capture split or exclusion is introduced by this annotation.')
                affected = []
                for stream, item in (finding.get('streams') or {}).items():
                    window = item.get('affected_pre_correction_range') or {}
                    if window:
                        affected.append({'Stream': stream,
                            'Affected sequences': f'{window.get("first_sequence", "?")}–{window.get("last_sequence", "?")}',
                            'First recorded receipt UTC': window.get('first_recorded_receipt_utc'),
                            'Last recorded receipt UTC': window.get('last_recorded_receipt_utc')})
                if affected:
                    doc.table(affected)
                native = finding.get('native_evidence') or {}
                if native.get('calibration_exclusion_reason'):
                    doc.paragraph('Existing calibration eligibility: ' + native['calibration_exclusion_reason'])
                for plot in context.get('clock_plots') or []:
                    if plot.get('panel') == finding.get('panel'):
                        doc.figure(plot['path'], 'Pi calendar-clock change relative to elapsed time; '
                                   'the capture-continuity checks are described above.',
                                   relative_to_plots=False)
            if links.get('integrity'):
                doc.link(links['integrity'], 'Receipt witnesses, counter checks and timestamp audit')
    elif not integrity.get('host_clock_audit'):
        doc.paragraph('A supplementary Pi clock-discontinuity audit was not supplied for this view; '
                      'the absence of an annotation is not an independent clock check.')

    irregular = integrity.get('irregular_pps_capture_intervals') or []
    if irregular:
        with doc.details('Irregular PPS capture intervals'):
            doc.paragraph(f'{len(irregular)} recorded intervals have irregular capture spacing. '
                          'These hardware-counter findings are separate from Pi calendar-clock adjustments; '
                          'the existing eligibility checks determine their use in frequency analysis.')
            doc.table([{key: row.get(key) for key in ('panel', 'sequence_before', 'sequence_after',
                       'nominal_interval_s', 'gps_status_before', 'gps_status_after')}
                       for row in irregular])
            if links.get('integrity'):
                doc.link(links['integrity'], 'Complete irregular-interval evidence')
    repairs = (integrity.get('clock_repair') or {}).get('source_audit_records') or []
    if repairs:
        with doc.details('Inferred receipt labels after startup clock synchronisation'):
            doc.paragraph('Some startup receipts were recorded before the Pi calendar clock '
                          'synchronised. Selection labels were inferred from a later timestamp '
                          'using elapsed time within the same session. Original receipt labels '
                          'and hardware capture counters remain preserved.')
            doc.table(repairs)
    if context.get('recording_note'):
        with doc.details('Recording selection and analysis origin'):
            doc.paragraph(context['recording_note'])
            if links.get('dataset'):
                doc.link(links['dataset'], 'Original dataset selection and verification audit')
    elif links.get('dataset'):
        doc.link(links['dataset'], 'Original dataset selection and verification audit')
    operator = summary.get('operator_context')
    if operator:
        from .operator_context import context_html, context_markdown
        doc.html.append(context_html(operator, compact=True))
        doc.markdown.append(context_markdown(operator, compact=True))


def reuse_audit(doc, context):
    records = [row for row in (context.get('reuse') or {}).get('reports') or []
               if row.get('package') == 'pps']
    if not records:
        return
    with doc.details('Computed and reused receiver analyses', anchor='analysis-reuse-audit'):
        computed = sum(row.get('action') == 'computed' for row in records)
        reused = sum(row.get('action') == 'reused' for row in records)
        doc.paragraph(f'{computed} PPS receiver-group analyses computed; {reused} reused in the '
                      'recorded analysis run. This describes the origins of these results; '
                      'changing their presentation does not recompute the analyses.')
        doc.table([{'Receiver group / part': row.get('panel'), 'Action': row.get('action'),
                    'Original computation revision': (row.get('analysis_origin') or {}).get('commit', 'Unknown')}
                   for row in records])
        if (context.get('links') or {}).get('reuse'):
            doc.link(context['links']['reuse'], 'Original computation and reuse audit')
