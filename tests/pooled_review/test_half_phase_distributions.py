"""Synthetic checks for pooled percentile windows and fully retained tails."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.half_phase_distributions import distribution_data, half_phase_distributions, shared_distribution_spec


def _halves():
    rows = []
    for phase in range(30):
        baseline = 8000 if phase % 2 == 0 else -8000
        offset = 120 if phase == 0 else 0
        for delta in (-2, -1, 0, 1, 2):
            rows.append(dict(part="a", phase=phase, error=baseline+offset+delta, reference=True))
    rows.append(dict(part="b", phase=0, error=8200, reference=False))
    return pd.DataFrame(rows)


def _percentile_halves():
    rows = []
    for phase in range(30):
        if phase == 0:
            values = np.tile([-2., -1., 0., 1., 2.], 1001)
        elif phase == 2:
            values = np.linspace(-.2, .2, 5001)
        elif phase == 3:
            values = np.linspace(14., 16., 401)
        else:
            values = np.linspace(-2., 2., 401)
        for value in values:
            rows.append(dict(part="a", phase=phase, error=value, reference=True))
    # A scope whose largest full-range bin is outside its primary window.
    for value in [0., 0., *([80.] * 20)]:
        rows.append(dict(part="b", phase=0, error=value, reference=False))
    halves = pd.DataFrame(rows)
    halves["source_row"] = np.arange(len(halves))
    halves["side"] = np.where(halves.phase.mod(2).eq(0), "left", "right")
    return halves


def _assert_scope_views(selected, data):
    for name in ("default", "all_common"):
        peaks = []
        for panel in data["panels"]:
            values = selected.loc[selected.phase.eq(panel["phase"]), "deviation_us"].to_numpy()
            view = panel["views"][name]
            lo, hi = view["xlim_us"]
            visible = values[(values >= lo) & (values <= hi)]
            expected, _ = np.histogram(visible, view["edges_us"])
            np.testing.assert_array_equal(view["counts"], expected)
            assert view["below_count"] == int((values < lo).sum())
            assert view["above_count"] == int((values > hi).sum())
            assert view["visible_count"] == len(visible) == sum(view["counts"])
            assert view["visible_count"] + view["below_count"] + view["above_count"] == panel["count"]
            assert view["edges_us"][0] == lo
            assert view["edges_us"][-1] == hi
            np.testing.assert_allclose(np.diff(view["edges_us"]), data["bin_width_us"])
            if len(values):
                # Denominator remains all phase observations, including clipped tails.
                peaks.append(max(expected, default=0) / len(values) * 108)
        expected_y = max(peaks, default=0) or 1.
        for panel in data["panels"]:
            assert panel["views"][name]["ylim_percent"] == pytest.approx([0., expected_y])
    assert data["ylim_percent"] == data["panels"][0]["views"]["default"]["ylim_percent"]


def test_baseline_is_one_pooled_constant_per_direction_not_phase_centering():
    selected, data = distribution_data(_halves(), "all")
    assert data["baseline_us"] == {"tick": 8000., "tock": -8000.}
    assert selected.loc[selected.phase.eq(0), "deviation_us"].median() > 100
    assert selected.loc[selected.phase.eq(1), "deviation_us"].median() == 0
    assert data["count"] == 151
    assert sum(sum(p["counts"]) for p in data["panels"]) == 151
    assert data["scale_rule"] == "pooled_phase_central_99_groups_0_1_and_2_29"
    assert data["quantile_probabilities"] == [.005, .995]
    assert len(data["panels"]) == 30
    assert selected.direction_reference_median_us.nunique() == 2


def test_primary_limits_envelope_each_pooled_phase_quantile_then_round_outward():
    halves = _percentile_halves()
    selected, data = distribution_data(halves, "all")
    width = data["bin_width_us"]
    for group, phases in (("0–1", range(2)), ("2–29", range(2, 30))):
        quantiles = []
        for phase in phases:
            expected = np.quantile(selected.loc[selected.phase.eq(phase), "deviation_us"], [.005, .995])
            np.testing.assert_allclose(data["pooled_phase_quantiles_us"][str(phase)], expected)
            quantiles.append(expected)
        low = min(q[0] for q in quantiles)
        high = max(q[1] for q in quantiles)
        expected = [np.floor(low / width) * width, np.ceil(high / width) * width]
        np.testing.assert_allclose(data["x_groups_us"][group], expected)
    # Unequal phase populations make pooled-group quantiles a different rule.
    pooled = np.quantile(selected.loc[selected.phase.ge(2), "deviation_us"], [.005, .995])
    assert data["x_groups_us"]["2–29"][1] > pooled[1]


def test_primary_ranges_and_bin_lattice_are_fixed_across_scopes_but_y_is_per_scope():
    halves = _percentile_halves()
    shared = shared_distribution_spec(halves)
    ys = {}
    for scope in ("all", "a", "b"):
        selected, data = distribution_data(halves, scope, shared)
        assert data is shared["summaries"][scope]
        assert data["bin_width_us"] == shared["bin_width_us"]
        for panel in data["panels"]:
            group = "0–1" if panel["phase"] < 2 else "2–29"
            assert panel["x_group"] == group
            assert panel["views"]["default"]["scale"] == f"Phases {group} x scale"
            assert panel["views"]["default"]["xlim_us"] == shared["x_groups_us"][group]
            assert panel["views"]["all_common"]["xlim_us"] == shared["xlim_us"]
            for edges in (panel["edges_us"], *(v["edges_us"] for v in panel["views"].values())):
                indices = np.asarray(edges) / data["bin_width_us"]
                np.testing.assert_allclose(indices, np.round(indices), atol=1e-7)
        _assert_scope_views(selected, data)
        ys[scope] = data["ylim_percent"][1]
    assert ys["a"] != ys["b"]
    _, b = distribution_data(halves, "b", shared)
    assert b["ylim_percent"][1] == pytest.approx(2 / 22 * 108)
    assert b["panels"][0]["views"]["all_common"]["ylim_percent"][1] == pytest.approx(20 / 22 * 108)


def test_scoped_counts_use_pooled_reference_and_missing_phases_remain_explicit():
    selected, data = distribution_data(_halves(), "b")
    assert selected.deviation_us.tolist() == [200]
    assert data["panels"][0]["count"] == 1
    assert all(p["count"] == 0 for p in data["panels"][1:])
    assert len(data["panels"]) == 30
    _assert_scope_views(selected, data)
    assert distribution_data(_halves().iloc[0:0], "unaligned")[1] is None


def test_reference_baseline_weights_individual_observations():
    halves = pd.DataFrame([
        dict(part="a", phase=0, error=value, reference=True) for value in (0., 1., 2., 3.)
    ] + [dict(part="b", phase=2, error=100., reference=True)])
    _, data = distribution_data(halves, "b")
    assert data["baseline_us"]["tick"] == 2.
    assert data["panels"][2]["median_us"] == 98.


def test_uncached_and_standalone_scopes_keep_pooled_limits_and_scope_y():
    halves = _percentile_halves()
    shared = shared_distribution_spec(halves, scopes=["a"])
    assert "b" not in shared["summaries"]
    for scope in ("a", "b"):
        selected, standalone = distribution_data(halves, scope)
        _, cached_or_fallback = distribution_data(halves, scope, shared)
        for left, right in zip(standalone["panels"], cached_or_fallback["panels"]):
            assert left["views"] == right["views"]
        _assert_scope_views(selected, cached_or_fallback)


def test_both_tail_sides_remain_in_full_histograms_with_exact_visible_counts():
    halves = _percentile_halves()
    for phase, error in ((1, -90.), (29, 90.)):
        halves.loc[len(halves)] = dict(part="tail", phase=phase, error=error, reference=False,
                                       source_row=len(halves), side="right")
    shared = shared_distribution_spec(halves)
    for scope in ("all", "a", "b", "tail"):
        selected, data = distribution_data(halves, scope, shared)
        for panel in data["panels"]:
            values = selected.loc[selected.phase.eq(panel["phase"]), "deviation_us"].to_numpy()
            expected, _ = np.histogram(values, panel["edges_us"])
            np.testing.assert_array_equal(panel["counts"], expected)
            assert sum(panel["counts"]) == len(values)
            assert panel["median_us"] == (float(np.median(values)) if len(values) else None)
            assert panel["mean_us"] == (float(np.mean(values)) if len(values) else None)
        _assert_scope_views(selected, data)
    _, tail = distribution_data(halves, "tail", shared)
    assert tail["panels"][1]["views"]["default"]["below_count"] == 1
    assert tail["panels"][29]["views"]["default"]["above_count"] == 1
    assert tail["ylim_percent"] == [0., 1.]


def test_exact_primary_boundary_values_are_visible_including_right_edge():
    halves = _percentile_halves()
    shared = shared_distribution_spec(halves)
    lo, hi = shared["x_groups_us"]["0–1"]
    selected, _ = distribution_data(halves, "all", shared)
    baseline = selected.loc[selected.phase.eq(0), "direction_reference_median_us"].iloc[0]
    for value in (lo, hi):
        halves.loc[len(halves)] = dict(part="boundary", phase=0, error=value + baseline,
                                      reference=False, source_row=len(halves), side="left")
    # Reuse the fixed pooled spec to exercise exact x-boundary membership.
    scoped, data = distribution_data(halves, "boundary", shared)
    view = data["panels"][0]["views"]["default"]
    assert view["visible_count"] == 2
    assert view["below_count"] == view["above_count"] == 0
    assert view["counts"][0] >= 1 and view["counts"][-1] >= 1
    _assert_scope_views(scoped, data)


def test_exports_preserve_all_readings_and_downloadable_outside_identities(tmp_path, monkeypatch):
    from pendulum_analysis.review import half_phase_distributions as module
    halves = _percentile_halves()
    selected, expected = distribution_data(halves, "all")
    seen = []
    monkeypatch.setattr(module, "_render", lambda data, path, view: seen.append(view))
    html = half_phase_distributions(halves, tmp_path, "all")
    assert seen == ["default", "all_common"]
    assert "mechanical_half_phase_distributions_outside.csv.gz" in html
    assert "<details>" not in html and html.count("<figure>") == 1
    base = tmp_path / "assets/charts/all"
    data = json.loads((base / "mechanical_half_phase_distributions.json").read_text())
    assert data == expected
    csv = pd.read_csv(base / "mechanical_half_phase_distributions_observations.csv.gz")
    assert len(csv) == len(halves)
    assert set(csv.source_row) == set(halves.source_row)
    outside = pd.read_csv(base / "mechanical_half_phase_distributions_outside.csv.gz")
    expected_rows = []
    for row in selected.itertuples():
        lo, hi = expected["x_groups_us"]["0–1" if row.phase < 2 else "2–29"]
        if row.deviation_us < lo or row.deviation_us > hi:
            expected_rows.append((row.source_row, row.part, row.phase, row.side,
                                  "below" if row.deviation_us < lo else "above"))
    actual_rows = list(outside[["source_row", "part", "phase", "side", "outside"]].itertuples(index=False, name=None))
    assert sorted(actual_rows) == sorted(expected_rows)
    assert len(outside) == sum(p["views"]["default"]["below_count"] + p["views"]["default"]["above_count"] for p in data["panels"])
    assert outside.deviation_us.max() == selected.deviation_us.max()


def test_absent_group_and_degenerate_windows_are_valid_and_missing_reference_is_unavailable():
    halves = _halves().loc[lambda x: x.phase.ge(2)]
    shared = shared_distribution_spec(halves)
    assert shared["x_groups_us"]["0–1"] == shared["xlim_us"]
    selected, data = distribution_data(halves, "all", shared)
    assert data["panels"][0]["count"] == data["panels"][1]["count"] == 0
    _assert_scope_views(selected, data)
    flat = pd.DataFrame([dict(part="a", phase=phase, error=0., reference=True) for phase in range(30)])
    selected, data = distribution_data(flat, "all")
    assert all(limits[1] - limits[0] >= data["bin_width_us"] for limits in data["x_groups_us"].values())
    _assert_scope_views(selected, data)
    halves = _halves()
    halves.loc[halves.phase.mod(2).eq(1), "reference"] = False
    assert distribution_data(halves, "all")[1] is None
    assert distribution_data(halves, "b")[1] is None
