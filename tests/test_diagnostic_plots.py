"""Verify the shared capture plots against synthetic timer coordinates."""
import base64
from pathlib import Path
import re
import struct

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis import diagnostic_plots as plots


@pytest.fixture
def traces():
    period = 2 ** 32
    channel = pd.DataFrame({
        "x": np.array([period - 150, period - 150, period - 149, period - 148,
                       period - 147, period - 146, period - 144, period - 1,
                       180, 181, period - 151, 32768, 0], dtype=np.uint32),
        "l": np.array([40, 40, 40, 40, 40, 40, 50, 40, 65535, 45, 200, 40, 0],
                      dtype=np.uint16),
        "c": np.array([0, 0, 1, 65535, 1, 0, 512, 0, 512, 0, 0, 65535, 2],
                      dtype=np.uint16),
    })
    return pd.concat([channel.assign(channel=name) for name in ("IR tick", "IR tock", "PPS trace")])


def _image_size(root, html):
    source = re.search(r'<img src="([^"]+)"', html).group(1)
    if source.startswith("data:image/png;base64,"):
        png = base64.b64decode(source.split(",", 1)[1])
    else:
        assert not Path(source).is_absolute()
        png = (root / source).read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


def test_all_views_share_panel_dimensions_and_population_rules(tmp_path, traces):
    before = traces.copy()
    sizes = []
    for view, make, expected in (
        ("pps", plots.make_pps_oscillator_plots, ["PPS trace"]),
        ("ir", plots.make_ir_oscillator_plots, ["IR tick", "IR tock"]),
        ("comparison", plots.make_comparison_plots, ["IR tick", "IR tock", "PPS trace"]),
    ):
        root = tmp_path / view / "nested"
        embedded = view == "pps"
        paired = make(traces, root, embedded=embedded)
        local = plots.make_capture_phase_plots(traces, root, view, embedded=embedded)
        assert len(paired["figures"]) == 2
        assert all(("data:image/png;base64," in html) == embedded
                   for html in [*paired["figures"], local["figure"]])
        common_size = _image_size(root, paired["figures"][0])
        assert _image_size(root, paired["figures"][1]) == common_size
        assert _image_size(root, local["figure"]) == common_size
        sizes.append(common_size)

        metadata = paired["metadata"]
        assert metadata["baseline_mode_cycles"] == 40
        assert metadata["shoulder_cycles"] == [45, 140]
        assert metadata["near_wrap_phase_cycles"] == [-150, 180]
        assert metadata["wrap_latency_ceiling_cycles"] == 250
        assert metadata["full_histogram_logarithmic_tail"]
        assert metadata["shared_max_exact_coordinate_captures"] == 2
        assert [row["channel"] for row in metadata["channels"]] == expected
        assert [row["channel"] for row in local["metadata"]["channels"]] == expected
        for row in metadata["channels"]:
            assert row["records"] == row["full_histogram_records"] == 13
            assert row["invalid_coordinate_records"] == 0
            assert row["near_wrap_records"] == 10
            assert row["away_wrap_records"] == 3
            assert row["near_wrap_plotted"] == 9
            assert row["near_wrap_above_latency_ceiling"] == 1
            assert row["wrap_distinct_phases"] == 8
            assert row["wrap_minimum_runs"] == 1
            assert row["shoulder_records"] == row["away_below_shoulder"] == row["away_above_shoulder"] == 1
        for result, links in ((paired, "exclusion_table"), (local, "support_links")):
            assert str(tmp_path) not in result[links]
            for filename in re.findall(r'href="([^"]+)"', result[links]):
                assert (root / filename).is_file()

    assert len({width for width, _ in sizes}) == 1
    first, second, third = [height for _, height in sizes]
    assert second > first
    assert second - first == pytest.approx(third - second, abs=1)
    pd.testing.assert_frame_equal(traces, before)


