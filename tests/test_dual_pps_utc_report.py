"""Synthetic UTC report populations, evidence boundaries and rendering."""
from html.parser import HTMLParser

import pandas as pd
import pytest

from pendulum_analysis.dual_pps.report import write_report
from pendulum_analysis.dual_pps.utc import analyze_utc_receipts
from pendulum_analysis.dual_pps.utc_report import (
    _current_rows, _prepare_rows, write_utc_section,
)


class Markup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def capture():
    start = pd.Timestamp("2032-03-04T05:06:00Z")
    utc = [start + pd.Timedelta(seconds=i) for i in range(12)]
    lag = [10, 40, 70, 100, 130, 160, 190, 20, 50, 80, 110, 140]
    return pd.DataFrame({
        "seq": range(100, 112), "pps_utc": utc, "pps_utc_source": "nmea_rmc",
        "receipt_utc": [stamp + pd.Timedelta(milliseconds=delay) for stamp, delay in zip(utc, lag)],
        "receipt_mono_ms": [i * 1000 + delay for i, delay in enumerate(lag)],
    })


def test_utc_section_in_health_tab_renders_figures_statistics_and_exports(tmp_path):
    result = analyze_utc_receipts(capture(), after_seq=105)
    tables = {"utc_" + key: frame for key, frame in result["tables"].items()}
    (tmp_path / "csv").mkdir()
    result["tables"]["rows"].to_csv(tmp_path / "csv/utc_rows.csv", index=False)
    report = write_report(tmp_path, {"utc_receipts": result["summary"]}, tables)
    html = report.read_text()
    elements = Markup(html).elements
    assert len([attrs for _, attrs in elements if attrs.get("role") == "tab"]) == 4
    assert html.index('id="panel-health"') < html.index('id="utc-receipt-analysis"')
    assert "Mean lag (ms)" in html and "p95 lag (ms)" in html
    assert "Wall-clock receipt intervals" in html and "Monotonic receipt intervals" in html
    assert "New data since baseline" in html
    assert "cannot certify absolute UTC phase" in html
    assert 'href="csv/utc_rows.csv"' in html
    assert len([attrs for tag, attrs in elements if tag == "img"]) == 2
    for name in ("utc-receipt-current", "utc-receipt-history"):
        assert (tmp_path / "plots" / f"{name}.png").stat().st_size > 1_000


def test_recent_chart_population_uses_time_not_count_of_rows():
    rows = _prepare_rows(pd.DataFrame({
        "pps_utc": ["2032-01-01T00:00:00Z", "2032-01-01T02:00:00Z", "2032-01-01T02:00:01Z"],
        "receipt_minus_pps_ms": [20, 30, 40],
    }))
    selected, title = _current_rows(rows, 3600)
    assert title == "Latest retained hour"
    assert selected.index.tolist() == [1, 2]
    selected, title = _current_rows(rows, 1)
    assert selected.index.tolist() == [2]
    assert title == "Latest retained 1 second"


def test_missing_utc_cells_produce_no_timing_figures_or_invented_lag(tmp_path):
    result = analyze_utc_receipts(pd.DataFrame({"seq": [1, 2], "pps_utc": ["", ""]}))
    html = write_utc_section(tmp_path, result)
    assert "UTC-label check" in html
    assert "—" in html
    assert "<img" not in html
    assert not (tmp_path / "plots").exists()


def test_recorder_context_and_clock_regimes_are_escaped_and_not_assumed(tmp_path):
    result = analyze_utc_receipts(capture(), clock_boundaries=[{
        "utc": "2032-03-04T05:06:04Z", "label": "</td><script>invalid()</script>",
    }])
    html = write_utc_section(tmp_path, result)
    assert "The logger uses a 0.2 s" not in html and "Mac wall clock" not in html
    assert "<script>invalid()</script>" not in html
    assert "&lt;script&gt;invalid()&lt;/script&gt;" in html
    html = write_utc_section(tmp_path, result, context={"reader": "read(4096)", "read_timeout_seconds": .2})
    assert "Declared recorder and host-clock context" in html and '0.2' in html


def test_minimal_row_tables_do_not_require_optional_monotonic_columns(tmp_path):
    result = {"summary": {"coverage": {"rows": 2}, "recent": {"seconds": 120}}, "tables": {
        "rows": pd.DataFrame({"pps_utc": ["2032-01-01T00:00:00Z", "2032-01-01T00:00:01Z"],
                              "receipt_minus_pps_ms": [20, 30]}),
    }}
    html = write_utc_section(tmp_path, result)
    assert "Latest retained 120 seconds" in html
    assert (tmp_path / "plots/utc-receipt-current.png").is_file()


def test_monotonic_reset_starts_a_separate_cumulative_comparison():
    rows = _prepare_rows(pd.DataFrame({
        "pps_utc": ["2032-01-01T00:00:00Z", "2032-01-01T00:00:01Z", "2032-01-01T00:00:02Z"],
        "receipt_utc": ["2032-01-01T00:00:00.1Z", "2032-01-01T00:00:01.1Z", "2032-01-01T00:00:02.1Z"],
        "receipt_mono_ms": [1000, 2000, 10], "monotonic_reset": [False, False, True],
    }))
    assert rows.monotonic_segment.tolist() == [0, 0, 1]
    assert rows.wall_minus_mono_cumulative_ms.tolist() == [0, 0, 0]


