"""Draw PPS diagnostics from stored populations and fits in the report style."""
from datetime import timezone
import hashlib
import json
import math
import os
from pathlib import Path

import matplotlib as mpl
from matplotlib.dates import DateFormatter
from matplotlib.figure import Figure
from matplotlib.transforms import ScaledTranslation
import numpy as np
import pandas as pd

from .combined import _plot_operator_annotations
from .diagnostic_plots import BLUE, INK, MUTED, PLOT_STYLE, RED
from .environment_presentation import PREFERRED_ENVIRONMENT_LABEL
from .pooled_pps import CHANNELS, LABELS


PALETTE = (BLUE, RED, '#448377', '#80639a', '#8c732d', '#556677',
           '#a64c72', '#708640', '#526899')


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _figure(rows=1, columns=1, height=3.8, **kwargs):
    figure = Figure(figsize=(12, height), layout='constrained')
    return figure, figure.subplots(rows, columns, **kwargs)


def _title(axis, label):
    axis.set_title(label, loc='left', fontsize=15, fontweight='bold', color=INK, pad=12)


def _legend(axis, columns=1, location='best', **placement):
    handles, labels = axis.get_legend_handles_labels()
    entries = dict(zip(labels, handles))
    if entries:
        axis.legend(entries.values(), entries, loc=location, ncol=columns, fontsize=9,
                    labelcolor=INK, facecolor='white', edgecolor='#dce5e8', framealpha=.94,
                    borderpad=.5, handletextpad=.6, columnspacing=1.15, **placement)


def _unavailable(axis, message='Unavailable'):
    axis.text(.5, .5, message, transform=axis.transAxes, ha='center', color=MUTED)


def _utc(seconds):
    return pd.to_datetime(seconds, unit='s', utc=True)


def _numbers(frame, columns, *, allow_missing=()):
    for column in columns:
        values = pd.to_numeric(frame[column], errors='raise')
        finite = values.dropna() if column in allow_missing else values
        if not np.isfinite(finite).all():
            raise ValueError(f'Invalid {column} in stored PPS plot data')
        frame[column] = values


def _counts(frame, columns):
    _numbers(frame, columns)
    for column in columns:
        values = frame[column]
        if values.lt(0).any() or values.mod(1).ne(0).any():
            raise ValueError(f'Invalid {column} count in stored PPS plot data')


def _eligible(frame, column):
    values = frame[column]
    if values.isna().any() or not values.isin([True, False]).all():
        raise ValueError(f'Invalid {column} in stored PPS plot data')
    return values.astype(bool)


class _Plots:
    def __init__(self, directory, assets_directory):
        self.directory = directory
        self.output = assets_directory
        self.assets = {}
        self.sources = {}
        self.notices = []

    def original(self, name):
        return self.directory / 'plots' / f'{name}.png'

    def path(self, name):
        return self.directory / 'csv' / name

    def record(self, path):
        path = path.resolve(strict=True)
        key = str(path)
        if key not in self.sources:
            self.sources[key] = _sha256(path)

    def read(self, original, path, columns, **kwargs):
        if not path.exists():
            self.notices.append(f'{original.stem}: saved {path.name} is unavailable. The original chart remains available.')
            return None
        self.record(path)
        frame = pd.read_csv(path, float_precision='round_trip', **kwargs)
        missing = set(columns) - set(frame)
        if missing:
            raise ValueError(f'{path.name} lacks stored PPS plot columns: {", ".join(sorted(missing))}')
        return frame

    def save(self, figure, original):
        self.record(original)
        for axis in figure.axes:
            axis.spines[['top', 'right']].set_visible(False)
            for spine in axis.spines.values():
                spine.set(color='#a5b6bf', linewidth=.7)
            axis.set_axisbelow(True)
            axis.grid(axis='y', color='#dce5e8', linewidth=.65, alpha=.8)
            axis.tick_params(axis='both', labelsize=10, colors=MUTED, length=3, width=.65)
            axis.xaxis.label.set(color=INK, fontsize=11)
            axis.yaxis.label.set(color=INK, fontsize=11)
            axis.xaxis.get_offset_text().set_color(MUTED)
            axis.yaxis.get_offset_text().set_color(MUTED)
        output = self.output / f'pps_style_{original.name}'
        if output.is_symlink() or (output.exists() and any(output.samefile(path) for path in self.sources)):
            raise ValueError('PPS diagnostic output would overwrite stored evidence')
        self.output.mkdir(parents=True, exist_ok=True)
        figure.savefig(output, dpi=155)
        relative = Path(os.path.relpath(original, self.directory)).as_posix()
        self.assets[relative] = str(output)


