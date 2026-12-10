"""Matched, regime-aware descriptive environmental associations across reports.

UTC here is host receipt UTC. User-declared regimes partition observations, never
repair chronology, establish causality, or change capture-validity decisions.
"""
from pathlib import Path
from types import SimpleNamespace
from html import escape
import json

import numpy as np
import pandas as pd
from .environment_fit_quality import pooled_quality

from .suite.common import ENV, environmental_validity, mechanical_cycles, finite_json
from .air_density import density_array
from .environment_presentation import (PREFERRED_ENVIRONMENT_MODEL, PREFERRED_ENVIRONMENT_LABEL,
    ENVIRONMENT_PREFERENCE, preferred_first, preferred_frame_first, preference_metadata)

SCHEMA = 'pendulum-analysis-regimes.v1'
MIN_HOURS = 24
MIN_TRAIN_HOURS = 24
MIN_TEST_HOURS = 12
MAX_CONDITION = 30.0
THERMAL_LAG_COLUMN = 'thermal_lag_C'
THERMAL_TIME_CONSTANT_S = 7200
THERMAL_MAX_GAP_S = 900
HOUR_COLUMNS = ['response_kind', 'analysis_epoch', 'regime', 'baseline_group', 'run',
                'hour', 'time_s', 'receipt_utc', 'start_s', 'end_s', 'channel',
                'samples', 'source_records', 'coverage_s', 'response', 'eligible', *ENV,
                'density_kg_m3']


def load_regimes(value):
    """Validate explicit, timezone-aware, disjoint UTC ranges; ends are exclusive."""
    if value is None:
        return dict(schema=SCHEMA, regimes=[])
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text())
    if not isinstance(value, dict) or value.get('schema') != SCHEMA:
        raise ValueError(f'Regimes require schema {SCHEMA}')
    unknown = set(value) - {'schema', 'regimes'}
    if unknown:
        raise ValueError('Unknown regime document fields: '+', '.join(sorted(map(str, unknown))))
    if not isinstance(value.get('regimes'), list):
        raise ValueError('Regimes must be a list')
    result, identifiers = [], set()
    for row in value['regimes']:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'].strip():
            raise ValueError('Each regime requires a nonempty string id')
        unknown = set(row) - {'id', 'label', 'start_utc', 'end_utc'}
        if unknown:
            raise ValueError('Unknown regime fields: '+', '.join(sorted(map(str, unknown))))
        identity = row['id']
        if identity in identifiers or identity == 'unclassified':
            raise ValueError('Regime ids must be unique and cannot be unclassified')
        identifiers.add(identity)
        times = {}
        for key in ('start_utc', 'end_utc'):
            raw = row.get(key)
            if raw is None and key == 'end_utc':
                times[key] = None
                continue
            if not isinstance(raw, str):
                raise ValueError(f'Regime {identity}: {key} must be timezone-aware ISO time')
            try:
                stamp = pd.Timestamp(raw)
            except (ValueError, TypeError) as exc:
                raise ValueError(f'Regime {identity}: invalid {key}') from exc
            if pd.isna(stamp) or stamp.tzinfo is None:
                raise ValueError(f'Regime {identity}: {key} must be timezone-aware')
            times[key] = stamp.tz_convert('UTC').isoformat()
        if times['end_utc'] is not None and pd.Timestamp(times['end_utc']) <= pd.Timestamp(times['start_utc']):
            raise ValueError('Regime end must be after its start')
        if 'label' in row and not isinstance(row['label'], str):
            raise ValueError('Regime label must be a string')
        result.append(dict(id=identity, label=row.get('label', identity), **times))
    result.sort(key=lambda row: pd.Timestamp(row['start_utc']))
    for left, right in zip(result, result[1:]):
        if left['end_utc'] is None or pd.Timestamp(left['end_utc']) > pd.Timestamp(right['start_utc']):
            raise ValueError('Explicit regimes must not overlap')
    return dict(schema=SCHEMA, regimes=result)


def assign_regimes(frame, regimes):
    """Assign receipt witnesses, keeping missing/uncovered times unclassified."""
    times = pd.to_numeric(frame.get('receipt_utc', pd.Series(np.nan, index=frame.index)), errors='coerce')
    labels = pd.Series('unclassified', index=frame.index, dtype=object)
    for row in regimes['regimes']:
        mask = times.ge(pd.Timestamp(row['start_utc']).timestamp())
        if row['end_utc'] is not None:
            mask &= times.lt(pd.Timestamp(row['end_utc']).timestamp())
        labels.loc[mask] = row['id']
    return labels


