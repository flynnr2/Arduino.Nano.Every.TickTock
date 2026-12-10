"""Absolute motion pooling follows mechanical phase, independent of source side."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.half_phase_chart import motion_phase_charts, motion_phase_summary, _render_phase_points


def _passages():
    return pd.DataFrame([
        dict(part=part, phase=phase, side=side, speed_mm_s=speed, amplitude_deg=speed / 10)
        for part, phase, side, speed in [
            ("a", 0, "tick", 1.), ("a", 0, "tick", 2.),
            ("a", 0, "tick", 3.), ("a", 0, "tick", 4.),
            ("b", 0, "tock", 100.), ("b", 1, "tick", 20.),
            ("a", 4, "tick", 8.)]])


def test_motion_pools_individual_halves_instead_of_session_medians():
    points = motion_phase_summary(_passages(), "all", "speed_mm_s").set_index("phase")
    assert points.loc[0, "count"] == 5
    assert points.loc[0, "median_speed_mm_s"] == 3
    assert points.loc[0, "median_speed_mm_s"] != (2.5 + 100) / 2
    assert points.loc[0, "p25_speed_mm_s"] == 2
    assert points.loc[0, "p75_speed_mm_s"] == 4
    assert points.loc[0, "aligned_direction"] == "tick"
    assert points.loc[1, "aligned_direction"] == "tock"
    swapped = _passages()
    swapped["side"] = swapped.side.map({"tick": "tock", "tock": "tick"})
    pd.testing.assert_frame_equal(motion_phase_summary(swapped, "all", "speed_mm_s"),
                                  points.reset_index())


def test_scoped_amplitude_missing_values_and_exports(tmp_path):
    halves = _passages()
    halves.loc[0, "amplitude_deg"] = np.nan
    points = motion_phase_summary(halves, "a", "amplitude_deg").set_index("phase")
    assert points.loc[0, "count"] == 3
    assert points.loc[0, "median_amplitude_deg"] == .3
    html = motion_phase_charts(halves, tmp_path, "a")
    assert html.count("<figure>") == 2
    assert "absolute mm/s" in html
    assert "absolute degrees" in html
    for suffix, metric in (("speed", "speed_mm_s"), ("amplitude", "amplitude_deg")):
        base = tmp_path / "assets/charts/a" / f"mechanical_half_phase_{suffix}"
        assert base.with_suffix(".png").is_file()
        csv = pd.read_csv(base.with_suffix(".csv"))
        assert csv.phase.tolist() == [0, 4]
        assert {"count", "median_" + metric, "p25_" + metric, "p75_" + metric} <= set(csv)


def test_missing_phases_break_lines_and_legend_shows_styles(tmp_path, monkeypatch):
    from matplotlib import pyplot as plt
    captured = []
    monkeypatch.setattr(plt, "close", lambda figure: captured.append(figure))
    points = motion_phase_summary(_passages(), "all", "speed_mm_s")
    _render_phase_points(points, tmp_path / "chart.png", "speed_mm_s", "Speed (mm/s)")
    ax = captured[-1].axes[0]
    even_trace = next(line for line in ax.lines if len(line.get_xdata()) == 15 and line.get_xdata()[0] == 0)
    assert np.isnan(even_trace.get_ydata()[1])  # absent phase 2 separates phases 0 and 4
    handles = ax.get_legend().legend_handles
    assert [line.get_linestyle() for line in handles] == ["-", "--"]


def test_bad_phases_and_metrics_rejected():
    halves = _passages()
    halves.loc[0, "phase"] = 30
    with pytest.raises(ValueError, match="swing position"):
        motion_phase_summary(halves, "all", "speed_mm_s")
    with pytest.raises(ValueError, match="Unknown"):
        motion_phase_summary(_passages(), "all", "error")
