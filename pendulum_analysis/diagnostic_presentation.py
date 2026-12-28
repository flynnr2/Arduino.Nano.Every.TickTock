"""Standard acquisition-system diagnostics over preserved analysis products."""
from datetime import datetime, timezone
from html import escape
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import numpy as np
import pandas as pd

TITLE = 'Acquisition System Diagnostics'
ASSETS = 'diagnostics'
SCHEMA = 'pendulum-diagnostic-presentation.v1'


def _sha(path, limit=None):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        remaining = limit
        while remaining is None or remaining > 0:
            block = stream.read(1024 * 1024 if remaining is None else min(1024 * 1024, remaining))
            if not block:
                break
            value.update(block)
            if remaining is not None:
                remaining -= len(block)
        if remaining:
            raise ValueError('Recorded diagnostic source prefix was truncated')
    return value.hexdigest()


def _list(value):
    return [] if value is None else [value] if isinstance(value, (str, Path)) else list(value)


def discover_sources(directory, summary, context_run=None):
    """Choose explicit run evidence; do not scan a user's wider data directory."""
    directory = Path(directory)
    if context_run is not None:
        run = Path(context_run)
        if (run / 'sources').is_dir():
            return [run / 'sources']
        windows = sorted((run / 'parts').glob('*/window'))
        if windows:
            return windows
    found = []
    native_paths = []
    for item in summary.get('reports', []):
        name = item.get('path')
        if not isinstance(name, str):
            continue
        native_paths.append((directory / name).resolve()/'summary.json')
    if not native_paths:
        for item in summary.get('provenance',{}).get('independent_reports',[]):
            path = (item.get('summary') or {}).get('path')
            if path:
                native_paths.append(Path(path))
    for path in dict.fromkeys(native_paths):
        if not path.is_file():
            continue
        native = json.loads(path.read_text())
        provenance = native.get('provenance',{})
        segments = [Path(row['path']) for row in provenance.get('recording_segments',[])
                    if isinstance(row,dict) and row.get('path') and Path(row['path']).is_dir()]
        if segments:
            found.extend(segments)
            continue
        saved = [Path(row['path']) for row in provenance.get('source_files',[])
                 if isinstance(row,dict) and row.get('role')=='sts' and row.get('path')
                 and Path(row['path']).is_file()]
        if saved:
            found.extend(path.parent for path in saved)
            continue
        for role, source in provenance.get('inputs', {}).items():
            if role != 'sts' or not isinstance(source, dict):
                continue
            source_path = Path(source.get('path', ''))
            if source_path.is_file():
                found.append(source_path.parent)
    return list(dict.fromkeys(found))


def _doc(output):
    from .pps_presentation import Report
    return Report(output, embedded=False)


def _append_plots(doc, result, assets):
    doc.html.extend(result['figures'])
    for name in result['figure_names']:
        if (assets / 'plots' / f'{name}.png').is_file():
            label = name.replace('_', ' ').capitalize()
            doc.markdown.append(f'![{label}]({ASSETS}/plots/{name}.png)\n')


def _exports(doc, result):
    doc.links((f'{ASSETS}/{name}', label) for name, label in result['exports'])


def _capture_timing(doc, rows):
    from .diagnostic_plots import capture_statistics_rows
    doc.paragraph('Capture-service latency is a modulo-65,536 counter difference measured at a counter read inside the ISR.')
    doc.table(capture_statistics_rows(rows))


def _local_phase(doc, assets, phase, view, *, show_plot=False):
    from .diagnostic_plots import phase_coverage_rows
    if show_plot:
        _append_plots(doc, phase, assets)
    with doc.details('Local capture-counter phase coverage', anchor=f'{view}-local-phase'):
        if not show_plot:
            _append_plots(doc, phase, assets)
        doc.table(phase_coverage_rows(phase['metadata']['channels']))
        _exports(doc, phase)


def _plot_populations(doc, plots, view):
    with doc.details('Capture plot populations and display limits', anchor=f'{view}-plot-populations'):
        doc.table(plots['population_rows'])
        _exports(doc, plots)


