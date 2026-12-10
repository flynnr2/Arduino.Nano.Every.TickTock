"""Synthetic frozen-model evidence; private captures remain outside fixtures."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.environment_chart import checked_holdout, environment_chart


@pytest.fixture
def frozen(tmp_path):
    folder = tmp_path / 'swing_analysis/csv'
    folder.mkdir(parents=True)
    rows = []
    for g, offset in [('a',10.), ('b',-5.)]:
        for hour in (7,8,10):
            temperature, density = hour/10+18, 1.2+hour/1000
            estimate = offset + 2*(temperature-18) + 100*(density-1.2)
            observed = estimate + (-1 if hour == 8 else 1)
            rows.append(dict(response_kind='swing_period_us', channel='temperature_density',
                population='chronological_holdout', baseline_group=g, run=1, hour=hour,
                response=observed, observed=observed, fitted=estimate, samples=hour,
                temperature_C=temperature, density_kg_m3=density, receipt_utc=1927886400+hour*3600))
    p = pd.DataFrame(rows)
    constant = p.baseline_group.map({'a':10., 'b':-5.})
    model = dict(response_kind='swing_period_us', channel='temperature_density', validation_status='available',
        training_slopes={'temperature_C':2.,'density_kg_m3':100.}, train_hours=14,test_hours=6,
        training_baselines=[dict(baseline_group=g,response_centre=c,
            sensor_centres={'temperature_C':18.,'density_kg_m3':1.2}) for g,c in [('a',10.),('b',-5.)]],
        test_rmse=1., test_baseline_rmse=float(np.sqrt(np.average((p.observed-constant)**2, weights=p.samples))))
    (folder/'pooled_environment_summary.json').write_text(json.dumps({'models':[model]}))
    p.to_csv(folder/'pooled_environment_predictions.csv',index=False)
    return tmp_path, model, p


def test_matches_frozen_equation_and_writes_chart(frozen, tmp_path):
    run, model, _ = frozen
    recovered, p = checked_holdout(run/'swing_analysis')
    assert recovered == model
    assert np.allclose(p.centred_estimate, p.estimate-p.constant)
    out = tmp_path/'review'
    html = environment_chart(run,out)
    assert (out/'assets/charts/all/environment_later_hours.png').stat().st_size > 10000
    assert 'saved earlier-hour fit' in html
    assert '10.000000000' in html
    assert environment_chart(run,out,'part-0001') == ''


@pytest.mark.parametrize('mutation', ['coefficient','prediction','rmse','population'])
def test_rejects_inconsistent_frozen_evidence(frozen, mutation):
    run, model, p = frozen
    folder = run/'swing_analysis/csv'
    if mutation == 'coefficient':
        model['training_slopes']['temperature_C'] += .1
    elif mutation == 'prediction':
        p.loc[0,'fitted'] += .1
    elif mutation == 'rmse':
        model['test_rmse'] += .1
    else:
        model['test_hours'] += 1
    (folder/'pooled_environment_summary.json').write_text(json.dumps({'models':[model]}))
    p.to_csv(folder/'pooled_environment_predictions.csv',index=False)
    with pytest.raises(ValueError):
        checked_holdout(run/'swing_analysis')


def test_missing_model_has_explicit_availability_message(tmp_path):
    assert 'unavailable' in environment_chart(tmp_path,tmp_path/'out')
