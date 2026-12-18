"""Exact raw populations and gate averages remain distinct in frequency plots."""
from unittest.mock import patch

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from pendulum_analysis.dual_pps.frequency_visuals import prepare_frequency_data, write_frequency_figure


def tables():
    return {
        "core_pps_intervals": pd.DataFrame({
            "qualified": [True, "true", "True", "1", False, "False", True, True],
            "elapsed_midpoint_seconds": [.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5, np.inf],
            "interval_error_hz": [-16, -15, -16, -17, -50, -60, -100, -16],
            "sequence_step": [1, 1, 1, 1, 1, 1, 2, 1],
        }),
        "core_gnss_gates": pd.DataFrame({
            "gate_seconds": [1, 60, 300, 1000, 10],
            "elapsed_midpoint_seconds": [.5, 30, 150, 500, 5],
            "direct_error_hz": [-16, -15.8, -15.9, -15.85, -15.7],
            "ir_minus_direct_hz": [0, 1/60, -1/300, 1/1000, 0],
        }),
    }


def test_raw_support_and_distribution_are_exact_and_inputs_unchanged():
    source = tables()
    before = {name: frame.copy(deep=True) for name, frame in source.items()}
    data = prepare_frequency_data(source)
    assert data["raw"].interval_error_hz.tolist() == [-16, -15, -16, -17]
    assert data["distribution"].to_dict("records") == [
        {"error_hz": -17, "count": 1, "percent": 25.0},
        {"error_hz": -16, "count": 2, "percent": 50.0},
        {"error_hz": -15, "count": 1, "percent": 25.0},
    ]
    assert data["gate_durations"] == [60, 300, 1000]
    for name, frame in before.items():
        assert_frame_equal(source[name], frame)


def test_plot_passes_every_raw_point_and_reports_units_and_percentages(tmp_path):
    seen = {}
    def capture(output, name, fig, caption):
        seen.update(name=name, fig=fig, caption=caption)
        return caption
    with patch("pendulum_analysis.dual_pps.report._figure", side_effect=capture):
        html = write_frequency_figure(tmp_path, tables())
    raw, distribution, direct, difference = seen["fig"].axes
    np.testing.assert_array_equal(raw.collections[0].get_offsets()[:, 1], [-16, -15, -16, -17])
    assert sum(bar.get_width() for bar in distribution.patches) == 100
    assert "Count error" in raw.get_ylabel() and "Hz" in raw.get_ylabel()
    assert "millihertz" in difference.get_ylabel()
    assert "Gate averages" not in raw.get_title()
    assert len(direct.collections) == 3
    assert "1\n(25.00%)" in [label.get_text() for label in distribution.texts]
    assert "no averaging" in html and "one cycle" in html


def test_raw_only_and_gate_only_fallbacks_and_empty_input(tmp_path):
    source = tables()
    raw = write_frequency_figure(tmp_path / "raw", {"core_pps_intervals": source["core_pps_intervals"]})
    assert "data:image/png;base64" in raw
    assert (tmp_path / "raw/plots/gnss-gates.png").stat().st_size > 1000
    gates = source["core_gnss_gates"].drop(columns="ir_minus_direct_hz")
    assert write_frequency_figure(tmp_path / "gates", {"core_gnss_gates": gates})
    assert write_frequency_figure(tmp_path / "empty", {}) == ""
    assert not (tmp_path / "empty").exists()


def test_nonfinite_and_missing_columns_are_unavailable():
    source = tables()
    source["core_pps_intervals"]["interval_error_hz"] = np.nan
    source["core_gnss_gates"]["direct_error_hz"] = np.nan
    source["core_gnss_gates"]["ir_minus_direct_hz"] = np.nan
    data = prepare_frequency_data(source)
    assert data["raw"].empty and data["distribution"].empty and data["gates"].empty
    assert prepare_frequency_data({"core_pps_intervals": pd.DataFrame({"qualified": [True]})})["raw"].empty
