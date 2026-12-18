from html.parser import HTMLParser

import pandas as pd

from pendulum_analysis.dual_pps.report import write_report


class ReportMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def role(self, role):
        return [attrs for _, attrs in self.elements if attrs.get("role") == role]


def test_report_tabs_and_exports_escape_optional_evidence(tmp_path):
    (tmp_path / "csv").mkdir()
    (tmp_path / "csv/core_pairs.csv").write_text("pps_seq\n1\n")
    (tmp_path / "summary.json").write_text("{}\n")
    report = write_report(tmp_path, {
        "core": {"nominal_hz": 100_000, "coverage": {"paired_rises": 1}},
        "provenance": {"operator_notes": "</pre><img src='invalid'>"},
    }, {"core_pairs": pd.DataFrame(), "core_latency": pd.DataFrame()})

    html = report.read_text(encoding="utf-8")
    markup = ReportMarkup(html)
    tabs, panels = markup.role("tab"), markup.role("tabpanel")
    assert len(tabs) == len(panels) == 4
    assert [tab["aria-controls"] for tab in tabs] == [panel["id"] for panel in panels]
    assert [panel["aria-labelledby"] for panel in panels] == [tab["id"] for tab in tabs]
    assert [tab["aria-selected"] for tab in tabs] == ["true", "false", "false", "false"]
    assert 'href="summary.json"' in html
    assert 'href="csv/core_pairs.csv"' in html
    assert 'href="csv/core_latency.csv"' not in html
    assert "</pre><img src='invalid'>" not in html
    assert "&lt;/pre&gt;&lt;img" in html
    assert "Production timescale residuals" not in html


def test_report_charts_and_residual_populations(tmp_path):
    statistics = {"n": 2, "mean": 5, "sd": 2, "rms": 5.2}
    production = {"production_residual_ns": statistics}
    summary = {
        "core": {"nominal_hz": 16_000_000, "coverage": {"paired_rises": 2}},
        "metrology": {
            "intervals": 2,
            "continuity_segments": 2,
            "channels": {"direct": production},
            "window_comparison": {"common_interval_count": 2},
        },
        "baseline": {"cutoff_seq": 2, "prefix_verified": True, "previous": {}, "new": {}},
        "features": {"available": True, "selected_dips": [
            {"elapsed_midpoint_seconds": 400, "departure_hz": -.03},
        ]},
    }
    tables = {
        "core_pairs": pd.DataFrame({"pps_seq": [1, 2], "delta_ticks": [-1, 0]}),
        "core_gnss_gates": pd.DataFrame({
            "gate_seconds": [2, 2], "elapsed_midpoint_seconds": [1, 3],
            "direct_error_hz": [-3, -4], "ir_minus_direct_hz": [.5, 0],
        }),
        "core_pps_intervals": pd.DataFrame({
            "qualified": [True, True], "elapsed_midpoint_seconds": [.5, 1.5],
            "interval_error_hz": [-2, -4],
        }),
        "core_allan": pd.DataFrame({
            "tau_seconds": [1,100], "overlapping_allan_deviation_hz": [.3,.01],
            "adequate_support": [True,False],
        }),
        "core_pulse_widths": pd.DataFrame({
            "elapsed_seconds": [0, 1], "high_calibrated_ns": [1e8, 1e8 + 12],
            "low_calibrated_ns": [9e8, 9e8 - 12],
        }),
        "core_latency": pd.DataFrame({
            "elapsed_seconds": [0, 1], "pps_latency_us": [1, 4], "ir_latency_us": [None, 12],
        }),
        "metrology_interval_residuals": pd.DataFrame({
            "segment": [0, 1], "elapsed_seconds": [1, 3],
            "direct_corrected_residual_ns": [3, 7], "ir_corrected_residual_ns": [3, 6],
        }),
        "metrology_gate_statistics": pd.DataFrame([
            {"gate_seconds": 1, "channel": "direct", "method": "production",
             "n": 2, "mean_ns": 5, "sd_ns": 2, "rms_ns": 5.2},
        ]),
        "metrology_window_comparison": pd.DataFrame([
            {"window_seconds": 7, "metric": "held_out_phase_prediction", "sd_ns": 4, "n": 2},
        ]),
        "feature_rate_autocorrelation": pd.DataFrame({
            "run": [0, 0], "lag_minutes": [1, 2], "correlation": [.1, -.2],
        }),
    }

    report = write_report(tmp_path, summary, tables)
    html = report.read_text(encoding="utf-8")
    assert "Production timescale residuals" in html
    assert "Held-out phase prediction" in html
    assert "Baseline comparison" in html
    assert "Frequency excursions and recurrence" in html
    assert "Mean (ns)" in html and "SD (ns)" in html and "RMS (ns)" in html
    assert len([attrs for tag, attrs in ReportMarkup(html).elements if tag == "img"]) == 8
    assert "data:image/png;base64,iVBOR" in html
    for name in ("gnss-gates", "stability", "pulse-widths", "path-comparison", "service-latency",
                 "production-residuals", "production-residual-gates", "rate-autocorrelation"):
        assert (tmp_path / "plots" / f"{name}.png").stat().st_size > 1_000
    scatter = tmp_path / "plots/individual-pps-scatter.png"
    assert not scatter.exists()
    assert 'every' in html.lower() and 'equivalent cycles' in html.lower()

    write_report(tmp_path, {"provenance": {"raw_scatter": True}}, {
        "core_pps_intervals": tables["core_pps_intervals"],
    })
    assert not scatter.exists()
    assert (tmp_path / "plots/gnss-gates.png").stat().st_size > 1_000


def test_corrected_residual_cycles_and_phase_segments_preserve_measured_values(tmp_path, monkeypatch):
    import numpy as np
    import pendulum_analysis.dual_pps.report as report_module
    captured = []
    monkeypatch.setattr(report_module, '_figure', lambda output,name,fig,caption: captured.append((fig,caption)) or caption)
    frame = pd.DataFrame({
        'segment':[0,0,1], 'elapsed_seconds':[1,2,4],
        'direct_corrected_residual_ns':[62.5,-125,31.25],
        'ir_corrected_residual_ns':[0,62.5,-62.5],
    })
    original = frame.copy(deep=True)
    report_module._residual_figure(tmp_path, {'metrology_interval_residuals':frame}, 16_000_000)
    fig,caption = captured[0]
    np.testing.assert_array_equal(fig.axes[0].collections[0].get_offsets()[:,1], [1,-2,.5])
    np.testing.assert_array_equal(fig.axes[1].lines[0].get_ydata(), [0,1,-1])
    np.testing.assert_array_equal(fig.axes[1].lines[1].get_ydata(), [0,.5])
    assert '62.5 ns' in caption and 'derived' in caption
    pd.testing.assert_frame_equal(frame, original)


def test_path_primary_axis_retains_ticks_with_nominal_time_scale(tmp_path, monkeypatch):
    import numpy as np
    import pendulum_analysis.dual_pps.report as report_module
    captured = []
    monkeypatch.setattr(report_module, '_figure', lambda output,name,fig,caption: captured.append((fig,caption)) or caption)
    pairs = pd.DataFrame({'pps_seq':[1,2,3], 'delta_ticks':[-2,-1,-1]})
    report_module._path_figure(tmp_path, {'core_pairs':pairs}, 10_000_000)
    fig,caption = captured[0]
    np.testing.assert_array_equal(fig.axes[0].collections[0].get_offsets()[:,1],[-2,-1,-1])
    assert 'capture ticks' in fig.axes[0].get_ylabel() and '100 ns' in caption
