"""Static print selection from the verified acquisition diagnostics package."""

import csv
from datetime import datetime, timezone
from html import escape
import json
from math import isfinite
from pathlib import Path

from .layout import Page, Report, figure, table


PPS = '01 · PPS ISR & oscillator'
IR = '02 · IR ISR & oscillator'
COMPARISON = '03 · IR ISR & PPS ISR'
EVIDENCE = '04 · Recording evidence'


def _read(path):
    return json.loads(path.read_bytes())


def _paragraph(text):
    return '<p>' + escape(text) + '</p>'


def _number(value, places=0):
    if value is None or value == '':
        return 'Unavailable'
    value = float(value)
    return f'{value:,.{places}f}' if isfinite(value) else 'Unavailable'


def _stamp(value):
    if not value:
        return 'Unavailable'
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return stamp.astimezone(timezone.utc).strftime('%d %b %Y, %H:%M:%S UTC')


def _path_name(channel):
    return 'PPS ISR' if channel == 'PPS trace' else channel


def _statistics(rows):
    if not rows:
        return _paragraph('Latency statistics are unavailable for this population.')
    return table(
        ('Capture path', 'Captures', 'Median (cycles)', 'Median (µs)', '99th pct. (cycles)',
         'Max. (cycles)', '≥160 cycles'),
        [(_path_name(row['channel']), _number(row['records']), _number(row.get('median_cycles')),
          _number(row.get('median_us'), 4), _number(row.get('p99_cycles'), 2),
          _number(row.get('max_cycles')), _number(row.get('firmware_spikes_ge160'))) for row in rows],
    )


def _phase_limits(rows):
    if not rows:
        return _paragraph('Local capture-counter phase coverage is unavailable in this run.')
    return table(
        ('Capture path', 'Captures with local phase', 'Distinct values', 'Occupied bins',
         'Largest unvisited gap (cycles)'),
        [(_path_name(row['channel']), _number(row.get('phase_coverage_input_records')),
          _number(row.get('distinct_cap16')), _number(row.get('occupied_phase_bins')),
          _number(row.get('largest_unvisited_phase_gap'))) for row in rows],
    )


def _separation(rows, close_window):
    if not rows:
        return _paragraph('Bracketed IR/PPS edge pairs are unavailable for this window.')
    body = table(
        ('Capture path', 'Bracketed matches', 'Nearest (µs)', f'Pairs within ±{close_window} µs',
         'Of those, wrap-flagged', 'Away-from-wrap close spikes ≥160 cycles'),
        [(_path_name(row['channel']), _number(row['matched']),
          _number(row.get('minimum_absolute_separation_us'), 2), _number(row.get('close_matched')),
          _number(row.get('close_wrap_flagged')), _number(row.get('close_away_spikes'))) for row in rows],
    )
    if all(row.get('close_matched') == '0' for row in rows):
        body += _paragraph(f'Zero bracketed arrivals fell within ±{close_window} µs. '
                           'Near-coincident ISR contention remains untested in this window.')
    return body


def _contention_analysis_flags(rows, metadata):
    away = metadata.get('analysis_threshold_away_cycles')
    near = metadata.get('analysis_threshold_near_wrap_cycles')
    count_keys = ('away_from_wrap_analysis_flags', 'near_wrap_analysis_flags')
    if away is None or near is None or not any(key in row for row in rows for key in count_keys):
        return ''

    def fraction(row, count_key, denominator_key):
        count, denominator = row.get(count_key), row.get(denominator_key)
        if count in (None, '') or denominator in (None, ''):
            return 'Unavailable'
        return f'{_number(count)} / {_number(denominator)}'

    return (
        _paragraph('The analysis classifies wrap using the target capture. Each cell shows flagged '
                   'targets / matched targets in that wrap category across all bracketed separations. '
                   'Firmware spike counts use the separate ≥160-cycle threshold.') +
        table(('Capture path', f'Away from wrap ≥{_number(away)} cycles',
               f'Near wrap ≥{_number(near)} cycles'),
              [(_path_name(row['channel']),
                fraction(row, count_keys[0], 'matched_target_away'),
                fraction(row, count_keys[1], 'matched_target_near_wrap')) for row in rows])
    )