def _capture_and_stability(plots):
    specifications = (
        ('combined_pps_latency', 'combined_pps_latency_histogram', ('latency_cycles', 'records')),
        ('combined_pps_swing_association', 'combined_pps_swing_association_bins',
         ('since_edge4_us_start', 'associated_valid_spot_captures', 'large_per_million')),
        ('combined_pps_states', 'combined_pps_gps_states', ('state', 'records')),
        ('combined_pps_allan', 'combined_pps_allan', ('channel', 'tau_s', 'adev_fractional')),
    )
    for name, export, columns in specifications:
        original = plots.original(name)
        if not original.is_file():
            continue
        frame = plots.read(original, plots.path(export + '.csv'), columns)
        if frame is None:
            continue
        if name == 'combined_pps_latency':
            _counts(frame, columns)
            if frame.latency_cycles.duplicated().any():
                raise ValueError('Duplicate latency bin in stored PPS counts')
            figure, axis = _figure()
            if frame.empty:
                _unavailable(axis, 'No retained spot latency captures')
            else:
                axis.bar(frame.latency_cycles, frame.records, width=1, color=BLUE)
                axis.set_yscale('log')
            axis.set(xlabel='Capture-service latency (cycles)', ylabel='Captures per cycle (log scale)')
            _title(axis, 'Full latency distribution')
        elif name == 'combined_pps_swing_association':
            _numbers(frame, columns, allow_missing=('large_per_million',))
            _counts(frame, ('associated_valid_spot_captures',))
            view = frame.loc[frame.since_edge4_us_start.lt(2000)]
            figure, axes = _figure(2, height=5.5, sharex=True)
            axes[0].bar(view.since_edge4_us_start, view.associated_valid_spot_captures,
                        width=50, align='edge', color=BLUE)
            axes[0].set_ylabel('Associated captures')
            _title(axes[0], 'PPS capture exposure after local period completion')
            axes[1].plot(view.since_edge4_us_start + 25, view.large_per_million,
                         'o-', markersize=3, color=RED)
            axes[1].set(xlabel='Time since locally associated period completion (µs)',
                        ylabel='Large latency per million')
        elif name == 'combined_pps_states':
            _counts(frame, ('records',))
            if frame.state.isna().any() or frame.state.duplicated().any():
                raise ValueError('Invalid GPS state label in stored PPS counts')
            figure, axis = _figure()
            axis.bar(frame.state.astype(str), frame.records, color=BLUE)
            axis.set_ylabel('Captures')
            axis.ticklabel_format(axis='y', style='plain')
            _title(axis, 'GPS state of spot captures, including unavailable records')
        else:
            _numbers(frame, ('tau_s', 'adev_fractional'))
            if (not frame.channel.isin(CHANNELS).all() or frame.tau_s.le(0).any() or
                    frame.adev_fractional.lt(0).any() or frame.duplicated(['channel', 'tau_s']).any()):
                raise ValueError('Invalid coordinates or channel in stored PPS Allan deviation')
            figure, axis = _figure(height=4.2)
            for color, channel in zip(PALETTE, CHANNELS):
                group = frame.loc[frame.channel.eq(channel)]
                if not group.empty:
                    axis.loglog(group.tau_s, group.adev_fractional, 'o-', markersize=4,
                                color=color, label=LABELS[channel])
            if frame.empty:
                _unavailable(axis, 'Insufficient uninterrupted pairs')
            axis.set(xlabel='Averaging time τ (s)', ylabel='Fractional Allan deviation')
            _title(axis, 'Pooled PPS Allan deviation')
            _legend(axis)
        plots.save(figure, original)