def _crosses_boundary(start, end, regimes):
    crossed = np.zeros(len(start), dtype=bool)
    for row in regimes['regimes']:
        for key in ('start_utc', 'end_utc'):
            if row[key] is not None:
                boundary = pd.Timestamp(row[key]).timestamp()
                crossed |= (start < boundary) & (end >= boundary)
    return crossed


def _prepare(frame, settings, regimes):
    f = frame.copy().reset_index(drop=True)
    cfg = SimpleNamespace(nominal_hz=settings.get('nominal_hz', 16_000_000.),
                          stale_seconds=settings.get('stale_seconds', 3600),
                          phase_origin=settings.get('phase_origin', 0))
    f['epoch'] = pd.factorize(f.analysis_epoch, sort=False)[0]
    masks, _, coverage = environmental_validity(f, f, cfg)
    for channel, mask in masks.items():
        f[channel] = f[channel].where(mask)
    f['regime'] = assign_regimes(f, regimes)
    f['time_s'] = f.elapsed_cycles / cfg.nominal_hz
    if 'receipt_utc' not in f:
        f['receipt_utc'] = np.nan
    return f, cfg, coverage


def _pps_samples(frame, settings, regimes):
    f, _, coverage = _prepare(frame, settings, regimes)
    nominal = settings['nominal_hz']
    offset = 'frequency_offset_cycles' if 'frequency_offset_cycles' in f else 'offset_cycles'
    f['response'] = f[offset] * 1e6 / nominal
    valid = f.frequency_valid.fillna(False).astype(bool) & np.isfinite(f.response)
    sequence = f.get('sequence_extended', f.seq)
    consecutive = (f.analysis_epoch.eq(f.analysis_epoch.shift()) & sequence.diff().eq(1)
                   & f.source_row.diff().eq(1))
    # A valid PPS interval owns both bounding records. Explicit receipt boundaries
    # crossed by that interval are excluded rather than assigned to either side.
    crossed = _crosses_boundary(f.receipt_utc.shift().to_numpy(), f.receipt_utc.to_numpy(), regimes)
    valid &= consecutive & f.regime.eq(f.regime.shift()) & ~crossed
    f['run'] = (~valid | ~valid.shift(fill_value=False) | ~consecutive).cumsum()
    f['samples'] = 1
    f['source_records'] = 1
    f['coverage_s'] = 1.0
    f['start_s'] = f.time_s - 1.
    f['end_s'] = f.time_s
    f['response_kind'] = 'clock_ppm'
    source = dict(records=len(f), valid_intervals=int(frame.frequency_valid.sum()),
        matched_interval_candidates=int(valid.sum()), regime_crossing_intervals=int((crossed & frame.frequency_valid.to_numpy(bool)).sum()))
    if not any(channel in f for channel in ENV):
        source['unavailable_reason'] = 'No environmental sensors'
    return f.loc[valid].copy(), coverage, source