def _historical(directory, assets, summary, context, context_run, link_directory=None):
    from .pps_presentation import render
    from .diagnostic_plots import make_pps_oscillator_plots, make_capture_phase_plots
    from .diagnostic_pps_style import render_pps_style
    style = render_pps_style(directory, assets, context_run=context_run)
    result = {'style': style, 'capture': None, 'phase': None, 'notices': []}
    path = directory / 'csv/combined_pps_intervals.csv.gz'
    needed = ['edge_tcb0', 'latency16', 'cap16', 'spot_latency_valid', 'spot_raw_edge_valid', 'spot_phase_valid']
    columns = pd.read_csv(path, nrows=0).columns if path.is_file() else ()
    capture = None
    if all(name in columns for name in needed):
        frame = pd.read_csv(path, usecols=needed + (['nominal_hz'] if 'nominal_hz' in columns else []))
        coordinates = {'edge_tcb0': 'x', 'latency16': 'l', 'cap16': 'c'}
        valid = frame.spot_latency_valid & frame.spot_raw_edge_valid
        traces = frame.loc[valid, list(coordinates)].rename(columns=coordinates).assign(channel='PPS trace')
        paired = make_pps_oscillator_plots(traces, assets)
        phase_frame = frame.loc[frame.spot_latency_valid & frame.spot_phase_valid,
                                list(coordinates)].rename(columns=coordinates).assign(channel='PPS trace')
        phase_only = frame.loc[frame.spot_phase_valid, ['cap16']].rename(
            columns={'cap16': 'c'}).assign(channel='PPS trace')
        phase = make_capture_phase_plots(phase_frame, assets, channels='pps', phase_traces=phase_only)
        rates = frame.loc[valid, 'nominal_hz'].dropna().unique() if 'nominal_hz' in frame else []
        hz = (summary.get('shared_settings') or {}).get('nominal_hz')
        if len(rates):
            hz = float(rates[0]) if len(rates) == 1 else None
        values = traces.l
        stats = [dict(channel='PPS trace', records=len(values), median_cycles=float(values.median()),
                      median_us=float(values.median()) * 1e6 / hz if hz else None,
                      p99_cycles=float(values.quantile(.99)), max_cycles=int(values.max()),
                      firmware_spikes_ge160=int(values.ge(160).sum()))] if len(values) else []

        def capture(doc):
            doc.paragraph('These charts use pooled historical PPS captures. The IR and comparison tabs use '
                          'the selected firmware-trace window. The historical PPS health tables retain their own thresholds.')
            _capture_timing(doc, stats)
            _append_plots(doc, paired, assets)
            _local_phase(doc, assets, phase, 'pps')
            _plot_populations(doc, paired, 'pps')

        result.update(capture=paired['metadata'], phase=phase['metadata'])
        result['style']['sources'][str(path)] = _sha(path)
    else:
        result['notices'].append('Historical capture coordinates are unavailable. The report uses the retained PPS products.')
    section = render(directory, summary, context=context, capture=capture)
    html, markdown = section['html'], section['markdown']
    for original, output in style['assets'].items():
        data = base64.b64encode(Path(output).read_bytes()).decode()
        html = html.replace('src="' + original + '"', 'src="data:image/png;base64,' + data + '"')
        markdown = markdown.replace('](' + original + ')', '](' + ASSETS + '/' + Path(output).relative_to(assets).as_posix() + ')')
    html = re.sub(r'<(/?)h([2-5])(?=[\s>])', lambda m: f'<{m[1]}h{int(m[2])+1}', html)
    markdown = re.sub(r'^(#{2,5}) ', lambda m: '#' + m[1] + ' ', markdown, flags=re.M)
    footer = _doc(directory)
    if summary.get('earthquake_watch') and ((directory if link_directory is None else Path(link_directory))/'seismic/report.html').is_file():
        footer.link('seismic/report.html','Earthquake watch · saved event comparisons')
    children = list(dict.fromkeys(row.get('detail_report') for row in summary.get('epochs',[]) if row.get('detail_report')))
    link_root = directory if link_directory is None else Path(link_directory)
    children = [name for name in children if (link_root/name).is_file()]
    if summary.get('detail_reports',True) and children:
        with footer.details('Individual epoch reports'):
            footer.links((name,Path(name).parent.name) for name in children)
    with footer.details('PPS numerical exports and reproducibility'):
        footer.link('summary.json','Preserved PPS numerical summary and computation provenance')
        footer.links(('csv/'+path.name,path.name) for path in sorted((directory/'csv').glob('*')) if path.is_file())
    html += '\n'.join(footer.html)
    markdown += '\n\n'+'\n\n'.join(footer.markdown)
    return html, markdown, result


def _trace_continuity(doc, evidence, view):
    with doc.details('Trace continuity and firmware drop counters', anchor=f'{view}-trace-continuity'):
        doc.paragraph('Tick and tock share one IR sequence. Firmware summaries describe the entire selected trace '
                      'population, including PPS. Sequence gaps and firmware drop counters are separate observations.')
        groups = {row['id']: number for number, row in enumerate(evidence['coverage'].get('segments', []), 1)}
        doc.table([{
            **({'Trace group': groups[row['cohort']]} if groups else {}),
            'Trace stream': 'PPS ISR' if row['stream'] == 'PPS trace' else row['stream'],
            'Captures': row['records'], 'First sequence': row['first_index'], 'Last sequence': row['last_index'],
            'Forward gaps': row['forward_gap_events'], 'Inferred missing': row['inferred_missing'],
            'Duplicates': row['duplicates'], 'Backward steps or resets': row['backwards_or_resets'],
            'Counter wraps': row['wraps'],
        } for row in evidence['continuity'] if view != 'ir' or row['stream'] != 'PPS trace'])
        summaries = evidence['summaries']
        if summaries.get('records'):
            doc.table([
                {'Firmware summary measure': 'Recorded summaries', 'Value': len(summaries['records'])},
                *({'Firmware summary measure': label,
                   'Value': summaries[key] if summaries[key] is not None else 'Unavailable'} for label, key in (
                    ('Fully reconciled windows', 'fully_reconciled_summaries'),
                    ('Mismatched windows', 'mismatched_summaries'),
                    ('Partial windows (all)', 'partial_windows'),
                    ('Of those, partial at the start', 'partial_start_summaries'),
                    ('Captures after the last summary', 'unsummarized_tail_records'),
                    ('Lowest cumulative drop count', 'trace_drop_min'),
                    ('Highest cumulative drop count', 'trace_drop_max'),
                    ('Observed counter increase', 'trace_drop_increase'),
                )),
            ])
        else:
            doc.paragraph('Firmware drop summaries are unavailable for this trace window.')
        doc.link(f'{ASSETS}/evidence.json', 'Complete firmware summary records and reconciliation windows (JSON)')


