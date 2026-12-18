"""Synthetic count and ratio geometry, independent of private captures."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.dual_pps.width_visuals import prepare_width_data, write_width_figures


def measurements():
    pps = np.array([15_999_984, 15_999_985, 15_999_984, 15_999_985, 15_999_984])
    high = np.array([1_599_998, 1_599_998, 1_599_997, 1_599_998, 1_599_998])
    low = np.array([14_399_986, 14_399_987, 14_399_987, 14_399_986, 14_399_986])
    widths = pd.DataFrame({"pps_index": np.arange(5), "elapsed_seconds": np.arange(5),
        "high_ticks": high, "low_ticks": low,
        "high_calibrated_ns": high * 1e9 / pps, "low_calibrated_ns": low * 1e9 / pps})
    return {"core_pulse_widths": widths, "core_pps_intervals": pd.DataFrame({
        "pps_index": np.arange(5), "interval_ticks": pps})}


def test_raw_counts_keep_integer_reference_and_ratio_combinations_remain_fractional():
    tables = measurements()
    original = {key: frame.copy(deep=True) for key, frame in tables.items()}
    result = prepare_width_data(tables, 16_000_000)
    high, low = (result["levels"][level] for level in ("high", "low"))
    assert high["reference_count"] == 1_599_998
    assert low["reference_count"] == 14_399_986
    assert high["raw"].relative_counts.tolist() == [0, 0, -1, 0, 0]
    assert high["distribution"].sum() == 5
    assert len(high["normalized"]) == 5
    combos = result["combinations"]
    assert len(combos.loc[combos.level.eq("HIGH")]) == 3
    assert len(combos.loc[combos.level.eq("LOW")]) == 4
    h = combos.loc[(combos.level == "HIGH") & (combos.pps_count == 15_999_984)
                   & (combos.width_count == 1_599_998)].iloc[0]
    expected = (1_599_998 * 1e9 / 15_999_984 - np.median(
        tables["core_pulse_widths"].high_calibrated_ns)) / 62.5
    assert h.relative_nominal_cycles == pytest.approx(expected, abs=1e-12)
    assert h.relative_nominal_cycles != round(h.relative_nominal_cycles)
    for key, frame in original.items():
        pd.testing.assert_frame_equal(tables[key], frame)


def test_raw_and_complete_populations_remain_separate_and_ambiguous_denominators_unavailable():
    tables = measurements()
    tables["core_pulse_widths"].loc[4, "high_calibrated_ns"] = np.nan
    result = prepare_width_data(tables, 16_000_000)
    assert len(result["levels"]["high"]["raw"]) == 5
    assert len(result["levels"]["high"]["normalized"]) == 4
    assert result["combinations"].loc[result["combinations"].level.eq("HIGH"), "count"].sum() == 4
    tables["core_pps_intervals"] = pd.concat([tables["core_pps_intervals"],
                                             tables["core_pps_intervals"].iloc[[0]]])
    assert prepare_width_data(tables, 16_000_000)["combinations"].empty


def test_figures_show_raw_counts_derived_cycles_time_scale_and_ratio_table(tmp_path):
    html = write_width_figures(tmp_path, measurements(), 16_000_000)
    assert "Raw sensor width counts" in html
    assert "equivalent nominal cycles" in html
    assert "one nominal cycle = 62.5 ns" in html
    assert "Observed normalisation count combinations" in html
    assert "finer hardware capture resolution" in html
    assert "width count ÷ local PPS count" in html
    for name in ("raw-pulse-widths.png", "pulse-widths.png"):
        assert (tmp_path / "plots" / name).stat().st_size > 1_000


def test_only_calibrated_fields_render_derived_plot_without_inventing_counts(tmp_path):
    frame = pd.DataFrame({"elapsed_seconds": [0, 1], "high_calibrated_ns": [100., 101.],
                          "low_calibrated_ns": [900., 899.]})
    result = prepare_width_data({"core_pulse_widths": frame}, 100_000)
    assert result["levels"]["high"]["raw"].empty
    assert result["combinations"].empty
    html = write_width_figures(tmp_path, {"core_pulse_widths": frame}, 100_000)
    assert (tmp_path / "plots/pulse-widths.png").is_file()
    assert not (tmp_path / "plots/raw-pulse-widths.png").exists()
    assert "Raw sensor width counts" not in html
    assert "Observed normalisation count combinations" not in html


def test_empty_and_invalid_nominal_inputs(tmp_path):
    assert write_width_figures(tmp_path, {}, 16_000_000) == ""
    assert write_width_figures(tmp_path, {}, None) == ""
    assert not (tmp_path / "plots").exists()
    for hz in (0, -1, np.nan, np.inf):
        with pytest.raises(ValueError, match="nominal_hz"):
            prepare_width_data({}, hz)


def test_raw_only_widths_and_missing_elapsed_do_not_invent_a_time_axis(tmp_path):
    tables = {"core_pulse_widths": pd.DataFrame({"high_ticks": [10, 11, np.nan, 10.5],
                                                 "low_ticks": [90, 89, 88, np.inf]})}
    result = prepare_width_data(tables, 100)
    assert len(result["levels"]["high"]["raw"]) == 2
    assert len(result["levels"]["low"]["raw"]) == 3
    html = write_width_figures(tmp_path, tables, 100)
    assert "Raw sensor width counts" in html
    assert "Local PPS-normalised widths" not in html


def test_missing_nominal_frequency_preserves_raw_counts_and_uses_ns_fallback(tmp_path):
    result = prepare_width_data(measurements(), None)
    assert result["levels"]["high"]["normalized"].equivalent_nominal_cycles.isna().all()
    assert result["combinations"].relative_nominal_cycles.isna().all()
    html = write_width_figures(tmp_path, measurements(), None)
    assert "Raw sensor width counts" in html
    assert "no equivalent-cycle scale is inferred" in html
    assert "one nominal cycle =" not in html
    assert (tmp_path / "plots/raw-pulse-widths.png").is_file()
    assert (tmp_path / "plots/pulse-widths.png").is_file()


def test_each_raw_panel_names_its_own_reference_and_zero_meaning(tmp_path, monkeypatch):
    import pendulum_analysis.dual_pps.report as report_module
    from pendulum_analysis.dual_pps.width_visuals import _raw_widths
    figures = []
    monkeypatch.setattr(report_module, '_figure',
                        lambda output,name,fig,caption: figures.append((fig,caption)) or caption)
    prepared = prepare_width_data(measurements(), 16_000_000)
    _raw_widths(tmp_path, prepared['levels'])
    fig,caption = figures[0]
    assert 'Reference = 1,599,998 cycles' in fig.axes[0].get_title()
    assert '0 = 1,599,998 cycles' in fig.axes[1].get_title()
    assert 'most frequent HIGH count' in fig.axes[1].get_title()
    assert 'Reference = 14,399,986 cycles' in fig.axes[2].get_title()
    assert '0 = 14,399,986 cycles' in fig.axes[3].get_title()
    assert 'most frequent LOW count' in fig.axes[3].get_title()
    assert 'not zero timing error' in caption and 'separate references' in caption