def test_exports_preserve_latency_tails_and_local_phase_gaps(tmp_path, traces):
    paired = plots.make_comparison_plots(traces, tmp_path, embedded=False)["metadata"]
    local = plots.make_capture_phase_plots(traces, tmp_path, "comparison", embedded=False)["metadata"]
    histogram = pd.read_csv(tmp_path / paired["histogram_csv"])
    wrap = pd.read_csv(tmp_path / paired["wrap_coordinates_csv"])
    bins = pd.read_csv(tmp_path / local["bins_csv"])
    coordinates = pd.read_csv(tmp_path / local["coordinates_csv"])
    assert histogram.away_from_wrap_captures.sum() == 9
    assert histogram.near_wrap_captures.sum() == wrap.captures.sum() == 30
    assert coordinates.captures.sum() == bins.captures.sum() == 39
    assert set(wrap.loc[~wrap.within_plot_latency_ceiling, "latency_cycles"]) == {65535}
    assert coordinates.loc[coordinates.latency_cycles.eq(65535), "captures"].sum() == 3
    first = wrap.loc[wrap.edge_phase_cycles.eq(-150)].set_index("channel")
    assert first.captures.eq(2).all()
    assert first.sample_time_cycles.to_dict() == {"IR tick": -106, "IR tock": -106, "PPS trace": -110}
    assert wrap.edge_phase_cycles.eq(-1).sum() == 3

    for row in local["channels"]:
        assert row["distinct_cap16"] == 5
        assert row["occupied_phase_bins"] == 3
        assert row["largest_unvisited_phase_gap"] == 65022
        assert row["max_exact_coordinate_captures"] == 4
        assert row["binned_median_points"] == row["binned_maximum_points"] == 3
    tick = bins.loc[bins.channel.eq("IR tick")].set_index("bin")
    assert tick.cap16_first.to_list() == list(range(0, 65536, 256))
    assert tick.cap16_last.to_list() == list(range(255, 65536, 256))
    assert tick.loc[1, "captures"] == 0
    assert pd.isna(tick.loc[1, "median_latency_cycles"])
    assert pd.isna(tick.loc[1, "maximum_latency_cycles"])
    assert tick.loc[2, "median_latency_cycles"] == 32792.5
    assert tick.loc[2, "maximum_latency_cycles"] == 65535
    assert tick.loc[255, "captures"] == 2


def test_each_shoulder_excludes_its_own_main_peak(tmp_path, monkeypatch):
    latencies = {
        "IR tick": [68] * 65 + [73] * 3 + [84] * 2,
        "IR tock": [68] * 65 + [73] * 4 + [92],
        "PPS trace": [79] * 100 + [83] * 8 + [84] * 2 + [96] * 3,
    }
    traces = pd.concat([pd.DataFrame({"channel": channel, "x": 200, "l": values, "c": 1})
                        for channel, values in latencies.items()], ignore_index=True)
    save_figure = plots._save_figure

    def check_shoulder(fig, root, name, caption, embedded):
        if name == "capture_latency":
            shoulders = fig.axes[1::2]
            assert [sum(bar.get_height() for bar in axis.patches) for axis in shoulders] == [5, 5, 5]
            assert [axis.get_ylim()[1] for axis in shoulders] == pytest.approx([4.48] * 3)
        return save_figure(fig, root, name, caption, embedded)

    monkeypatch.setattr(plots, "_save_figure", check_shoulder)
    paired = plots.make_comparison_plots(traces, tmp_path, embedded=False)
    assert paired["metadata"]["baseline_mode_cycles"] == 68
    assert paired["metadata"]["shoulder_cycles"] == [73, 96]
    populations = paired["metadata"]["channels"]
    assert [row["shoulder_baseline_cycles"] for row in populations] == [68, 68, 79]
    assert [row["shoulder_low_cycles"] for row in populations] == [73, 73, 84]
    assert [row["shoulder_records"] for row in populations] == [5, 5, 5]


@pytest.mark.parametrize(("maximum", "scale"), [(196, "linear"), (65535, "symlog")])
def test_full_latency_histogram_labels_its_left_edge(tmp_path, monkeypatch, maximum, scale):
    traces = pd.DataFrame({"channel": ["IR tick", "IR tock", "PPS trace"],
                           "x": [200, 300, 400], "l": [68, 68, maximum]})
    save_figure = plots._save_figure

    def check_ticks(fig, root, name, caption, embedded):
        if name == "capture_latency":
            axis = fig.axes[-2]
            assert axis.get_xscale() == scale
            assert axis.get_xlim()[0] == axis.get_xticks()[0] == 65
            assert axis.get_xticklabels()[0].get_text() == "65"
        return save_figure(fig, root, name, caption, embedded)

    monkeypatch.setattr(plots, "_save_figure", check_ticks)
    plots.make_comparison_plots(traces, tmp_path, embedded=False)