def _capture_views(output, assets, evidence, capture_inputs=None):
    from .diagnostic_plots import make_capture_phase_plots, make_comparison_plots, make_ir_oscillator_plots
    ir, comparison = _doc(output), _doc(output)
    ir.heading('IR ISR & oscillator', anchor='ir-oscillator')
    ir.heading('Capture timing', 3)
    ir.paragraph('Tick and tock share the TCB1 capture ISR. TCB0 supplies their common timebase and wrap-phase reference. '
                 'Oscillator frequency and stability are measured in the PPS tab.')
    comparison.heading('IR ISR & PPS ISR', anchor='ir-pps')
    comparison.heading('Capture timing', 3)
    coverage = evidence['coverage']
    pooled = coverage.get('pooled', False)
    if pooled:
        comparison.paragraph('The comparison pools IR and PPS captures from the selected GMT window. '
                             'Arrival pairs are formed within each continuous segment.')
    else:
        comparison.paragraph('The comparison uses IR and PPS captures from the same firmware-trace window.')
    traces = evidence['traces']
    product_metadata = {}
    if traces.empty or not traces.channel.isin(['IR tick', 'IR tock']).any():
        message = 'Every-event IR captures are unavailable in the supplied evidence.'
        ir.paragraph(message)
        comparison.paragraph(message)
        return ir, comparison, product_metadata
    stats = evidence['statistics']
    ir_stats = [row for row in stats if row['channel'] in ('IR tick', 'IR tock')]
    minutes = coverage.get('coverage_monotonic_minutes')
    if pooled:
        window = (f'Trace receipts run from {coverage["first_receipt_utc"]} through '
                  f'{coverage["last_receipt_utc"]} GMT. See Overview and evidence windows for the recording breakdown.')
    else:
        window = (f'The shared trace window spans {minutes:,.3f} receiver-monotonic minutes.'
                  if minutes is not None else 'Receiver-monotonic duration is unavailable.')
    for doc, rows in ((ir, ir_stats), (comparison, stats)):
        doc.paragraph(f'This view contains {sum(row["records"] for row in rows):,} captures. {window}')
        _capture_timing(doc, rows)
    paired_ir = make_ir_oscillator_plots(traces, assets)
    _append_plots(ir, paired_ir, assets)
    ir.paragraph('The derived counter-sample view includes the four-cycle optical filter correction. '
                 'The emitted local CNT field is computed from cap16 and latency16.')
    phase = make_capture_phase_plots(traces, assets, channels='ir')
    _local_phase(ir, assets, phase, 'ir')
    _plot_populations(ir, paired_ir, 'ir')
    _trace_continuity(ir, evidence, 'ir')
    product_metadata.update(ir=paired_ir['metadata'], local_phase=phase['metadata'])
    if not traces.channel.eq('PPS trace').any():
        comparison.paragraph('Cross-path charts are unavailable because this trace window has no PPS captures.')
        return ir, comparison, product_metadata
    paired_all = make_comparison_plots(traces, assets)
    _append_plots(comparison, paired_all, assets)
    contention = _arrival_separation(comparison, assets, evidence, capture_inputs)
    if contention is not None:
        product_metadata['contention'] = contention
    _plot_populations(comparison, paired_all, 'comparison')
    _trace_continuity(comparison, evidence, 'comparison')
    product_metadata['comparison'] = paired_all['metadata']
    return ir, comparison, product_metadata


def _arrival_separation(doc, assets, evidence, capture_inputs=None):
    from .diagnostic_contention import make_contention_plots

    coverage = evidence['coverage']
    pooled = coverage.get('pooled', False)
    traces = evidence['traces']
    doc.heading('Separation between IR and PPS arrivals', 3)
    nominal_hz = coverage.get('nominal_hz')
    if nominal_hz or (pooled and 'nominal_hz' in traces and traces.nominal_hz.notna().any()):
        paired = make_contention_plots(traces, assets, summaries=evidence['summaries'],
                                      nominal_hz=nominal_hz, capture_inputs=capture_inputs,
                                      continuous_segments=pooled)
        if pooled:
            matched = paired['metadata']['matched_records']
            runs = paired['metadata']['matched_clock_runs']
            doc.paragraph(f"{matched:,} target captures had bracketed matches across "
                                 f"{runs:,} continuous runs.")
        if paired['phase_plot']:
            doc.paragraph('For bracketed IR captures away from TCB0 wrap, the timeline shows drift '
                                 'relative to the preceding PPS. The bars show how often latency reached '
                                 '90 cycles in each phase bin. Compare the capture counts before interpreting '
                                 'differences in flag rates.')
            _append_plots(doc, paired['phase_plot'], assets)
        else:
            doc.paragraph('The IR phase view requires bracketed IR captures away from TCB0 wrap.')
        if paired['history_plot']['figures']:
            doc.heading('IR and PPS across the trace window', 4)
            _append_plots(doc, paired['history_plot'], assets)
        if paired['close_note']:
            doc.paragraph(paired['close_note'])
        doc.heading('Latency flags across all bracketed matches', 4)
        doc.paragraph('The away-from-wrap cutoff starts above the observed 89-cycle latency '
                             'shoulder. The near-wrap cutoff is provisional and allows for the '
                             'normal counter reread and overflow service paths. Each analysis '
                             'cutoff uses the target capture’s own wrap flag. These flags measure '
                             'service delay. The firmware spike count uses its original threshold.')
        doc.table(paired['analysis_rows'])
        with doc.details('Signed separation and close-arrival exposure', anchor='signed-capture-separation'):
            _append_plots(doc, paired, assets)
            doc.table(paired['summary_rows'])
        _exports(doc, paired)
        return paired['metadata']
    doc.paragraph('Cross-path separation in microseconds is unavailable because the trace clock rate was not recorded.')
    return None


