"""Compare fixed thermal memory with the ordinary environmental model of the pendulum period."""
from html import escape
import json

import numpy as np
import pandas as pd

from pendulum_analysis.pooled_regression import (
    THERMAL_LAG_COLUMN, THERMAL_MAX_GAP_S, THERMAL_TIME_CONSTANT_S,
    _chronological_split, _predict, _rmse, _solve,
)
from pendulum_analysis.suite.common import finite_json

from .sections import table

BASE = ('temperature_C', 'density_kg_m3')
LAG = (*BASE, THERMAL_LAG_COLUMN)
MIN_RECORDING_HOURS = 12
MIN_TRAIN_HOURS = 8
MIN_TEST_HOURS = 4
MODELS = {'baseline': 'Temperature + air density', 'thermal': 'With 2-hour thermal lag'}
FEATURES = {'baseline': BASE, 'thermal': LAG}


def _hours(rows):
    return len(rows[['baseline_group', 'hour']].drop_duplicates())


def _fit_pair(hours):
    """Fit both equations on identical support and keep later observations out."""
    supported = hours.groupby('baseline_group').hour.transform('nunique').ge(4)
    hours = hours.loc[supported].copy()
    info = dict(hours=_hours(hours), train_hours=0, test_hours=0)
    if info['hours'] < MIN_RECORDING_HOURS:
        return pd.DataFrame(), dict(info, status='insufficient matched hourly coverage')
    train, test = _chronological_split(hours)
    info.update(train_hours=_hours(train), test_hours=_hours(test))
    comparisons = [(hours, hours, 'full_fit')]
    if info['train_hours'] >= MIN_TRAIN_HOURS and info['test_hours'] >= MIN_TEST_HOURS:
        comparisons.append((train, test, 'later_hours'))
    results, predictions = {}, []
    for training, observed, name in comparisons:
        fits = {key: _solve(training, list(features)) for key, features in FEATURES.items()}
        status = next((f['status'] for f in fits.values() if f['status'] != 'available'), None)
        if status:
            results[name] = dict(status=status)
            continue
        rows = observed.assign(population=name)
        scores = {}
        for key, fit in fits.items():
            features = FEATURES[key]
            fitted, constant = _predict(observed, list(features), fit)
            residual = rows['response'] - fitted
            rows[key + '_fitted_us'] = fitted
            rows[key + '_residual_us'] = residual
            error, baseline = (_rmse(values, rows.samples)
                               for values in (residual, rows['response'] - constant))
            scores[key] = dict(rmse_us=error, condition=fit['condition'],
                               within_r_squared=1-(error/baseline)**2 if baseline and name == 'full_fit' else None,
                               slopes=dict(zip(features, fit['beta'].tolist())),
                               group_centres={group: dict(predictor_means=dict(zip(features, x.tolist())),
                                                          response_mean_us=y)
                                              for group, (x, y) in fit['centres'].items()})
        predictions.append(rows)
        results[name] = dict(status='available', models=scores)
    results.setdefault('later_hours', dict(status='insufficient earlier or later hours'))
    return (pd.concat(predictions, ignore_index=True) if predictions else pd.DataFrame(),
            dict(info, status=results['full_fit']['status'], **results))


def _lag_one(rows):
    """Describe adjacent residual persistence without joining gaps or settings."""
    pairs = []
    for _, group in rows.groupby(['baseline_group', 'run'], sort=False):
        group = group.sort_values('hour')
        residual = group.thermal_residual_us
        previous = residual.shift().where(group.hour.diff().eq(1))
        pairs.append(pd.DataFrame(dict(current=residual, previous=previous)).dropna())
    paired = pd.concat(pairs, ignore_index=True) if pairs else pd.DataFrame()
    if len(paired) < 8 or not (paired.nunique() > 1).all():
        return None
    return dict(pairs=len(paired), correlation=float(paired.current.corr(paired.previous)))