def test_excluded_rows_do_not_set_plot_anchor_or_enter_current_population():
    raw = pd.DataFrame({
        "pps_utc": ["2032-01-01T00:00:00Z", "2032-01-01T00:00:01Z", "2032-01-01T00:00:02Z"],
        "receipt_utc": ["2031-12-31T23:59:59Z", "2032-01-01T00:00:01.025Z", "2032-01-01T00:00:02.030Z"],
        "receipt_mono_ms": [1000, 2025, 3030],
        "receipt_minus_pps_ms": [-1000, 25, 30],
        "is_new": [True, True, True],
        "analysis_included": [False, True, True],
    })
    before = raw.copy(deep=True)
    rows = _prepare_rows(raw)
    assert rows.index.tolist() == [1, 2]
    assert rows.apparent_lag_ms.tolist() == [25, 30]
    assert rows.wall_minus_mono_cumulative_ms.tolist() == pytest.approx([0, 0], abs=1e-9)
    selected, _ = _current_rows(rows, 3600)
    assert selected.index.tolist() == [1, 2]
    pd.testing.assert_frame_equal(raw, before)


def test_selected_report_excludes_old_lag_and_cross_boundary_interval_from_figures(tmp_path, monkeypatch):
    from pendulum_analysis.dual_pps import utc_report
    rows = pd.DataFrame({
        "pps_utc": ["2032-01-01T00:00:00Z", "2032-01-01T00:00:01Z", "2032-01-01T00:00:02Z"],
        "receipt_minus_pps_ms": [-1000, 25, 30],
        "seq_delta": [None, 1, 1],
        "mono_interval_minus_utc_ms": [None, 10000, 5],
        "analysis_included": [False, True, True],
        "interval_analysis_included": [False, False, True],
        "is_new": [True, True, True],
    })
    figures = {}
    def keep_figure(output, name, figure, caption):
        figures[name] = (figure, caption)
        return '<figure></figure>'
    monkeypatch.setattr(utc_report, '_figure', keep_figure)
    result = {"summary": {
        "selection": {"analysis_start_utc": "2032-01-01T00:00:01Z", "source_rows": 3,
                      "included_rows": 2, "excluded_rows": 1,
                      "first_included_pps_utc": "2032-01-01T00:00:01Z",
                      "last_included_pps_utc": "2032-01-01T00:00:02Z"},
        "coverage": {"rows": 2}, "recent": {"seconds": 3600},
        "full": {"rows": 2, "valid_labels": 2, "apparent_lag_ms": {"mean": 27.5}},
    }, "tables": {"rows": rows}}
    html = write_utc_section(tmp_path, result)
    assert 'Selected UTC analysis period' in html
    assert 'Full history (mixed clock regimes)' not in html
    assert 'Original source rows retained' in html
    timeline, caption = figures['utc-receipt-history.png']
    assert timeline.axes[0].get_title().endswith('selected period')
    assert timeline.axes[0].collections[0].get_offsets()[:, 1].tolist() == [25, 30]
    assert 'Earlier raw rows are retained but excluded' in caption
    current, _ = figures['utc-receipt-current.png']
    assert sum(p.get_height() for p in current.axes[3].patches) == 1
    assert current.axes[3].get_xlim()[1] < 10000


def test_selection_with_no_included_rows_has_no_timing_figures(tmp_path):
    result = {"summary": {"selection": {"analysis_start_utc": "2032-01-02T00:00:00Z",
        "source_rows": 1, "included_rows": 0, "excluded_rows": 1}, "coverage": {"rows": 0}},
        "tables": {"rows": pd.DataFrame({"pps_utc": ["2032-01-01T00:00:00Z"],
            "receipt_minus_pps_ms": [-1000], "analysis_included": [False]})}}
    html = write_utc_section(tmp_path, result)
    assert '<img' not in html
    assert 'Original source rows retained' in html
    assert 'Selected UTC analysis period' not in html  # No populated statistics table row.


def test_selected_core_result_renders_without_earlier_clock_error(tmp_path):
    source = capture()
    source.loc[:5, 'receipt_utc'] = [stamp-pd.Timedelta(seconds=1)
                                   for stamp in source.loc[:5, 'pps_utc']]
    before = source.copy(deep=True)
    result = analyze_utc_receipts(source, after_seq=105,
                                 analysis_start_utc='2032-03-04T05:06:06Z')
    html = write_utc_section(tmp_path, result)
    assert 'Full history (mixed clock regimes)' not in html
    assert 'Selected UTC analysis period' in html
    assert '-1000' not in html
    assert len(result['tables']['rows']) == 12
    assert result['summary']['selection']['excluded_rows'] == 6
    assert result['summary']['full']['negative_apparent_lags'] == 0
    assert _prepare_rows(result['tables']['rows']).apparent_lag_ms.min() >= 0
    pd.testing.assert_frame_equal(source, before)


def test_monotonic_reset_on_excluded_row_still_breaks_plot_segments():
    rows = _prepare_rows(pd.DataFrame({
        "pps_utc": ["2032-01-01T00:00:00Z", "", "2032-01-01T00:00:02Z"],
        "receipt_utc": ["2032-01-01T00:00:00.1Z", "2032-01-01T00:00:01.1Z", "2032-01-01T00:00:02.1Z"],
        "receipt_mono_ms": [1000, 10, 1010],
        "monotonic_reset": [False, True, False],
        "analysis_included": [True, False, True],
    }))
    assert rows.index.tolist() == [0, 2]
    assert rows.monotonic_segment.tolist() == [0, 1]
    assert rows.wall_minus_mono_cumulative_ms.tolist() == [0, 0]