def _swing_samples(frame, settings, regimes):
    f, cfg, coverage = _prepare(frame, settings, regimes)
    source = dict(records=len(f), valid_intervals=int(f.calibrated_valid.sum()), matched_complete_cycles=0,
                  regime_crossing_or_missing_ownership_cycles=0)
    required = {'sequence_extended', 'source_row', 'phase15', 'full_pps_s'}
    if not required.issubset(f) or not any(channel in f for channel in ENV):
        source['unavailable_reason'] = ('No environmental sensors' if not any(channel in f for channel in ENV)
                                        else 'Full mechanical cycle ownership columns unavailable')
        return pd.DataFrame(), coverage, source
    period = settings.get('swing_period_s', 2.)
    f['cycle'] = mechanical_cycles(f, cfg)
    f['valid_response'] = f.calibrated_valid.fillna(False).astype(bool) & np.isfinite(f.full_pps_s)
    consecutive = (f.analysis_epoch.eq(f.analysis_epoch.shift()) & f.sequence_extended.diff().eq(1)
                   & f.source_row.diff().eq(1))
    f['run'] = (~f.valid_response | ~f.valid_response.shift(fill_value=False) | ~consecutive).cumsum()
    # Resolve each reconstructed half through the globally unique source epoch.
    # Vectorized ownership lookup avoids rescanning the full capture per cycle.
    lookup = f.set_index(['analysis_epoch', 'source_row'])
    if not lookup.index.is_unique:
        source['unavailable_reason'] = 'Ambiguous duplicate source ownership'
        return pd.DataFrame(), coverage, source
    witness_times = [f.receipt_utc.to_numpy(float)]
    owners_valid = np.ones(len(f), bool)
    for side in ('tick_source_row', 'tock_source_row'):
        if side in f:
            keys = pd.MultiIndex.from_arrays([f.analysis_epoch, f[side]], names=lookup.index.names)
            owners_valid &= keys.isin(lookup.index)
            witness_times.append(lookup.receipt_utc.reindex(keys).to_numpy(float))
            owner_regime = lookup.regime.reindex(keys).to_numpy()
            owners_valid &= owner_regime == f.regime.to_numpy()
    witness_times = np.column_stack(witness_times)
    f['witness_min'] = pd.DataFrame(witness_times).min(axis=1).to_numpy()
    f['witness_max'] = pd.DataFrame(witness_times).max(axis=1).to_numpy()
    f['all_utc'] = np.isfinite(witness_times).all(axis=1)
    # Missing receipt UTC can remain unclassified; a partially mapped classified
    # cycle cannot prove that all contributing records share its regime.
    owners_valid &= f.all_utc | f.regime.eq('unclassified').to_numpy()
    f['owners_valid'] = owners_valid
    f['response'] = (f.full_pps_s-period)*1e6
    good_phase = f.phase15.ge(0) & np.isfinite(f.cycle) & np.isfinite(f.sequence_extended)
    grouped = f.loc[good_phase].groupby(['analysis_epoch', 'cycle'], sort=False)
    aggregates = dict(records=('source_row','size'), eligible=('valid_response','sum'),
        phases=('phase15','nunique'), first_sequence=('sequence_extended','min'),
        last_sequence=('sequence_extended','max'), first_source=('source_row','min'), last_source=('source_row','max'),
        run_count=('run','nunique'), run=('run','first'), regime_count=('regime','nunique'), regime=('regime','first'),
        start_s=('time_s','min'), last_start_s=('time_s','max'), response=('response','mean'),
        witness_min=('witness_min','min'), witness_max=('witness_max','max'),
        ownership=('owners_valid','all'), all_utc=('all_utc','all'))
    for channel in ENV:
        if channel in f:
            aggregates[channel] = (channel,'mean')
            aggregates[channel+'_count'] = (channel,'count')
    if all(channel in f for channel in ENV):
        f['density_kg_m3'] = density_array(f.temperature_C, f.humidity_pct, f.pressure_hPa)
        # Compute density at matched raw readings before cycle aggregation.
        grouped = f.loc[good_phase].groupby(['analysis_epoch','cycle'],sort=False)
        aggregates['density_kg_m3'] = ('density_kg_m3','mean')
        aggregates['density_kg_m3_count'] = ('density_kg_m3','count')
    blocks = grouped.agg(**aggregates).reset_index()
    complete = (blocks.records.eq(15) & blocks.eligible.eq(15) & blocks.phases.eq(15)
                & (blocks.last_sequence-blocks.first_sequence).eq(14)
                & (blocks.last_source-blocks.first_source).eq(14) & blocks.run_count.eq(1))
    crossing = _crosses_boundary(blocks.witness_min.to_numpy(), blocks.witness_max.to_numpy(), regimes)
    regime_valid = blocks.regime_count.eq(1) & blocks.ownership & ~crossing
    source['regime_crossing_or_missing_ownership_cycles'] = int((complete & ~regime_valid).sum())
    blocks = blocks.loc[complete & regime_valid].copy()
    for channel in (*ENV, 'density_kg_m3'):
        if channel in blocks:
            blocks[channel] = blocks[channel].where(blocks[channel+'_count'].eq(15))
    blocks['time_s'] = (blocks.start_s+blocks.last_start_s+period)/2
    blocks['end_s'] = blocks.last_start_s+period
    blocks['receipt_utc'] = ((blocks.witness_min+blocks.witness_max)/2).where(blocks.all_utc)
    blocks['response_kind'] = 'swing_period_us'
    blocks['samples'] = 1
    blocks['source_records'] = 15
    blocks['coverage_s'] = 15*period
    source['matched_complete_cycles'] = len(blocks)
    return blocks, coverage, source