def _distributions(plots):
    original = plots.original('combined_pps_frequency')
    if original.is_file():
        columns = ['nominal_hz', *CHANNELS.values(), *(channel + '_eligible' for channel in CHANNELS)]
        frame = plots.read(original, plots.path('combined_pps_intervals.csv.gz'), columns, usecols=columns)
        if frame is not None:
            _numbers(frame, ('nominal_hz',))
            if frame.nominal_hz.le(0).any():
                raise ValueError('Invalid nominal frequency in stored PPS intervals')
            figure, axes = _figure(columns=3, height=4.1)
            titles = ('Raw frequency offset', 'Timer-projection offset', 'Previous-window residual')
            for axis, heading, color, (channel, column) in zip(axes, titles, PALETTE, CHANNELS.items()):
                group = frame.loc[_eligible(frame, channel + '_eligible'), [column, 'nominal_hz']].copy()
                _numbers(group, (column,))
                values = group[column] / group.nominal_hz * 1e6
                if len(values):
                    axis.hist(values, bins=min(100, max(1, int(np.sqrt(len(values))))), color=color)
                else:
                    _unavailable(axis)
                _title(axis, heading)
                axis.set(xlabel='ppm', ylabel='Intervals')
            plots.save(figure, original)

    original = plots.original('distribution')
    if not original.is_file():
        return
    columns = ['analysis_epoch', 'eligible', 'value']
    frame = plots.read(original, plots.path('combined_intervals.csv.gz'), columns, usecols=columns)
    if frame is None:
        return
    raw = frame.loc[_eligible(frame, 'eligible')].copy()
    _numbers(raw, ('value',))
    if raw.analysis_epoch.isna().any():
        raise ValueError('Epoch identity is missing from stored eligible PPS intervals')
    bins = np.histogram_bin_edges(raw.value, bins=80) if len(raw) else np.linspace(-1, 1, 10)
    figure, axis = _figure(height=4.4)
    for index, (epoch, group) in enumerate(raw.groupby('analysis_epoch', sort=False)):
        axis.hist(group.value, bins=bins, histtype='step', linewidth=1.35,
                  color=PALETTE[index % len(PALETTE)], label=epoch)
    axis.set(xlabel='PPS frequency offset (ppm)', ylabel='Eligible intervals')
    _title(axis, 'Raw frequency distributions by independent epoch')
    _legend(axis, columns=3, location='upper right')
    plots.save(figure, original)


def _diagnostic_timelines(plots, epoch_colors):
    originals = [('receipt', plots.original('combined_pps_diagnostics')),
                 ('elapsed', plots.original('combined_pps_diagnostics_elapsed'))]
    originals = [(basis, path) for basis, path in originals if path.is_file()]
    if not originals:
        return
    # Early writers used a reduced header for a valid empty timeline.
    base_columns = ['analysis_epoch', 'run', 'channel', 'elapsed_s', 'receipt_utc', 'value_cycles', 'samples']
    extra_columns = ['time_basis', 'source_report', 'display_run', 'nominal_hz']
    timeline = plots.read(originals[0][1], plots.path('combined_pps_diagnostic_timeline.csv'), base_columns)
    if timeline is None:
        return
    if not timeline.empty:
        missing = set(extra_columns) - set(timeline)
        if missing:
            raise ValueError(f'Diagnostic timeline lacks columns: {", ".join(sorted(missing))}')
        _numbers(timeline, ('elapsed_s', 'receipt_utc', 'value_cycles', 'nominal_hz'),
                 allow_missing=('receipt_utc',))
        identity = ['source_report', 'analysis_epoch', 'run', 'display_run']
        if (timeline[identity].isna().any().any() or timeline.nominal_hz.le(0).any() or
                not timeline.time_basis.isin(('receipt', 'elapsed')).all() or
                not timeline.channel.isin(('normalized', 'offline_residual')).all() or
                timeline.loc[timeline.time_basis.eq('receipt'), 'receipt_utc'].isna().any()):
            raise ValueError('Invalid PPS diagnostic timeline coordinates or population identities')
    for basis, original in originals:
        population = timeline if timeline.empty else timeline.loc[timeline.time_basis.eq(basis)]
        figure, axes = _figure(2, height=6.2)
        for axis, channel in zip(axes, ('normalized', 'offline_residual')):
            channel_rows = population.loc[population.channel.eq(channel)]
            labelled = set()
            if channel_rows.empty:
                _unavailable(axis)
            else:
                for (_, epoch, _, _), run in channel_rows.groupby(identity, sort=False):
                    times = _utc(run.receipt_utc) if basis == 'receipt' else run.elapsed_s / 3600
                    axis.plot(times, run.value_cycles / run.nominal_hz * 1e6, '.-', markersize=3,
                              linewidth=.8, color=epoch_colors.get(epoch, BLUE),
                              label=epoch if epoch not in labelled else None)
                    labelled.add(epoch)
            _title(axis, LABELS[channel])
            axis.set(xlabel='Recorded receipt UTC' if basis == 'receipt' else 'Source analysis elapsed hours',
                     ylabel='ppm')
            if len(labelled) <= 16:
                _legend(axis, columns=3)
        plots.save(figure, original)


