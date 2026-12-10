"""Synthetic evidence for shared mechanical phase products and their exports."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_swing import _collect
from pendulum_analysis.review import phase_diagnostics as phase_charts
from pendulum_analysis.review.phase_diagnostics import (
    complete_cycle_data, eligible_spots, full_phase_distribution_data,
    full_phase_distribution_ranges, phase_diagnostics, phase_history_exports, phase_history_table, phase_statistics,
)
from pendulum_analysis.review.phase_history import build_phase_history
from tests.test_pooled_swing import part


def products_with_spots(values, phases=None, ids=None, **extra):
    values = np.asarray(values, dtype=float)
    n = len(values)
    spots = pd.DataFrame(dict(report_id=ids if ids is not None else "a",
        analysis_epoch="a:e0", source_row=np.arange(n)+1, seq=np.arange(n),
        sequence_extended=np.arange(n), phase15=phases if phases is not None else np.arange(n) % 15,
        receipt_utc=1_790_000_000.+np.arange(n)*2, full_error_us=values,
        accepted_alignment=True, eligible=True))
    for column, value in extra.items():
        spots[column] = value
    return {"spots": spots}


def spots_history(products, **metadata):
    frame = products["spots"].assign(epoch=0, full_pps_s=lambda x: 2+x.full_error_us/1e6,
                                     calibrated_valid=lambda x: x.eligible,
                                     impulse_aligned=lambda x: x.accepted_alignment, **metadata)
    return build_phase_history([dict(id="a", settings=dict(swing_period_s=2, profile="synchronome"),
                                     frame=frame)], (0, 1))


def test_all_observation_weighting_does_not_average_recording_medians():
    products = products_with_spots([0]*9+[100], phases=[0]*10, ids=["a"]*9+["b"])
    spots = eligible_spots(products)
    stats = phase_statistics(spots)
    assert stats.phase.tolist() == list(range(15))
    assert stats.loc[0, "count"] == 10
    assert stats.loc[0, "median_us"] == 0
    assert stats.loc[0, "recordings"] == 2
    assert stats.loc[1:, "count"].eq(0).all()
    assert stats.loc[1:, "median_us"].isna().all()
    # A scope-filtered pool keeps only that scope's actual exposure.
    products["spots"] = products["spots"].loc[products["spots"].report_id.eq("b")]
    assert phase_statistics(eligible_spots(products)).loc[0, "median_us"] == 100


def test_missing_unanchored_invalid_and_nonfinite_phases_are_not_invented():
    products = products_with_spots([1, 2, 3, 4, 5, 6, np.nan, 8],
        phases=[0, 1, 15, -1, 2.5, 3, 4, 5],
        accepted_alignment=[True, False, True, True, True, True, True, True],
        eligible=[True, True, True, True, True, False, True, True])
    spots = eligible_spots(products)
    assert spots.phase15.tolist() == [0, 5]
    stats = phase_statistics(spots)
    assert stats["count"].sum() == 2
    assert stats.loc[stats["count"].eq(0), "median_us"].isna().all()


def test_histograms_share_group_axes_across_recordings_and_conserve_tails():
    # One large tail at each phase stays in the denominator and data export.
    phase = np.tile(np.arange(15), 1000)
    offsets = np.array([1400, 80, -140, -150, -110]+[-120]*10)
    values = np.repeat(np.linspace(-3, 3, 1000), 15)+offsets[phase]
    values[-15:] = 1e6
    spots = eligible_spots(products_with_spots(values, phase))
    ranges = full_phase_distribution_ranges(spots)
    data = full_phase_distribution_data(spots, ranges=ranges)
    assert [p["phase"] for p in data["panels"]] == list(range(15))
    assert data["count"] == 15000
    assert data["x_groups_us"]["0"][0] > 1300
    assert data["x_groups_us"]["1"][1] < 100
    assert np.ptp(data["x_groups_us"]["5–14"]) < np.ptp(data["x_groups_us"]["2–4"])
    for panel in data["panels"]:
        assert sum(panel["counts"])+panel["below_count"]+panel["above_count"] == panel["count"] == 1000
        assert panel["above_count"] == 1
    for start, end in ((2, 4), (5, 14)):
        for panel in data["panels"][start:end+1]:
            assert panel["edges_us"] == data["panels"][start]["edges_us"]
            assert panel["ylim_percent"] == data["panels"][start]["ylim_percent"]
    tails = full_phase_distribution_data(spots.tail(15), ranges=ranges)
    for panel, pooled in zip(tails["panels"], data["panels"]):
        assert panel["edges_us"] == pooled["edges_us"]
        assert panel["above_count"] == panel["count"] == 1
        assert sum(panel["counts"]) == 0
    json.dumps(data, allow_nan=False)


def test_history_preserves_real_extrema_source_ids_and_even_median():
    products = products_with_spots([10, 30, -5, 11], phases=[0]*4)
    history = phase_history_table(spots_history(products), "all")
    row, = history.itertuples(index=False)
    assert row.count == 4 and row.median_us == pytest.approx(10.5)
    assert (row.median_source_row, row.median_observed_us) == pytest.approx((1, 10))
    assert (row.min_source_row, row.min_seq, row.min_us) == pytest.approx((3, 2, -5))
    assert (row.max_source_row, row.max_seq, row.max_us) == pytest.approx((2, 1, 30))


def test_history_uses_phase_local_limits_and_flags_measured_extreme(tmp_path, monkeypatch):
    from matplotlib import pyplot as plt

    phases = np.tile([0, 1], 300)
    values = np.where(phases == 0, 1400., -100.)
    values[-1] = 1e5
    products = products_with_spots(values, phases=phases)
    history = phase_history_table(spots_history(products), "all")
    ranges = phase_charts._phase_central_ranges(eligible_spots(products))
    figures = []
    monkeypatch.setattr(phase_charts, "_save", lambda fig, _: figures.append(fig))
    phase_charts._history_chart(history, 300, tmp_path/"history.png", {}, ranges)

    fig, = figures
    try:
        first, second = fig.axes[:2]
        assert first.get_xlim() == second.get_xlim()
        assert first.get_ylim() == ranges[0]
        assert second.get_ylim() == ranges[1]
        assert second.get_ylim()[1] < 0
        assert not any(line.get_marker() == "^" for line in first.lines)
        assert any(line.get_marker() == "^" for line in second.lines)
        assert history.loc[history.phase15.eq(1), "max_us"].max() == pytest.approx(1e5)
    finally:
        plt.close(fig)


@pytest.mark.parametrize("column,values", [
    ("source_row", [1, 2, 5, 6]),
    ("sequence_extended", [1, 2, 5, 6]),
    ("receipt_utc", [100., 102., 101., 103.]),
    ("receipt_utc", [100., 102., 200., 202.]),
    ("calibration_counter_segment", [0, 0, 1, 1]),
    ("source_segment", ["a", "a", "b", "b"]),
    ("boundary", [False, False, True, False]),
])
def test_history_never_merges_across_continuity_boundaries(column, values):
    products = products_with_spots([0]*4, phases=[0]*4)
    history = phase_history_table(spots_history(products, **{column: values}), "all", weekly=True)
    assert history["count"].tolist() == [2, 2]
    assert history.run.nunique() == 2


def test_history_invalid_and_unanchored_rows_split_before_filtering():
    products = products_with_spots([10, 20, 30, 40], phases=[0]*4, eligible=[True, False, True, True])
    history = phase_history_table(spots_history(products), "all")
    assert history["count"].tolist() == [1, 2]
    assert history.run.nunique() == 2
    products["spots"]["accepted_alignment"] = False
    assert phase_history_table(spots_history(products), "all").empty


def test_native_complete_cycle_sums_and_local_baselines_are_preserved():
    a, b, unanchored = part("a", n=60), part("b", n=90, offset=1000), part("unknown", n=60, aligned=False)
    a["frame"] = a["frame"].drop(index=20)
    products = _collect([a, b, unanchored])
    cycles = complete_cycle_data(products)
    assert set(cycles.report_id) == {"a", "b"}
    assert len(cycles.loc[cycles.report_id.eq("a")]) == 3
    assert len(cycles.loc[cycles.report_id.eq("b")]) == 6
    assert cycles.loc[cycles.report_id.eq("a"), "run"].nunique() == 2
    for _, group in cycles.groupby("analysis_epoch"):
        values = group[[f"phase{p}_us" for p in range(15)]].to_numpy(float)
        departure = group[[f"phase{p}_departure_us" for p in range(15)]].to_numpy(float)
        np.testing.assert_allclose(values.sum(axis=1), group.cycle_error_us)
        np.testing.assert_allclose(departure, values-np.median(values, axis=0), atol=1e-9)
        np.testing.assert_allclose(departure.sum(axis=1), group.comparison_error_us, atol=1e-9)
    broken = {"cycles": cycles.copy()}
    broken["cycles"].loc[broken["cycles"].index[0], "cycle_error_us"] += 1
    with pytest.raises(ValueError, match="do not sum"):
        complete_cycle_data(broken)


def test_rendered_diagnostics_export_only_active_scope_and_every_supported_phase(tmp_path):
    a = part("selected", n=60)
    products = _collect([a])
    html = phase_diagnostics([a], products, tmp_path, "selected", {"selected": "#148080"})
    exports = phase_history_exports(build_phase_history([a], (0, 1)), tmp_path, "selected", {})
    folder = tmp_path/"assets/charts/selected"
    expected = ["full_phase_profile", "full_phase_recording_comparison", "full_phase_distributions",
                "full_phase_weekly_history", "full_phase_five_minute_history",
                "pooled_signed_cycle_nominal", "pooled_signed_cycle_comparison"]
    assert all((folder/f"{stem}.png").is_file() for stem in expected)
    exported = pd.read_csv(folder/"full_phase_observations.csv.gz")
    assert len(exported) == 60
    assert set(exported.report_id) == {"selected"}
    assert set(exported.phase15) == set(range(15))
    for mode in ("weekly", "five_minute"):
        history = pd.read_csv(folder/f"full_phase_{mode}_history.csv.gz")
        assert history["count"].sum() == len(exported)
        assert set(history.report_id) == {"selected"}
    cycles = pd.read_csv(folder/"pooled_signed_cycle_values.csv.gz")
    assert len(cycles) == 4 and set(cycles.report_id) == {"selected"}
    assert "25–75%" in html and "Five-minute" in exports
    assert "full_phase_five_minute_history.png" not in html
    assert "full_phase_distributions.json" in html
    assert "segment phase medians" in html
    assert not (tmp_path/"assets/charts/all").exists()


def test_unavailable_mechanical_data_is_explicit_and_writes_no_false_profile(tmp_path):
    a = part("unknown", n=30, aligned=False)
    html = phase_diagnostics([a], _collect([a]), tmp_path, "unknown", {})
    assert "No eligible impulse-aligned" in html
    assert not list(tmp_path.rglob("*.png"))


def test_recording_overlay_keeps_pooled_whiskers_and_group_limits(tmp_path, monkeypatch):
    from matplotlib import pyplot as plt

    offsets = np.array([1400, 80, -140, -150, -110]+[-120]*10)
    phase = np.tile(np.arange(15), 4)
    spots = eligible_spots(products_with_spots(offsets[phase]+np.repeat([0., 2., 8., 16.], 15),
        phases=phase, ids=np.repeat(['a', 'b'], 30)))
    pooled = phase_statistics(spots)
    recordings = pd.concat([phase_statistics(group).assign(report_id=pid)
                            for pid, group in spots.groupby('report_id')])
    figures = []
    monkeypatch.setattr(phase_charts, '_save', lambda fig, _: figures.append(fig))
    phase_charts._profile_charts(pooled, recordings, tmp_path, {}, {})

    try:
        base, overlay = figures
        for index, phases in enumerate(phase_charts.PROFILE_GROUPS):
            plain, combined = base.axes[index], overlay.axes[index]
            assert plain.get_ylim() == combined.get_ylim()
            assert plain.get_xticks().tolist() == list(phases)
            expected = pooled.loc[pooled.phase.isin(phases), ['q25_us', 'q75_us']].to_numpy()
            for axes in (plain, combined):
                whiskers = axes.containers[0][2][0].get_segments()
                np.testing.assert_allclose(np.asarray(whiskers)[:, :, 1], expected)
            assert sum(line.get_marker() == 'o' for line in combined.lines) == 2
    finally:
        for fig in figures:
            plt.close(fig)


def test_active_phase_view_selects_one_profile_and_one_baseline(tmp_path, monkeypatch):
    a, b = part('a', n=60), part('b', n=30, offset=1000)
    # The plotting test checks the artists. Here the report controls and export links matter.
    monkeypatch.setattr(phase_charts, '_profile_charts', lambda *args: None)
    monkeypatch.setattr(phase_charts, '_distribution_chart', lambda *args: None)
    monkeypatch.setattr(phase_charts, '_cycle_charts', lambda *args: None)
    all_views = phase_diagnostics([a, b], _collect([a, b]), tmp_path, 'all', {})
    assert all_views.count('data-chart-switcher') == 2
    assert 'data-chart-view="pooled"><figure>' in all_views
    assert 'data-chart-view="recordings" hidden><figure>' in all_views
    assert 'data-chart-view="nominal"><figure>' in all_views
    assert 'data-chart-view="segment" hidden><figure>' in all_views
    assert '<details><summary>Distributions at all 15 period positions</summary>' in all_views
    for suffix in ('nominal', 'comparison'):
        assert f'href="assets/charts/all/pooled_signed_cycle_{suffix}.png"' in all_views

    single = phase_diagnostics([a], _collect([a]), tmp_path, 'a', {})
    assert single.count('data-chart-switcher') == 1
    assert 'Add recording medians' not in single
    assert 'href="assets/charts/a/full_phase_recording_comparison.png"' in single