def _thermal_lag(samples, start_utc):
    """Calculate smoothed minus current air temperature using only past cycles."""
    matched = np.isfinite(samples[['temperature_C', 'density_kg_m3', 'response']]).all(axis=1)
    if start_utc is not None:
        matched &= samples.witness_min.ge(start_utc) & samples.receipt_utc.notna()
    ordered = samples.loc[matched].sort_values(['analysis_epoch', 'time_s'], kind='stable')
    delta = ordered.time_s.diff()
    resets = (ordered.analysis_epoch.ne(ordered.analysis_epoch.shift())
              | ordered.regime.ne(ordered.regime.shift()) | delta.gt(THERMAL_MAX_GAP_S)
              | delta.le(0))
    decay = np.exp(-delta.where(~resets, 0).to_numpy() / THERMAL_TIME_CONSTANT_S)
    temperature = ordered.temperature_C.to_numpy(dtype=float)
    state = temperature.copy()
    for i in range(1, len(state)):
        if not resets.iat[i]:
            state[i] = temperature[i-1] + decay[i] * (state[i-1] - temperature[i-1])
    return pd.Series(state - temperature, index=ordered.index).reindex(samples.index)


def _aggregate(samples, settings, *, include_thermal_lag=False, thermal_start_utc=None):
    if samples.empty:
        return pd.DataFrame(columns=HOUR_COLUMNS)
    samples = samples.copy()
    # Local elapsed bins preserve the original hardware timeline. Receipt UTC is
    # a display/partition witness, never a replacement sampling clock.
    samples['hour'] = np.floor(samples.time_s/3600).astype(np.int64)
    samples['baseline_group'] = samples.analysis_epoch + ' / ' + samples.regime
    channels = [channel for channel in ENV if channel in samples]
    specifications = [(channel, [channel]) for channel in channels]
    if len(channels) > 1:
        specifications.append(('joint_sensors', channels))
    if all(channel in samples for channel in ENV):
        if 'density_kg_m3' not in samples:
            samples['density_kg_m3'] = density_array(samples.temperature_C, samples.humidity_pct, samples.pressure_hPa)
        specifications.extend([('density_kg_m3', ['density_kg_m3']),
                               ('temperature_density', ['temperature_C', 'density_kg_m3'])])
        if include_thermal_lag and samples.response_kind.iloc[0] == 'swing_period_us':
            samples[THERMAL_LAG_COLUMN] = _thermal_lag(samples, thermal_start_utc)
    tables = []
    for label, features in specifications:
        # Density and joint models require the exact same valid raw population.
        population = samples.loc[np.isfinite(samples[features + ['response']]).all(axis=1)].copy()
        if population.empty:
            continue
        keys = ['response_kind', 'analysis_epoch', 'regime', 'baseline_group', 'run', 'hour']
        aggregations = dict(response=('response', 'mean'), samples=('samples', 'sum'),
            source_records=('source_records', 'sum'), coverage_s=('coverage_s', 'sum'),
            time_s=('time_s', 'mean'), receipt_utc=('receipt_utc', 'mean'),
            start_s=('start_s', 'min'), end_s=('end_s', 'max'))
        aggregations.update({feature: (feature, 'mean') for feature in features})
        if label == 'temperature_density' and THERMAL_LAG_COLUMN in population:
            aggregations[THERMAL_LAG_COLUMN] = (THERMAL_LAG_COLUMN, 'mean')
            aggregations['_lag_cycles'] = (THERMAL_LAG_COLUMN, 'count')
        hourly = population.groupby(keys, sort=False).agg(**aggregations).reset_index()
        if '_lag_cycles' in hourly:
            hourly[THERMAL_LAG_COLUMN] = hourly[THERMAL_LAG_COLUMN].where(
                hourly.pop('_lag_cycles').eq(hourly.samples))
        hourly['channel'] = label
        threshold = 1800. if label and population.response_kind.iloc[0] == 'swing_period_us' else settings.get(
            'min_hour_samples', settings.get('min_hourly_samples', 1800))
        hourly['eligible'] = hourly.coverage_s.ge(threshold)
        tables.append(hourly)
    return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame(columns=HOUR_COLUMNS)