def _daily_capture_views(output, assets, evidence, pps_captures):
    from .diagnostic_evidence import _statistics
    from .diagnostic_plots import (make_capture_phase_plots, make_comparison_plots,
                                   make_ir_oscillator_plots, make_pps_oscillator_plots)

    wraps, arrivals, ir = (_doc(output) for _ in range(3))
    wraps.heading('TCB0 wraps', anchor='tcb0-wraps')
    arrivals.heading('IR/PPS arrivals', anchor='ir-pps')
    ir.heading('IR ISR', anchor='ir-oscillator')

    traces = evidence['traces']
    ir_channels = ('IR tick', 'IR tock')
    columns = ['x', 'l', 'c', 'channel']
    ir_traces = traces.loc[traces.channel.isin(ir_channels), columns]
    trace_pps = traces.channel.eq('PPS trace')

    if pps_captures.empty:
        pps_captures = traces.loc[trace_pps, columns]
        stats = evidence['statistics']
        if not pps_captures.empty:
            wraps.paragraph('PPS coverage in these plots uses the selected every-event traces. '
                            'Validated sealed PPS wrap coordinates are unavailable.')
    else:
        stats = [row for row in evidence['statistics'] if row['channel'] in ir_channels]
        stats.extend(_statistics(pps_captures, None))
        wraps.paragraph('PPS coverage in these plots uses validated sealed PPS coordinates.')
    if not ir_traces.empty:
        wraps.paragraph('IR coverage uses every-event tick and tock traces captured by TCB1.')
    if not pps_captures.empty or not ir_traces.empty:
        _capture_timing(wraps, stats)
        if pps_captures.empty:
            plots = make_ir_oscillator_plots(ir_traces, assets)
        elif ir_traces.empty:
            plots = make_pps_oscillator_plots(pps_captures, assets)
        else:
            combined = pd.concat([ir_traces, pps_captures[columns]], ignore_index=True)
            plots = make_comparison_plots(combined, assets)
        _append_plots(wraps, plots, assets)
        _plot_populations(wraps, plots, 'tcb0-wraps')
    else:
        wraps.paragraph('TCB0 wrap coordinates are unavailable in this window.')

    if ir_traces.empty:
        ir.paragraph('Every-event IR captures are unavailable in this window.')
        arrivals.paragraph('Arrival pairing requires every-event IR traces.')
    else:
        ir.paragraph('Tick and tock both latch the local TCB1 counter.')
        phase = make_capture_phase_plots(ir_traces, assets, channels='ir')
        _local_phase(ir, assets, phase, 'ir', show_plot=True)
        _trace_continuity(ir, evidence, 'ir')
        if not trace_pps.any():
            arrivals.paragraph('Arrival pairing requires PPS traces in the same continuous segments as IR.')
        else:
            arrivals.paragraph('Arrival pairs use IR and PPS traces from the selected GMT window. '
                               'Matches are formed within each continuous segment.')
            _arrival_separation(arrivals, assets, evidence)
    return wraps, arrivals, ir


