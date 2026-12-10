"""Shared pendulum diagnostics from independently calibrated report populations.

Local calculations run before stacking.  A stacked table is never passed to a
rolling, cycle, stability, spectral or optical-pair constructor.  Mechanical
phase comparisons require a separately accepted impulse anchor in every input.
"""
from dataclasses import fields
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from .suite.common import Settings, finite_json, half_phases, stats
from .swing_components import core
from .swing_components.report import frame_events


TIMING = ('full', 'tick_half', 'tock_half', 'tick_open', 'tock_open',
          'tick_blocked', 'tock_blocked')
OPTIONS = ('swing_components', 'swing_pca', 'swing_spectra',
           'motion_distributions', 'motion_pairing_checks', 'motion_tail_pairs',
           'motion_decay_pairs', 'motion_split_hours')


def _settings(values):
    names = {f.name for f in fields(Settings)}
    # Saved reports without this setting predate midpoint-derived intervals.
    return Settings(**{'timing_reference': 'exit', **{k: v for k, v in values.items() if k in names}})


def _stack(frames, columns=()):
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)


def _tag(frame, part, identity, local, aligned):
    frame = frame.copy()
    frame['report_id'] = part['id']
    frame['analysis_epoch'] = identity
    frame['local_epoch'] = local
    frame['accepted_alignment'] = aligned
    # All local identifiers remain local, with an explicit composite key.
    for name in ('valid_run', 'run', 'series_run', 'pair_run'):
        if name in frame:
            frame[name + '_key'] = identity + ':r' + frame[name].astype(str)
    if 'cycle' in frame:
        frame['cycle_key'] = identity + ':c' + frame.cycle.astype(str)
    return frame


def _receipt_for_endpoints(frame, sequence):
    """Last contributing capture receipt, never an estimated event timestamp."""
    lookup = frame.set_index('sequence_extended')
    endpoint = lookup.reindex(sequence)
    owner = endpoint.source_row.copy()
    for side in ('tick', 'tock'):
        name = side + '_source_row'
        if name in endpoint:
            owner = pd.concat([owner, endpoint[name]], axis=1).max(axis=1)
    receipts = frame.set_index('source_row').receipt_utc
    return owner.map(receipts).to_numpy(float)


def _pool_stability(table):
    """Combine only existing squared differences with actual support weights."""
    rows = []
    if table.empty:
        return pd.DataFrame()
    for size, group in table.groupby('averaging_cycles', sort=True):
        lo, hi = group.tau_s.min(), group.tau_s.max()
        row = dict(averaging_cycles=int(size), tau_s=float(group.tau_s.mean()),
                   tau_min_s=lo, tau_max_s=hi, epochs=group.analysis_epoch.nunique(),
                   status='available' if lo > 0 and hi / lo <= 1.001 else 'cadences differ')
        for metric, count in (('adev_ppm', 'allan_pairs'), ('hdev_ppm', 'hadamard_triples')):
            valid = np.isfinite(group[metric]) & group[count].gt(0)
            row[count] = int(group.loc[valid, count].sum())
            row[metric] = (float(np.sqrt(np.average(group.loc[valid, metric]**2,
                           weights=group.loc[valid, count])))
                           if valid.any() and row['status'] == 'available' else np.nan)
        for count in ('disjoint_allan_spans', 'disjoint_hadamard_spans'):
            row[count] = int(group[count].sum())
        row['low_support'] = row['disjoint_hadamard_spans'] < 10
        rows.append(row)
    return pd.DataFrame(rows)