def _raw_timelines(plots, summary, epoch_colors):
    original = plots.original('timeline')
    boundaries = sorted((plots.directory / 'plots').glob('boundary_*.png'))
    if not original.is_file() and not boundaries:
        return
    columns = ['analysis_epoch', 'run', 'receipt_utc', 'time_s', 'value']
    timeline = plots.read(original if original.is_file() else boundaries[0],
                          plots.path('timeline.csv.gz'), columns)
    if timeline is None:
        return
    _numbers(timeline, ('receipt_utc', 'time_s', 'value'), allow_missing=('receipt_utc',))
    epochs = {row['analysis_epoch']: row for row in summary['epochs']}
    if timeline.run.isna().any() or not timeline.analysis_epoch.isin(epochs).all():
        raise ValueError('Invalid run or epoch identity in stored PPS timeline')
    timeline = timeline.assign(time=_utc(timeline.receipt_utc))
    context = summary.get('operator_context')
    mapped = {epoch for epoch, item in epochs.items() if item['utc_records'] == item['records']}
    elapsed = [epoch for epoch in epochs if epoch not in mapped]
    calendar = timeline.loc[timeline.analysis_epoch.isin(mapped)]
    if calendar.time.isna().any():
        raise ValueError('Fully mapped epoch has missing receipt UTC in stored PPS timeline')
    if original.is_file():
        panels = max(1, bool(mapped) + len(elapsed))
        figure, axes = _figure(panels, height=3.8 * panels, squeeze=False)
        axes = iter(axes[:, 0])
        if mapped:
            axis = next(axes)
            labelled = set()
            for (epoch, _), group in calendar.groupby(['analysis_epoch', 'run'], sort=False):
                axis.plot(group.time, group.value, '.-', lw=.65, markersize=2,
                          color=epoch_colors[epoch], label=epoch if epoch not in labelled else None)
                labelled.add(epoch)
            if calendar.empty:
                _unavailable(axis, 'No eligible recorded frequency summaries')
            else:
                _plot_operator_annotations(axis, context, calendar.time.min(), calendar.time.max())
                axis.xaxis.set_major_formatter(DateFormatter('%d %b\n%H:%M', tz=timezone.utc))
            axis.set(xlabel='Host receipt UTC · inferred boot labels remain identified in exports',
                     ylabel='Frequency offset (ppm)')
            _title(axis, 'Raw PPS frequency offset across independent epochs')
            if 0 < len(labelled) <= 16:
                columns = 3
                _, labels = axis.get_legend_handles_labels()
                legend_rows = math.ceil(len(set(labels)) / columns)
                figure.set_figheight(figure.get_figheight() + .45 + .2 * legend_rows)
                # Keep a fixed gap below the two-line date ticks and x-axis label.
                below_axis = axis.transAxes + ScaledTranslation(0, -.8, figure.dpi_scale_trans)
                _legend(axis, columns=columns, location='upper center', bbox_to_anchor=(.5, 0),
                        bbox_transform=below_axis, borderaxespad=0)
        for axis, epoch in zip(axes, elapsed):
            for _, group in timeline.loc[timeline.analysis_epoch.eq(epoch)].groupby('run', sort=False):
                axis.plot(group.time_s / 3600, group.value, '.-', lw=.65, markersize=2,
                          color=epoch_colors[epoch])
            axis.set(xlabel='Observed elapsed hours within this input', ylabel='Frequency offset (ppm)')
            _title(axis, epochs[epoch]['label'] + ' · UTC unavailable or incomplete')
        plots.save(figure, original)

    for number, gap in enumerate(summary.get('gaps') or [], 1):
        original = plots.original(f'boundary_{number:04d}')
        if not original.is_file():
            continue
        left = pd.Timestamp(epochs[gap['before']]['last_receipt_utc'])
        right = pd.Timestamp(epochs[gap['after']]['first_receipt_utc'])
        if pd.isna(left) or pd.isna(right):
            raise ValueError('PPS boundary lacks stored receipt endpoints')
        start = min(left, right) - pd.Timedelta(seconds=180)
        end = max(left, right) + pd.Timedelta(seconds=180)
        figure, axis = _figure(height=4)
        for epoch, color in zip((gap['before'], gap['after']), (BLUE, RED)):
            view = timeline.loc[timeline.analysis_epoch.eq(epoch) & timeline.time.between(start, end)]
            for index, (_, group) in enumerate(view.groupby('run', sort=False)):
                axis.plot(group.time, group.value, 'o-', label=epoch if not index else None,
                          markersize=4, linewidth=1, color=color)
        axis.axvspan(min(left, right), max(left, right), color='#a5b6bf', alpha=.27)
        _plot_operator_annotations(axis, context, start, end)
        axis.set(xlim=(start, end), xlabel='Host receipt UTC · shaded region marks receipt separation',
                 ylabel='Frequency offset (ppm)')
        _title(axis, f"Independent epoch boundary {number} · receipt separation {gap['receipt_separation_s']:.3f} s")
        axis.xaxis.set_major_formatter(DateFormatter('%d %b\n%H:%M:%S', tz=timezone.utc))
        _legend(axis)
        plots.save(figure, original)
    for boundary in boundaries:
        if f'plots/{boundary.name}' not in plots.assets:
            plots.notices.append(f'{boundary.stem}: stored boundary metadata is unavailable. The original chart remains available.')