def _support(output, assets, summary, evidence, context):
    overview, nano, pi, sources = (_doc(output) for _ in range(4))
    overview.paragraph('This report covers Nano timestamp capture, PPS timebase behaviour and the recorded reliability of the Pi receiver. '
                       'Historical PPS and current every-event capture evidence have separate populations and coverage windows.')
    selection = context.get('selection') or {}
    coverage = evidence['coverage']
    overview.table([
        {'Evidence':'Pooled PPS', 'Records':(summary.get('shared_panels',{}).get('pps') or {}).get('spot_latency_records'),
         'Start (UTC)':summary.get('requested_start_utc') or selection.get('requested_start_utc') or 'Unavailable',
         'End (UTC)':summary.get('requested_end_utc_exclusive') or selection.get('requested_end_utc_exclusive') or 'Unavailable',
         'Timestamp basis':'Requested selection, end excluded'},
        {'Evidence':'Selected every-event capture cohort', 'Records':coverage.get('trace_records'),
         'Start (UTC)':coverage.get('first_receipt_utc') or 'Unavailable',
         'End (UTC)':coverage.get('last_receipt_utc') or 'Unavailable',
         'Timestamp basis':'Observed first and last host receipts'},
    ])
    for notice in evidence['notices']:
        overview.paragraph(notice)
    nano_evidence = evidence['nano']
    nano.table(nano_evidence.get('identities', []))
    counts = [{'Measure':key.replace('_', ' ').capitalize(), 'Records':value}
              for key, value in nano_evidence.items() if type(value) is int]
    nano.table(counts)
    if nano_evidence.get('raw_sts_pairs'):
        with nano.details('Trace records matched to RAW receipts'):
            nano.table([{
                'Status file':row['sts_source'], 'RAW file':row['raw_source'],
                'Status traces':row['sts_lt_records'], 'RAW traces':row['raw_lt_records'],
                'Matched traces':row['lt_matches'],
                'Same order, time and text':row['ordered_timestamp_and_text_equal'],
            } for row in nano_evidence['raw_sts_pairs']])
    if nano_evidence.get('cohorts'):
        with nano.details('Recorded build and diagnostic coverage cohorts'):
            nano.table([{
                'Cohort':row['id'], 'Firmware revision':(row.get('identity') or {}).get('git'),
                'Trace mode':row['mode'].replace('_', ' '), 'Trace captures':row['records'],
                'IR tick':row['channels'].get('IR tick', 0), 'IR tock':row['channels'].get('IR tock', 0),
                'PPS ISR':row['channels'].get('PPS trace', 0), 'Firmware summaries':row['summaries'],
                'Lowest cumulative drop count':row['trace_drop_min'],
                'Highest cumulative drop count':row['trace_drop_max'],
            } for row in nano_evidence['cohorts']])
    if nano_evidence.get('reset_markers'):
        with nano.details('Recorded Nano startup and reset markers'):
            nano.table([{
                'Source':row['source'], 'Source row':row['source_row'], 'Receiver elapsed (ms)':row.get('ts_ms'),
                'Event':row['kind'].replace('_', ' '), 'Boot sequence':row.get('boot_seq'),
            } for row in nano_evidence['reset_markers']])
    nano.link(f'{ASSETS}/evidence.json', 'Complete Nano firmware and trace evidence (JSON)')
    metrics = evidence['pi']
    pi.paragraph('Pi health uses separately recorded receiver snapshots and host-condition evidence. Missing measurements remain unavailable; '
                 'sampled internal rails and throttle flags do not establish incoming supply quality.')
    pi.table([{'Saved receiver snapshots':metrics.get('snapshot_count',0),
               'Host records':len(metrics.get('host_records',[])),
               'Recorded host clock steps':len(metrics.get('clock_steps',[])),
               'Coverage':metrics.get('status','unavailable')}])
    if metrics.get('counter_epochs'):
        with pi.details('Receiver and recording counter epochs'):
            epochs = metrics['counter_epochs']
            pi.table([{
                'Session':row['session'], 'Boot ID':row['boot_id'], 'Counter epoch':row['epoch'],
                'Source files':len(row['sources']), 'Snapshots':row['snapshots'],
                'First receipt (UTC)':row['first_receipt_utc'], 'Last receipt (UTC)':row['last_receipt_utc'],
                'Long snapshot intervals':row['long_snapshot_intervals'],
                'Longest snapshot interval (s)':row['max_snapshot_interval_seconds'],
                'Reset or rollback':', '.join(name.replace('_', ' ') for name in row['reset_or_rollback_counters']) or 'None observed',
            } for row in epochs])
            pi.table([{
                'Session':row['session'], 'Boot ID':row['boot_id'], 'Counter epoch':row['epoch'],
                'Counter':name.replace('_', ' '), 'First':counter['first'], 'Last':counter['last'],
                'Samples':counter['samples'], 'Increase':counter['increase'],
            } for row in epochs for name, counter in row['counters'].items()])
            pi.link(f'{ASSETS}/evidence.json', 'Complete Pi snapshots and counter evidence (JSON)')
    if metrics.get('events') or metrics.get('host_event_counts'):
        from collections import Counter
        with pi.details('Recorded events and host probe coverage'):
            counts = Counter((row['category'],row['key']) for row in metrics.get('events',[]))
            pi.table([{'Category':category,'Event':key,'Records':count}
                      for (category,key),count in sorted(counts.items())])
            pi.table([{'Host event':event,'Records':count}
                      for event,count in sorted(metrics.get('host_event_counts',{}).items())])
            pi.paragraph('Event counts describe saved records, not independent failures. Full records are retained in the diagnostic evidence export.')
    if metrics.get('clock_steps'):
        with pi.details('Recorded receipt-clock corrections'):
            pi.table(metrics['clock_steps'])
    _pi_figures(pi, assets, metrics)
    sources.paragraph('Inputs are saved evidence. Diagnostics are not live hardware qualification, and no source records are repaired or synthesized.')
    sources.table(evidence['sources'])
    sources.link('summary.json','Preserved PPS analysis summary and computation origins')
    sources.link('presentation.json','Diagnostic presentation provenance and output hashes')
    sources.link(ASSETS+'/evidence.json','Diagnostic evidence coverage and exclusions')
    return overview, nano, pi, sources


def _snapshot_runs(snapshots):
    """Keep recording order and expose missing or reset receiver clocks."""
    runs, current, previous = [], [], None
    for row in snapshots:
        stamp = row.get('ts_ms')
        if stamp is None:
            if current:
                runs.append(current)
            current, previous = [], None
            continue
        key = tuple(row.get(name) for name in ('session','segment','boot_id','source'))
        if previous is not None:
            old_key, old_stamp = previous
            if key != old_key or not 0 < stamp-old_stamp <= 90000:
                if current:
                    runs.append(current)
                current = []
        current.append(row)
        previous = key, stamp
    if current:
        runs.append(current)
    return runs


def _pi_figures(doc, assets, metrics):
    """Plot existing receiver and host samples without performing live probes."""
    import matplotlib.pyplot as plt
    from .diagnostic_plots import BLUE, PLOT_STYLE
    from .report_assets import png_data_uri
    snapshots = metrics.get('snapshots', [])
    if snapshots:
        with plt.rc_context(PLOT_STYLE):
            fig, axes = plt.subplots(2,1,figsize=(12,5.6),sharex=True,layout='constrained')
        for rows in _snapshot_runs(snapshots):
            x = np.array([row['ts_ms'] for row in rows],dtype=float)/3600000
            axes[0].plot(x, [(r.get('logging') or {}).get('last_sync_duration_seconds',np.nan) for r in rows],'.-',color=BLUE,lw=.7,ms=2)
            axes[1].plot(x, [(r.get('transport') or {}).get('queued',np.nan) for r in rows],'.-',color=BLUE,lw=.7,ms=2)
        axes[0].set(ylabel='Last recording sync (s)',title='Recorded receiver and storage samples')
        axes[1].set(ylabel='Queued receiver events',xlabel='Receiver-monotonic hours within each recording session')
        path = assets/'plots/pi_receiver.png';fig.savefig(path,dpi=155);plt.close(fig)
        doc.html.append('<figure><img src="'+png_data_uri(path)+'" alt="Recorded receiver and storage samples"><figcaption>Lines stay within recording segments and break across gaps over 90 seconds; independent session origins remain separate.</figcaption></figure>')
        doc.markdown.append(f'![Recorded receiver and storage samples]({ASSETS}/plots/pi_receiver.png)\n')
    hosts = metrics.get('host_records', [])
    condition = []
    for record in hosts:
        row = record.get('data', record)
        result = row.get('result') or row
        if row.get('event') != 'condition_probe' or not result:
            continue
        condition.append((row,result))
    if condition:
        latest = condition[-1][1]
        selected = condition[-1][0]
        doc.paragraph('Selected saved host-condition sample: '+str(selected.get('receipt_utc','UTC unavailable'))+
                      '; source '+str(selected.get('source','unavailable'))+'. Source order does not establish recency across independent logs.')
        rows = []
        for category, fields in (('clocks', ('arm','core','emmc')), ('voltages', ('core','sdram_c','sdram_i','sdram_p'))):
            for field in fields:
                value = (latest.get(category) or {}).get(field) or {}
                rows.append({'Saved host condition':category+'.'+field,'Value':value.get('value'), 'Unit':value.get('unit'),'Error':value.get('error')})
        rows.append({'Saved host condition':'temperature','Value':(latest.get('temperature') or {}).get('value'),'Unit':'°C','Error':None})
        throttled = latest.get('throttled') or {}
        rows.append({'Saved host condition':'throttle flags','Value':throttled.get('value'),
                     'Unit':'firmware status','Error':throttled.get('error')})
        doc.table(rows)
        if latest.get('capabilities'):
            doc.table([latest['capabilities']])
        _host_figure(doc, assets, condition)
    else:
        doc.paragraph('Host-condition history is unavailable in the supplied evidence.')