def _collect(parts):
    """Return local products and auditable support; no rendering side effects."""
    products, support, requests = {}, [], []

    def add(name, frame):
        if not frame.empty:
            products.setdefault(name, []).append(frame)

    for part in parts:
        if part.get('package', 'swing') != 'swing':
            continue
        cfg = _settings(part['settings'])
        requests.append(dict(report_id=part['id'], **{k: getattr(cfg, k) for k in OPTIONS}))
        anchors = {int(a['epoch']): a for a in
                   part['summary'].get('swings', {}).get('impulse_alignment', {}).get('epochs', [])}
        for local, original in part['frame'].groupby('local_epoch', sort=False):
            frame = original.copy()
            identity = str(frame.analysis_epoch.iloc[0])
            anchor = anchors.get(int(local), {})
            aligned = anchor.get('status') == 'aligned'
            if 'impulse_aligned' in frame:
                aligned = aligned and frame.impulse_aligned.eq(True).all()
            valid = frame.calibrated_valid.to_numpy(bool) & np.isfinite(frame.full_pps_s)
            row = dict(analysis_epoch=identity, report_id=part['id'], local_epoch=int(local),
                       records=len(frame), eligible_spots=int(valid.sum()),
                       excluded_spots=int((~valid).sum()), accepted_alignment=bool(aligned),
                       original_anchor_half_phase=anchor.get('anchor_phase30'),
                       phase_spots=int(valid.sum()) if aligned else 0,
                       phase_excluded_unaligned=int(valid.sum()) if not aligned else 0,
                       complete_cycles=0, aligned_complete_cycles=0,
                       rolling_dense_points=0, rolling_cycle_points=0,
                       complete_dense_ranges=0, complete_cycle_ranges=0,
                       motion_passages=0, motion_complete_pairs=0,
                       components_requested=cfg.swing_components,
                       local_status='disabled' if not cfg.swing_components else 'available')
            support.append(row)
            if not cfg.swing_components:
                continue
            columns = ['source_row', 'seq', 'phase15', 'receipt_utc']
            columns += [c for c in ('utc_basis', 'source_session', 'sequence_extended',
                        'tick_source_row', 'tock_source_row', 'tick_source_sequence',
                        'tock_source_sequence') if c in frame]
            spots = frame[columns].copy()
            spots['elapsed_s'] = frame.elapsed_cycles / cfg.nominal_hz
            spots['eligible'] = valid
            spots['full_error_us'] = (frame.full_pps_s - cfg.swing_period_s) * 1e6
            for metric in TIMING:
                name = metric + '_pps_s'
                if name in frame:
                    spots[metric + '_us'] = frame[name] * 1e6
            for side in ('tick', 'tock'):
                spots[side + '_phase30'] = half_phases(frame, side)
            add('spots', _tag(spots, part, identity, local, aligned))
            needed = {'sequence_extended', 'full_s'}
            if not needed.issubset(frame):
                row['local_status'] = 'unavailable: missing ' + ', '.join(sorted(needed - set(frame)))
                continue
            events = frame_events(frame, cfg)
            # Validity also includes finite coordinates in the mathematical helpers.
            cycle = None
            try:
                cycle = core.cycles(events)
            except ValueError as error:
                row['cycle_status'] = str(error)
            if cycle is not None:
                row['complete_cycles'] = len(cycle['mean'])
                row['aligned_complete_cycles'] = row['complete_cycles'] if aligned else 0
                run = np.empty(len(cycle['mean']), dtype=int)
                for rid, section in enumerate(cycle['runs']):
                    run[section] = rid
                values = cycle['phases']
                medians = np.median(values, axis=0)
                table = pd.DataFrame(dict(start_seq=cycle['seq'], end_seq=cycle['seq']+14,
                    source_first=cycle['source_first'], source_last=cycle['source_last'],
                    elapsed_mid_s=cycle['t'], run=run, mean_error_us=cycle['mean'],
                    cycle_error_us=values.sum(axis=1),
                    reference_sum_phase_medians_us=medians.sum(),
                    comparison_error_us=(values-medians).sum(axis=1),
                    nominal_s=cfg.swing_period_s,
                    receipt_end_utc=_receipt_for_endpoints(frame, cycle['seq']+14),
                    pca_requested=cfg.swing_pca, spectra_requested=cfg.swing_spectra))
                for phase in range(15):
                    table[f'phase{phase}_us'] = values[:, phase]
                    table[f'phase{phase}_departure_us'] = values[:, phase] - medians[phase]
                add('cycles', _tag(table, part, identity, local, aligned))
                direct = ((cfg.swing_period_s+values/1e6).sum(axis=1)-15*cfg.swing_period_s)*1e6
                row['contribution_sum_max_error_us'] = float(np.max(abs(values.sum(axis=1)-direct)))
                stable, meta = core.stability(cycle)
                row['stability_status'] = meta['status']
                add('stability_local', _tag(stable, part, identity, local, aligned))
                if cfg.swing_spectra:
                    spectra, meta = core.spectra(cycle)
                    row['spectra'] = meta
                    for spectrum in spectra:
                        scalar = {k: v for k, v in spectrum.items() if k not in
                                  ('frequency_hz', 'psd_us2_per_hz')}
                        table = pd.DataFrame(dict(frequency_hz=spectrum['frequency_hz'],
                            psd_us2_per_hz=spectrum['psd_us2_per_hz'], **scalar))
                        add('spectra', _tag(table, part, identity, local, aligned))
            try:
                dense, sparse, meta = core.rolling(events)
                row['rolling'] = meta
                for name, series in (('dense', dense), ('cycle', sparse)):
                    table = series.frame()
                    table['sampling'] = name
                    table['receipt_end_utc'] = _receipt_for_endpoints(frame, series.seq)
                    add('rolling', _tag(table, part, identity, local, aligned))
                    row['rolling_' + name + '_points'] = len(table)
                    row['complete_' + name + '_ranges'] = int(np.isfinite(series.range).sum())
            except ValueError as error:
                row['rolling_status'] = str(error)
            motion_needed = {s + '_' + m + '_pps_s' for s in ('tick', 'tock')
                             for m in ('open', 'blocked')}
            if not motion_needed.issubset(frame):
                row['motion_status'] = 'unavailable: missing calibrated optical components'
                continue
            from .suite.time_series import cycle_series
            from .suite.motion import motion_analysis
            blocks, _, meta = cycle_series(frame, cfg)
            tables, motion_meta = motion_analysis(frame, blocks, cfg, meta['evolution_bin_seconds'])
            # Older motion helpers split missing cycles and sequences, but a
            # source-row-only gap exactly between otherwise complete cycles
            # also separates pair sections and their local density bandwidths.
            motion_cycles = tables['swing_motion_cycles']
            same = motion_cycles.series_run.eq(motion_cycles.series_run.shift())
            extra = same & motion_cycles.first_source_row.diff().ne(15)
            if extra.any():
                motion_cycles['series_run'] = (motion_cycles.series_run.ne(
                    motion_cycles.series_run.shift()) | extra).cumsum().astype(np.int64)
                from .suite.motion_pairs import pair_analysis
                pair_tables, pair_meta = pair_analysis(tables['swing_motion_observations'],
                    motion_cycles, cfg, meta['evolution_bin_seconds'])
                tables.update(pair_tables)
                motion_meta['adjacent_pairs'] = pair_meta
            row['motion_passages'] = 2 * motion_meta['eligible_swings']
            row['motion_complete_pairs'] = motion_meta['adjacent_pairs']['complete_pairs']
            row['motion_status'] = 'available'
            for name, table in tables.items():
                # Fits retain local origins and validation; shared environment fits
                # are integrated separately by the combined-report builder.
                if name in ('swing_motion_fits', 'swing_motion_validation', 'swing_motion_predictions'):
                    continue
                add(name.removeprefix('swing_'), _tag(table, part, identity, local, aligned))
    result = {name: _stack(frames) for name, frames in products.items()}
    result['support'] = pd.DataFrame(support)
    result['stability_pooled'] = _pool_stability(result.get('stability_local', pd.DataFrame()))
    result['requests'] = pd.DataFrame(requests)
    return result


