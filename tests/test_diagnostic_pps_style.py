"""Restyling uses saved PPS chart populations and retains evidence hashes."""
import hashlib
import json
from pathlib import Path

import matplotlib.colors as colors
from matplotlib.backends.backend_agg import FigureCanvasAgg
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis import diagnostic_pps_style as style


@pytest.fixture
def stored(tmp_path):
    report = tmp_path / 'pps_analysis'
    (report / 'csv').mkdir(parents=True)
    (report / 'plots').mkdir()
    (report / 'summary.json').write_text(json.dumps({'epochs': []}))
    return report, tmp_path / 'assets'


def _chart(report, filename):
    path = report / 'plots' / (filename + '.png')
    path.write_bytes(b'synthetic original chart')
    return path


def test_uses_full_spot_histogram_gps_population_and_saved_allan(stored, monkeypatch):
    report, assets = stored
    exports = {
        'combined_pps_latency': ('latency_histogram', 'latency_cycles,records\n10,17\n11,52\n640,1\n'),
        'combined_pps_states': ('gps_states', 'state,records\n2,42\nunavailable,28\n'),
        'combined_pps_allan': ('allan', 'channel,tau_s,adev_fractional\nraw,1,2e-8\nraw,2,4e-8\nnormalized,2,8e-9\n'),
    }
    for chart, (export, contents) in exports.items():
        _chart(report, chart)
        (report / 'csv' / ('combined_pps_' + export + '.csv')).write_text(contents)
    before = {path: path.read_bytes() for path in report.rglob('*') if path.is_file()}
    axes = {}
    save = style._Plots.save

    def inspect(plots, figure, original):
        axes[original.stem] = figure.axes[0]
        save(plots, figure, original)

    monkeypatch.setattr(style._Plots, 'save', inspect)
    result = style.render_pps_style(report, assets)
    histogram = axes['combined_pps_latency']
    assert histogram.get_yscale() == 'log'
    assert [(bar.get_x() + bar.get_width() / 2, bar.get_height()) for bar in histogram.patches] == [
        (10, 17), (11, 52), (640, 1)]
    gps = axes['combined_pps_states']
    assert [tick.get_text() for tick in gps.get_xticklabels()] == ['2', 'unavailable']
    assert [bar.get_height() for bar in gps.patches] == [42, 28]
    assert gps.patches[0].get_facecolor() == colors.to_rgba(style.BLUE)
    allan = axes['combined_pps_allan']
    assert allan.get_xscale() == allan.get_yscale() == 'log'
    assert [line.get_xydata().tolist() for line in allan.lines] == [[[1, 2e-8], [2, 4e-8]], [[2, 8e-9]]]
    assert result['notices'] == []
    assert set(result['assets']) == {f'plots/{name}.png' for name in exports}
    for output in result['assets'].values():
        assert Path(output).parent == assets
        assert Path(output).read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    assert result['sources'] == {str(path): hashlib.sha256(data).hexdigest() for path, data in before.items()}
    assert {path: path.read_bytes() for path in report.rglob('*') if path.is_file()} == before


def test_missing_optional_export_retains_original_and_corrupt_present_export_fails(stored):
    report, assets = stored
    original = _chart(report, 'combined_pps_latency')
    result = style.render_pps_style(report, assets)
    assert not result['assets']
    assert 'combined_pps_latency_histogram.csv is unavailable' in result['notices'][0]
    assert not assets.exists()
    export = report / 'csv' / 'combined_pps_latency_histogram.csv'
    export.write_text('latency_cycles,records\n10,corrupt\n')
    with pytest.raises(ValueError):
        style.render_pps_style(report, assets)
    assert original.read_bytes() == b'synthetic original chart'


def test_elapsed_timeline_keeps_all_epochs_and_run_gaps(stored, monkeypatch):
    report, assets = stored
    epochs = [dict(analysis_epoch=f'e-{index}', label=f'Epoch {index}', utc_records=0, records=2)
              for index in range(11)]
    (report / 'summary.json').write_text(json.dumps({'epochs': epochs}))
    rows = [{'analysis_epoch': epoch['analysis_epoch'], 'run': run, 'time_s': point,
             'receipt_utc': np.nan, 'value': index + run}
            for index, epoch in enumerate(epochs) for run, point in ((0, 10), (1, 608))]
    pd.DataFrame(rows).to_csv(report / 'csv' / 'timeline.csv.gz', index=False)
    _chart(report, 'timeline')
    observed = []

    def inspect(plots, figure, original):
        observed.extend(figure.axes)

    monkeypatch.setattr(style._Plots, 'save', inspect)
    style.render_pps_style(report, assets)
    assert len(observed) == len(epochs)
    assert all(len(axis.lines) == 2 for axis in observed)
    assert all([list(line.get_xdata()) for line in axis.lines] == [[10 / 3600], [608 / 3600]]
               for axis in observed)


def test_timeline_legend_fits_below_calendar_axis_and_above_elapsed_panel(stored, monkeypatch):
    report, assets = stored
    start = 1_700_000_000
    epochs = [dict(analysis_epoch=f'group-{index:04d}:e0', utc_records=2, records=2)
              for index in range(13)]
    epochs.append(dict(analysis_epoch='elapsed', label='Elapsed epoch', utc_records=0, records=2))
    context = {'events': [{'receipt_utc': pd.Timestamp(start + 1, unit='s', tz='UTC').isoformat(),
                           'approximate': True}]}
    (report / 'summary.json').write_text(json.dumps(dict(epochs=epochs, operator_context=context)))
    rows = [dict(analysis_epoch=epoch['analysis_epoch'], run=1, time_s=point,
                 receipt_utc=start + index * 60 + point if epoch['utc_records'] else np.nan,
                 value=-.1 + index * .01)
            for index, epoch in enumerate(epochs) for point in (0, 30)]
    pd.DataFrame(rows).to_csv(report / 'csv' / 'timeline.csv.gz', index=False)
    _chart(report, 'timeline')

    def inspect(plots, figure, original):
        canvas = FigureCanvasAgg(figure)
        canvas.draw()
        renderer = canvas.get_renderer()
        calendar, elapsed = figure.axes
        legend = calendar.get_legend()
        assert [text.get_text() for text in legend.get_texts()] == [
            *(epoch['analysis_epoch'] for epoch in epochs[:-1]), 'Operator annotation (approx.)']
        bounds = legend.get_window_extent(renderer)
        assert bounds.y1 < calendar.xaxis.label.get_window_extent(renderer).y0
        assert bounds.y0 > elapsed.get_tightbbox(renderer).y1
        assert 0 < bounds.x0 < bounds.x1 < figure.bbox.width

    monkeypatch.setattr(style._Plots, 'save', inspect)
    style.render_pps_style(report, assets)
