"""Subset fits preserve source groups and keep later observations out of training."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.selection_environment import environment_for_selection, stability_for_selection


def _archive(tmp_path):
    run = tmp_path / "run"
    csv = run / "swing_analysis/csv"
    csv.mkdir(parents=True)
    reports = [dict(path=f"part-{i:04d}") for i in range(1, 8)]
    (csv.parent / "summary.json").write_text(json.dumps(dict(reports=reports)))
    return run, csv


def _hours(group, slope, n=60, later_shift=0):
    hour = np.arange(n)
    temperature = 20 + .1 * hour + np.sin(hour / 7)
    density = 1.2 + .01 * np.cos(hour / 3)
    response = 40 + slope * (temperature - 20) + 500 * (density - 1.2)
    response[hour >= int(n * .7)] += later_shift
    return pd.DataFrame(dict(response_kind="swing_period_us", channel="temperature_density",
                             analysis_epoch=group + ":e0", baseline_group=group + ":e0 / setting-a",
                             regime="setting-a", run=1, hour=hour, time_s=hour * 3600,
                             receipt_utc=1927886400 + hour * 3600, start_s=hour * 3600,
                             end_s=hour * 3600 + 3600, samples=hour + 100,
                             source_records=1800, coverage_s=3600, response=response,
                             eligible=True, temperature_C=temperature, density_kg_m3=density))


def test_selected_environment_refits_stable_original_groups_without_holdout_leakage(tmp_path):
    run, csv = _archive(tmp_path)
    unrelated = _hours("group-0001", slope=20)
    chosen = _hours("group-0003", slope=2, later_shift=100)
    pd.concat([unrelated, chosen], ignore_index=True).to_csv(csv / "pooled_environment_hourly.csv", index=False)
    out = tmp_path / "out"
    text = environment_for_selection(run, [dict(id="part-0003", session="capture3")], out, scope="part-0003")
    folder = out / "assets/charts/part-0003"
    audit = json.loads((folder / "selected_environment_models.json").read_text())
    assert audit["native_groups"] == {"part-0003": "group-0003"}
    model, = audit["models"]
    assert model["training_slopes"] == pytest.approx(dict(temperature_C=2, density_kg_m3=500))
    assert model["train_hours"] == 42 and model["test_hours"] == 18
    assert model["test_rmse"] == pytest.approx(100)
    baseline, = model["training_baselines"]
    train = chosen.iloc[:42]
    assert baseline["response_centre"] == pytest.approx(np.average(train.response, weights=train.samples))
    predictions = pd.read_csv(folder / "selected_environment_predictions.csv")
    assert predictions.analysis_epoch.eq("group-0003:e0").all()
    assert (folder / "selected_environment_later_hours.png").is_file()
    assert "recalculated from only the selected recordings" in text


def test_sparse_recording_does_not_borrow_an_unselected_model(tmp_path):
    run, csv = _archive(tmp_path)
    pd.concat([_hours("group-0001", 20), _hours("group-0005", 2, n=3)]).to_csv(
        csv / "pooled_environment_hourly.csv", index=False)
    out = tmp_path / "out"
    text = environment_for_selection(run, [dict(id="part-0005", session="capture5")], out)
    folder = out / "assets/charts/all"
    audit = json.loads((folder / "selected_environment_models.json").read_text())
    assert audit["models"][0]["status"] == "insufficient hourly coverage"
    assert audit["models"][0]["slopes"] == {}
    assert not (folder / "selected_environment_later_hours.png").exists()
    assert pd.read_csv(folder / "selected_environment_predictions.csv").empty
    assert "unavailable for this selection" in text


def test_stability_pools_selected_local_squares_with_pair_weights(tmp_path):
    run, csv = _archive(tmp_path)
    rows = []
    for group, deviation, pairs in (("group-0001", 1., 1), ("group-0003", 3., 3), ("group-0007", 100., 100)):
        rows.append(dict(report_id=group, analysis_epoch=group + ":e0", averaging_cycles=1,
                         tau_s=30., adev_ppm=deviation, hdev_ppm=deviation,
                         allan_pairs=pairs, hadamard_triples=pairs,
                         disjoint_allan_spans=10, disjoint_hadamard_spans=10))
    pd.DataFrame(rows).to_csv(csv / "shared_swing_stability_local.csv", index=False)
    out = tmp_path / "out"
    text = stability_for_selection(run, [dict(id="part-0001"), dict(id="part-0003")], out)
    folder = out / "assets/charts/all"
    result = pd.read_csv(folder / "selected_stability_pooled.csv").iloc[0]
    assert result.epochs == 2 and result.allan_pairs == 4
    assert result.adev_ppm == pytest.approx(np.sqrt(7))
    assert result.disjoint_allan_spans == 20
    local = pd.read_csv(folder / "selected_stability_local.csv")
    assert set(local.report_id) == {"group-0001", "group-0003"}
    assert "selected_complete_cycle_stability.png" in text


def test_unknown_recording_is_rejected_before_reading_products(tmp_path):
    run, _ = _archive(tmp_path)
    with pytest.raises(ValueError, match="known recordings"):
        environment_for_selection(run, [dict(id="part-0012")], tmp_path / "out")


def test_single_segment_curve_keeps_supported_points_and_marks_its_support(tmp_path, monkeypatch):
    from matplotlib.axes import Axes
    original = Axes.scatter
    drawn = []

    def capture(self, x, y, *args, **kwargs):
        drawn.append((list(x), kwargs.get("label")))
        return original(self, x, y, *args, **kwargs)

    monkeypatch.setattr(Axes, "scatter", capture)
    run, csv = _archive(tmp_path)
    rows = []
    for cycles, spans in ((1, 21), (2, 19)):
        rows.append(dict(report_id="group-0007", analysis_epoch="group-0007:e0",
                         averaging_cycles=cycles, tau_s=30. * cycles, adev_ppm=.3,
                         hdev_ppm=.4, allan_pairs=50, hadamard_triples=40,
                         disjoint_allan_spans=spans, disjoint_hadamard_spans=spans))
    pd.DataFrame(rows).to_csv(csv / "shared_swing_stability_local.csv", index=False)
    out = tmp_path / "out"
    text = stability_for_selection(run, [dict(id="part-0007")], out)
    folder = out / "assets/charts/all"
    assert (folder / "selected_complete_cycle_stability.png").is_file()
    assert "one continuous segment" in text and "at least 20 disjoint Allan spans" in text
    assert "No averaging time" not in text
    assert drawn == [([30.], "1 segment")]
    # The complete audit retains unsupported points while the plot filters them.
    pooled = pd.read_csv(folder / "selected_stability_pooled.csv")
    assert pooled.disjoint_allan_spans.tolist() == [21, 19]


def test_single_segment_without_support_does_not_use_other_recordings(tmp_path):
    run, csv = _archive(tmp_path)
    rows = [dict(report_id=group, analysis_epoch=group + ":e0", averaging_cycles=1,
                 tau_s=30., adev_ppm=.3, hdev_ppm=.4, allan_pairs=50,
                 hadamard_triples=40, disjoint_allan_spans=spans,
                 disjoint_hadamard_spans=spans)
            for group, spans in (("group-0001", 100), ("group-0007", 19))]
    pd.DataFrame(rows).to_csv(csv / "shared_swing_stability_local.csv", index=False)
    out = tmp_path / "out"
    text = stability_for_selection(run, [dict(id="part-0007")], out)
    assert "No averaging time has 20 disjoint Allan spans" in text
    assert not (out / "assets/charts/all/selected_complete_cycle_stability.png").exists()
    local = pd.read_csv(out / "assets/charts/all/selected_stability_local.csv")
    assert set(local.report_id) == {"group-0007"}
