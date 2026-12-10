"""Synthetic matched-cycle and report checks for the fixed thermal comparison."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_regression import THERMAL_LAG_COLUMN, _aggregate, _thermal_lag
from pendulum_analysis.review.thermal_residuals import ThermalComparison, _fit_pair


def test_thermal_state_is_causal_and_resets_at_declared_boundaries():
    samples = pd.DataFrame(dict(
        time_s=[0, 600, 1200, 1800, 2400, 3400, 4000, 4600],
        witness_min=np.arange(8)*2, receipt_utc=np.arange(8)*2.,
        temperature_C=[16., 18, 19, 21, 20, 17, 18, 21],
        analysis_epoch=['g:e0']*7+['g:e1'], regime=['a']*3+['b']*5,
        density_kg_m3=[1.2]*8, response=[0.]*8,
    ))
    assert np.isnan(_thermal_lag(samples, 1).iat[0])
    missing_receipt = samples.copy()
    missing_receipt.loc[3, 'receipt_utc'] = np.nan
    assert np.isnan(_thermal_lag(missing_receipt, 1).iat[3])
    decay = np.exp(-600/7200)
    np.testing.assert_allclose(_thermal_lag(samples, None),
                               [0, -2, 18-2*decay-19, 0, 1, 0, -1, 0])
    past = _thermal_lag(samples.iloc[:5], None)
    pd.testing.assert_series_equal(past, _thermal_lag(samples, None).iloc[:5])


def test_lag_column_preserves_original_matched_hour_and_rejects_mixed_clean_hour():
    n = 120
    time = np.arange(n)*30 + 15.
    samples = pd.DataFrame(dict(
        time_s=time, receipt_utc=time+1000, witness_min=time+1000,
        start_s=time-15, end_s=time+15, temperature_C=18+np.sin(time/300),
        density_kg_m3=1.2, humidity_pct=55., pressure_hPa=1015., response=0.,
        response_kind='swing_period_us', run=1, analysis_epoch='g:e0', regime='a',
        samples=1, source_records=15, coverage_s=30.,
    ))
    original = _aggregate(samples, {})
    enriched = _aggregate(samples, {}, include_thermal_lag=True)
    pd.testing.assert_frame_equal(original, enriched.drop(columns=THERMAL_LAG_COLUMN))
    only_density_pair = enriched.channel.eq('temperature_density')
    assert enriched[THERMAL_LAG_COLUMN].notna().eq(only_density_pair).all()
    assert enriched.loc[only_density_pair, THERMAL_LAG_COLUMN].iat[0] == pytest.approx(
        _thermal_lag(samples, None).mean())
    mixed = _aggregate(samples, {}, include_thermal_lag=True, thermal_start_utc=1100)
    assert mixed[THERMAL_LAG_COLUMN].isna().all()


def _hourly(group, n=40, *, collinear=False, base=0):
    hour = np.arange(n)
    temp = 18 + np.sin(hour / 5)
    density = 1.2 + .01*(temp if collinear else np.cos(hour / 3))
    lag = .2*np.sin(hour/2+.3)
    y = base + 2*temp + 275*density - 4*lag
    return pd.DataFrame(dict(
        response_kind='swing_period_us', channel='temperature_density', eligible=True,
        analysis_epoch=group+':e0', baseline_group=group+':e0 / a', regime='a', run=1,
        hour=hour, receipt_utc=1_000_000+hour*3600, samples=120,
        temperature_C=temp, density_kg_m3=density, thermal_lag_C=lag, response=y,
    ))


def test_later_response_shifts_do_not_leak_into_thermal_fit():
    source = _hourly('g')
    source.loc[source.hour.ge(28), 'response'] += 50
    rows, audit = _fit_pair(source)
    assert audit['status'] == 'available'
    assert audit['test_hours'] == 12 and audit['train_hours'] == 28
    model = audit['later_hours']['models']['thermal']
    assert model['slopes'] == pytest.approx(dict(temperature_C=2, density_kg_m3=275, thermal_lag_C=-4))
    assert model['rmse_us'] == pytest.approx(50)
    later = rows[rows.population.eq('later_hours')]
    assert later.hour.tolist() == list(range(28, 40))
    np.testing.assert_allclose(later.thermal_residual_us, later.response - later.thermal_fitted_us)


def test_pooled_exclusions_independent_fit_and_pooled_fallback(tmp_path):
    groups = {f'part-{i:04d}': f'g{i}' for i in range(1, 5)}
    panels = []
    for i, part in enumerate(groups):
        coverage = dict(first_receipt_utc='2026-01-01T13:00:02Z' if i == 0 else '2026-01-02T13:00:02Z',
                        last_receipt_utc='2026-01-03T13:00:00Z' if i < 3 else '2026-01-02T14:00:02Z',
                        first_sequence=200 if i == 0 else 1)
        panels.append(dict(id=part, coverage=dict(CSW=coverage)))
    reporting = ThermalComparison(dict(panels=panels,
                                       operator_context=dict(clean_period_start_utc='2026-01-01T13:00:00Z')),
                                  [dict(id=part, settings={}) for part in groups])
    inputs = dict(g1=_hourly('g1'), g2=_hourly('g2', base=100),
                  g3=_hourly('g3', collinear=True), g4=_hourly('g4'))
    for scope in ['all', *groups]:
        chosen = groups if scope == 'all' else {scope: groups[scope]}
        relative = tmp_path.joinpath(scope).relative_to(tmp_path)
        (tmp_path / relative).mkdir()
        html = reporting.render(pd.concat([inputs[g] for g in chosen.values()], ignore_index=True),
                                chosen, tmp_path, relative, scope, 'midpoint')
        info = json.loads((tmp_path / relative / 'selected_thermal_models.json').read_text())
        csv = tmp_path / relative / 'selected_thermal_residuals.csv'
        if scope == 'part-0004':
            assert not csv.exists() and 'Less than 12 hours' in html
            continue
        rows = pd.read_csv(csv)
        assert rows.timing_reference.eq('midpoint').all()
        assert (tmp_path / relative / 'selected_thermal_residuals.png').is_file()
        if scope == 'all':
            assert set(rows.recording) == {'part-0002', 'part-0003'}
            assert info['comparison_basis'] == 'pooled cohort'
        elif scope == 'part-0003':
            assert info['comparison_basis'] == 'pooled coefficients for this recording'
            assert 'slopes withheld' in html
            for population, model in info['applied_pooled_equations'].items():
                thermal = model['thermal']
                selected = rows[rows.population.eq(population)]
                centre, = thermal['group_centres'].values()
                estimate = centre['response_mean_us'] + sum(
                    slope * (selected[column] - centre['predictor_means'][column])
                    for column, slope in thermal['slopes'].items())
                np.testing.assert_allclose(selected.thermal_fitted_us, estimate)
        else:
            assert rows.recording.eq(scope).all()
            assert info['comparison_basis'] == 'independent recording'