def _phase_statistics(spots):
    """Spot phase exposure need not wait for a complete cycle."""
    pieces = []
    aligned = spots.loc[spots.accepted_alignment]
    definitions = [('full', 'full_error_us', 'phase15', 'full')]
    definitions += [(kind, f'{side}_{kind}_us', side + '_phase30', side)
                    for kind in ('half', 'open', 'blocked') for side in ('tick', 'tock')]
    for metric, column, phase, side in definitions:
        if column not in aligned:
            continue
        work = aligned[['analysis_epoch', 'eligible', column, phase]].rename(
            columns={column: 'value', phase: 'phase'})
        work = work.loc[work.phase.ge(0)]
        for scope, keys in (('epoch', ['analysis_epoch', 'phase']), ('pooled', ['phase'])):
            records = work.groupby(keys).size().rename('records')
            valid = work.loc[work.eligible & np.isfinite(work.value)]
            grouped = valid.groupby(keys).value
            table = grouped.agg(['count', 'mean', 'median', 'std', 'min', 'max'])
            table['p05'], table['p95'] = grouped.quantile(.05), grouped.quantile(.95)
            table = records.to_frame().join(table).reset_index()
            table['count'] = table['count'].fillna(0).astype(int)
            table['excluded'] = table.records - table['count']
            table['scope'], table['metric'], table['side'] = scope, metric, side
            pieces.append(table)
    return _stack(pieces)


def _table(frame):
    """Small aligned Markdown tables and their HTML counterpart."""
    if frame.empty:
        return '<p>Unavailable for this population.</p>', 'Unavailable for this population.\n'
    view = frame.copy()
    for column in view:
        view[column] = view[column].map(lambda x: '' if pd.isna(x) else
            f'{x:.6g}' if isinstance(x, (float, np.floating)) else str(x))
    rows = [[str(c) for c in view.columns]] + view.values.tolist()
    rows = [[v.replace('|', '\\|').replace('\n', ' ') for v in row] for row in rows]
    widths = [max(3, max(len(row[i]) for row in rows)) for i in range(len(rows[0]))]
    def line(row):
        return '| ' + ' | '.join(v.ljust(w) for v, w in zip(row, widths)) + ' |'
    markdown = '\n'.join([line(rows[0]), line(['-'*w for w in widths]),
                          *[line(row) for row in rows[1:]]]) + '\n'
    return view.to_html(index=False, escape=True), markdown