def _host_figure(doc, assets, condition):
    import matplotlib.pyplot as plt
    from .diagnostic_plots import BLUE, RED, INK, MUTED, PLOT_STYLE
    from .report_assets import png_data_uri
    groups = {}
    for row, fields in condition:
        if row.get('receipt_epoch') is not None and row.get('monotonic') is not None:
            groups.setdefault(row.get('boot_id') or row.get('source'),[]).append((row,fields))
    retained = []
    for group in groups.values():
        group.sort(key=lambda item:item[0]['monotonic'])
        last_step = 0
        for index, ((a,_),(b,_)) in enumerate(zip(group,group[1:]),1):
            if abs((b['receipt_epoch']-a['receipt_epoch'])-(b['monotonic']-a['monotonic']))>5:
                last_step=index
        group = group[last_step:]
        start = 0
        for index in range(1,len(group)):
            if group[index][0]['monotonic']-group[index-1][0]['monotonic']>150:
                retained.append(group[start:index])
                start = index
        retained.append(group[start:])
    if not any(retained):
        return
    tracks = [
        ('Temperature (°C)', [('temperature',None,'Thermal zone',BLUE),('firmware_temperature',None,'Firmware','#80639a')]),
        ('Clock (MHz)', [('clocks','arm','ARM',BLUE),('clocks','core','Core','#448377'),('clocks','emmc','eMMC controller','#80639a')]),
        ('Internal rail (V)', [('voltages','core','VC4 core',BLUE),('voltages','sdram_c','SDRAM core','#448377'),
                              ('voltages','sdram_i','SDRAM I/O','#80639a'),('voltages','sdram_p','SDRAM PHY','#8c732d')]),
    ]
    with plt.rc_context(PLOT_STYLE):
        fig, axes = plt.subplots(3,1,figsize=(12,7.6),sharex=True,layout='constrained')
        for axis,(label,signals) in zip(axes,tracks):
            for group_index,group in enumerate(retained):
                x=pd.to_datetime([row['receipt_epoch'] for row,_ in group],unit='s',utc=True)
                for category,field,name,color in signals:
                    y=[]
                    for _,values in group:
                        value=values.get(category) or {}
                        if field is not None:value=value.get(field) or {}
                        value=value.get('value') if isinstance(value,dict) else None
                        y.append(value/1e6 if category=='clocks' and value is not None else value)
                    axis.plot(x,y,'.-',lw=.8,ms=3,color=color,label=name if group_index==0 else None)
            axis.set_ylabel(label);axis.spines[['top','right']].set_visible(False);axis.grid(axis='y',alpha=.18)
            axis.legend(frameon=False,fontsize=9,ncol=len(signals))
        axes[0].set_title('Recorded Pi host conditions',loc='left',fontsize=15,fontweight='bold')
        axes[-1].set_xlabel('Recorded host UTC after detected clock corrections; boot epochs stay separate')
        path=assets/'plots/pi_conditions.png';fig.savefig(path,dpi=155);plt.close(fig)
    doc.html.append('<figure><img src="'+png_data_uri(path)+'" alt="Recorded Pi host conditions"><figcaption>Pre-correction host times are excluded. Internal rail readings are not incoming 5 V measurements; minute-scale samples do not resolve Nano ISR events.</figcaption></figure>')
    doc.markdown.append(f'![Recorded Pi host conditions]({ASSETS}/plots/pi_conditions.png)\n')