def _quality(evidence, selection, verification):
    nano, summaries = evidence.get('nano', {}), evidence.get('summaries', {})
    identity = ', '.join(sorted({str(row['git']) for row in nano.get('identities', []) if row.get('git')}))
    matched = [row['lt_matches'] for row in nano.get('raw_sts_pairs', []) if 'lt_matches' in row]
    rows = [
        ('Verified receiver groups', _number(verification.get('physical_receiver_groups'))),
        ('Nano firmware revision in saved evidence', identity or 'Unavailable'),
        ('Trace witnesses paired with RAW records', _number(sum(matched) if matched else None)),
        ('Fully reconciled firmware summary windows', _number(summaries.get('fully_reconciled_summaries'))),
        ('Mismatched firmware summary windows', _number(summaries.get('mismatched_summaries'))),
        ('Highest recorded firmware trace drop counter', _number(summaries.get('trace_drop_max'))),
        ('Inconsistent Nano counter records', _number(nano.get('inconsistent_counter_records'))),
    ]
    body = table(('Verification measure', 'Value'), rows)
    streams = evidence.get('continuity', [])
    if streams:
        body += table(('Trace stream', 'Captures', 'Inferred missing', 'Duplicates', 'Reset/backward steps'),
                      [(_path_name(row['stream']), _number(row['records']), _number(row.get('inferred_missing')),
                        _number(row.get('duplicates')), _number(row.get('backwards_or_resets')))
                       for row in streams])
    if not selection.get('all_canonical_fields_match_raw_receipt_log', False):
        body += _paragraph('See the recording selection audit for canonical and RAW source matching.')
    return body


def _exports(run):
    entries = (
        ('Recording window, receiver groups and source identities', 'selection-audit.json'),
        ('Checks, report coverage and analysis revision', 'final-verification.json'),
        ('PPS numerical summary and analysis provenance', 'pps_analysis/summary.json'),
        ('PPS source rows, eligibility and timer coordinates', 'pps_analysis/csv/combined_pps_intervals.csv.gz'),
        ('IR/PPS pairing and close-window populations', 'pps_analysis/diagnostics/capture_edge_separation_pairs.csv'),
        ('IR phase after preceding PPS, capture counts and flag rates', 'pps_analysis/diagnostics/ir_pps_phase_bins.csv'),
        ('Nano trace continuity, recorded Pi health and source filenames', 'pps_analysis/diagnostics/evidence.json'),
        ('Reference figure and data inventory', 'pps_analysis/presentation.json'),
    )
    return table(('Companion evidence', 'Path relative to the verified run'),
                 [(description, path) for description, path in entries if (run / path).is_file()])


