"""Preferred presentation retains fitted comparison models and validation."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.environment_presentation import (
    PREFERRED_ENVIRONMENT_LABEL, preference_metadata,
)
from pendulum_analysis.suite.environment_models import fit_environment, JOINT
from pendulum_analysis.suite import report_environment
from pendulum_analysis.suite.report import _table
from test_environment_three_channel import population
from test_pooled_regression import model_hours


def fitted_tables():
    from pendulum_analysis.air_density import density_array
    t = np.arange(100.)
    x = np.column_stack([20+np.sin(t/13), 55+3*np.cos(t/17), 1010+5*np.sin(t/8)])
    rho = density_array(*x.T)
    long, joint = population(x, 3*x[:, 0]+900*rho)
    joint['density_kg_m3'] = rho
    joint['density_legacy_kg_m3'] = density_array(*x.T, legacy=True)
    models, validation, predictions = fit_environment(long, joint, [0])
    return dict(clock_environment_fits=models, clock_environment_validation=validation,
                clock_environment_predictions=predictions, clock_environment_hourly=long)


def test_individual_report_prefers_density_and_keeps_all_comparisons(tmp_path, monkeypatch):
    tables = fitted_tables()
    original = {key: value.copy(deep=True) for key, value in tables.items()}
    monkeypatch.setattr(report_environment, 'draw', lambda *args: 'test.png')
    monkeypatch.setattr(report_environment, 'png_data_uri', lambda *args: 'data:image/png;base64,')
    result = report_environment.render(tables, 'clock_environment', tmp_path, 'ppm', 'Environment', _table)
    for text in (result['html'], result['markdown']):
        assert text.index(PREFERRED_ENVIRONMENT_LABEL) < text.index('Temperature (°C)')
        assert 'All three together' in text
        assert 'Previous density' in text
        assert 'not a claim that it wins every held-out comparison' in text
    metadata = preference_metadata(tables['clock_environment_fits'].to_dict('records'))
    assert metadata['preferred_environment_model'] == 'temperature_density'
    assert metadata['preferred_environment_model_status']['available']
    for key in original:
        pd.testing.assert_frame_equal(tables[key], original[key])


@pytest.mark.parametrize('preferred_available', [True, False])
def test_individual_response_panels_use_preferred_predictions_without_fallback(tmp_path, monkeypatch, preferred_available):
    from matplotlib.figure import Figure
    import matplotlib.pyplot as plt
    tables = fitted_tables()
    predictions = tables['clock_environment_predictions']
    # A deliberately distinct comparison response exposes accidental fallback.
    predictions.loc[predictions.channel.eq(JOINT), 'observed'] = -12345.
    if not preferred_available:
        tables['clock_environment_predictions'] = predictions.loc[predictions.channel.ne('temperature_density')]
    figures = []
    monkeypatch.setattr(Figure, 'savefig', lambda figure, *a, **kw: figures.append(figure))
    monkeypatch.setattr(report_environment.plt, 'close', lambda *a: None)
    report_environment.draw(tables, 'clock_environment', tmp_path, 'ppm')
    observed = figures[0].axes[3]
    if preferred_available:
        expected = predictions.loc[predictions.channel.eq('temperature_density'), 'observed']
        np.testing.assert_allclose(observed.lines[0].get_ydata(), expected)
        assert observed.lines[1].get_label() == 'Preferred temperature + density fit'
    else:
        assert not observed.lines
        assert 'unavailable' in observed.texts[0].get_text()
    plt.close('all')


def test_pooled_summary_orders_preferred_model_and_retains_scores(tmp_path, monkeypatch):
    from pendulum_analysis import pooled_regression
    temperature = model_hours()
    preferred = temperature.copy()
    preferred['channel'] = 'temperature_density'
    preferred['density_kg_m3'] = np.sin(preferred.hour/5)
    preferred['response'] += preferred.density_kg_m3*2
    # Future response changes leave preference fixed, including a losing holdout.
    preferred.loc[preferred.hour.ge(42), 'response'] -= 1000
    hourly = pd.concat([temperature, preferred], ignore_index=True)
    before, _, _ = pooled_regression.fit_models(hourly)
    monkeypatch.setattr(pooled_regression, 'build_hourly', lambda *a: (hourly, [], []))
    result = pooled_regression.render([], tmp_path, {})
    summary = result['summary']
    assert summary['preferred_environment_model'] == 'temperature_density'
    assert summary['models'][0]['channel'] == 'temperature_density'
    assert summary['models'][0]['test_rmse'] > summary['models'][0]['test_baseline_rmse']
    assert {row['channel']: row for row in summary['models']} == {row['channel']: row for row in before}
    assert result['html'].index(PREFERRED_ENVIRONMENT_LABEL) < result['html'].index('<td>temperature_C</td>')
    assert 'not a claim that it wins every held-out comparison' in result['markdown']
    saved = json.loads((tmp_path/'csv/pooled_environment_summary.json').read_text())
    assert saved['preferred_environment_model_status']['available']
    exported = pd.read_csv(tmp_path/'csv/pooled_environment_models.csv')
    assert exported.channel.tolist() == ['temperature_density', 'temperature_C']


def test_individual_summary_records_unavailable_without_detail_report(tmp_path):
    from pendulum_analysis.suite.__main__ import _run_single
    from test_suite import clock_frame
    source = tmp_path/'PCPS.CSV'
    clock_frame().drop(columns=['source_row']).to_csv(source, index=False)
    summary = _run_single(source, tmp_path/'suite', render_detail=False, progress=lambda *a: None)
    assert summary['preferred_environment_model'] == 'temperature_density'
    assert not summary['preferred_environment_model_status']['available']
    assert summary['preferred_environment_model_status']['unavailable_reason']
    assert not (tmp_path/'suite/report.html').exists()


def test_legacy_pps_summary_does_not_claim_preferred_model_is_fitted(tmp_path):
    from pendulum_analysis.pps import analyze_files
    from pendulum_analysis.pps.report import write_report
    from test_pps import captures
    source = tmp_path/'PCPS.CSV'
    captures().to_csv(source, index=False)
    result = analyze_files(source)
    write_report(result, tmp_path/'pps', render_detail=False)
    assert result.summary['preferred_environment_model'] == 'temperature_density'
    state = result.summary['preferred_environment_model_status']
    assert not state['available']
    assert 'fits temperature only' in state['unavailable_reason']


def test_compact_environment_keeps_worse_holdout_visible_and_inputs_unchanged(tmp_path, monkeypatch):
    tables = fitted_tables()
    validation = tables['clock_environment_validation']
    preferred = validation.channel.eq('temperature_density')
    validation.loc[preferred, 'model_rmse'] = 2.0
    validation.loc[preferred, 'constant_rmse'] = 1.0
    original = {key: value.copy(deep=True) for key, value in tables.items()}
    monkeypatch.setattr(report_environment, 'draw', lambda *args: 'test.png')
    monkeypatch.setattr(report_environment, 'png_data_uri', lambda *args: 'data:image/png;base64,')
    result = report_environment.render(tables, 'clock_environment', tmp_path, 'ppm', 'Environment', _table, compact=True)
    for text in (result['html'], result['markdown']):
        assert text.index('100.0% worse') < text.index('<summary>Environmental methods, coefficients and validation detail</summary>')
        assert 'Previous density' in text and 'All three together' in text
        assert PREFERRED_ENVIRONMENT_LABEL in text
    assert result['html'].count('data:image/png;base64,') == 1
    assert result['markdown'].count('](plots/test.png)') == 1
    for key in original:
        pd.testing.assert_frame_equal(tables[key], original[key])


def test_weighted_within_group_r_squared_excludes_between_group_offsets():
    from pendulum_analysis.environment_fit_quality import r_squared, pooled_quality
    y = np.array([0., 2., 100., 104.])
    predicted = y + np.array([1., 1., -1., -1.])
    weights = np.array([1., 3., 2., 1.])
    groups = np.array(['first', 'first', 'second', 'second'])
    expected = 20 / 41
    assert r_squared(y, predicted, weights, groups) == pytest.approx(expected)
    assert r_squared(y, predicted, weights) > .99  # Offsets would dominate an overall R².
    row = dict(response_kind='clock_ppm', channel='temperature_C', fit_rmse=1.,
               baseline_rmse=np.sqrt(41/21))
    assert pooled_quality(row)['fit_r_squared'] == pytest.approx(expected)
    # Old saved products lacking summary diagnostics can use their full-fit rows.
    predictions = pd.DataFrame(dict(response_kind='clock_ppm', channel='temperature_C',
        population='full_fit', observed=y, fitted=predicted, samples=weights, baseline_group=groups))
    assert pooled_quality(dict(response_kind='clock_ppm', channel='temperature_C'), predictions)['fit_r_squared'] == pytest.approx(expected)
    assert r_squared([2., 2.], [2., 2.]) is None
    assert r_squared([1., np.nan], [1., 2.]) is None  # Never silently change the population.


@pytest.mark.parametrize('compact', [False, True])
def test_local_fit_quality_is_visible_for_all_families(tmp_path, monkeypatch, compact):
    from pendulum_analysis.environment_fit_quality import local_quality
    tables = fitted_tables()
    original = tables['clock_environment_fits'].copy(deep=True)
    missing = original.drop(columns='r_squared')
    restored = local_quality(missing, tables['clock_environment_predictions'])
    np.testing.assert_allclose(restored.r_squared, original.r_squared, equal_nan=True)
    monkeypatch.setattr(report_environment, 'draw', lambda *args: 'test.png')
    monkeypatch.setattr(report_environment, 'png_data_uri', lambda *args: 'data:image/png;base64,')
    result = report_environment.render(tables, 'clock_environment', tmp_path, 'ppm', 'Environment', _table, compact=compact)
    for text in (result['html'], result['markdown']):
        visible = text.split('<details', 1)[0]
        assert 'Full-fit R²' in visible
        assert 'Full-fit RMSE' in visible if compact else 'Full-run residual RMS' in visible
        assert 'Matched samples' in visible
        assert 'equally weighted matched hourly' in visible
        for label in ('All three together', 'Previous density', PREFERRED_ENVIRONMENT_LABEL):
            assert label in visible
    pd.testing.assert_frame_equal(tables['clock_environment_fits'], original)


@pytest.mark.parametrize('package', ['pps', 'swing'])
def test_every_pooled_environment_figure_shows_exact_old_product_quality(tmp_path, package):
    import copy
    from pendulum_analysis import pps_presentation, swing_presentation
    kind = 'clock_ppm' if package == 'pps' else 'swing_period_us'
    models = [dict(response_kind=kind, channel=channel, hours=60, samples=10000,
        fit_rmse=2., baseline_rmse=4., test_rmse=3., test_baseline_rmse=2.5,
        validation_status='available', status='available', slopes={})
        for channel in ('temperature_density', 'temperature_C')]
    (tmp_path/'plots').mkdir()
    for model in models:
        (tmp_path/'plots'/f'pooled_environment_{kind}_{model["channel"]}.png').touch()
    summary = dict(shared_panels=dict(regression=dict(models=models)))
    original = copy.deepcopy(summary)
    module = pps_presentation if package == 'pps' else swing_presentation
    result = module.render(tmp_path, summary)
    import re
    captions = re.findall(r'<figcaption>(.*?)</figcaption>', result['html'])
    assert len(captions) == 2
    for caption in captions:
        for phrase in ('60 hours', '10000 matched samples', 'full-fit weighted RMSE 2',
                       'within-group R² 0.75', 'later holdout RMSE 3 vs matched constant 2.5'):
            assert phrase in caption
    for text in (result['html'], result['markdown']):
        assert 'Within-group R²' in text and 'Full-fit RMSE' in text
        assert text.count('within-group R² 0.75') == (4 if text is result['html'] else 2)
    assert summary == original


def test_pooled_fit_r_squared_matches_exact_weighted_retained_predictions():
    from pendulum_analysis import pooled_regression
    from pendulum_analysis.environment_fit_quality import r_squared
    first = model_hours()
    second = model_hours(regime='b', intercept=10000., epoch='h:e0')
    data = pd.concat([first, second], ignore_index=True)
    data['samples'] = 100 + data.hour % 7 * 200
    data['response'] += np.sin(data.hour) * 10
    models, _, predictions = pooled_regression.fit_models(data)
    full = predictions.loc[predictions.population.eq('full_fit')]
    expected = r_squared(full.observed, full.fitted, full.samples, full.baseline_group)
    assert models[0]['fit_r_squared'] == pytest.approx(expected)
    assert models[0]['fit_r_squared_method'] == 'sample-weighted within epoch/regime groups'