def _environment(plots):
    originals = sorted((plots.directory / 'plots').glob('pooled_environment_clock_ppm_*.png'))
    if not originals:
        return
    columns = ['response_kind', 'channel', 'population', 'baseline_group', 'run', 'hour',
               'receipt_utc', 'time_s', 'observed', 'fitted', 'residual']
    predictions = plots.read(originals[0], plots.path('pooled_environment_predictions.csv'), columns)
    if predictions is None:
        return
    names = {'temperature_density': PREFERRED_ENVIRONMENT_LABEL, 'temperature_C': 'Temperature',
             'humidity_pct': 'Humidity', 'pressure_hPa': 'Pressure', 'density_kg_m3': 'Air density',
             'joint_sensors': 'Three sensors'}
    grouped = predictions.loc[predictions.response_kind.eq('clock_ppm')].groupby('channel', sort=False)
    for original in originals:
        channel = original.stem.removeprefix('pooled_environment_clock_ppm_')
        if channel not in grouped.groups:
            raise ValueError(f'{original.name} has no matching rows in stored environmental predictions')
        model = grouped.get_group(channel).copy()
        if not model.population.isin(('full_fit', 'chronological_holdout')).all():
            raise ValueError('Invalid population in stored PPS environmental predictions')
        _numbers(model, ('hour', 'receipt_utc', 'time_s', 'observed', 'fitted', 'residual'),
                 allow_missing=('receipt_utc',))
        full = model.loc[model.population.eq('full_fit')]
        heldout = model.loc[model.population.eq('chronological_holdout')]
        if full.empty or full[['baseline_group', 'run']].isna().any().any():
            raise ValueError('Stored PPS environmental predictions lack full-fit data or run identity')
        figure, axes = _figure(2, height=7.4)
        use_utc = full.receipt_utc.notna().all()
        for index, (identity, group) in enumerate(full.groupby('baseline_group', sort=False)):
            color = PALETTE[index % len(PALETTE)]
            axes[0].scatter(group.observed, group.fitted, s=13, label=identity, alpha=.75, color=color)
            for _, run in group.groupby('run', sort=False):
                run = run.sort_values('hour')
                for _, segment in run.groupby(run.hour.diff().gt(1).cumsum(), sort=False):
                    coordinate = _utc(segment.receipt_utc) if use_utc else segment.time_s / 3600
                    axes[1].plot(coordinate, segment.residual, '.-', lw=.8, ms=3, color=color)
        if len(heldout):
            axes[0].scatter(heldout.observed, heldout.fitted, s=18, marker='s', facecolors='none',
                            edgecolors=INK, linewidths=.6, label='Later holdout predictions')
        low, high = full.observed.min(), full.observed.max()
        axes[0].plot([low, high], [low, high], color=MUTED, lw=.8)
        axes[0].set(xlabel='Observed hourly response (ppm)', ylabel='Fitted hourly response (ppm)')
        _title(axes[0], names.get(channel, channel))
        _legend(axes[0], columns=2, location='upper left')
        axes[1].axhline(0, color=MUTED, lw=.8)
        axes[1].set(xlabel=('Host receipt UTC' if use_utc else
                            'Observed elapsed hours within each input (independent origins)'),
                    ylabel='Residual (ppm)')
        plots.save(figure, original)


