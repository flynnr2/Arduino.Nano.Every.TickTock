"""Concise PPS report presentation over existing, unchanged analysis products."""
from ast import literal_eval
from contextlib import contextmanager
from html import escape
import base64
import json
import math
from pathlib import Path

import pandas as pd
from .environment_fit_quality import pooled_quality, quality_caption, POOLED_R2_METHOD, metric


def _predictor_values(value):
    """Read model coefficients from structured summaries or older CSVs."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            try:
                value = literal_eval(value)
            except (ValueError, SyntaxError):
                return {}
    return value if isinstance(value, dict) else {}


class Report:
    """Parallel HTML and Markdown fragments, with accessible supporting details."""

    def __init__(self, output, embedded=True):
        self.output, self.embedded = Path(output), embedded
        self.html, self.markdown = [], []

    def heading(self, title, level=2, *, anchor=None):
        identity = ' id="' + escape(anchor, quote=True) + '"' if anchor else ''
        self.html.append(f'<h{level}{identity}>{escape(title)}</h{level}>')
        if anchor:
            self.markdown.append('<a id="' + escape(anchor, quote=True) + '"></a>')
        self.markdown.append('#' * level + ' ' + title + '\n')

    def paragraph(self, text, *, link=None):
        html, markdown = escape(str(text)), str(text)
        if link:
            path, label = link
            html += ' <a href="' + escape(str(path), quote=True) + '">' + escape(label) + '</a>'
            markdown += f' [{label}]({path})'
        self.html.append('<p>' + html + '</p>')
        self.markdown.append(markdown + '\n')

    def table(self, rows, *, digits=9):
        frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
        if frame.empty:
            self.paragraph('Unavailable for this population.')
            return
        # Nine significant digits retain microsecond differences in seconds.
        from .combined import _table
        html, markdown = _table(frame, digits=digits)
        self.html.append('<div class="scroll">' + html + '</div>')
        self.markdown.append(markdown + '\n')

    def figure(self, filename, caption, title=None, *, relative_to_plots=True):
        relative = Path(filename)
        if relative_to_plots and relative.parts[0] != 'plots':
            relative = Path('plots') / relative
        path = self.output / relative
        if not path.is_file():
            return
        if title:
            self.heading(title, 3)
        source = relative.as_posix()
        if self.embedded:
            source = 'data:image/png;base64,' + base64.b64encode(path.read_bytes()).decode('ascii')
        self.html.append('<figure><img src="' + escape(source, quote=True) +
                         '" alt="' + escape(caption, quote=True) + '"><figcaption>' +
                         escape(caption) + '</figcaption></figure>')
        self.markdown.append(f'![{caption}]({relative.as_posix()})\n')

    def link(self, relative_path, label):
        self.html.append('<p><a href="' + escape(str(relative_path), quote=True) +
                         '">' + escape(label) + '</a></p>')
        self.markdown.append(f'[{label}]({relative_path})\n')

    def links(self, items):
        items = list(items)
        self.html.append('<ul>' + ''.join('<li><a href="' + escape(str(path), quote=True) +
                         '">' + escape(label) + '</a></li>' for path, label in items) + '</ul>')
        self.markdown.append('\n'.join(f'- [{label}]({path})' for path, label in items))

    def write(self, title):
        style = ('<style>body{font:16px system-ui;line-height:1.5;max-width:1250px;'
                 'margin:2em auto;padding:0 1em}table{border-collapse:collapse}'
                 'td,th{padding:.4em .7em;border:1px solid #ccd4dc;text-align:left}'
                 '.scroll{overflow:auto}img{max-width:100%}a{color:#006580}'
                 'figcaption{color:#455365}details{margin:1em 0}'
                 'summary{cursor:pointer;font-weight:600}</style>')
        self.output.mkdir(parents=True, exist_ok=True)
        html = ('<!doctype html><html lang="en"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1"><title>' +
                escape(title) + '</title>' + style + '<body><h1>' + escape(title) +
                '</h1>' + '\n'.join(self.html) + '</body></html>')
        (self.output / 'report.html').write_text(html, encoding='utf-8')
        (self.output / 'report.md').write_text('# ' + title + '\n\n' +
                                             '\n\n'.join(fragment.strip() for fragment in self.markdown) + '\n', encoding='utf-8')

    @contextmanager
    def details(self, title, *, anchor=None):
        identity = ' id="' + escape(anchor, quote=True) + '"' if anchor else ''
        self.html.append('<details' + identity + '><summary>' + escape(title) + '</summary>')
        self.markdown.append('<details' + identity + '>\n<summary>' + escape(title) + '</summary>\n')
        yield
        self.html.append('</details>')
        self.markdown.append('</details>\n')


def render(directory, summary, *, context=None, capture=None):
    """Return body fragments without recalculating or changing any evidence."""
    directory = Path(directory)
    doc = Report(directory, embedded=False)
    from .pps_report_context import terms, quality_note, supplementary_quality, reuse_audit
    context = context if context is not None else summary.get('report_context') or {}
    panels = summary.get('shared_panels') or {}
    pps, environment = panels.get('pps') or {}, panels.get('regression') or {}
    used = set()

    def figure(name, caption):
        if name not in used and (directory / 'plots' / name).is_file():
            if name.startswith('pooled_environment_'):
                row = next((row for row in models if
                            name == 'pooled_environment_' + str(row.get('response_kind')) + '_' + str(row.get('channel')) + '.png'), {})
                caption += ' ' + quality_caption(row, 'ppm')
            doc.figure('plots/' + name, caption)
            used.add(name)

    def csv(name, fallback=None, columns=None):
        path = directory / 'csv' / name
        try:
            frame = pd.read_csv(path) if path.is_file() else pd.DataFrame(fallback or [])
        except pd.errors.EmptyDataError:
            frame = pd.DataFrame(fallback or [])
        if columns and not frame.empty:
            frame = frame[[column for column in columns if column in frame]]
        return frame

    def table(title, name, fallback=None, columns=None):
        doc.heading(title, 3)
        doc.table(csv(name, fallback, columns))

    def display(value):
        if value is None:
            return 'Unavailable'
        if isinstance(value, float):
            return f'{value:.6g}' if math.isfinite(value) else 'Unavailable'
        return f'{value:,}' if isinstance(value, int) else str(value)

    characteristics = csv('combined_pps_characteristics.csv', pps.get('characteristics'))
    models = environment.get('models') or []
    if not models:
        models = csv('pooled_environment_models.csv').to_dict('records')
    models = [pooled_quality(row) for row in models]
    pooled = summary.get('pooled_statistics') or {}
    epochs = summary.get('epochs') or []
    doc.heading('Overview')
    doc.paragraph('This report combines PPS capture timing, oscillator frequency and stability, '
                  'and their associations with the measured environment. Capture timing describes '
                  'individual PPS edges; frequency and stability use eligible consecutive intervals.')
    selection = context.get('selection') or {}
    window_start = summary.get('requested_start_utc') or selection.get('requested_start_utc')
    window_end = summary.get('requested_end_utc_exclusive') or selection.get('requested_end_utc_exclusive')
    if window_start and window_end:
        doc.paragraph('Selected recording window: ' + window_start + ' through ' + window_end + ' (end excluded).')
    metrics = [('Valid spot captures', pps.get('spot_latency_records')),
               ('Eligible frequency intervals', pps.get('eligible_frequency_intervals', pooled.get('n'))),
               ('Independent epochs', len(epochs)), ('Raw mean offset (ppm)', pooled.get('mean'))]
    if not characteristics.empty and 'channel' in characteristics:
        residual = characteristics.loc[characteristics.channel.eq('offline_residual')]
        if not residual.empty:
            metrics.append(('Previous-window residual intervals', residual.iloc[0].get('n')))
    doc.table([dict(Measure=label, Value=display(value)) for label, value in metrics])
    doc.paragraph(quality_note(summary, pps, context),
                  link=('#data-quality', 'Data quality details'))
    terms(doc)
    figure('timeline.png', 'Raw PPS frequency offset; lines stop at each valid run and epoch boundary.')

    doc.heading('Capture timing')
    if capture is None:
        doc.paragraph('Valid spot captures contribute independently of frequency eligibility. '
                      'TCB0 supplies wrap phase. The local cap16 counter supplies a separate timer phase.')
        figure('combined_pps_capture_overview.png', 'Capture overview: latency counts, background shoulder, raw wrap phase and counter sample phase.')
        if pps.get('capture_overview_status') == 'unavailable' or 'combined_pps_capture_overview.png' not in used:
            doc.paragraph('Capture overview is unavailable in the retained PPS products.')
        with doc.details('Local capture-counter phase coverage', anchor='pps-local-phase'):
            figure('combined_pps_cap16.png', 'Captured cap16 timer-phase coverage in 256 equal bins; empty bins remain visible.')
            table('Timer-phase coverage', 'combined_pps_cap16_coverage.csv')
        with doc.details('Capture plot populations and display limits', anchor='pps-plot-populations'):
            table('Overview selection and display tails', 'combined_pps_capture_overview_exclusions.csv')
            figure('combined_pps_latency.png', 'Full pooled spot-latency histogram on a logarithmic count scale.')
    else:
        capture(doc)
        used.update(('combined_pps_capture_overview.png', 'combined_pps_cap16.png'))
        if (directory / 'plots/combined_pps_latency.png').is_file():
            with doc.details('All valid historical PPS latency captures'):
                figure('combined_pps_latency.png', 'Includes valid latency captures without a usable TCB0 edge coordinate. '
                       'The wrap-coloured figures use captures with both latency and edge coordinates.')
    with doc.details('Historical PPS and period-record association'):
        figure('combined_pps_swing_association.png', 'Local PPS/period-record association in the first 2 ms after period completion.')
        doc.paragraph('The association uses stored local matches and their original counter-alignment assumptions. '
                      'The coverage table includes unmatched captures and the original large-latency threshold.')
        table('Local association coverage', 'combined_pps_swing_association_coverage.csv')

    doc.heading('Frequency and stability')
    doc.paragraph('Assuming stable GPS PPS, raw frequency measures the capture oscillator. Raw frequency is primary. Timer-projection normalization and previous-window residuals '
                  'are separate diagnostics with their own retained eligibility. Allan deviation pools '
                  'within-run squared differences by actual overlapping-pair counts; counts are not independent '
                  'degrees of freedom. Fewer than 20 disjoint pairs means limited support; no uncertainty interval is claimed.')
    figure('combined_pps_allan.png', 'Gap-aware pooled PPS Allan deviation; full overlapping and disjoint support is available below.')
    with doc.details('Frequency diagnostics and complete distribution statistics'):
        figure('combined_pps_frequency.png', 'Raw, normalized and previous-window residual distributions use their own local populations.')
        figure('combined_pps_diagnostics.png', 'Diagnostic minute summaries stop at channel gaps, missing receipt witnesses and receipt jumps over five seconds.')
        figure('combined_pps_diagnostics_elapsed.png', 'Records without receipt UTC are shown separately in local elapsed time.')
        figure('distribution.png', 'Eligible raw frequency distributions by epoch and pooled; spread includes epoch differences.')
        doc.heading('Complete channel statistics', 3)
        doc.table(characteristics)
        doc.link('csv/combined_pps_runs.csv', 'Complete channel run boundaries (CSV)')
        for notice in pps.get('notices') or []:
            doc.paragraph(notice)
    with doc.details('Allan support and pooling method'):
        doc.paragraph('Each power-of-two tau uses adjacent equal-length one-second frequency averages. '
                      'Every 2m window is confined to one uninterrupted local run. Original epoch offsets '
                      'are retained; no missing observations are synthesized.')
        table('Pooled Allan support', 'combined_pps_allan.csv', pps.get('stability'))
        doc.link('csv/combined_pps_allan_contributions.csv', 'Complete within-run Allan contributions (CSV)')

    doc.heading('Environment')
    doc.paragraph('Temperature + CIPM-2007 air density is the preferred model; preference does not claim '
                  'the lowest historical error. Separate epoch/regime intercepts retain operating context. '
                  'Earlier 70% of observed hours within each group train slopes, sensor centres and response '
                  'baselines; later 30% only score predictions. This retrospective within-group check '
                  'does not forecast an unseen regime. Associations are not causal effects; no correction is applied.')
    doc.paragraph(POOLED_R2_METHOD)
    preferred = next((row for row in models if row.get('channel') == 'temperature_density'), None)
    if preferred and preferred.get('test_rmse') is not None:
        doc.paragraph('Preferred-model holdout RMSE: ' + display(preferred['test_rmse']) +
                      ' ppm; matched constant baseline: ' + display(preferred.get('test_baseline_rmse')) + ' ppm.')
    sensitivity = environment.get('regime_sensitivity') or []
    for row in sensitivity:
        if row.get('channel') == 'temperature_density' and row.get('status') != 'available':
            doc.paragraph(str(row.get('regime', 'Unclassified regime')) + ': ' +
                          display(row.get('hours')) + ' eligible hours; ' + str(row.get('status')) +
                          '. No standalone sensitivity estimate is available for this regime.')
    for warning in environment.get('warnings') or []:
        doc.paragraph(warning)
    figure('pooled_environment_clock_ppm_temperature_density.png', 'Preferred temperature + air-density model: matched hourly fit and residuals; outlined squares show later holdout predictions.')
    comparison = []
    labels = {'temperature_density': 'Temperature + air density (preferred)',
              'temperature_C': 'Temperature', 'humidity_pct': 'Humidity',
              'pressure_hPa': 'Pressure', 'density_kg_m3': 'Air density', 'joint_sensors': 'Three sensors'}
    for row in models:
        comparison.append({'Model': labels.get(row.get('channel'), row.get('channel', 'Unavailable')),
                           'Hours': row.get('hours'), 'Samples': row.get('samples'),
                           'Full-fit RMSE (ppm)': metric(row.get('fit_rmse')), 'Within-group R²': metric(row.get('fit_r_squared')),
                           'Holdout': row.get('validation_status', 'Unavailable'),
                           'Test RMSE (ppm)': metric(row.get('test_rmse')),
                           'Baseline RMSE (ppm)': metric(row.get('test_baseline_rmse'))})
    doc.table(comparison, digits=4)
    with doc.details('Environmental comparisons, coefficients and sensitivity'):
        doc.paragraph('Only matched screened sensor/response populations are used. Regime ends are exclusive; '
                      'intervals spanning a declared boundary are excluded. Unavailable UTC remains unclassified. '
                      'Hourly summaries retain runs and missing hours; coverage counts distinct observed hours. '
                      'Per-regime slopes assess sensitivity to pooling. Correlated hours have no independent-sample p-values. '
                      'Approximate operator boundaries remain approximate; no case-door closing times are inferred.')
        doc.heading('Source populations', 3)
        doc.table(environment.get('source_counts') or [])
        doc.link('csv/pooled_environment_summary.json', 'Complete sensor coverage and model definitions')
        doc.heading('Model coefficients and validation', 3)
        doc.table([{
            'Response': row.get('response_kind'), 'Model': labels.get(row.get('channel'), row.get('channel')),
            'Status': row.get('status'), 'Full-fit RMSE (ppm)': row.get('fit_rmse'),
            'Baseline groups': row.get('baseline_groups'), 'Training hours': row.get('train_hours'),
            'Test hours': row.get('test_hours'), 'Predictor rank': row.get('predictor_rank'),
            'Condition number': row.get('condition_number'),
        } for row in models])
        doc.table([{
            'Response': row.get('response_kind'), 'Model': labels.get(row.get('channel'), row.get('channel')),
            'Predictor': labels.get(predictor, predictor), 'Slope (ppm per predictor unit)': slope,
        } for row in models for predictor, slope in _predictor_values(row.get('slopes')).items()])
        regime_models = environment.get('regime_sensitivity') or csv(
            'pooled_environment_regime_sensitivity.csv').to_dict('records')
        doc.heading('Per-regime sensitivity', 3)
        doc.table([{
            'Response': row.get('response_kind'), 'Model': labels.get(row.get('channel'), row.get('channel')),
            'Regime': row.get('regime'), 'Hours': row.get('hours'), 'Samples': row.get('samples'),
            'Status': row.get('status'), 'Predictor rank': row.get('predictor_rank'),
            'Condition number': row.get('condition_number'),
        } for row in regime_models])
        slopes = [{
            'Regime': row.get('regime'), 'Model': labels.get(row.get('channel'), row.get('channel')),
            'Predictor': labels.get(predictor, predictor), 'Slope (ppm per predictor unit)': slope,
        } for row in regime_models for predictor, slope in _predictor_values(row.get('slopes')).items()]
        if slopes:
            doc.table(slopes)
        for path in sorted((directory / 'plots').glob('pooled_environment_*.png')):
            figure(path.name, 'Matched environmental comparison: full-fit predictions and residuals; later holdout predictions remain distinct. Lines stop at run, regime and missing-hour boundaries.')
    doc.heading('Data quality and recording context', anchor='data-quality')
    doc.paragraph('Results above use each calculation\'s validated population. This section records '
                  'coverage, exclusions and timestamp issues, with the evidence needed to inspect them.')
    with doc.details('Validation, coverage and exclusions'):
        doc.paragraph('No frequency intervals or stability windows cross exclusions, sequence gaps, '
                      'runs or epochs. A valid individual capture can still be ineligible for a '
                      'frequency interval, for example during GPS acquisition or at a boundary.')
        table('Channel populations', 'combined_pps_quality.csv', pps.get('quality'))
        for warning in summary.get('warnings') or []:
            doc.paragraph(warning)
        table('Epoch coverage', 'epochs.csv', epochs, ['analysis_epoch', 'session', 'records',
              'eligible', 'excluded', 'first_receipt_utc', 'last_receipt_utc', 'utc_records', 'inferred_utc_records'])
        doc.heading('Unavailable or excluded source segments', 3)
        if summary.get('excluded'):
            doc.table(summary['excluded'])
        else:
            doc.paragraph('No source segments listed as excluded. Individual interval exclusions '
                          'remain included in the population and coverage tables.')
        doc.heading('Receipt timestamps and separations', 3)
        doc.paragraph('Receipt UTC labels when the Pi received a message. Hardware counters measure '
                      'the captured timing. Calendar-clock adjustments can change receipt spacing '
                      'without interrupting capture; separations alone do not establish physical '
                      'PPS outage durations or exact event UTC.')
        doc.table(summary.get('gaps') or [])
        for path in sorted((directory / 'plots').glob('boundary_*.png')):
            figure(path.name, 'Independent epoch boundary detail; receipt labels are witnesses, not event UTC.')
    with doc.details('GPS acquisition and receiver health'):
        table('GPS state counts', 'combined_pps_gps_states.csv')
        figure('combined_pps_states.png', 'GPS states are capture-weighted, not elapsed-time-weighted.')
        table('GPS health by epoch', 'combined_pps_health.csv')
    supplementary_quality(doc, summary, context)
    used.update(Path(plot['path']).name for plot in context.get('clock_plots') or [])
    reuse_audit(doc, context)
    remaining = [path for path in sorted((directory / 'plots').glob('*.png')) if path.name not in used]
    if remaining:
        with doc.details('Additional supporting charts'):
            for path in remaining:
                figure(path.name, path.stem.replace('_', ' '))
    return dict(html='\n'.join(doc.html), markdown='\n\n'.join(fragment.strip() for fragment in doc.markdown))


def refresh_pps(directory, *, context_run=None, presentation_source=None):
    """Finalize the default pooled PPS view after supplementary audits exist.

    Only the two report documents and a separate presentation manifest change.
    Stored summaries, numerical exports, plots and independent reports keep their
    original bytes and computation provenance.
    """
    import hashlib
    import os
    import tempfile
    from .pps_report_context import load_context

    directory = Path(directory).resolve(strict=True)
    summary_path = directory / 'summary.json'
    summary_bytes = summary_path.read_bytes()
    summary = json.loads(summary_bytes)
    if (summary.get('schema') != 'pendulum-combined-analysis.v1' or
            summary.get('package') != 'pps' or summary.get('complete') is not True):
        raise ValueError('Presentation refresh requires a complete combined PPS analysis')
    if context_run is None and (directory.parent / 'selection-audit.json').is_file():
        context_run = directory.parent
    context = load_context(context_run, directory) if context_run is not None else summary.get('report_context') or {}
    def sha(path):
        value = hashlib.sha256()
        with Path(path).open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                value.update(block)
        return value.hexdigest()

    source_files = context.get('source_files') or []
    context_hashes = {str(path): sha(path) for path in source_files}
    implementation = {name: sha(Path(__file__).parent / name)
                      for name in ('pps_presentation.py', 'pps_report_context.py', 'combined.py',
                                   'environment_fit_quality.py', 'operator_context.py')}
    fragments = render(directory, summary, context=context)
    with tempfile.TemporaryDirectory(prefix='.pps-presentation-', dir=directory.parent) as temporary:
        stage = Path(temporary)
        doc = Report(stage, embedded=False)
        doc.html.append(fragments['html'])
        doc.markdown.append(fragments['markdown'])
        details = dict.fromkeys(epoch.get('detail_report') for epoch in summary.get('epochs') or []
                                if epoch.get('detail_report') and (directory / epoch['detail_report']).is_file())
        if summary.get('detail_reports', True) and details:
            with doc.details('Individual epoch reports'):
                doc.links((path, Path(path).parent.name) for path in details)
        with doc.details('Data exports and reproducibility'):
            doc.link('summary.json', 'Original analysis summary, settings and provenance')
            doc.link('presentation.json', 'Report presentation origin and source evidence')
            doc.links(('csv/' + path.name, path.name) for path in sorted((directory / 'csv').glob('*'))
                      if path.is_file())
        doc.write('Combined PPS analysis')
        manifest = dict(schema='pendulum-pps-presentation.v1', complete=True,
            analysis_summary_sha256=hashlib.sha256(summary_bytes).hexdigest(),
            analysis_source=summary.get('production_source'),
            analysis_sources=summary.get('production_sources', []),
            presentation_source=presentation_source, implementation_sha256=implementation,
            context_sha256=context_hashes,
            report_sha256={name: sha(stage / name) for name in ('report.html', 'report.md')})
        (stage / 'presentation.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        if (summary_path.read_bytes() != summary_bytes or
                any(sha(path) != value for path, value in context_hashes.items())):
            raise ValueError('Analysis summary or supplementary evidence changed during presentation refresh')
        names = ('report.html', 'report.md', 'presentation.json')
        previous = {name: (directory / name).read_bytes() if (directory / name).exists() else None
                    for name in names}
        try:
            for name in names:
                os.replace(stage / name, directory / name)
        except BaseException:
            for name, value in previous.items():
                path = directory / name
                if value is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(value)
            raise
    return manifest


def refresh(directory, *, context_run=None, presentation_source=None,
            diagnostic_sources=None, host_health=None):
    """Keep the established PPS entry point for the standard diagnostic report."""
    from .diagnostic_presentation import refresh as diagnostic_refresh
    return diagnostic_refresh(directory, context_run=context_run, presentation_source=presentation_source,
                              diagnostic_sources=diagnostic_sources, host_health=host_health)


def main(argv=None):
    from .diagnostic_presentation import main as diagnostic_main
    return diagnostic_main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
