"""Descriptive fit quality from retained, exactly matched fit populations."""
import math

import numpy as np
import pandas as pd


POOLED_R2_METHOD = ('Sample-weighted within-epoch/regime R² = 1 − weighted residual sum of squares / '
                    'weighted sum of squared deviations from each fitted group mean. '
                    'Between-group offsets contribute no explained variance; constant response gives unavailable R².')
LOCAL_R2_METHOD = ('Full-fit R² uses equally weighted matched hourly observations within each epoch: '
                   '1 − residual sum of squares / squared deviations from their mean. '
                   'Constant response gives unavailable R². Full-fit quality is separate from chronological holdout performance.')


def finite(value):
    return isinstance(value, (int, float, np.number)) and math.isfinite(value)


def metric(value):
    """Render absent diagnostics explicitly while retaining numeric precision."""
    return value if finite(value) else 'Unavailable'


def r_squared(observed, fitted, weights=None, groups=None):
    """Evaluate exact supplied rows; never drop invalid rows or infer weights."""
    y, prediction = np.asarray(observed, float), np.asarray(fitted, float)
    w = np.ones(len(y)) if weights is None else np.asarray(weights, float)
    if y.ndim != 1 or y.shape != prediction.shape or y.shape != w.shape or not len(y):
        return None
    if not np.isfinite(np.column_stack([y, prediction, w])).all() or (w <= 0).any():
        return None
    group = np.zeros(len(y), int) if groups is None else np.asarray(groups)
    if len(group) != len(y) or pd.isna(group).any():
        return None
    total = 0.
    for identity in pd.unique(group):
        selected = group == identity
        centre = np.average(y[selected], weights=w[selected])
        total += float(np.sum(w[selected] * (y[selected] - centre)**2))
    return float(1 - np.sum(w*(y-prediction)**2)/total) if total > 0 else None


def pooled_quality(row, predictions=None):
    """Add within-group R² without refitting; old products retain both RMSEs."""
    result = dict(row)
    value = row.get('fit_r_squared')
    if not finite(value):
        error, baseline = row.get('fit_rmse'), row.get('baseline_rmse')
        value = 1 - (error / baseline)**2 if finite(error) and finite(baseline) and baseline > 0 else None
        if value is None and predictions is not None and not predictions.empty:
            required = {'response_kind', 'channel', 'population', 'observed', 'fitted', 'samples', 'baseline_group'}
            if required.issubset(predictions):
                data = predictions.loc[predictions.response_kind.eq(row.get('response_kind')) &
                                       predictions.channel.eq(row.get('channel')) & predictions.population.eq('full_fit')]
                value = r_squared(data.observed, data.fitted, data.samples, data.baseline_group)
    result['fit_r_squared'] = value if finite(value) else None
    result['fit_r_squared_method'] = 'sample-weighted within epoch/regime groups'
    return result


def local_quality(models, predictions):
    """Retain existing local hourly R², with exact saved-prediction fallback."""
    result = models.copy()
    if 'r_squared' not in result:
        result['r_squared'] = np.nan
    if not {'epoch', 'channel', 'observed', 'fitted'}.issubset(predictions):
        return result
    for index, row in result.iterrows():
        if not finite(row.r_squared):
            data = predictions.loc[predictions.epoch.eq(row.epoch) & predictions.channel.eq(row.channel)]
            value = r_squared(data.observed, data.fitted)
            result.loc[index, 'r_squared'] = value if value is not None else np.nan
    return result


def quality_caption(row, unit):
    """Explicit full-fit and holdout quality immediately beside a pooled chart."""
    def show(value):
        return f'{value:.4g}' if finite(value) else 'unavailable'
    def count(value):
        return str(int(value)) if finite(value) and value == int(value) else show(value)
    row = pooled_quality(row)
    return ('Fit quality: ' + count(row.get('hours')) + ' hours, ' + count(row.get('samples')) +
            ' matched samples; full-fit weighted RMSE ' + show(row.get('fit_rmse')) + ' ' + unit +
            '; within-group R² ' + show(row.get('fit_r_squared')) +
            '; later holdout RMSE ' + show(row.get('test_rmse')) + ' vs matched constant ' +
            show(row.get('test_baseline_rmse')) + ' ' + unit + '.')