def _draw(products, directory):
    """One shared figure for each diagnostic, with common definitions and axes."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plots = []
    def finish(fig, name, caption):
        filename = 'shared_swing_' + name + '.png'
        fig.savefig(directory / filename, dpi=125)
        plt.close(fig)
        plots.append((filename, caption))

    duration_labels = {"full": "Period − nominal", "half": "Swing duration",
                       "open": "Open duration", "blocked": "Blocked duration"}
    spots = products.get('spots', pd.DataFrame())
    if not spots.empty:
        fig, axes = plt.subplots(2, 2, figsize=(13, 8), layout='constrained')
        for ax, metric in zip(axes.flat, ('full', 'half', 'open', 'blocked')):
            columns = ['full_error_us'] if metric == 'full' else [s+'_'+metric+'_us' for s in ('tick', 'tock')]
            columns = [c for c in columns if c in spots]
            population = spots.loc[spots.eligible, columns].to_numpy().ravel()
            population = population[np.isfinite(population)]
            bins = np.histogram_bin_edges(population, bins=70) if len(population) else np.linspace(-1, 1, 10)
            for epoch, group in spots.loc[spots.eligible].groupby('analysis_epoch', sort=False):
                for column in columns:
                    values = group[column].dropna()
                    if len(values):
                        ax.hist(values, bins=bins, histtype='step',
                                linestyle='--' if column.startswith('tock') else '-',
                                label=epoch + (' / '+column.split('_')[0] if metric != 'full' else ''))
            ax.set(xlabel=duration_labels[metric]+' (µs)',
                   ylabel='Eligible observations')
            ax.grid(alpha=.15)
            if ax.get_legend_handles_labels()[0]:
                ax.legend(fontsize=6)
        fig.suptitle('Shared valid spot distributions · all eligible observations, including unaligned epochs')
        finish(fig, 'spot_distributions', 'Full eligible spot populations; tick/tock retain capture identity. Common histogram bins within each metric. Between-epoch changes remain in the spread.')
    phase = products.get('phase_statistics', pd.DataFrame())
    if not phase.empty:
        fig, axes = plt.subplots(2, 2, figsize=(13, 8), layout='constrained')
        for ax, metric in zip(axes.flat, ('full', 'half', 'open', 'blocked')):
            for (epoch, side), group in phase.loc[phase.scope.eq('epoch') & phase.metric.eq(metric)].groupby(['analysis_epoch', 'side'], sort=False):
                ax.plot(group.phase, group['mean'], '.-', alpha=.4, lw=.7,
                        label=epoch + (' / '+side if side != 'full' else ''))
            for side, group in phase.loc[phase.scope.eq('pooled') & phase.metric.eq(metric)].groupby('side'):
                ax.plot(group.phase, group['mean'], 'k--' if side == 'tock' else 'k-', lw=1.8,
                        marker='^' if side == 'tock' else 'o', ms=3, label='Pooled / '+side)
            ax.set(xlabel='Aligned period phase' if metric == 'full' else 'Aligned swing phase',
                   ylabel=duration_labels[metric]+' (µs)')
            ax.grid(alpha=.15)
            if ax.get_legend_handles_labels()[0]:
                ax.legend(fontsize=6)
        fig.suptitle('Shared mechanical phase profiles · independently accepted anchors only')
        finish(fig, 'phase_profiles', 'Eligible spots, not only complete cycles. Pooled means use actual observation counts. Recorded swing direction preserves odd-anchor tick/tock reversal; unaligned epochs contribute no mechanical phase values.')
        full = spots.loc[spots.accepted_alignment & spots.eligible & spots.phase15.ge(0)]
        fig, axes = plt.subplots(5, 3, figsize=(14, 13), layout='constrained')
        for p, ax in enumerate(axes.flat):
            sample = full.loc[full.phase15.eq(p)]
            values = sample.full_error_us.dropna().to_numpy()
            bins = np.histogram_bin_edges(values, bins=50) if len(values) else np.linspace(-1, 1, 10)
            for epoch, group in sample.groupby('analysis_epoch', sort=False):
                ax.hist(group.full_error_us, bins=bins, histtype='step', label=epoch)
            ax.set(title=f'Phase {p} · n={len(values)}', xlabel='Full period − nominal (µs)', ylabel='Spots')
            ax.grid(alpha=.15)
        if axes.flat[0].get_legend_handles_labels()[0]:
            axes.flat[0].legend(fontsize=6)
        fig.suptitle('Shared phase-15 distributions · complete eligible spot exposure retained')
        finish(fig, 'phase_distributions', 'Each phase uses its actual eligible aligned spot population. All observations enter the bins and exported moments; no complete-cycle selection or tail clipping.')
    cycles = products.get('cycles', pd.DataFrame())
    aligned = cycles.loc[cycles.accepted_alignment] if not cycles.empty else cycles
    if not aligned.empty:
        # Facets share vertical units. Coordinates remain each epoch's actual
        # elapsed clock; they never assert cross-epoch temporal continuity.
        epochs = list(aligned.groupby('analysis_epoch', sort=False))
        from .swing_components.contributions import draw
        fig, axes = plt.subplots(len(epochs), 2, figsize=(15, max(4, 3*len(epochs))),
                                 squeeze=False, sharey='col', layout='constrained')
        for (epoch, group), pair in zip(epochs, axes):
            for ax, suffix, title in zip(pair, ('_us', '_departure_us'),
                                        ('Signed contributions vs nominal', 'Signed contributions vs own-epoch phase medians')):
                values = group[[f'phase{p}'+suffix for p in range(15)]].to_numpy()
                draw(ax, dict(t=group.elapsed_mid_s.to_numpy(), seq=group.start_seq.to_numpy(),
                              nominal_s=group.nominal_s.iloc[0]), values)
                ax.lines[0].remove()  # Redraw the net with every declared local boundary.
                for _, section in group.groupby('run', sort=False):
                    total = section[[f'phase{p}'+suffix for p in range(15)]].sum(axis=1)
                    ax.plot(section.elapsed_mid_s/86400, total/1000, 'k-', lw=.65)
                ax.set(title=epoch+' · '+title, xlabel='Observed elapsed days in this epoch', ylabel='Signed cycle error (ms)')
                ax.axhline(0, color='#555', lw=.5)
                ax.grid(axis='y', alpha=.15)
        finish(fig, 'phase_contributions', 'Every bar contains one real complete phase-0…14 cycle. Phase errors stack with their signs; black is the exact sum without division by 15. Separate epoch facets share units; lines stop at every local continuity boundary.')
    plots.extend(_draw_variation(products, directory))
    spectra = products.get('spectra', pd.DataFrame())
    if not spectra.empty:
        fig, ax = plt.subplots(figsize=(11, 5), layout='constrained')
        for (epoch, size), group in spectra.groupby(['analysis_epoch', 'segment_cycles'], sort=False):
            group = group.loc[group.frequency_hz.gt(0)]
            ax.loglog(group.frequency_hz, group.psd_us2_per_hz,
                      label=f'{epoch} / {int(size)} cycles / {int(group.segments.iloc[0])} segments')
        ax.set(xlabel='Frequency (Hz)', ylabel='PSD (µs²/Hz)', title='Shared local Welch spectra · requested inputs only')
        ax.grid(alpha=.2)
        ax.legend(fontsize=7)
        finish(fig, 'spectra', 'Locally calculated physical-power spectra share one panel. Hann windows, 50% overlap, linear detrending per segment; no segment spans a gap or epoch. Each curve retains its own measured cadence and resolution. Curves are not interpolated onto a fabricated shared grid.')
    model = products.get('_pca')
    if model is not None:
        population = products['_pca_population']
        fig, axes = plt.subplots(2, 2, figsize=(14, 9), layout='constrained')
        covariance = products['pca_covariance'].pivot(index='phase', columns='other_phase', values='covariance_us2')
        image = axes[0, 0].imshow(covariance, cmap='RdBu_r', origin='lower')
        fig.colorbar(image, ax=axes[0, 0], label='Covariance (µs²)')
        axes[0, 0].set(title='Shared covariance', xlabel='Phase', ylabel='Phase')
        axes[0, 1].bar(np.arange(len(model['fraction']))+1, model['fraction']*100)
        axes[0, 1].set(xlabel='Principal component', ylabel='Variance (%)')
        for k, values in enumerate(model['loadings'][:3]):
            axes[1, 0].plot(values, '.-', label=f'PC{k+1}')
        axes[1, 0].set(xlabel='Aligned phase', ylabel='Loading')
        axes[1, 0].legend(fontsize=8)
        for (epoch, run), group in population.groupby(['analysis_epoch', 'run'], sort=False):
            axes[1, 1].plot(group.elapsed_mid_s/3600, model['scores'][group.index, 0], lw=.7,
                            label=epoch if run == population.loc[population.analysis_epoch.eq(epoch), 'run'].iloc[0] else None)
        axes[1, 1].set(xlabel='Observed elapsed hours within each epoch', ylabel='Shared PC1 score (µs)')
        axes[1, 1].legend(fontsize=7)
        fig.suptitle('Shared complete-cycle phase PCA · accepted alignment and explicit request required')
        finish(fig, 'pca', 'One covariance PCA basis is fitted to all requested aligned complete cycles in unscaled microseconds, centred by phase. Between-epoch changes remain in the covariance. Scores use local elapsed axes and stop at run boundaries; components do not identify physical mechanisms.')
    _draw_motion(products, directory, finish, plt)
    return plots


def _draw_variation(products, directory):
    """Render display-only variation/stability views over retained local products."""
    import matplotlib.pyplot as plt
    directory=Path(directory)
    plots=[]
    def finish(fig,name,caption):
        filename='shared_swing_'+name+'.png'
        fig.savefig(directory/filename,dpi=125);plt.close(fig)
        plots.append((filename,caption))
    rolling = products.get('rolling', pd.DataFrame())
    if not rolling.empty:
        from .suite.plot_limits import flag_offscale
        fig, axes = plt.subplots(3, 2, figsize=(15, 10), sharex='col', layout='constrained')
        metrics = ('mean_period_minus_nominal_us', 'trailing_range_us', 'trailing_sd_us')
        palette=plt.rcParams['axes.prop_cycle'].by_key()['color']
        epoch_colors={epoch:palette[i%len(palette)] for i,epoch in enumerate(rolling.analysis_epoch.unique())}
        for col, sampling in enumerate(('dense', 'cycle')):
            for (epoch, run), group in rolling.loc[rolling.sampling.eq(sampling)].groupby(['analysis_epoch', 'valid_run'], sort=False):
                for row,(ax,metric) in enumerate(zip(axes[:,col],metrics)):
                    ax.plot(group.elapsed_end_s/3600,group[metric],lw=.85,color=epoch_colors[epoch],
                            label=epoch if row==0 and run == rolling.loc[rolling.analysis_epoch.eq(epoch) & rolling.sampling.eq(sampling), 'valid_run'].iloc[0] else None)
            axes[0, col].set_title('Every eligible period' if sampling == 'dense' else 'Once per complete cycle')
            axes[-1, col].set_xlabel('Observed elapsed hours within each epoch · independent overlays')
            if axes[0, col].get_legend_handles_labels()[0]:
                axes[0, col].legend(fontsize=7)
        for row, label in enumerate(('15-period mean − nominal (µs)', 'Trailing 120 s range (µs)', 'Trailing 120 s population SD (µs)')):
            for ax in axes[row]:
                ax.set_ylabel(label)
                ax.grid(alpha=.15)
                if row:ax.set_ylim(bottom=0)
        full_name='shared_swing_rolling_variation_full_range.png'
        fig.savefig(directory/full_name,dpi=125)
        offscale=[]
        for col, sampling in enumerate(('dense','cycle')):
            selected=rolling.loc[rolling.sampling.eq(sampling)]
            for row,metric in enumerate(metrics):
                side,bounds=flag_offscale(axes[row,col],selected.elapsed_end_s/3600,selected[metric],
                    selected.analysis_epoch,quantiles=(0.,.98) if row else (.01,.99),zero=bool(row))
                if bounds is not None:
                    view=selected.iloc[np.flatnonzero(side)].copy()
                    keep=[name for name in ('report_id','analysis_epoch','local_epoch','sampling','valid_run',
                          'end_seq','elapsed_end_s','receipt_end_utc') if name in view]
                    view=view[keep]
                    view['panel']=metric
                    view['value']=selected[metric].to_numpy()[side!=0]
                    view['display_low'],view['display_high']=bounds
                    view['side']=np.where(side[side!=0]<0,'below','above')
                    offscale.extend(view.to_dict('records'))
        products['rolling_offscale']=pd.DataFrame(offscale,columns=['report_id','analysis_epoch','local_epoch',
            'sampling','valid_run','end_seq','elapsed_end_s','receipt_end_utc','panel','value',
            'display_low','display_high','side'])
        finish(fig, 'rolling_variation', 'Locally calculated means and exact trailing 120 s range/SD retain every observation. Display bounds use each epoch’s central 98% for means and 0–P98 for range/SD, unioned across epochs, with 10% padding. Counted black Xs retain off-scale times; full-range views and exact off-scale values are exported. Cadences remain separate and gaps stay gaps.')
        plots.append((full_name,'The same local means and variation on full-range axes; all extreme episodes remain visible.'))
    stable = products['stability_pooled']
    if not stable.empty:
        from matplotlib.lines import Line2D
        fig, ax = plt.subplots(figsize=(11, 5.5), layout='constrained')
        local = products['stability_local']
        for epoch, group in local.groupby('analysis_epoch', sort=False):
            if group.adev_ppm.gt(0).any():
                line,=ax.loglog(group.tau_s,group.adev_ppm.where(group.adev_ppm.gt(0)),alpha=.65,lw=1.8,label=epoch)
                ax.loglog(group.tau_s,group.hdev_ppm.where(group.hdev_ppm.gt(0)), '--',color=line.get_color(),alpha=.65,lw=1.8)
        valid = stable.loc[stable.status.eq('available')]
        for metric, label, marker, color in (('adev_ppm','Pooled Allan','o','#245a78'),('hdev_ppm','Pooled Hadamard','^','#bb652f')):
            group=valid.loc[valid[metric].gt(0)]
            strong=group.loc[~group.low_support];weak=group.loc[group.low_support]
            ax.scatter(strong.tau_s,strong[metric],marker=marker,s=58,facecolors=color,edgecolors=color,
                       linewidths=1.4,label=label,zorder=4)
            ax.scatter(weak.tau_s,weak[metric],marker=marker,s=76,facecolors='white',edgecolors=color,
                       linewidths=1.8,zorder=5)
        ax.set(xscale='log',yscale='log',xlabel='Averaging time (s)',ylabel='Fractional-frequency deviation (ppm)', title='Shared complete-cycle stability')
        ax.grid(alpha=.2)
        handles,labels=ax.get_legend_handles_labels()
        handles += [Line2D([],[],color='#444',lw=1.8,ls='-',label='Epoch Allan: solid'),
                    Line2D([],[],color='#444',lw=1.8,ls='--',label='Epoch Hadamard: dashed'),
                    Line2D([],[],ls='none',marker='o',ms=7,mfc='#444',mec='#444'),
                    Line2D([],[],ls='none',marker='o',ms=8,mfc='white',mec='#444',mew=1.8)]
        labels += ['Epoch Allan: solid','Epoch Hadamard: dashed',
                   'Filled: ≥10 disjoint three-block spans','Open: <10 disjoint three-block spans']
        ax.legend(handles,labels,fontsize=8,ncol=2)
        finish(fig, 'stability', 'Local epoch curves are thicker: solid Allan and dashed Hadamard. Pooled circles/triangles remain unconnected because contributing epochs can change with averaging time. Filled markers have at least 10 disjoint three-block spans; white-centred open markers have fewer. This is a support flag, not a confidence interval; overlapping counts are not independent degrees of freedom.')
    return plots


def _draw_motion(products, directory, finish, plt):
    observations = products.get('motion_observations', pd.DataFrame())
    if observations.empty:
        return
    fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout='constrained')
    for epoch, group in observations.loc[observations.available].groupby('analysis_epoch', sort=False):
        for side, style in (('tick', '-'), ('tock', '--')):
            for row, metric in enumerate(('velocity_mm_s', 'amplitude_deg')):
                values = group[side+'_'+metric].dropna()
                if len(values):
                    axes[row, 0].hist(values, bins=60, histtype='step', linestyle=style, label=epoch+' / '+side)
    cycles = products.get('motion_cycles', pd.DataFrame())
    if not cycles.empty:
        for (epoch, run), group in cycles.loc[cycles.available].groupby(['analysis_epoch', 'series_run'], sort=False):
            for side, style in (('tick', '-'), ('tock', '--')):
                for row, metric in enumerate(('velocity_mm_s', 'amplitude_deg')):
                    axes[row, 1].plot(group.time_s/3600, group[side+'_'+metric], linestyle=style, lw=.8,
                        label=epoch+' / '+side if run == cycles.loc[cycles.analysis_epoch.eq(epoch)&cycles.available, 'series_run'].iloc[0] else None)
    for row, label in enumerate(('Passage speed (mm/s)', 'Estimated semi-amplitude (°)')):
        axes[row, 0].set(xlabel=label, ylabel='Eligible passages')
        axes[row, 1].set(xlabel='Observed elapsed hours within each epoch', ylabel=label)
        for ax in axes[row]:
            ax.grid(alpha=.15)
            if ax.get_legend_handles_labels()[0]:
                ax.legend(fontsize=6)
    fig.suptitle('Shared optical motion · locally transformed passages and complete cycles')
    finish(fig, 'motion', 'Speed is effective optical path divided by calibrated blocked duration. Semi-amplitude uses vP/(2πr) near bottom dead centre. Individual transforms precede averaging. Tick/tock preserve capture identity; physical direction is unassigned. No phase anchor is needed for the absolute distributions or local timelines.')
    pairs = products.get('motion_pairs', pd.DataFrame())
    if not pairs.empty:
        fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout='constrained')
        for ax, metric in zip(axes.flat, ('pair_speed_mm_s', 'speed_difference_mm_s',
                                          'pair_speed_pct', 'speed_difference_pct')):
            values = pairs[metric].dropna().to_numpy()
            bins = np.histogram_bin_edges(values, bins=60) if len(values) else np.linspace(-1, 1, 10)
            for epoch, group in pairs.groupby('analysis_epoch', sort=False):
                ax.hist(group[metric].dropna(), bins=bins, histtype='step', label=epoch)
            ax.set(xlabel=metric.replace('_', ' '), ylabel='Complete local pairs')
            ax.grid(alpha=.15)
            ax.legend(fontsize=7)
        fig.suptitle('Shared valid adjacent-pair distributions · all local alignments')
        finish(fig, 'pair_distributions', 'All complete locally calculated pairs, including epochs without accepted impulse alignment. Cycle normalization and tick-minus-tock signs are preserved. No cross-report or cross-gap pairs are created; phase ownership is retained in the exports.')
    pairs = pairs.loc[pairs.accepted_alignment] if not pairs.empty else pairs
    if pairs.empty:
        return
    metrics = ['pair_speed_pct', 'speed_difference_pct', 'blocked_mean_s', 'blocked_difference_fraction']
    fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout='constrained')
    for ax, metric in zip(axes.flat, metrics):
        for epoch, group in pairs.groupby('analysis_epoch', sort=False):
            profile = group.groupby('phase')[metric].agg(['mean', 'count'])
            ax.plot(profile.index, profile['mean'], '.-', alpha=.5, label=epoch)
        pooled = pairs.groupby('phase')[metric].mean()
        ax.plot(pooled.index, pooled, 'k-', lw=2, label='Pooled eligible pairs')
        ax.set(xlabel='Aligned adjacent pair phase', ylabel=metric.replace('_', ' '))
        ax.grid(alpha=.15)
        ax.legend(fontsize=7)
    fig.suptitle('Shared adjacent optical pairs · complete local cycles and accepted anchors only')
    finish(fig, 'motion_pairs', 'Every pair and its cycle normalization were calculated locally before stacking. Differences are source tick minus source tock even for odd anchors. Phase means use actual pair counts; run, source half ownership and cycle keys remain exported.')
    optional = [('motion_pair_shifted', 'speed_difference_pct', 'Shifted tick-minus-tock (%)'),
                ('motion_pair_decay', 'corrected_fraction', 'Selected decay-adjusted fraction')]
    if 'pair_speed_residual_pct' in pairs:
        optional.append(('motion_pairs', 'pair_speed_residual_pct', 'Requested within-cycle tail reference residual (%)'))
    optional = [(n, m, t) for n, m, t in optional if n in products and m in products[n]]
    if optional:
        fig, axes = plt.subplots(len(optional), 1, figsize=(12, 3.7*len(optional)), squeeze=False, layout='constrained')
        for ax, (name, metric, title) in zip(axes.flat, optional):
            table = products[name]
            for epoch, group in table.loc[table.accepted_alignment].groupby('analysis_epoch', sort=False):
                means = group.groupby('phase')[metric].mean()
                ax.plot(means.index, means, '.-', label=epoch)
            ax.set(title=title, xlabel='Aligned pair phase')
            ax.grid(alpha=.15)
            if ax.get_legend_handles_labels()[0]:
                ax.legend(fontsize=7)
        finish(fig, 'motion_pair_options', 'Only explicitly requested local shifted-pair, selected smooth-phase or per-cycle tail references enter these panels. Their original support, bounds and capture ownership are retained. They do not establish settling, a physical mode or a direction.')
    distribution = products.get('motion_pair_distributions', pd.DataFrame())
    if not distribution.empty:
        # Plot each locally computed whole-run density with its own absolute
        # bandwidth, never refit a common KDE across gaps or report populations.
        import json
        fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout='constrained')
        for ax, metric in zip(axes.flat, ('pair_speed_mm_s', 'speed_difference_mm_s', 'pair_speed_pct', 'speed_difference_pct')):
            chosen = distribution.loc[distribution.accepted_alignment & distribution.metric.eq(metric)
                & distribution.split_bin.eq(-1) & distribution.density_status.eq('available')]
            for row in chosen.itertuples():
                ax.plot(json.loads(row.density_grid), json.loads(row.density), lw=.6, alpha=.35)
            ax.set(xlabel=metric.replace('_', ' '), ylabel='Local density (inverse metric units)')
            ax.grid(alpha=.15)
        fig.suptitle('Shared requested pair densities · each phase and continuous section keeps its local bandwidth')
        finish(fig, 'motion_pair_distributions', 'Overlaid local whole-section phase densities from requesting aligned inputs only. No common bandwidth or unit-power normalization is imposed across reports. Exact counts, bandwidths, Tukey boxes and every requested time split are in the CSV export; sparse/constant densities remain explicitly unavailable.')


def render(parts, stage, metadata):
    """Write shared CSV/plot products and return embeddable report fragments."""
    stage = Path(stage)
    products = _collect(parts)
    spots = products.get('spots', pd.DataFrame())
    products['phase_statistics'] = _phase_statistics(spots) if not spots.empty else pd.DataFrame()
    cycles = products.get('cycles', pd.DataFrame())
    pca_population = (cycles.loc[cycles.accepted_alignment & cycles.pca_requested].reset_index(drop=True)
                      if not cycles.empty else pd.DataFrame())
    model = None
    if not pca_population.empty:
        values = pca_population[[f'phase{p}_us' for p in range(15)]].to_numpy()
        model = core.pca(dict(phases=values))
        if len(values) > 1:
            cov = np.cov(values, rowvar=False, ddof=1)
            products['pca_covariance'] = pd.DataFrame([dict(phase=p, other_phase=q,
                covariance_us2=cov[p, q], complete_cycles=len(values)) for p in range(15) for q in range(15)])
        if model is not None:
            products['_pca'], products['_pca_population'] = model, pca_population
            products['pca_loadings'] = pd.DataFrame([dict(component=k+1, phase=p, loading=v,
                variance_fraction=model['fraction'][k]) for k, row in enumerate(model['loadings']) for p, v in enumerate(row)])
            scores = pca_population[['analysis_epoch', 'run', 'start_seq', 'source_first', 'source_last',
                                     'elapsed_mid_s', 'receipt_end_utc']].copy()
            for k in range(model['scores'].shape[1]):
                scores[f'PC{k+1}_us'] = model['scores'][:, k]
            products['pca_scores'] = scores
    exports = []
    for name, table in products.items():
        if name.startswith('_') or not isinstance(table, pd.DataFrame):
            continue
        filename = 'shared_swing_' + name + ('.csv.gz' if len(table) > 1000 else '.csv')
        table.to_csv(stage/'csv'/filename, index=False)
        exports.append(filename)
    plots = _draw(products, stage/'plots')
    if 'rolling_offscale' in products:
        filename='shared_swing_rolling_offscale.csv'
        products['rolling_offscale'].to_csv(stage/'csv'/filename,index=False)
        exports.append(filename)
    support = products['support']
    enabled = support.loc[support.components_requested] if not support.empty else support
    summary = dict(status='available' if not spots.empty else 'disabled or unavailable',
        eligible_spots=int(enabled.eligible_spots.sum()) if not enabled.empty else 0,
        aligned_spots=int(enabled.phase_spots.sum()) if not enabled.empty else 0,
        excluded_unaligned_spots=int(enabled.phase_excluded_unaligned.sum()) if not enabled.empty else 0,
        complete_cycles=len(cycles), aligned_complete_cycles=int(cycles.accepted_alignment.sum()) if not cycles.empty else 0,
        pca=dict(requested_epochs=int(cycles.loc[cycles.pca_requested, 'analysis_epoch'].nunique()) if not cycles.empty else 0,
                 eligible_aligned_cycles=len(pca_population), status='available' if model is not None else 'unavailable or not requested',
                 variance_fractions=model['fraction'].tolist() if model is not None else []),
        stability=products['stability_pooled'].to_dict('records'),
        epochs=support.to_dict('records'), requested_options=products['requests'].to_dict('records'),
        exports=['csv/'+p for p in exports], plots=['plots/'+p for p, _ in plots],
        policy='Local calibration is reused without recalibration. All local windows, complete cycles, stability differences, spectra and motion pairs are constructed separately inside their original epoch and continuity runs before stacking. Mechanical phase pooling requires accepted per-epoch impulse alignment. No missing samples, gap duration or event UTC are reconstructed.')
    policy = summary['policy']
    body = ['<section id="shared-swing-components"><h2>Shared pendulum analysis panels</h2><p>'+escape(policy)+'</p>']
    markdown = ['## Shared pendulum analysis panels', '', policy, '']
    if not support.empty:
        view = support[['analysis_epoch', 'components_requested', 'eligible_spots', 'excluded_spots',
                        'accepted_alignment', 'phase_excluded_unaligned', 'complete_cycles',
                        'complete_dense_ranges', 'motion_complete_pairs', 'local_status']]
        h, m = _table(view)
        body += ['<h3>Support and exclusions</h3><div class="scroll">'+h+'</div>']
        markdown += ['### Support and exclusions', '', m]
    for filename, caption in plots:
        body.append('<figure><img src="plots/'+filename+'" alt="'+escape(caption, quote=True)+'"><figcaption>'+escape(caption)+'</figcaption></figure>')
        markdown += [f'![{caption}](plots/{filename})', '']
    if not products['stability_pooled'].empty:
        h, m = _table(products['stability_pooled'])
        body += ['<h3>Shared stability support</h3><div class="scroll">'+h+'</div>']
        markdown += ['### Shared stability support', '', m]
    body.append('<details><summary>Shared analysis exports and requested options</summary><ul>')
    body += ['<li><a href="csv/'+name+'">'+name+'</a></li>' for name in exports]
    body.append('</ul><p>Options are preserved separately for each independent report. Unaligned populations still contribute valid absolute spot, local variation, stability, spectral and optical motion results. They are excluded from mechanical phase profiles, signed phase contributions and shared phase PCA. Receipt fields identify actual last contributing capture receipts, with absent mappings left blank.</p></details></section>')
    markdown += ['Options remain per input report; full local products and support are available in the shared CSV exports.', '']
    return dict(html=''.join(body), markdown='\n'.join(markdown), summary=finite_json(summary))