def build_hourly(parts, regimes, *, include_thermal_lag=False, thermal_start_utc=None):
    """Rebuild matched populations from intervals; never reuse old hourly means."""
    tables, counts, sensors = [], [], []
    for part in parts:
        inputs = [(part['frame'], part['package'])]
        if part['package'] == 'swing' and part.get('clock_frame') is not None:
            inputs.append((part['clock_frame'], 'pps'))
        for frame, package in inputs:
            samples, coverage, source = (_swing_samples if package == 'swing' else _pps_samples)(
                frame, part['settings'], regimes)
            hourly = _aggregate(samples, part['settings'], include_thermal_lag=include_thermal_lag,
                                thermal_start_utc=thermal_start_utc)
            if not hourly.empty:
                tables.append(hourly)
            counts.append(dict(report=part['id'], response_kind='swing_period_us' if package == 'swing' else 'clock_ppm', **source))
            sensors.extend(dict(report=part['id'], response_kind=counts[-1]['response_kind'], **row)
                           for row in coverage.to_dict('records'))
    return (pd.concat(tables, ignore_index=True) if tables else pd.DataFrame(columns=HOUR_COLUMNS), counts, sensors)


def _features(channel, data):
    if channel == 'joint_sensors':
        return [column for column in ENV if column in data and data[column].notna().any()]
    if channel == 'temperature_density':
        return ['temperature_C', 'density_kg_m3']
    return [channel]


def _solve(data, features):
    centres, xs, ys, ws = {}, [], [], []
    for identity, group in data.groupby('baseline_group', sort=False):
        weights = group.samples.to_numpy(float)
        x, y = group[features].to_numpy(float), group.response.to_numpy(float)
        x0, y0 = np.average(x, axis=0, weights=weights), float(np.average(y, weights=weights))
        centres[identity] = (x0, y0)
        xs.append(x-x0); ys.append(y-y0); ws.append(weights)
    if not xs:
        return None
    x, y, w = np.concatenate(xs), np.concatenate(ys), np.concatenate(ws)
    scale = np.sqrt(np.average(x*x, axis=0, weights=w))
    if (scale <= 1e-12).any():
        return dict(status='constant within-group sensor readings', rank=0, condition=None)
    design = x/scale * np.sqrt(w[:, None])
    beta, _, rank, singular = np.linalg.lstsq(design, y*np.sqrt(w), rcond=1e-10)
    condition = float(singular[0]/singular[-1]) if rank == len(features) and singular[-1] > 0 else np.inf
    if rank != len(features) or condition > MAX_CONDITION:
        return dict(status='predictors not separable; slopes withheld', rank=int(rank), condition=condition)
    beta = beta/scale
    return dict(status='available', rank=int(rank), condition=condition, beta=beta, centres=centres)


def _predict(data, features, fitted):
    prediction, baseline = pd.Series(index=data.index, dtype=float), pd.Series(index=data.index, dtype=float)
    for identity, group in data.groupby('baseline_group', sort=False):
        x0, y0 = fitted['centres'][identity]
        prediction.loc[group.index] = y0 + (group[features].to_numpy(float)-x0) @ fitted['beta']
        baseline.loc[group.index] = y0
    return prediction, baseline


def _rmse(residual, weights):
    return float(np.sqrt(np.average(np.square(residual), weights=weights)))


def _chronological_split(data):
    """Split each group's distinct observed hours, retaining run fragments."""
    training, testing = [], []
    for _, group in data.groupby('baseline_group', sort=False):
        ordered = sorted(group.hour.unique())
        split = int(len(ordered)*.7)
        if split >= 4 and len(ordered)-split >= 2:
            training.append(group.loc[group.hour.isin(ordered[:split])])
            testing.append(group.loc[group.hour.isin(ordered[split:])])
    return (pd.concat(training), pd.concat(testing)) if training else (data.iloc[:0], data.iloc[:0])