def _residual_chart(rows, target, title):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.dates as dates
    from matplotlib import pyplot as plt

    populations = [('full_fit', 'All supported hours · descriptive fit'),
                   ('later_hours', 'Later hours · predictions from earlier hours')]
    populations = [(p, text) for p, text in populations if rows.population.eq(p).any()]
    fig, axes = plt.subplots(len(populations), 1, figsize=(10, 2.15 + 2.0*len(populations)),
                            sharex=True, sharey=True, squeeze=False, layout='constrained')
    fig.suptitle(title, x=.08, ha='left', fontsize=14)
    use_utc = np.isfinite(rows.receipt_utc).all()
    for ax, (population, subtitle) in zip(axes[:, 0], populations):
        labelled = False
        for _, run in rows.loc[rows.population.eq(population)].groupby(['baseline_group', 'run'], sort=False):
            run = run.sort_values('hour')
            for _, line in run.groupby(run.hour.diff().ne(1).cumsum(), sort=False):
                x = pd.to_datetime(line.receipt_utc, unit='s', utc=True) if use_utc else line.hour
                for variant, colour in [('baseline', '#647d90'), ('thermal', '#087e78')]:
                    ax.plot(x, line[variant + '_residual_us'], '.-', ms=3, lw=.85, color=colour,
                            label=MODELS[variant] if not labelled else None)
                labelled = True
        ax.axhline(0, color='#8b9ba3', linewidth=.7)
        ax.set_title(subtitle, loc='left', fontsize=10)
        ax.set_ylabel('Period residual (µs)')
        ax.spines[['top', 'right']].set_visible(False)
        ax.grid(axis='y', alpha=.18)
    axes[0, 0].legend(loc='best', frameon=False, fontsize=8)
    if use_utc:
        locator = dates.AutoDateLocator(minticks=4, maxticks=8)
        axes[-1, 0].xaxis.set_major_locator(locator)
        axes[-1, 0].xaxis.set_major_formatter(dates.ConciseDateFormatter(locator, tz='UTC'))
    axes[-1, 0].set_xlabel('Source receipt time (GMT)' if use_utc else 'Local elapsed hour')
    fig.savefig(target, dpi=135)
    plt.close(fig)