CSS = '''
:root{--ink:#172b3d;--muted:#526573;--blue:#145c80;--line:#d9e2e7}*{box-sizing:border-box}
body{margin:0;background:#f7f9fa;color:var(--ink);font:16px/1.65 system-ui,sans-serif;overflow-wrap:anywhere}main{max-width:1240px;margin:auto;padding:30px 34px 70px;background:white}
h1{font-size:36px;line-height:1.2;letter-spacing:-.025em;margin:12px 0}h2{font-size:26px;line-height:1.3}h3{font-size:20px}h4{font-size:17px}.subtitle{font-size:19px;color:var(--muted)}.meta{font-size:13px;color:var(--muted)}
.tabs{display:flex;gap:6px;flex-wrap:wrap;border-bottom:1px solid var(--line);padding-bottom:10px;background:white;position:sticky;top:0;z-index:2}.tabs button{font:600 14px system-ui;border:0;border-radius:5px;background:#edf2f5;color:#335168;padding:10px 15px;cursor:pointer}.tabs button[aria-selected=true]{background:var(--blue);color:white}.tabs button:focus-visible{outline:2px solid var(--blue);outline-offset:2px}.panel{padding-top:15px}.panel[hidden]{display:none}
.scroll,.table-scroll{overflow:auto;max-width:100%}table{border-collapse:collapse;width:100%;font-size:13px;line-height:1.5}td,th{padding:10px 11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{background:#f0f4f6}tr:nth-child(even){background:#fbfcfd}figure{margin:24px 0;border:1px solid #e1e8ec;border-radius:6px;padding:12px}img{display:block;max-width:100%;height:auto;margin:auto}figcaption{font-size:13px;color:var(--muted);padding:8px 4px}details{margin:18px 0;border:1px solid var(--line);border-radius:5px;padding:10px 14px}summary{font-weight:650;cursor:pointer;color:#245e7e}a{color:#075f8c}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}.support{margin-top:32px;border-top:1px solid var(--line)}section[id],details[id],h2[id],h3[id]{scroll-margin-top:80px}
@media(max-width:760px){main{padding:20px 16px}h1{font-size:28px}.tabs{position:static}.tabs button{padding:9px 12px}td,th{padding:8px}figure{padding:5px}}
@media print{.tabs{display:none}.panel[hidden]{display:block}.panel{break-before:page}}
'''
JS = '''
const tabs = [...document.querySelectorAll('[role=tab]')];
function show(name) {
  const panel = document.getElementById('panel-' + name);
  if (!panel) return;
  document.querySelectorAll('.panel').forEach(p => p.hidden = p !== panel);
  tabs.forEach(tab => {
    const selected = tab.dataset.panel === name;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
  });
}
function activate(tab) {
  const name = tab.dataset.panel;
  show(name);
  history.replaceState(null, '', '#' + name);
  scrollTo(0, 0);
}
tabs.forEach((tab, index) => {
  tab.addEventListener('click', () => activate(tab));
  tab.addEventListener('keydown', event => {
    const next = {
      ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length,
      Home: 0, End: tabs.length - 1
    }[event.key];
    if (!Number.isInteger(next)) return;
    event.preventDefault();
    activate(tabs[next]);
    tabs[next].focus();
  });
});
function reveal() {
  let id;
  try { id = decodeURIComponent(location.hash.slice(1)); } catch { return; }
  if (tabs.some(tab => tab.dataset.panel === id)) { show(id); return; }
  const target = document.getElementById(id);
  if (!target) return;
  const panel = target.closest('.panel');
  if (panel) show(panel.id.slice(6));
  for (let parent = target; parent; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true;
  }
  requestAnimationFrame(() => target.scrollIntoView());
}
addEventListener('hashchange', reveal);
reveal();
'''