def fit_models(hourly, min_hours=MIN_HOURS):
    """Shared slopes after weighted group centering, with earlier/later holdouts.

    Every baseline group needs four distinct observed hours. A training split
    needs four hours per group and 24 overall; tests need two per group and 12
    overall. Multiple runs in one hour never inflate the hour thresholds.
    """
    models, sensitivity, predictions = [], [], []
    for (response, channel), population in hourly.groupby(['response_kind', 'channel'], sort=False):
        features = _features(channel, population)
        population = population.copy()
        # Empty products or CSV concatenation can promote numeric columns to
        # object. Normalize before finite checks and retain malformed values as
        # missing observations rather than letting object arrays reach NumPy.
        numeric = [*features, 'response', 'samples', 'source_records', 'hour',
                   'time_s', 'receipt_utc', 'start_s', 'end_s', 'coverage_s']
        for column in dict.fromkeys(numeric):
            if column in population:
                population[column] = pd.to_numeric(population[column], errors='coerce')
        finite = np.isfinite(population[features+['response', 'samples']].to_numpy(dtype=float)).all(axis=1)
        data = population.loc[population.eligible.eq(True) & population.samples.gt(0) & finite].copy()
        support = data.groupby('baseline_group').hour.nunique()
        supported = support.index[support.ge(4)]
        data = data.loc[data.baseline_group.isin(supported)]
        hours = int(len(data[['baseline_group', 'hour']].drop_duplicates()))
        row = dict(response_kind=response, channel=channel, features=features, hours=hours,
            hourly_rows=len(data), samples=int(data.samples.sum()), source_records=int(data.source_records.sum()),
            baseline_groups=int(data.baseline_group.nunique()), regimes=int(data.regime.nunique()),
            excluded_sparse_groups=int((support < 4).sum()), status='insufficient hourly coverage',
            slopes={}, validation_status='insufficient chronological holdout', train_hours=0, test_hours=0)
        if hours >= min_hours:
            fitted = _solve(data, features)
            row.update(status=fitted['status'], predictor_rank=fitted['rank'], condition_number=fitted['condition'])
            if fitted['status'] == 'available':
                prediction, baseline = _predict(data, features, fitted)
                row.update(slopes=dict(zip(features, fitted['beta'].tolist())),
                    fit_rmse=_rmse(data.response-prediction, data.samples),
                    baseline_rmse=_rmse(data.response-baseline, data.samples),
                    baselines=[dict(baseline_group=key, sensor_centres=dict(zip(features, x.tolist())), response_centre=y)
                               for key, (x, y) in fitted['centres'].items()])
                p = data.copy();p['observed'] = data.response;p['fitted'] = prediction;p['residual'] = data.response-prediction
                p['population'] = 'full_fit';predictions.append(p)
                train, test = _chronological_split(data)
                if not train.empty:
                    train_hours = len(train[['baseline_group','hour']].drop_duplicates())
                    test_hours = len(test[['baseline_group','hour']].drop_duplicates())
                    row.update(train_hours=train_hours, test_hours=test_hours)
                    if train_hours >= MIN_TRAIN_HOURS and test_hours >= MIN_TEST_HOURS:
                        trained = _solve(train, features)
                        row['validation_status'] = trained['status']
                        if trained['status'] == 'available':
                            estimate, constant = _predict(test, features, trained)
                            model_rmse, baseline_rmse = _rmse(test.response-estimate, test.samples), _rmse(test.response-constant, test.samples)
                            row.update(test_rmse=model_rmse, test_baseline_rmse=baseline_rmse,
                                improvement_fraction=1-model_rmse/baseline_rmse if baseline_rmse > 0 else None,
                                training_slopes=dict(zip(features, trained['beta'].tolist())),
                                training_baselines=[dict(baseline_group=key, sensor_centres=dict(zip(features,x.tolist())), response_centre=y)
                                                    for key,(x,y) in trained['centres'].items()])
                            p = test.copy();p['observed'] = test.response;p['fitted'] = estimate;p['residual'] = test.response-estimate
                            p['population'] = 'chronological_holdout';predictions.append(p)
        row = pooled_quality(row)
        models.append(row)
        for regime, group in data.groupby('regime', sort=False):
            n = len(group[['baseline_group','hour']].drop_duplicates())
            detail = dict(response_kind=response, channel=channel, regime=regime, hours=n,
                          samples=int(group.samples.sum()), status='insufficient hourly coverage', slopes={})
            if n >= min_hours:
                fitted = _solve(group, features)
                detail.update(status=fitted['status'], predictor_rank=fitted['rank'], condition_number=fitted['condition'])
                if fitted['status'] == 'available':
                    detail['slopes'] = dict(zip(features, fitted['beta'].tolist()))
            sensitivity.append(detail)
    return models, sensitivity, (pd.concat(predictions, ignore_index=True) if predictions else pd.DataFrame())