def _host_clock(plots, context_run):
    integrity = context_run / 'additional-integrity.json'
    if not integrity.is_file():
        return
    plots.record(integrity)
    audit = json.loads(integrity.read_text(encoding='utf-8'))
    for finding in (audit.get('host_clock_audit') or {}).get('findings') or []:
        panel = finding.get('panel')
        if not isinstance(panel, str) or panel in ('', '.', '..') or Path(panel).name != panel:
            continue
        original = context_run / 'comparison' / f'host_clock_{panel}.png'
        streams = finding.get('streams') or {}
        if not original.is_file() or not streams:
            continue
        rows = []
        for role, item in streams.items():
            if role not in ('PCPS', 'PCSW'):
                raise ValueError('Unsupported stream in stored Pi receipt-clock audit')
            names = ['receipt_ts_ms', 'host_receipt_epoch']
            path = context_run / 'parts' / panel / 'window' / f'{role}_provenance.csv'
            frame = plots.read(original, path, names, nrows=80, usecols=names)
            if frame is None:
                break
            if frame.empty:
                raise ValueError(f'{path.name} is empty for recorded Pi receipt-clock audit')
            _numbers(frame, names)
            rows.append((role, item, frame))
        if len(rows) < len(streams):
            continue
        figure, axis = _figure(height=4.1)
        for color, (role, item, frame) in zip(PALETTE, rows):
            # The original audit uses the first 80 receipts in source order.
            elapsed = frame.receipt_ts_ms.to_numpy() / 1000
            residual = frame.host_receipt_epoch.to_numpy() - elapsed
            residual -= residual[0]
            axis.plot(elapsed, residual, '.-', markersize=3, lw=1, color=color,
                      label=f'{role} · unchanged recorded receipts')
            for row in item['raw_rows']:
                axis.axvline(row['receipt_ts_ms'] / 1000, color=MUTED, alpha=.15)
        _title(axis, f'Host receipt UTC correction within verified continuous capture · {panel}')
        axis.set(xlabel='Same-session receiver monotonic elapsed seconds',
                 ylabel='Host UTC minus monotonic\nchange from first receipt (s)')
        _legend(axis)
        plots.save(figure, original)


def render_pps_style(directory, assets_directory, *, context_run=None):
    """Return replacements for original image URLs and hashes of the evidence used.

    New assets are rendered into the caller's staging directory. Missing exports
    leave the original chart in place, while invalid stored data fails the refresh.
    """
    directory, assets_directory = Path(directory).resolve(strict=True), Path(assets_directory).resolve()
    if assets_directory == directory or assets_directory in (directory / 'csv', directory / 'plots'):
        raise ValueError('PPS diagnostic assets require a separate directory')
    plots = _Plots(directory, assets_directory)
    summary_path = directory / 'summary.json'
    plots.record(summary_path)
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    epoch_colors = {item['analysis_epoch']: PALETTE[index % len(PALETTE)]
                    for index, item in enumerate(summary.get('epochs') or [])}
    with mpl.rc_context({**PLOT_STYLE, 'axes.formatter.use_mathtext': True, 'savefig.facecolor': 'white'}):
        _capture_and_stability(plots)
        _distributions(plots)
        _diagnostic_timelines(plots, epoch_colors)
        _raw_timelines(plots, summary, epoch_colors)
        _environment(plots)
        if context_run is not None:
            _host_clock(plots, Path(context_run).resolve(strict=True))
    return dict(assets=plots.assets, sources=plots.sources, notices=plots.notices)
