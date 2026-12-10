"""Synthetic regime confounding, raw matching and prospective validation checks."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_regression import (
    SCHEMA, HOUR_COLUMNS, assign_regimes, build_hourly, fit_models, load_regimes, render,
)

UTC = pd.Timestamp('2026-11-01T00:00:00Z').timestamp()


def regimes(*rows):
    return load_regimes(dict(schema=SCHEMA, regimes=list(rows)))


def boundary(seconds):
    stamp = pd.Timestamp(UTC+seconds, unit='s', tz='UTC').isoformat()
    return regimes(dict(id='before', start_utc='2026-10-31T00:00:00Z', end_utc=stamp),
                   dict(id='after', start_utc=stamp))


def part(frame, package='pps', **settings):
    return dict(id='group-0001', package=package, frame=frame,
                settings=dict(nominal_hz=1_000_000., stale_seconds=3600, min_hour_samples=1,
                              swing_period_s=2., **settings))


def pps_frame(n=7200):
    t = np.arange(n, dtype=float)
    return pd.DataFrame(dict(source_row=np.arange(n)+2, seq=np.arange(n), analysis_epoch='g:e0',
        elapsed_cycles=t*1_000_000., receipt_utc=UTC+t, frequency_valid=True,
        frequency_offset_cycles=t*.01, temperature_C=20+t*.001))


def swing_frame(n=120):
    t = np.arange(n, dtype=float)
    return pd.DataFrame(dict(source_row=np.arange(n)+2, seq=np.arange(n), analysis_epoch='g:e0',
        sequence_extended=np.arange(n), elapsed_cycles=t*2_000_000., receipt_utc=UTC+t*2,
        calibrated_valid=True, full_pps_s=2+t*1e-8, phase15=np.arange(n)%15,
        temperature_C=20+t*.001))


def model_hours(regime='a', n=60, intercept=0., x_offset=0., epoch='g:e0'):
    h = np.arange(n)
    x = h.astype(float)+x_offset
    return pd.DataFrame(dict(response_kind='clock_ppm', analysis_epoch=epoch, regime=regime,
        baseline_group=epoch+' / '+regime, run=0, hour=h, time_s=h*3600., receipt_utc=UTC+h*3600.,
        start_s=h*3600., end_s=(h+1)*3600., channel='temperature_C', samples=1800,
        source_records=1800, coverage_s=1800., response=3*x+intercept, eligible=True, temperature_C=x))


def test_regimes_validate_timezone_identity_overlap_and_end_exclusivity(tmp_path):
    value = boundary(30)
    path = tmp_path/'regimes.json';path.write_text(json.dumps(value))
    assert load_regimes(path) == value
    frame = pd.DataFrame({'receipt_utc': [UTC+29.99, UTC+30, np.nan, UTC-1000000]})
    assert assign_regimes(frame, value).tolist() == ['before','after','unclassified','unclassified']
    invalid = [dict(schema='bad', regimes=[]), dict(schema=SCHEMA, regimes={}),
        dict(schema=SCHEMA, regimes=[dict(id='a',start_utc='2026-11-01')]),
        dict(schema=SCHEMA, regimes=[dict(id='a',start_utc=1)]),
        dict(schema=SCHEMA, regimes=[dict(id='a',start_utc='2026-11-01T00:00Z',end_utc='2026-10-01T00:00Z')]),
        dict(schema=SCHEMA, regimes=[dict(id='unclassified',start_utc='2026-11-01T00:00Z')]),
        dict(schema=SCHEMA, regimes=[dict(id='a',start_utc='2026-11-01T00:00Z'),dict(id='a',start_utc='2026-12-01T00:00Z')]),
        dict(schema=SCHEMA, regimes=[dict(id='a',start_utc='2026-11-01T00:00Z'),dict(id='b',start_utc='2026-12-01T00:00Z')])]
    for item in invalid:
        with pytest.raises(ValueError):load_regimes(item)


def test_regime_baselines_remove_opposite_pooled_confounding():
    data = pd.concat([model_hours('before'), model_hours('after',intercept=-1500,x_offset=200)], ignore_index=True)
    assert np.polyfit(data.temperature_C, data.response, 1)[0] < 0
    models, sensitivity, predictions = fit_models(data)
    result = models[0]
    assert result['status'] == 'available'
    assert result['slopes']['temperature_C'] == pytest.approx(3)
    assert result['fit_rmse'] < 1e-10
    assert result['validation_status'] == 'available'
    assert result['test_rmse'] < 1e-10
    assert len(result['baselines']) == 2
    assert [row['slopes']['temperature_C'] for row in sensitivity] == pytest.approx([3,3])
    assert set(predictions.population) == {'full_fit','chronological_holdout'}


def test_holdout_centres_and_slopes_use_training_data_only():
    data = model_hours()
    data.loc[data.hour.ge(42), 'response'] += 1000
    models, _, predictions = fit_models(data)
    row = models[0]
    assert row['training_slopes']['temperature_C'] == pytest.approx(3)
    assert row['training_baselines'][0]['sensor_centres']['temperature_C'] == pytest.approx(20.5)
    assert row['training_baselines'][0]['response_centre'] == pytest.approx(61.5)
    assert row['test_rmse'] == pytest.approx(1000)
    heldout = predictions.loc[predictions.population.eq('chronological_holdout')]
    assert heldout.fitted.to_numpy() == pytest.approx(heldout.temperature_C.to_numpy()*3)


def test_raw_pps_rebuild_splits_mid_hour_and_excludes_crossing_interval():
    frame = pps_frame()
    frame.loc[frame.receipt_utc.ge(UTC+1800), 'frequency_offset_cycles'] += 500
    hourly, counts, _ = build_hourly([part(frame)], boundary(1800))
    first = hourly.loc[hourly.hour.eq(0)]
    assert set(first.regime) == {'before','after'}
    assert first.loc[first.regime.eq('before'),'samples'].iloc[0] == 1799
    assert first.loc[first.regime.eq('after'),'samples'].iloc[0] == 1799
    assert counts[0]['regime_crossing_intervals'] == 1
    assert hourly.samples.sum() == len(frame)-2
    assert first.loc[first.regime.eq('after'),'response'].iloc[0] > 500
    assert first.loc[first.regime.eq('before'),'response'].iloc[0] < 20


def test_cycle_crossing_regime_is_rejected_before_hourly_aggregation():
    frame = swing_frame()
    hourly, counts, _ = build_hourly([part(frame,'swing')], boundary(35))
    assert counts[0]['matched_complete_cycles'] == 7
    assert counts[0]['regime_crossing_or_missing_ownership_cycles'] == 1
    assert hourly.samples.sum() == 7
    assert set(hourly.regime) == {'before','after'}
    assert not hourly.eligible.any()  # These short fragments cannot claim half an hour.


def test_reconstructed_half_ownership_extending_cycle_crosses_boundary():
    frame = swing_frame(60)
    frame['tick_source_row'] = frame.source_row
    frame['tock_source_row'] = frame.source_row+1
    _, counts, _ = build_hourly([part(frame,'swing')], boundary(29))
    assert counts[0]['matched_complete_cycles'] == 2
    # First cycle's final half owns the following source record at receipt t=30.
    # Last cycle has an absent contributing source record and is excluded.
    assert counts[0]['regime_crossing_or_missing_ownership_cycles'] == 2


def test_cycle_never_bridges_source_row_gap_even_with_consecutive_sequence():
    frame = swing_frame(45)
    frame.loc[frame.index >= 7, 'source_row'] += 1
    _, counts, _ = build_hourly([part(frame,'swing')], load_regimes(None))
    assert counts[0]['matched_complete_cycles'] == 2


def test_screened_sensor_matches_its_own_response_population():
    frame = pps_frame(100)
    frame['humidity_pct'] = np.linspace(30,40,len(frame))
    frame.loc[frame.index < 50, 'temperature_C'] = np.nan
    frame.loc[frame.index >= 50, 'frequency_offset_cycles'] = 1000
    frame.loc[frame.index < 50, 'frequency_offset_cycles'] = 0
    hourly, _, _ = build_hourly([part(frame)], load_regimes(None))
    temp = hourly.loc[hourly.channel.eq('temperature_C')].iloc[0]
    humidity = hourly.loc[hourly.channel.eq('humidity_pct')].iloc[0]
    joint = hourly.loc[hourly.channel.eq('joint_sensors')].iloc[0]
    assert temp.samples == joint.samples == 50
    assert temp.response == joint.response == pytest.approx(1000)
    assert humidity.samples == 99
    assert humidity.response == pytest.approx(50000/99)


def test_stale_physical_invalid_and_missing_sensors_are_unavailable(tmp_path):
    frame = pps_frame(150)
    frame['temperature_C'] = 20.
    frame['humidity_pct'] = 200.
    frame['pressure_hPa'] = -1.
    config = part(frame);config['settings']['stale_seconds'] = 60
    hourly, _, coverage = build_hourly([config], load_regimes(None))
    assert hourly.empty
    assert coverage[0]['stale_records'] == 150
    result = render([config],tmp_path,{})
    assert result['summary']['models'] == []
    assert 'No screened' in result['html']
    legacy = part(swing_frame().drop(columns=['sequence_extended','temperature_C']), 'swing')
    assert build_hourly([legacy],load_regimes(None))[0].empty


def test_rank_and_condition_limits_and_constant_within_group():
    data = model_hours()
    data['temperature_C'] = 20.
    models, _, _ = fit_models(data)
    assert models[0]['status'] == 'constant within-group sensor readings'
    data = model_hours()
    data['channel'] = 'joint_sensors'
    data['humidity_pct'] = data.temperature_C*2
    models, _, _ = fit_models(data)
    assert models[0]['status'] == 'predictors not separable; slopes withheld'
    assert models[0]['slopes'] == {}


def test_multiple_run_fragments_in_same_hour_do_not_inflate_coverage():
    data = model_hours(n=60)
    data['hour'] = 0
    data['run'] = np.arange(len(data))
    models, _, _ = fit_models(data)
    assert models[0]['hours'] == 0
    assert models[0]['status'] == 'insufficient hourly coverage'


def test_suite_clock_frame_keeps_its_own_unique_epoch():
    item = part(swing_frame(), 'swing')
    item['clock_frame'] = pps_frame(500)
    item['clock_frame']['analysis_epoch'] = 'g:pps-e0'
    hourly, counts, _ = build_hourly([item], load_regimes(None))
    assert set(hourly.response_kind) == {'clock_ppm','swing_period_us'}
    assert set(hourly.analysis_epoch) == {'g:e0','g:pps-e0'}
    assert len(counts) == 2


def test_render_available_model_exports_matched_predictions_and_panels(tmp_path):
    item = part(pps_frame(60*3600))
    result = render([item], tmp_path, {'operator_context': {'events': [dict(receipt_utc='2026-11-01T14:00:00Z')]}})
    model = result['summary']['models'][0]
    assert model['status'] == model['validation_status'] == 'available'
    assert model['slopes']['temperature_C'] == pytest.approx(10)
    assert (tmp_path/'plots/pooled_environment_clock_ppm_temperature_C.png').is_file()
    prediction = pd.read_csv(tmp_path/'csv/pooled_environment_predictions.csv')
    assert set(prediction.population) == {'full_fit', 'chronological_holdout'}
    assert result['summary']['warnings']
    saved = json.loads((tmp_path/'csv/pooled_environment_summary.json').read_text())
    assert saved['warnings'] == result['summary']['warnings']
    assert 'operator observations do not establish' in result['html']


@pytest.mark.parametrize('value, field', [
    (dict(schema=SCHEMA, regimes=[], regime=[]), 'regime'),
    (dict(schema=SCHEMA, regimes=[dict(id='a', start_utc='2026-11-01T00:00:00Z', end_uct='2026-11-02T00:00:00Z')]), 'end_uct'),
])
def test_regime_unknown_fields_are_rejected(value, field):
    with pytest.raises(ValueError, match='Unknown.*'+field):
        load_regimes(value)


def test_empty_swing_population_and_nonempty_pps_keep_numeric_fit_inputs():
    item = part(swing_frame(5), 'swing')
    item['clock_frame'] = pps_frame(60*3600)
    item['clock_frame']['analysis_epoch'] = 'g:pps-e0'
    hourly, _, _ = build_hourly([item], load_regimes(None))
    assert set(hourly.response_kind) == {'clock_ppm'}
    models, _, _ = fit_models(hourly)
    assert models[0]['status'] == 'available'
    assert models[0]['slopes']['temperature_C'] == pytest.approx(10)


def test_object_numeric_columns_after_empty_concatenation_are_normalized():
    data = model_hours()
    empty = pd.DataFrame(columns=HOUR_COLUMNS)
    mixed = pd.concat([empty, data], ignore_index=True)
    for column in ['samples', 'source_records', 'temperature_C', 'response']:
        mixed[column] = mixed[column].astype(object)
    models, _, _ = fit_models(mixed)
    assert models[0]['status'] == models[0]['validation_status'] == 'available'
    assert models[0]['slopes']['temperature_C'] == pytest.approx(3)