def _table(rows):
    from .combined import _table as render_table
    return render_table(pd.DataFrame(rows))


def render(parts, stage, metadata):
    """Write pooled regression exports/figures and return report fragments."""
    stage = Path(stage)
    (stage/'csv').mkdir(exist_ok=True);(stage/'plots').mkdir(exist_ok=True)
    regimes = load_regimes(metadata.get('regimes'))
    hourly, counts, coverage = build_hourly(parts, regimes)
    models, sensitivity, predictions = fit_models(hourly)
    models, sensitivity = preferred_first(models), preferred_first(sensitivity)
    predictions = preferred_frame_first(predictions)
    summary = finite_json(dict(method='Sample-weighted shared environmental slopes with separate epoch × explicit regime intercepts',
        regime_definition=regimes, minimum_fit_hours=MIN_HOURS, minimum_train_hours=MIN_TRAIN_HOURS,
        minimum_test_hours=MIN_TEST_HOURS, maximum_condition_number=MAX_CONDITION,
        validation_design='Earlier 70% versus later 30% within each epoch × regime group; shared slopes fitted on pooled training groups. Retrospective within-group validation, not a global calendar forecast into an unseen regime.',
        source_counts=counts, sensor_coverage=coverage, models=models, regime_sensitivity=sensitivity,
        response_units=dict(clock_ppm='ppm', swing_period_us='microseconds'),
        independent_sample_p_values=False,
        **preference_metadata(models, unavailable_reason='No matched temperature and density fit is available.')))
    hourly.to_csv(stage/'csv/pooled_environment_hourly.csv', index=False)
    predictions.to_csv(stage/'csv/pooled_environment_predictions.csv', index=False)
    pd.DataFrame(finite_json(models)).to_csv(stage/'csv/pooled_environment_models.csv', index=False)
    pd.DataFrame(finite_json(sensitivity)).to_csv(stage/'csv/pooled_environment_regime_sensitivity.csv', index=False)
    policy = (ENVIRONMENT_PREFERENCE + ' Environmental associations use only matched sensor/response populations rebuilt from validated raw intervals and complete 15-period cycles. '
        'Separate intercepts for each independent epoch and explicit receipt-time regime remove their mean offsets before shared slopes are fitted. '
        'Regime ends are exclusive; cycles or PPS intervals spanning a declared boundary are excluded. Uncovered or unavailable UTC remains unclassified. '
        'Hourly averages retain runs and gaps; thresholds count distinct observed hours. '
        'The earlier 70% of hours in each epoch/regime group train the shared holdout slopes, sensor centres and response baselines; the later 30% only score predictions. This retrospective within-group check does not forecast an unseen operating regime. '
        'Per-regime slopes check sensitivity to pooling. These are descriptive associations, not causal effects or an automatic clock correction; correlated hours have no independent-sample p-values.')
    warnings = []
    if not summary['preferred_environment_model_status']['available']:
        warnings.append('Preferred temperature + air-density model unavailable: '+
                        summary['preferred_environment_model_status']['unavailable_reason'])
    if not regimes['regimes']:
        warnings.append('No explicit operating regimes were supplied. Baselines are separated by epoch only; operator observations do not establish stationary conditions or infer an intervention effect.')
    if not hourly.empty and regimes['regimes'] and hourly.regime.eq('unclassified').any():
        warnings.append('Some matched observations are unclassified; their baseline does not assert stationary operating conditions.')
    if hourly.empty:
        warnings.append('No screened, matched environmental populations are available.')
    summary['warnings'] = warnings
    (stage/'csv/pooled_environment_summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False)+'\n')
    from .environment_fit_quality import POOLED_R2_METHOD, quality_caption
    policy += ' ' + POOLED_R2_METHOD
    body = ['<h2>Pooled environmental regression</h2>', '<p>'+escape(policy)+'</p>']
    markdown = ['## Pooled environmental regression', '', policy, '']
    for warning in warnings:
        body.append('<p>'+escape(warning)+'</p>');markdown.extend([warning, ''])
    model_rows = []
    for row in models:
        model_rows.append(dict(response=row['response_kind'], model=(PREFERRED_ENVIRONMENT_LABEL if row['channel'] == PREFERRED_ENVIRONMENT_MODEL else row['channel']), hours=row['hours'],
            samples=row['samples'], baseline_groups=row['baseline_groups'], status=row['status'],
            slopes=json.dumps(finite_json(row['slopes']), sort_keys=True), fit_rmse=row.get('fit_rmse'),
            within_group_r_squared=row.get('fit_r_squared'),
            holdout=row['validation_status'], train_hours=row['train_hours'], test_hours=row['test_hours'],
            test_rmse=row.get('test_rmse'), test_baseline_rmse=row.get('test_baseline_rmse')))
    for title, rows in [('Source populations', counts), ('Pooled fits and chronological validation', model_rows),
                        ('Per-regime slope sensitivity', [dict(response=row['response_kind'], model=(PREFERRED_ENVIRONMENT_LABEL if row['channel'] == PREFERRED_ENVIRONMENT_MODEL else row['channel']), regime=row['regime'],
                            hours=row['hours'], status=row['status'], slopes=json.dumps(finite_json(row['slopes']), sort_keys=True)) for row in sensitivity])]:
        html, md = _table(rows)
        body.extend(['<h3>'+title+'</h3>', '<div class="scroll">'+html+'</div>'])
        markdown.extend(['### '+title, '', md])
    if not predictions.empty:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        for (kind, channel), data in predictions.groupby(['response_kind','channel'], sort=False):
            full = data.loc[data.population.eq('full_fit')]
            fig, axes = plt.subplots(2, 1, figsize=(12, 7), layout='constrained')
            use_utc = full.receipt_utc.notna().all()
            for identity, group in full.groupby('baseline_group', sort=False):
                axes[0].scatter(group.observed, group.fitted, s=9, label=identity, alpha=.7)
                # Split at each missing hourly bin, run or epoch/regime boundary.
                for _, run in group.groupby('run', sort=False):
                    run = run.sort_values('hour')
                    for _, segment in run.groupby(run.hour.diff().gt(1).cumsum(), sort=False):
                        coordinate = pd.to_datetime(segment.receipt_utc, unit='s', utc=True) if use_utc else segment.time_s/3600
                        axes[1].plot(coordinate, segment.residual, '.-', lw=.6, ms=3)
            heldout = data.loc[data.population.eq('chronological_holdout')]
            if len(heldout):
                axes[0].scatter(heldout.observed, heldout.fitted, s=13, marker='s', facecolors='none',
                                edgecolors='#222', linewidths=.5, label='Later holdout predictions')
            low, high = float(full.observed.min()), float(full.observed.max())
            axes[0].plot([low, high],[low, high], color='#555', lw=.8)
            axes[0].set(xlabel='Observed hourly response', ylabel='Fitted hourly response', title=kind+' · '+(PREFERRED_ENVIRONMENT_LABEL if channel == PREFERRED_ENVIRONMENT_MODEL else channel))
            axes[0].legend(fontsize=6)
            axes[1].axhline(0,color='#555',lw=.8)
            axes[1].set(xlabel=('Host receipt UTC' if use_utc else 'Observed elapsed hours within each input (independent origins)'), ylabel='Residual ('+('µs' if kind=='swing_period_us' else 'ppm')+')')
            for ax in axes:ax.grid(alpha=.2)
            filename = 'pooled_environment_'+kind+'_'+channel+'.png'
            fig.savefig(stage/'plots'/filename,dpi=125);plt.close(fig)
            caption = 'Matched hourly full-fit predictions and residuals; outlined squares show later holdout predictions when available. Lines stop at run, regime and missing-hour boundaries.'
            fitted_model = next((row for row in models if row['response_kind'] == kind and row['channel'] == channel), {})
            caption += ' ' + quality_caption(fitted_model, 'µs' if kind == 'swing_period_us' else 'ppm')
            body.append('<figure><img src="plots/'+filename+'" alt="'+caption+'"><figcaption>'+caption+'</figcaption></figure>')
            markdown.extend(['!['+caption+'](plots/'+filename+')', ''])
    summary['warnings'] = warnings
    return dict(html=''.join(body), markdown='\n'.join(markdown), summary=summary)