def build(run: Path) -> Report:
    base = run / 'pps_analysis'
    diagnostics = base / 'diagnostics'
    selection = _read(run / 'selection-audit.json')
    verification = _read(run / 'final-verification.json')
    summary = _read(base / 'summary.json')
    presentation = _read(base / 'presentation.json')
    evidence_path = diagnostics / 'evidence.json'
    evidence = _read(evidence_path)
    inputs = [evidence_path]
    assets = presentation.get('assets_sha256', {})

    def plot(relative, caption, *, size='full'):
        chart = diagnostics / relative
        if relative not in assets:
            return _paragraph('Chart unavailable in this run. ' + caption)
        return figure(chart, caption, size=size)

    def records(relative):
        if relative not in assets:
            return []
        path = diagnostics / relative
        inputs.append(path)
        with path.open(newline='', encoding='utf-8') as stream:
            return list(csv.DictReader(stream))

    coverage = presentation.get('coverage') or {}
    trace_available = coverage.get('status') == 'available' and bool(coverage.get('trace_records'))
    trace_minutes = coverage.get('coverage_monotonic_minutes')
    window = table(('Evidence population', 'Records', 'Start', 'End'), [
        ('Pooled PPS, selected window', _number(selection.get('counts', {}).get('CPS')),
         _stamp(selection.get('requested_start_utc')), _stamp(selection.get('requested_end_utc_exclusive'))),
        ('Selected every-event trace, observed receipts', _number(coverage.get('trace_records')),
         _stamp(coverage.get('first_receipt_utc')), _stamp(coverage.get('last_receipt_utc'))),
    ])
    pooled = summary.get('pooled_statistics') or {}
    clock_metrics = table(('Oscillator measure', 'Verified result'), [
        ('Eligible frequency intervals', _number(pooled.get('n'))),
        ('Independent analysis epochs', _number(len(summary.get('epochs', [])))),
        ('Mean raw frequency offset (ppm)', _number(pooled.get('mean'), 6)),
    ])
    notes = 'The pooled reporting cutoff is exclusive. Trace receipt times identify when the Pi received the records.'
    if trace_available and trace_minutes is not None:
        hours, minutes = divmod(round(float(trace_minutes)), 60)
        notes += f' The selected trace spans {hours} h {minutes:02d} min of receiver-monotonic time.'
    if coverage.get('receipt_clock_steps'):
        notes += ' The selected trace contains a Pi receipt-clock adjustment.'
    pages = [Page('PPS ISR & oscillator',
                  _paragraph('Historical PPS captures and eligible consecutive intervals describe the acquisition timebase. '
                             'The IR and comparison sections use the selected every-event firmware trace.') + window +
                  _paragraph(notes) + clock_metrics + plot('pps_style_timeline.png',
                      'Raw PPS frequency offset. Lines stop at valid-run and epoch boundaries.'), PPS),
             Page('Historical PPS capture timing',
                  _paragraph('TCB2 captures PPS. Capture-service latency is the modulo-65,536 counter difference '
                             'measured at a counter read inside the ISR.') +
                  plot('plots/pps_oscillator_latency.png',
                       'Historical pooled latency counts and the away-from-wrap shoulder. Panels label their own populations.') +
                  plot('plots/pps_oscillator_wrap_phase.png',
                       'PPS latency and derived counter-sample time near the shared TCB0 wrap.'), PPS),
             Page('PPS counter phase and stability',
                  plot('plots/pps_local_phase.png',
                       'PPS latched local capture-counter phase, separate from the shared TCB0 wrap coordinate.') +
                  plot('pps_style_combined_pps_allan.png',
                       'Pooled raw PPS Allan deviation from eligible contiguous intervals. Counts are support, '
                       'and disjoint-pair coverage identifies the poorly supported averaging times.'), PPS)]

    preferred = 'pps_style_pooled_environment_clock_ppm_temperature_density.png'
    if preferred in assets:
        pages.append(Page('PPS environmental response',
                          plot(preferred, 'Temperature and air density model for raw PPS frequency. Outlined squares '
                               'identify later holdout predictions in a retrospective within-group check.') +
                          _paragraph('The model describes associations using matched hourly data and separate '
                                     'epoch/regime baselines. The frequency series shows measured offsets.'), PPS))

    stats = evidence.get('statistics', [])
    if trace_available:
        separation = presentation.get('capture_products', {}).get('contention', {})
        separation_rows = records('capture_edge_separation_counts.csv')
        pages.extend([
            Page('IR ISR & oscillator', _paragraph('Tick and tock share the TCB1 capture ISR and its TCB0 '
                                                    'timebase. Oscillator frequency is measured using PPS.') +
                 plot('plots/ir_oscillator_latency.png', 'IR latency counts and the away-from-wrap shoulder.') +
                 plot('plots/ir_oscillator_wrap_phase.png', 'IR latched latency and derived sample time near TCB0 wrap.'), IR),
            Page('IR capture-counter phase',
                 plot('plots/ir_local_phase.png', 'IR local capture-counter phase and latency. The full phase range is split '
                                                   'into 256 equal bins with empty bins retained.') +
                 _phase_limits(records('ir_local_phase_counts.csv')) +
                 _statistics([row for row in stats if row['channel'] in ('IR tick', 'IR tock')]), IR),
            Page('IR ISR & PPS ISR', _paragraph('Latency statistics below use IR and PPS from the same saved '
                                                'firmware-trace window shown on the first page.') +
                 plot('plots/capture_latency.png', 'Full capture latency counts and away-from-wrap shoulder. Each row retains its own population.') +
                 _statistics(stats), COMPARISON),
        ])
        phase_plot = 'plots/ir_pps_phase.png'
        if phase_plot in assets:
            pages.append(Page('IR capture phase after PPS',
                              plot(phase_plot, 'Phase is elapsed time since the actual preceding PPS in the verified '
                                   'bracket. The axis labels the timeline’s time basis. Flag rates and capture counts '
                                   'use matched tick and tock targets away from TCB0 wrap, with 50 ms bins and an '
                                   'explicit ≥1,000 ms overflow bucket.', size='tall'), COMPARISON))
        full_trace_plots = (
            ('ir_pps_unwrapped_phase', 'Unwrapped IR phase',
             'Cumulative IR phase through one-second wraps. The panel below removes a linear fit '
             'to show changes in the rate of drift.'),
            ('ir_pps_phase_density', 'IR arrival phase density',
             'Colors show the capture count per time and PPS phase bin for IR tick and tock.'),
            ('ir_pps_close_arrivals', 'Closest IR and PPS arrivals',
             'Signed trigger separation for IR captures near PPS. Negative separations place IR before PPS. '
             'Outlines mark the firmware’s 160-cycle latency threshold.'),
        )
        for name, title, caption in full_trace_plots:
            relative = f'plots/{name}.png'
            if relative in assets and (diagnostics / relative).is_file():
                pages.append(Page(title, plot(relative, caption, size='tall'), COMPARISON))
        edges = separation.get('close_bin_edges_us') or [-100, 100]
        close_window = _number(max(abs(edge) for edge in edges))
        pages.append(Page('Separation between IR and PPS arrivals',
                          plot('plots/capture_edge_separation.png', 'Capture latency against signed separation to the '
                               'nearest opposite-path edge. The close-window population is listed below.') +
                          _separation(separation_rows, close_window), COMPARISON))
        flags = _contention_analysis_flags(separation_rows, separation)
        if flags:
            pages.append(Page('TCB0 wrap and analysis flags',
                              plot('plots/capture_wrap_phase.png', 'TCB0 wrap phase for eligible trace captures. '
                                   'The table uses the bracketed target captures.') + flags, COMPARISON))
    else:
        unavailable = _paragraph('Every-event trace evidence is unavailable for this verified run.')
        pages.extend([Page('IR ISR & oscillator', unavailable, IR), Page('IR ISR & PPS ISR', unavailable, COMPARISON)])

    if any(name in assets for name in ('plots/pi_receiver.png', 'plots/pi_conditions.png')):
        pi = evidence.get('pi', {})
        pages.append(Page('Pi receiver and host health',
                          _paragraph(f'The retained evidence has {_number(pi.get("snapshot_count"))} receiver snapshots '
                                     f'and {_number(len(pi.get("host_records", [])))} host records.') +
                          plot('plots/pi_receiver.png', 'Recorded Pi receiver and storage samples.') +
                          plot('plots/pi_conditions.png', 'Saved Pi host conditions. Firmware internal rails represent the '
                               'reported internal voltages. Pi input 5 V is outside this measurement scope.'), EVIDENCE))
    revision = verification.get('production_source', {}).get('commit')
    pages.append(Page('Verification and companion exports',
                      _paragraph('Analysis checkout ' + (revision or 'unavailable') + '.') +
                      _quality(evidence, selection, verification) +
                      _paragraph('These saved recordings document the observed conditions. Exact measurements, '
                                 'counter identities and supporting records are available in the companion files.') +
                      _exports(run), EVIDENCE))
    return Report('Acquisition System Diagnostics', pages, inputs)
