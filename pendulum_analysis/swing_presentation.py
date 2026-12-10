"""Present existing combined pendulum evidence without changing analysis products."""
import math
from pathlib import Path

import pandas as pd

from .pps_presentation import Report
from .environment_fit_quality import pooled_quality, quality_caption, POOLED_R2_METHOD, metric


def render(directory, summary):
    """Return concise HTML/Markdown body fragments over saved charts and tables."""
    directory = Path(directory)
    report = Report(directory, embedded=False)
    panels = summary.get('shared_panels') or {}
    swing, pps, environment = (panels.get(name) or {} for name in ('swing', 'pps', 'regression'))
    used = set()
    exports = set(swing.get('exports') or [])

    def csv_path(filename):
        relative = 'csv/' + filename
        if relative not in exports and relative + '.gz' in exports:
            relative += '.gz'
        return directory / relative

    def csv_link(filename, label):
        report.link(csv_path(filename).relative_to(directory).as_posix(), label)

    def figure(name, caption):
        if name not in used and (directory / 'plots' / name).is_file():
            if name.startswith('pooled_environment_'):
                row = next((row for row in environment.get('models') or [] if
                            name == 'pooled_environment_' + str(row.get('response_kind')) + '_' + str(row.get('channel')) + '.png'), {})
                caption += ' ' + quality_caption(row, 'µs' if name.startswith('pooled_environment_swing_period_us_') else 'ppm')
            report.figure(name, caption)
            used.add(name)

    def table(title, filename=None, fallback=None, columns=None):
        path = csv_path(filename) if filename else None
        try:
            frame = pd.read_csv(path) if path and path.is_file() else pd.DataFrame(fallback or [])
        except pd.errors.EmptyDataError:
            frame = pd.DataFrame(fallback or [])
        if columns and not frame.empty:
            frame = frame[[name for name in columns if name in frame]]
        report.heading(title, 3)
        report.table(frame)

    def number(value):
        return f'{value:.6g}' if isinstance(value, (int, float)) and math.isfinite(value) else 'Unavailable'

    def finite(value):
        return isinstance(value, (int, float)) and math.isfinite(value)

    def models(kind):
        return [pooled_quality(row) for row in environment.get('models') or [] if row.get('response_kind') == kind]

    def comparison(rows, unit):
        labels = {'temperature_density': 'Temperature + air density (preferred)',
                  'temperature_C': 'Temperature', 'humidity_pct': 'Humidity',
                  'pressure_hPa': 'Pressure', 'joint_sensors': 'Three sensors',
                  'density_kg_m3': 'Air density'}
        report.table([{'Model': labels.get(row.get('channel'), row.get('channel')),
                       'Hours': row.get('hours'), 'Samples': row.get('samples'),
                       f'Full-fit RMSE ({unit})': metric(row.get('fit_rmse')), 'Within-group R²': metric(row.get('fit_r_squared')),
                       'Holdout': row.get('validation_status'),
                       f'Test RMSE ({unit})': metric(row.get('test_rmse')),
                       f'Baseline RMSE ({unit})': metric(row.get('test_baseline_rmse'))}
                      for row in rows], digits=4)

    report.heading('Overview')
    report.paragraph('Eligible individual periods, complete 15-period cycles and adjacent optical pairs '
                     'are distinct populations. Calibration and all cycles, pairs and windows remain '
                     'inside their original valid runs and epochs; no gaps are filled. Receipt UTC is '
                     'a recording witness, not independently verified event UTC. Local elapsed overlays '
                     'compare independent epochs and do not establish shared absolute time.')
    figure('timeline.png', 'Eligible calibrated full-period deviations; separate lines stop at every run and epoch boundary. Blank spans are not interpolated.')
    support = {row.get('analysis_epoch'): row for row in swing.get('epochs') or []}
    coverage = []
    for epoch in summary.get('epochs') or []:
        row = support.get(epoch.get('analysis_epoch'), {})
        coverage.append({'Epoch': epoch.get('analysis_epoch'), 'Records': epoch.get('records'),
                         'Eligible spots': epoch.get('eligible'), 'Excluded': epoch.get('excluded'),
                         'Alignment': epoch.get('alignment'), 'Complete cycles': row.get('complete_cycles'),
                         'Complete local pairs': row.get('motion_complete_pairs')})
    report.table(coverage)
    for warning in summary.get('warnings') or []:
        report.paragraph(warning)
    with report.details('Coverage, receipt separations and overall distribution'):
        table('Receipt coverage', 'epochs.csv', summary.get('epochs'),
              ['analysis_epoch', 'session', 'first_receipt_utc', 'last_receipt_utc',
               'utc_records', 'inferred_utc_records', 'original_anchor_half_phase'])
        table('Receipt separations only', fallback=summary.get('gaps'))
        if summary.get('excluded'):
            table('Unavailable or excluded segments', fallback=summary['excluded'])
        else:
            report.paragraph('No segments excluded.')
        table('Overall eligible population', fallback=[summary['pooled_statistics']] if summary.get('pooled_statistics') else [])
        for path in sorted((directory / 'plots').glob('boundary_*.png')):
            figure(path.name, 'Independent boundary detail: exclusions retained; receipt labels are witnesses, not event UTC.')
        figure('distribution.png', 'Full eligible period distributions by epoch and pooled; no clipping or recalibration. Spread includes between-epoch changes.')
        figure('shared_swing_spot_distributions.png', 'All eligible spots, including unaligned epochs: period, swing, open and blocked interval distributions. Tick/tock retain source identity; common bins within each metric.')

    report.heading('Phase pattern and contributions')
    report.paragraph('Shared mechanical phase requires an independently accepted impulse anchor in each '
                     'epoch. Unaligned observations still support absolute timing and motion analyses. '
                     'Profiles and pooled phase distributions use all eligible aligned spots, including incomplete-cycle exposure; signed contributions use complete cycles. Tick/tock retain source capture identity; physical travel direction is unassigned. '
                     'Phase zero is an inferred impulse-associated pair, not a measured contact instant.')
    figure('phase.png', 'Full-period mechanical phase profile from eligible spots in accepted aligned epochs only; pooled means use actual observation counts.')
    figure('shared_swing_phase_contributions.png', 'Each bar is one real complete phase-0…14 cycle. Signed errors stack against nominal or own-epoch phase medians; black is their exact sum, without division by 15. Epoch facets share units and stop at local continuity boundaries.')
    with report.details('Phase profiles and complete distribution shapes'):
        figure('shared_swing_phase_profiles.png', 'Period, swing, open and blocked interval profiles use all eligible aligned spots, not only complete cycles. Pooled means use actual counts; recorded swing direction preserves odd-anchor tick/tock reversal.')
        figure('shared_swing_phase_distributions.png', 'Each phase uses all of its eligible aligned spots, including incomplete-cycle exposure. All observations enter bins and moments; no tail clipping. Individual epoch phase-15 distribution charts instead use equal exposure from complete cycles.')
        report.paragraph('Means, medians and spread answer different questions. Whole-population spread '
                         'retains drift and operating changes; it is not uncertainty of a mean.')
        csv_link('shared_swing_phase_statistics.csv', 'Full phase statistics and exact support')

    report.heading('Local variation and stability')
    figure('shared_swing_rolling_variation.png', 'Locally calculated 15-period means and exact (t−120 s, t] range and population SD. Signed-mean display bounds use the union of each epoch’s 1st–99th percentiles plus 10% padding; range/SD panels start at zero and extend to each epoch’s 98th-percentile union plus 10% padding. Counted black Xs mark every off-scale point at its actual time and display edge. This changes display only: all values and statistics remain retained. The rolling mean advances by one period, and the complete-cycle mean advances by 15 periods; fresh history is required after gaps. Overlapping means are correlated and local scatter retains drift.')
    report.paragraph('Allan pairs and Hadamard triples are constructed locally before pooling by actual '
                     'support counts. Contributing epochs can change with averaging time, so pooled markers '
                     'are unconnected; adjacent turns need not describe one population. Hollow markers flag '
                     'fewer than ten disjoint three-block spans. Overlapping counts are not independent '
                     'degrees of freedom, and a sampled minimum is not an optimal averaging time.')
    figure('shared_swing_stability.png', 'Complete-cycle Allan and Hadamard stability use distinct colours/shapes. Filled markers have at least ten disjoint three-block spans; open markers have fewer than ten. Pooled markers remain unconnected because contributors can change. Cadences differing by more than 0.1% stay separate; real local support is retained.')
    with report.details('Local variation support, stability and exploratory spectra/PCA'):
        figure('shared_swing_rolling_variation_full_range.png', 'Full-range companion: every retained rolling mean, two-minute range and population SD on untrimmed axes. Cadences and independent epoch origins remain separate.')
        if csv_path('shared_swing_rolling_offscale.csv').is_file():
            csv_link('shared_swing_rolling_offscale.csv', 'Every off-scale rolling point and its display bounds (CSV)')
        table('Shared stability support', 'shared_swing_stability_pooled.csv', swing.get('stability'))
        figure('shared_swing_spectra.png', 'Local physical-power Welch spectra: Hann windows, 50% overlap and linear detrending per segment. No segment crosses a gap or epoch; measured cadence and resolution remain local, without a fabricated shared frequency grid.')
        figure('shared_swing_pca.png', 'One shared covariance PCA basis uses requested aligned complete cycles in unscaled microseconds, centred by phase. Between-epoch changes remain in covariance. Local score traces stop at runs; components and signs do not identify physical mechanisms or match individual epoch PCA bases automatically.')
        report.paragraph('Spectra and PCA are exploratory and appear only when requested and supported. '
                         'Spectral peaks do not identify physical oscillators; PPS calibration can affect '
                         'short-timescale structure.')

    report.heading('Optical motion and paired response')
    figure('shared_swing_motion.png', 'Locally transformed passages: speed is effective optical path / calibrated blocked duration; semi-amplitude uses vP/(2πr) near bottom dead centre. Each passage is transformed before averaging. Absolute distributions and local timelines do not require phase alignment.')
    report.paragraph('Geometry and direction-dependent optical response limit the motion interpretation. '
                     'Impulse-overlapping passages need not represent free-swing amplitude. Shared edges '
                     'and period-dependent amplitude estimation can induce associations; no causal correction '
                     'or sensor-displacement estimate follows. Tick-minus-tock signs retain source identity.')
    figure('shared_swing_motion_pairs.png', 'Aligned adjacent-pair phase response: each pair and cycle normalization is calculated locally. Phase means use actual pair counts; differences remain source tick minus source tock, including odd anchors. No cross-gap or cross-report pairs are created.')
    with report.details('Pair distributions and requested reference checks'):
        figure('shared_swing_pair_distributions.png', 'All complete locally calculated pairs, including unaligned epochs: absolute and cycle-normalized speed and tick-minus-tock differences. Original phase ownership remains in exports.')
        figure('shared_swing_motion_pair_options.png', 'Only requested local shifted-pair, selected smooth-phase or per-cycle tail references are shown. Original support, bounds and capture ownership remain; these do not establish settling, a physical mode or direction.')
        figure('shared_swing_motion_pair_distributions.png', 'Requested aligned local whole-section phase densities retain their own bandwidths and sections. No common bandwidth or unit-power normalization across reports. Exact counts, Tukey boxes, time splits and unavailable sparse/constant densities remain in exports.')
        csv_link('shared_swing_motion_summary.csv', 'Full optical motion statistics (CSV)')

    report.heading('Environment')
    report.paragraph('Temperature + CIPM-2007 air density is preferred by interpretation, not selected '
                     'by the lowest historical error. Separate epoch/regime intercepts remove their mean '
                     'offsets. Earlier 70% of observed hours in each group train slopes, sensor centres '
                     'and response baselines; later 30% only score predictions. This is retrospective '
                     'within-group validation, not forecasting an unseen operating regime. Associations '
                     'are not causal effects; no timing correction is applied.')
    report.paragraph(POOLED_R2_METHOD)
    swing_models = models('swing_period_us')
    preferred = next((row for row in swing_models if row.get('channel') == 'temperature_density'), {})
    error, baseline = preferred.get('test_rmse'), preferred.get('test_baseline_rmse')
    if finite(error) and finite(baseline) and baseline > 0:
        delta = (error / baseline - 1) * 100
        result = f'{abs(delta):.1f}% ' + ('worse' if delta > 0 else 'better') if delta else 'the same'
        report.paragraph('Preferred-model held-out RMSE is ' + number(error) + ' µs versus ' +
                         number(baseline) + ' µs for the matched constant baseline (' + result + ').')
    else:
        report.paragraph('Preferred-model matched held-out comparison is unavailable.')
    for row in environment.get('regime_sensitivity') or []:
        if row.get('response_kind') == 'swing_period_us' and row.get('channel') == 'temperature_density' and row.get('status') != 'available':
            report.paragraph(str(row.get('regime', 'Unclassified regime')) + ': ' + number(row.get('hours')) +
                             ' eligible hours; ' + str(row.get('status')) + '. No standalone slope-sensitivity estimate is available.')
    for warning in environment.get('warnings') or []:
        report.paragraph(warning)
    figure('pooled_environment_swing_period_us_temperature_density.png', 'Preferred period model: matched hourly full-fit predictions and residuals; outlined squares show later holdout predictions. Lines stop at run, regime and missing-hour boundaries.')
    comparison(swing_models, 'µs')
    with report.details('Period environmental comparisons, coefficients and sensitivity'):
        for path in sorted((directory / 'plots').glob('pooled_environment_swing_period_us_*.png')):
            figure(path.name, 'Matched period environmental comparison: full-fit predictions and residuals, with later holdout predictions distinct; run, regime and missing-hour boundaries retained.')
        table('Period model coefficients and validation', fallback=swing_models, columns=['channel', 'status', 'slopes', 'fit_rmse', 'baseline_groups', 'train_hours', 'test_hours'])
        table('Period regime sensitivity', fallback=[row for row in environment.get('regime_sensitivity') or [] if row.get('response_kind') == 'swing_period_us'], columns=['channel', 'regime', 'hours', 'status', 'slopes'])
        report.paragraph('Environmental fits use screened matched complete-cycle populations. Intervals '
                         'or cycles crossing declared regime boundaries are excluded; unavailable UTC remains '
                         'unclassified. Approximate intervention times remain approximate and no case-door '
                         'closing time is inferred. Correlated hours have no independent-sample p-values.')

    report.heading('Calibration and supporting detail')
    report.paragraph('Capture-clock diagnostics use the clock observations retained with these pendulum '
                     'reports, not a replacement external PPS population. Capture spots, eligible frequency '
                     'intervals and screened environmental matches remain distinct.')
    with report.details('PPS capture quality, frequency diagnostics and stability'):
        report.paragraph('latency16 is modulo 65,536 cycles and cannot resolve longer aliased delays. '
                         'Raw TCB0 wrap phase and captured cap16 are separate coordinates. GPS-state counts '
                         'are capture-weighted, not elapsed-time fractions. Raw oscillator frequency assumes '
                         'stable GPS PPS; normalized offsets and previous-window residuals are diagnostics. '
                         'PPS Allan windows never bridge gaps; fewer than 20 disjoint pairs means limited support.')
        captions = {'capture_overview': 'Raw TCB0 wrap-phase overview and uncorrected latency16; observed per-phase minima are not a firmware timing model. Full tails remain exported.',
                    'cap16': 'Capture timer-phase coverage: 256 equal bins, including empty bins.',
                    'latency': 'Full pooled valid spot-latency counts on logarithmic axes.',
                    'states': 'GPS states from local retained captures; capture-weighted counts.',
                    'frequency': 'Raw, normalized and previous-window residual frequency channels retain their own local eligibility.',
                    'diagnostics': 'Diagnostic minute means retain channel and receipt-witness gaps; missing witnesses and receipt jumps over five seconds break lines.',
                    'diagnostics_elapsed': 'Captures without a receipt-UTC witness remain on separate local-elapsed axes.',
                    'allan': 'Pooled within-run PPS Allan deviation with explicit pair support; no uncertainty or independence claim.'}
        for suffix, caption in captions.items():
            figure('combined_pps_' + suffix + '.png', caption)
        for suffix, title in [('quality', 'Channel populations'), ('capture_overview_exclusions', 'Overview selection and display tails'),
                              ('gps_states', 'GPS state counts'), ('health', 'GPS health'), ('cap16_coverage', 'Timer-phase coverage'),
                              ('characteristics', 'Complete PPS statistics'), ('allan', 'PPS Allan support')]:
            table(title, 'combined_pps_' + suffix + '.csv', pps.get({'quality': 'quality', 'characteristics': 'characteristics', 'allan': 'stability'}.get(suffix, '')))
        for notice in pps.get('notices') or []:
            report.paragraph(notice)
    with report.details('Capture-clock environmental comparisons and matched support'):
        for path in sorted((directory / 'plots').glob('pooled_environment_clock_ppm_*.png')):
            figure(path.name, 'Local matched capture-clock environmental fit and residuals in ppm; later holdout predictions remain distinct. Epoch, regime and missing-hour boundaries remain separate.')
        comparison(models('clock_ppm'), 'ppm')
        table('Clock model coefficients', fallback=models('clock_ppm'), columns=['channel', 'status', 'slopes', 'fit_rmse', 'baseline_groups', 'train_hours', 'test_hours'])
        table('Clock regime sensitivity', fallback=[row for row in environment.get('regime_sensitivity') or [] if row.get('response_kind') == 'clock_ppm'], columns=['channel', 'regime', 'hours', 'status', 'slopes'])
        table('Environmental source populations', fallback=environment.get('source_counts'))
        report.link('csv/pooled_environment_summary.json', 'Full environmental support, sensor coverage and model definitions')
    remaining = [path for path in sorted((directory / 'plots').glob('*.png')) if path.name not in used]
    if remaining:
        with report.details('Additional supporting charts'):
            for path in remaining:
                figure(path.name, path.stem.replace('_', ' '))
    return dict(html='\n'.join(report.html), markdown='\n\n'.join(part.strip() for part in report.markdown))