def test_invalid_integer_coordinates_are_counted_per_view(tmp_path):
    invalid = [-1, 65536, 3.5, None, np.nan, np.inf, True, 1 + 2j, "invalid"]
    data = pd.DataFrame({
        "channel": "PPS trace",
        "x": [0, 65535, 2 ** 32 - 1, 2 ** 32, *([7] * len(invalid))],
        "c": [0, 65535, -1, 1, *invalid],
        "l": [0, 0, 0, 0, *invalid],
    })
    result = plots.make_pps_oscillator_plots(data, tmp_path, embedded=False)
    local = plots.make_capture_phase_plots(data, tmp_path, "pps", embedded=False)
    for calls in (result, local):
        row = calls["metadata"]["channels"][0]
        assert row["input_records"] == 13
        assert row["records"] == 3
        assert row["invalid_coordinate_records"] == 10
    assert local["metadata"]["channels"][0]["largest_unvisited_phase_gap"] == 65533
    wrap = pd.read_csv(tmp_path / result["metadata"]["wrap_coordinates_csv"])
    assert wrap.set_index("edge_phase_cycles").captures.to_dict() == {-1: 2, 0: 1}


def test_phase_coverage_retains_samples_without_valid_latency(tmp_path):
    pairs = pd.DataFrame({"channel": "PPS trace", "c": [0, 4], "l": [50, 70]})
    coverage = pd.DataFrame({"channel": "PPS trace", "c": [0, 4, 1024, 65535, 65536]})
    result = plots.make_capture_phase_plots(
        pairs, tmp_path, "pps", embedded=False, phase_traces=coverage,
    )
    metadata = result["metadata"]
    row, = metadata["channels"]
    assert row["records"] == 4
    assert row["phase_coverage_invalid_records"] == 1
    assert row["phase_latency_records"] == row["phase_only_records"] == 2
    assert row["distinct_cap16"] == 4
    assert row["occupied_phase_bins"] == 3
    assert row["largest_unvisited_phase_gap"] == 64510
    assert row["binned_median_points"] == row["binned_maximum_points"] == 1
    assert "Dots and guides use captures with both valid cap16 and valid latency." in result["figure"]
    assert "Captures with cap16 and latency" in plots.phase_coverage_table([row])

    bins = pd.read_csv(tmp_path / metadata["bins_csv"]).set_index("bin")
    assert bins.captures.sum() == 4
    assert bins.latency_captures.sum() == 2
    assert bins.loc[0, "median_latency_cycles"] == 60
    assert bins.loc[0, "maximum_latency_cycles"] == 70
    assert bins.loc[4, "captures"] == 1
    assert bins.loc[4, "latency_captures"] == 0
    assert pd.isna(bins.loc[4, "median_latency_cycles"])
    assert pd.isna(bins.loc[4, "maximum_latency_cycles"])
    coordinates = pd.read_csv(tmp_path / metadata["coordinates_csv"])
    assert coordinates.cap16.to_list() == [0, 4]


def test_empty_views_yield_readable_figures_and_consistent_exports(tmp_path):
    paired = plots.make_pps_oscillator_plots(pd.DataFrame(), tmp_path, embedded=False)
    local = plots.make_capture_phase_plots(pd.DataFrame(), tmp_path, "pps", embedded=False)
    assert paired["metadata"]["baseline_mode_cycles"] is None
    assert paired["metadata"]["channels"][0]["records"] == 0
    assert pd.read_csv(tmp_path / paired["metadata"]["histogram_csv"]).empty
    assert pd.read_csv(tmp_path / paired["metadata"]["wrap_coordinates_csv"]).empty
    assert len(plots.phase_coverage_table(local["metadata"]["channels"])) > 0
    assert "65,536" in plots.phase_coverage_table(local["metadata"]["channels"])
    assert local["metadata"]["channels"][0]["largest_unvisited_phase_gap"] == 65536
    assert pd.read_csv(tmp_path / local["metadata"]["bins_csv"]).captures.eq(0).all()
    assert pd.read_csv(tmp_path / local["metadata"]["coordinates_csv"]).empty
    assert _image_size(tmp_path, local["figure"])[0] > 0