def refresh(directory, *, context_run=None, presentation_source=None, diagnostic_sources=None, host_health=None,
            _link_directory=None):
    """Replace the standard presentation atomically; preserve numerical products."""
    from .diagnostic_evidence import load_evidence
    from .diagnostic_capture_inputs import resolve_capture_inputs
    from .pps_report_context import load_context
    directory = Path(directory).resolve(strict=True)
    summary_path = directory/'summary.json';original = summary_path.read_bytes();summary = json.loads(original)
    if summary.get('schema') != 'pendulum-combined-analysis.v1' or summary.get('package') != 'pps' or summary.get('complete') is not True:
        raise ValueError('Diagnostic presentation requires a complete combined PPS analysis')
    if context_run is None and (directory.parent/'selection-audit.json').is_file():
        context_run = directory.parent
    context = load_context(context_run,directory) if context_run is not None else summary.get('report_context') or {}
    inputs = (_list(diagnostic_sources) if diagnostic_sources is not None else
              discover_sources(_link_directory or directory,summary,context_run))
    evidence = load_evidence(inputs + _list(host_health))
    capture_inputs = resolve_capture_inputs(evidence, summary, _link_directory or directory, context_run)
    capture_hashes = {}
    for role in ('pcps', 'pcsw', 'pcsw_receipt'):
        if role in capture_inputs:
            path, digest = capture_inputs[role]
            capture_hashes[str(path)] = digest
    context_hashes = {str(p):_sha(p) for p in context.get('source_files',[])}
    with tempfile.TemporaryDirectory(prefix='.diagnostic-presentation-',dir=directory.parent) as temporary:
        stage = Path(temporary);assets = stage/ASSETS;assets.mkdir();(assets/'plots').mkdir()
        pps_html, pps_md, pps_meta = _historical(directory,assets,summary,context,context_run,_link_directory)
        ir, comparison, products = _capture_views(stage,assets,evidence,capture_inputs)
        overview,nano,pi,sources = _support(stage,assets,summary,evidence,context)
        panels = [('pps','PPS ISR & oscillator','<h2 id="pps">PPS ISR &amp; oscillator</h2>'+pps_html),
                  ('ir-oscillator','IR ISR & oscillator','\n'.join(ir.html)),
                  ('ir-pps','IR ISR & PPS ISR','\n'.join(comparison.html))]
        buttons = ''.join(
            f'<button role="tab" id="tab-{name}" aria-controls="panel-{name}" data-panel="{name}" '
            f'aria-selected="{str(i == 0).lower()}" tabindex="{0 if i == 0 else -1}">{escape(label)}</button>'
            for i, (name, label, _) in enumerate(panels))
        body = ''.join(f'<section class="panel" id="panel-{name}" role="tabpanel" aria-labelledby="tab-{name}"'+('' if i==0 else ' hidden')+'>'+html+'</section>' for i,(name,_,html) in enumerate(panels))
        sections = [('nano-health', 'Nano firmware and receiver health', nano),
                    ('pi-health', 'Raspberry Pi health', pi),
                    ('diagnostic-sources', 'Sources and reproducibility', sources)]
        supporting = '<div class="support">' + ''.join(
            f'<details id="{anchor}"><summary>{label}</summary>{"".join(doc.html)}</details>'
            for anchor, label, doc in sections) + '</div>'
        document = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+TITLE+'</title><style>'+CSS+'</style></head><body><main><h1>'+TITLE+'</h1><p class="subtitle">Nano capture, PPS timebase and Raspberry Pi recording health.</p><details id="diagnostic-overview"><summary>Overview and evidence windows</summary>'+''.join(overview.html)+'</details><p class="meta">Supporting: <a href="#nano-health">Nano health</a> · <a href="#pi-health">Pi health</a> · <a href="#diagnostic-sources">Sources</a></p><nav class="tabs" role="tablist" aria-label="Timing diagnostics">'+buttons+'</nav>'+body+supporting+'</main><script>'+JS+'</script></body></html>'
        (stage/'report.html').write_text(document)
        markdown = '\n\n'.join([
            '# ' + TITLE, '## Overview and evidence windows', *overview.markdown,
            '## PPS ISR & oscillator', pps_md, *ir.markdown, *comparison.markdown,
            *(fragment for _, label, doc in sections for fragment in [f'## {label}', *doc.markdown]),
        ])
        (stage/'report.md').write_text(markdown+'\n')
        serializable = {k:v for k,v in evidence.items() if not isinstance(v,pd.DataFrame)}
        (assets/'evidence.json').write_text(json.dumps(serializable,indent=2,allow_nan=False)+'\n')
        manifest = dict(schema=SCHEMA,complete=True,report_kind='acquisition_system_diagnostics',
            generated_utc=datetime.now(timezone.utc).isoformat(),analysis_summary_sha256=hashlib.sha256(original).hexdigest(),
            analysis_source=summary.get('production_source'),analysis_sources=summary.get('production_sources',[]),
            presentation_source=presentation_source,context_sha256=context_hashes,
            diagnostic_sources=evidence['sources'],coverage=evidence['coverage'],capture_products=products,
            diagnostic_capture_sha256=capture_hashes,
            pps_presentation=pps_meta,
            implementation_sha256={name:_sha(Path(__file__).with_name(name)) for name in (
                'diagnostic_presentation.py', 'diagnostic_evidence.py', 'diagnostic_plots.py',
                'diagnostic_contention.py', 'diagnostic_capture_inputs.py', 'diagnostic_ir_pps_history.py',
                'diagnostic_ir_pps_phase.py', 'diagnostic_pps_style.py',
                'pps_presentation.py', 'pps_report_context.py')},
            report_sha256={name:_sha(stage/name) for name in ('report.html','report.md')},
            assets_sha256={p.relative_to(assets).as_posix():_sha(p) for p in sorted(assets.rglob('*')) if p.is_file()})
        def final_paths(value):
            if isinstance(value,dict):return {final_paths(key):final_paths(item) for key,item in value.items()}
            if isinstance(value,list):return [final_paths(item) for item in value]
            if isinstance(value,str) and value.startswith(str(assets)+os.sep):
                return ASSETS+'/'+Path(value).relative_to(assets).as_posix()
            if _link_directory is not None and isinstance(value,str) and value.startswith(str(directory)+os.sep):
                return str(Path(_link_directory)/Path(value).relative_to(directory))
            return value
        manifest=final_paths(manifest)
        (stage/'presentation.json').write_text(json.dumps(manifest,indent=2,allow_nan=False)+'\n')
        if summary_path.read_bytes()!=original or any(_sha(p)!=sha for p,sha in context_hashes.items()):
            raise ValueError('Historical or context evidence changed during diagnostic rendering')
        if any(_sha(path) != digest for path, digest in capture_hashes.items()):
            raise ValueError('Canonical capture input changed during diagnostic rendering')
        for path,expected in pps_meta['style']['sources'].items():
            if _sha(path)!=expected:
                raise ValueError('Stored PPS products changed during diagnostic rendering')
        for source in evidence['sources']:
            if source.get('selected_sha256'):
                if _sha(source['path'],source['selected_bytes'])!=source['selected_sha256']:
                    raise ValueError('Diagnostic source prefix changed during report generation')
        names=('report.html','report.md','presentation.json')
        previous={name:(directory/name).read_bytes() if (directory/name).exists() else None for name in names}
        old=stage/'previous-assets';promoted=False
        try:
            if (directory/ASSETS).exists():os.replace(directory/ASSETS,old)
            os.replace(assets,directory/ASSETS);promoted=True
            for name in names:os.replace(stage/name,directory/name)
        except BaseException:
            if promoted:shutil.rmtree(directory/ASSETS)
            if old.exists():os.replace(old,directory/ASSETS)
            for name,value in previous.items():
                if value is None:(directory/name).unlink(missing_ok=True)
                else:(directory/name).write_bytes(value)
            raise
    return manifest


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path,help='Existing combined PPS analysis directory')
    parser.add_argument('--context-run',type=Path,help='Saved daily selection and quality context')
    parser.add_argument('--diagnostic-source',action='append',type=Path,help='Saved diagnostic file or directory; repeat for independent evidence roots')
    parser.add_argument('--host-health',action='append',type=Path,help='Saved independent Pi host-health JSONL; repeat as needed')
    args=parser.parse_args(argv)
    try:refresh(args.directory,context_run=args.context_run,diagnostic_sources=args.diagnostic_source,host_health=args.host_health)
    except (OSError,ValueError,KeyError,TypeError) as error:parser.exit(2,'Diagnostic report failed: '+str(error)+'\n')
    print(args.directory.resolve()/'report.html')
    return 0


if __name__=='__main__':main()
