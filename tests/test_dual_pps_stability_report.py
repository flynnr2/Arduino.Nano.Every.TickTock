"""Synthetic presentation of count arithmetic, temporal evidence and limitations."""
import numpy as np
import pandas as pd

from pendulum_analysis.dual_pps.stability_report import write_stability_section


def result():
    sd = float(np.sqrt(.5 * .5 * 4 / 3))
    populations = {
        "full": {"n": 8, "first_utc": "2035-02-03T00:00:01Z", "last_utc": "2035-02-03T00:00:08Z"},
        "previous_equal_length": {"n": 4, "first_utc": "2035-02-03T00:00:01Z",
            "last_utc": "2035-02-03T00:00:04Z", "requested_intervals": 4, "comparison_complete": True},
        "new": {"n": 4, "first_utc": "2035-02-03T00:00:05Z", "last_utc": "2035-02-03T00:00:08Z"},
    }
    mix = {key: {"n": value["n"], "mean_error_hz": -1.5, "sample_sd_hz": sd,
                 "minimum_integer_sd_hz": sd, "excess_variance_hz2": 0., "adjacent_counts_only": True}
           for key, value in populations.items()}
    longer = [{"population": key, "tau_seconds": tau, "allan_deviation_hz": .3 / tau,
               "gate_sd_hz": .2 / tau, "overlapping_pairs": 3, "disjoint_two_tau_windows": 2,
               "adequate_support": False, "gate_count": 4}
              for key in populations for tau in (1, 2)]
    event = {"event_id": "E1", "start_utc": "2035-02-03T00:00:05Z", "end_utc": "2035-02-03T00:00:06Z",
             "peak_utc": "2035-02-03T00:00:06Z", "elapsed_start_seconds": 4.5,
             "elapsed_end_seconds": 5.5, "departure_hz": -.1, "padding_seconds": 1,
             "overlaps_new": True}
    sensitivity = [{"population": "new", "event_id": "E1", "tau_seconds": 1,
                    "whole_allan_deviation_hz": .3, "diagnostic_allan_deviation_hz": .2,
                    "retained_intervals": 2, "excluded_intervals": 2, "diagnostic_terms": 1,
                    "diagnostic_disjoint_two_tau_windows": 1, "adequate_support": False}]
    return {"available": True, "populations": populations, "count_mix": mix,
            "longer_stability": longer, "excursions": [event], "excursion_sensitivity": sensitivity,
            "methods": ["Synthetic arithmetic"], "limitations": ["Shared reference"]}


def test_count_mix_and_temporal_statistics_are_separate_and_whole_window_primary(tmp_path):
    summary = result()
    html = write_stability_section(tmp_path, summary, {})
    assert "Integer-count minimum SD (Hz)" in html
    assert "Excess variance above minimum (Hz²)" in html
    assert "0.57735" in html
    assert "identical histograms can have different temporal stability" in html
    assert "does not prove that all physical variation is quantisation" in html
    assert "not an estimate of intrinsic TCXO noise" in html
    assert html.index("Whole-window longer-timescale measurements") < html.index("Diagnostic excursion sensitivity")
    assert "whole-window results remain primary" in html
    assert "gaps are never stitched together" in html
    assert "Limited coverage" in html
    assert (tmp_path / "plots/count-mix-and-stability.png").stat().st_size > 1000


def test_prefixed_pipeline_tables_are_rendered_without_modifying_them(tmp_path):
    summary = result()
    rows = pd.DataFrame([dict(row, population=key) for key, row in summary["count_mix"].items()])
    original = rows.copy(deep=True)
    rows.loc[rows.population.eq("new"), "sample_sd_hz"] = .75
    original = rows.copy(deep=True)
    histogram = pd.DataFrame([{"population": "new", "count": 100, "error_hz": -2, "n": 2, "percent": 50.}])
    html = write_stability_section(tmp_path, summary, {
        "stability_count_mix": rows, "stability_count_histogram": histogram,
    })
    assert "0.75" in html and "Observed integer-count populations" in html
    assert "Observed count mix" in html
    pd.testing.assert_frame_equal(rows, original)


def test_unavailable_metrics_are_not_rendered_as_healthy_measurements(tmp_path):
    html = write_stability_section(tmp_path, {"available": False, "reason": "No <qualified> intervals"}, {})
    assert "No &lt;qualified&gt; intervals" in html
    assert "Integer-count minimum SD (Hz)" not in html
    assert "<img" not in html
    assert not (tmp_path / "plots").exists()
    assert write_stability_section(tmp_path, {}, {}) == ""


def test_window_support_and_excursion_fields_are_escaped(tmp_path):
    summary = result()
    summary["populations"]["previous_equal_length"]["comparison_complete"] = False
    summary["populations"]["previous_equal_length"]["first_utc"] = "<script>bad()</script>"
    summary["excursions"][0]["event_id"] = "<img src=bad>"
    html = write_stability_section(tmp_path, summary, {})
    assert "Shorter available comparison" in html
    assert "<script>bad()</script>" not in html and "&lt;script&gt;bad()&lt;/script&gt;" in html
    assert "<img src=bad>" not in html and "&lt;img src=bad&gt;" in html
    assert "Shared reference" in html
    assert "not, by itself, evidence of sustained TCXO deterioration" in html


def test_plot_uses_published_whole_window_allan_not_diagnostic_exclusion(tmp_path, monkeypatch):
    import pendulum_analysis.dual_pps.report as report_module
    captured = []
    monkeypatch.setattr(report_module, "_figure", lambda output, name, fig, caption:
                        captured.append((fig, caption)) or caption)
    summary = result()
    html = write_stability_section(tmp_path, summary, {})
    figure, caption = captured[0]
    # Each population's first line retains its whole-window sequence.
    assert any(np.allclose(line.get_ydata(), [.3, .15]) for line in figure.axes[1].lines
               if len(line.get_ydata()) == 2)
    assert "without excluding flagged excursions" in caption
    assert "0.2" in html  # The separately labelled sensitivity table remains available.
