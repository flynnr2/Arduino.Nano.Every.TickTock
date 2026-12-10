"""Selected diagnostics keep native response timing and exact matched populations."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review import selection_environment as diagnostics


def _run(tmp_path):
    run = tmp_path / "run"
    (run / "swing_analysis").mkdir(parents=True)
    (run / "swing_analysis/summary.json").write_text(json.dumps({"reports": [{"path": "part-0001"}, {"path": "part-0002"}]}))
    (run / "operating-regimes.json").write_text(json.dumps({"schema": "pendulum-analysis-regimes.v1", "regimes": []}))
    return run


def _motion(ident="part-0001", *, later_shift=0, intercept=50):
    hour = np.arange(60)
    amplitude = .01 + .00001 * hour + .0003 * np.sin(hour / 3)
    temperature = 20 + .001 * hour + .7 * np.sin(hour / 7)
    humidity = 50 + np.sin(hour / 5)
    pressure = 1000 + 2 * np.cos(hour / 9)
    response = intercept + 10000 * amplitude + 4 * temperature + 2 * humidity + .1 * pressure
    response[42:] += later_shift
    shared = pd.DataFrame(dict(report_id=ident, analysis_epoch=ident + ":e0", epoch=0, hour=hour,
                               eligible=True, cycles=100 + hour, period_error_us=response,
                               amplitude_squared_rad2=amplitude, temperature_C=temperature,
                               humidity_pct=humidity, pressure_hPa=pressure, population="shared_environment"))
    # Deliberately different broad amplitude-only population must never enter
    # comparison models or their constant baseline.
    broad = shared.assign(population="motion", period_error_us=response + 5000)
    minutes = np.arange(60 * 60)
    frame = pd.DataFrame(dict(epoch=0, elapsed_cycles=minutes * 60 * 16_000_000.,
                              receipt_utc=1927886400 + minutes * 60, source_row=minutes,
                              sequence_extended=minutes))
    part = dict(id=ident, frame=frame, settings=dict(nominal_hz=16_000_000., timing_reference="midpoint"))
    return part, pd.concat([shared, broad], ignore_index=True)


def test_amplitude_models_have_identical_selected_hours_and_train_only_arithmetic(tmp_path):
    run = _run(tmp_path)
    part, chosen = _motion(later_shift=75)
    _, excluded = _motion("part-0002", intercept=100000)
    out = tmp_path / "out"
    html = diagnostics.amplitude_environment_for_selection(run, [part], {"motion_hourly": pd.concat([chosen, excluded])}, out)
    folder = out / "assets/charts/all"
    audit = json.loads((folder / "selected_amplitude_models.json").read_text())
    models = {row["channel"]: row for row in audit["models"]}
    predictions = pd.read_csv(folder / "selected_amplitude_predictions.csv")
    matched = pd.read_csv(folder / "selected_amplitude_matched_hourly.csv")
    assert set(matched.report_id) == {"part-0001"}
    assert len(matched) == 60
    assert all(model["hours"] == 60 for model in models.values())
    assert all(model["train_hours"] == 42 and model["test_hours"] == 18 for model in models.values())
    for _, group in predictions.groupby(["channel", "population"]):
        expected = list(range(42, 60)) if group.population.iloc[0] == "chronological_holdout" else list(range(60))
        assert group.hour.tolist() == expected
        assert group.observed.max() < 2000  # excludes broad motion and unselected recording
    combined = models["environment_amplitude"]
    assert combined["training_slopes"] == pytest.approx(dict(temperature_C=4, humidity_pct=2, pressure_hPa=.1, amplitude_squared_rad2=10000))
    assert combined["test_rmse"] == pytest.approx(75)
    centre, = combined["training_baselines"]
    train = matched.loc[matched.hour < 42]
    assert centre["response_centre"] == pytest.approx(np.average(train.response, weights=train.samples))
    heldout = predictions.loc[predictions.channel.eq("environment_amplitude") & predictions.population.eq("chronological_holdout")]
    estimate = np.full(len(heldout), centre["response_centre"])
    for feature, slope in combined["training_slopes"].items():
        estimate += (heldout[feature] - centre["sensor_centres"][feature]) * slope
    assert np.asarray(estimate) == pytest.approx(heldout.fitted.to_numpy())
    assert heldout.residual.to_numpy() == pytest.approx((heldout.observed-heldout.fitted).to_numpy())
    assert audit["timing_reference"] == "midpoint"
    assert "Amplitude²" in html and "identical" in html and "Individual continuous segment" in html
    assert (folder / "selected_amplitude_squared_period.png").is_file()
    assert (folder / "selected_amplitude_environment_amplitude_full_hours.png").is_file()


def test_amplitude_training_slopes_do_not_change_when_later_response_changes(tmp_path):
    run = _run(tmp_path)
    audits = []
    for shift in (0, 200):
        part, hourly = _motion(later_shift=shift)
        out = tmp_path / str(shift)
        diagnostics.amplitude_environment_for_selection(run, [part], {"motion_hourly": hourly}, out)
        audits.append(json.loads((out / "assets/charts/all/selected_amplitude_models.json").read_text()))
    for before, after in zip(audits[0]["models"], audits[1]["models"]):
        assert before["training_slopes"] == pytest.approx(after["training_slopes"])
        assert before["training_baselines"] == after["training_baselines"]
        assert before["slopes"] != after["slopes"]


def test_short_recording_keeps_unavailable_models_and_unique_export_columns(tmp_path):
    run = _run(tmp_path)
    part, hourly = _motion()
    hourly = hourly.loc[hourly.hour.lt(4)].copy()
    out = tmp_path/'short'
    html = diagnostics.amplitude_environment_for_selection(run, [part], {'motion_hourly': hourly}, out)
    folder = out/'assets/charts/all'
    predictions = pd.read_csv(folder/'selected_amplitude_predictions.csv')
    assert predictions.empty and predictions.columns.is_unique
    assert not any(name.endswith('.1') for name in predictions.columns)
    audit = json.loads((folder/'selected_amplitude_models.json').read_text())
    assert all(row['status'] == 'insufficient hourly coverage' for row in audit['models'])
    assert 'insufficient hourly coverage' in html


def test_setting_crossing_motion_hours_are_excluded_without_repartitioning_means(tmp_path):
    part, hourly = _motion()
    boundary = pd.Timestamp(part["frame"].receipt_utc.iloc[0], unit="s", tz="UTC") + pd.Timedelta(hours=30, minutes=30)
    regimes = {"schema": "pendulum-analysis-regimes.v1", "regimes": [
        {"id": "before", "label": "before", "start_utc": "2020-01-01T00:00:00Z", "end_utc": boundary.isoformat()},
        {"id": "after", "label": "after", "start_utc": boundary.isoformat(), "end_utc": None}]}
    result = diagnostics._motion_regimes([part], hourly, regimes)
    assert not result.loc[result.hour.eq(30), "setting_owned"].any()
    assert result.loc[result.hour.eq(20), "regime"].eq("before").all()
    assert result.loc[result.hour.eq(40), "regime"].eq("after").all()
    assert result.loc[result.hour.eq(20), "baseline_group"].eq("part-0001:e0 / before").all()
    assert result.loc[result.hour.eq(40), "baseline_group"].eq("part-0001:e0 / after").all()


def test_matched_pooled_fit_centres_independent_recording_baselines():
    parts, hours = [], []
    for ident, intercept in (("part-0001", 20), ("part-0002", 50000)):
        part, source = _motion(ident, intercept=intercept)
        parts.append(part); hours.append(source)
    hourly = diagnostics._motion_regimes(parts, pd.concat(hours), {"schema": "pendulum-analysis-regimes.v1", "regimes": []})
    shared = hourly.loc[hourly.population.eq("shared_environment")].copy()
    shared["response"], shared["samples"] = shared.period_error_us, shared.cycles
    models, _, predictions = diagnostics._fit_matched_motion(shared)
    combined = next(row for row in models if row["channel"] == "environment_amplitude")
    assert combined["baseline_groups"] == 2
    assert combined["test_rmse"] < 1e-8
    assert combined["training_slopes"]["amplitude_squared_rad2"] == pytest.approx(10000)
    assert set(predictions.baseline_group) == {"part-0001:e0 / unclassified", "part-0002:e0 / unclassified"}


def test_clock_environment_rebuilds_native_pps_response_independently_of_swing_reference(tmp_path, monkeypatch):
    run = _run(tmp_path)
    seen = []
    hour = np.arange(60)
    temperature, density = 20 + np.sin(hour/7), 1.2 + .01*np.cos(hour/3)
    hourly = pd.DataFrame(dict(response_kind="clock_ppm", channel="temperature_density", analysis_epoch="group-0001:e0",
                               baseline_group="group-0001:e0 / unclassified", regime="unclassified", run=1,
                               hour=hour, time_s=hour*3600, receipt_utc=1927886400+hour*3600,
                               start_s=hour*3600, end_s=(hour+1)*3600, samples=1800, source_records=1800,
                               coverage_s=1800, response=3*temperature+200*density,
                               eligible=True, temperature_C=temperature, density_kg_m3=density))
    def rebuild(parts, regimes):
        part, = parts
        seen.append(part)
        assert part["package"] == "pps"
        assert part["clock_frame"] is None
        assert part["frame"].native_clock.eq(True).all()
        assert part["frame"].analysis_epoch.eq("group-0001:e0").all()
        return hourly.copy(), [], []
    monkeypatch.setattr(diagnostics, "build_hourly", rebuild)
    for reference in ("midpoint", "exit"):
        part = dict(id="part-0001", settings=dict(timing_reference=reference),
                    frame=pd.DataFrame(dict(epoch=[0], native_clock=[False])),
                    clock_frame=pd.DataFrame(dict(epoch=[0], native_clock=[True])))
        out = tmp_path / reference
        html = diagnostics.clock_environment_for_selection(run, [part], out)
        audit = json.loads((out / "assets/charts/all/selected_clock_environment_models.json").read_text())
        assert audit["timing_reference"] == "capture-clock"
        assert audit["response_kind"] == "clock_ppm"
        assert audit["models"][0]["training_slopes"] == pytest.approx(dict(temperature_C=3, density_kg_m3=200))
        assert "ppm" in html and "independent" in html
        assert "Full-hour fits, residuals, coefficients and setting sensitivity" in html
        assert "Earlier training hours" in html and "Sensor centres" in html
    assert len(seen) == 2


def test_amplitude_only_evidence_remains_visible_without_shared_sensors(tmp_path):
    run = _run(tmp_path)
    part, hourly = _motion()
    hourly = hourly.loc[hourly.population.eq("motion")].copy()
    hourly[["temperature_C", "humidity_pct", "pressure_hPa"]] = np.nan
    html = diagnostics.amplitude_environment_for_selection(run, [part], {"motion_hourly": hourly}, tmp_path / "out")
    folder = tmp_path / "out/assets/charts/all"
    assert "shared environmental comparison unavailable" in html
    assert "Amplitude² slope" in html
    assert (folder / "selected_amplitude_squared_period.png").is_file()
    check = pd.read_csv(folder / "selected_amplitude_only_validation.csv")
    assert check.model.eq("amplitude").all()
    assert check.train_hours.tolist() == [42] and check.test_hours.tolist() == [18]
    assert not (folder / "selected_amplitude_matched_hourly.csv").exists()