class ThermalComparison:
    """Fit the pooled cohort once, then calculate separate recording slopes."""

    def __init__(self, audit, parts):
        clean = audit.get('operator_context', {}).get('clean_period_start_utc')
        self.clean_start_utc = pd.Timestamp(clean).timestamp() if clean else None
        settings = {p['id']: p['settings'] for p in parts}
        self.carry_in, self.spans = set(), {}
        for panel in audit.get('panels', []):
            ident = panel['id']
            if ident not in settings:
                continue
            coverage = panel.get('coverage', {}).get('CSW', {})
            first, last = [coverage.get(f'{edge}_receipt_utc') for edge in ('first', 'last')]
            if first is None or last is None:
                continue
            start, stop = pd.Timestamp(first).timestamp(), pd.Timestamp(last).timestamp()
            self.spans[ident] = (stop-start) / 3600
            if (self.clean_start_utc is not None and coverage.get('first_sequence', 1) > 1
                    and 0 <= start-self.clean_start_utc <= 2*settings[ident].get('swing_period_s', 2)):
                self.carry_in.add(ident)
        self.pooled_predictions = pd.DataFrame()
        self.pooled_fit = {}

    def _support(self, recording):
        if self.spans.get(recording, 0) < MIN_RECORDING_HOURS:
            return 'Less than 12 hours of recording coverage'
        return 'Recording already in progress at the clean-period start' if recording in self.carry_in else ''

    def render(self, hourly, mapping, out, relative, scope, timing_reference):
        pooled = scope == 'all'
        recording_ids = {group: recording for recording, group in mapping.items()}
        support = {recording: self._support(recording) for recording in mapping}
        columns = ['response', 'samples', *LAG]
        hours = hourly.iloc[:0]
        if THERMAL_LAG_COLUMN in hourly:
            hours = hourly.loc[hourly.channel.eq('temperature_density') & hourly.eligible
                               & np.isfinite(hourly[columns]).all(axis=1) & hourly.samples.gt(0)].copy()
            hours['recording'] = hours.analysis_epoch.str.split(':', n=1).str[0].map(recording_ids)
            allowed = [recording for recording, reason in support.items()
                       if not reason or (not pooled and recording in self.carry_in)]
            hours = hours.loc[hours.recording.isin(allowed)]
        predictions, primary = _fit_pair(hours)
        basis = 'pooled cohort' if pooled else 'independent recording'
        if pooled:
            self.pooled_predictions = predictions
            self.pooled_fit = primary
        elif predictions.empty and not self.pooled_predictions.empty:
            predictions = self.pooled_predictions.loc[self.pooled_predictions.recording.eq(scope)].copy()
            if not predictions.empty:
                basis = 'pooled coefficients for this recording'
        if THERMAL_LAG_COLUMN not in hourly:
            primary['status'] = 'no matched cycle-level temperature history'
        audit = dict(timing_reference=timing_reference, scope=scope, comparison_basis=basis,
                     time_constant_seconds=THERMAL_TIME_CONSTANT_S, reset_gap_seconds=THERMAL_MAX_GAP_S,
                     clean_start_utc=self.clean_start_utc, recording_support=support,
                     minimum_matched_hours=MIN_RECORDING_HOURS, minimum_training_hours=MIN_TRAIN_HOURS,
                     minimum_test_hours=MIN_TEST_HOURS, fit=primary)
        info = ('<h4>2-hour thermal lag and remaining period variation</h4>'
                '<p>Both models use the same complete-cycle hourly data, weighted by cycle count. '
                'The added term is smoothed air temperature minus current air temperature. '
                'The state uses a fixed two-hour time constant. It restarts at diagnostic segment or rating-setting '
                'changes and carries through missing matched cycles only for gaps of at most 15 minutes.</p>')
        if any(support.values()):
            explanations = [f'{recording.replace("part-", "Recording ")} · {reason}'
                            for recording, reason in support.items() if reason]
            label = 'Outside the pooled thermal comparison' if pooled else 'Pooled cohort status'
            info += f'<p>{label}.</p><ul>' + ''.join(f'<li>{escape(text)}</li>' for text in explanations) + '</ul>'
        if primary['status'] == 'available':
            full, later = (primary[name] for name in ('full_fit', 'later_hours'))
            row = []
            for key, label in MODELS.items():
                model = full['models'][key]
                later_rmse = (f"{later['models'][key]['rmse_us']:.3f}" if later['status'] == 'available'
                              else 'Unavailable')
                r_squared = model['within_r_squared']
                row.append([label, f"{model['rmse_us']:.3f}",
                            f"{r_squared:.1%}" if r_squared is not None else 'Unavailable', later_rmse])
            info += table(['Model', 'Full-fit RMSE (µs)', 'Within-group variation explained',
                           'Later-hour RMSE (µs)'], row)
            info += f'<p>{primary["hours"]} matched hourly bins.'
            if later['status'] == 'available':
                info += f' The chronological check fitted {primary["train_hours"]} earlier hours and scored {primary["test_hours"]} later hours.'
            else:
                info += f' Later-hour check unavailable ({escape(later["status"])}).'
            info += '</p>'
        else:
            info += f'<p>Thermal comparison fit unavailable ({escape(primary["status"])}).</p>'
        if not predictions.empty:
            if basis == 'pooled coefficients for this recording':
                info += '<p>The curves use the pooled slopes and this recording’s group baselines.</p>'
                groups = set(predictions.baseline_group)
                audit['applied_pooled_equations'] = {
                    population: {
                        key: dict(slopes=model['slopes'], group_centres={
                            g: centre for g, centre in model['group_centres'].items() if g in groups
                        })
                        for key, model in self.pooled_fit[population]['models'].items()
                    }
                    for population in predictions.population.unique()
                }
            predictions['timing_reference'] = timing_reference
            image = relative / 'selected_thermal_residuals.png'
            results = relative / 'selected_thermal_residuals.csv'
            _residual_chart(predictions, out / image, f'Remaining full-period variation · {basis}')
            predictions.to_csv(out / results, index=False)
            audit['lag_one'] = _lag_one(predictions.loc[predictions.population.eq('full_fit')])
            info += (f'<figure><img loading="lazy" src="{image.as_posix()}" '
                     'alt="Hourly period residuals with and without the two-hour thermal lag">'
                     '<figcaption>Residual is observed minus predicted period. Traces stop at setting, run and missing-hour boundaries. '
                     f'<a href="{results.as_posix()}">Residual values (CSV)</a>.</figcaption></figure>')
            if audit['lag_one'] is not None:
                lag_one = audit['lag_one']
                info += (f'<p>After the thermal term, adjacent observed hours have residual correlation '
                         f'<strong>{lag_one["correlation"]:+.2f}</strong> across {lag_one["pairs"]} pairs within runs.</p>')
        details = relative / 'selected_thermal_models.json'
        (out / details).write_text(json.dumps(finite_json(audit), indent=2, allow_nan=False) + '\n')
        return info + f'<p><a href="{details.as_posix()}">Thermal fit support and coefficients (JSON)</a></p>'
