"""Shared PPS panels from independently derived captures, without recalibration.

Spot captures and eligible one-second intervals are different populations. Runs
are formed before selecting finite values, and Allan differences stay inside
those runs. No receipt-time gap, reset or excluded interval is compacted away.
"""
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from .suite.common import stats

CHANNELS = {
    'raw': 'raw_frequency_cycles',
    'normalized': 'diagnostic_normalized_cycles',
    'offline_residual': 'offline_residual_cycles',
}
LABELS = {
    'raw': 'Raw frequency offset',
    'normalized': 'Timer-projection normalized offset (diagnostic)',
    'offline_residual': 'Previous-window residual (diagnostic)',
}
def _number(frame, *names):
    for name in names:
        if name in frame:
            return pd.to_numeric(frame[name], errors='coerce')
    return pd.Series(np.nan, index=frame.index, dtype=float)


def _boolean(frame, name):
    if name not in frame:
        return pd.Series(False, index=frame.index)
    value = frame[name]
    if not value.dropna().isin([True, False]).all():
        raise ValueError(f'Invalid boolean {name} in PPS interval export')
    return value.fillna(False).astype(bool)


def _collect(parts):
    frames, notices = [], []
    for part in parts:
        original = part.get('clock_frame') if part['package'] == 'swing' else part['frame']
        if original is None or original.empty:
            notices.append(f"{part['id']}: PPS interval export unavailable; PPS channels cannot be pooled.")
            continue
        f = original.copy().reset_index(drop=True)
        z = pd.DataFrame(index=f.index)
        z['source_report'] = part['id']
        local = f.get('local_epoch', f.get('epoch', f.get('segment', pd.Series(0, index=f.index))))
        z['local_epoch'] = local
        z['analysis_epoch'] = f.get('analysis_epoch', part['id'] + ':pps-e' + local.astype(str))
        z['source_session'] = f.get('source_session', '')
        z['utc_basis'] = f.get('utc_basis', '')
        for name in ['source_row', 'seq', 'receipt_utc']:
            z[name] = _number(f, name)
        hz = float(part['settings']['nominal_hz'])
        z['nominal_hz'] = hz
        z['elapsed_s'] = _number(f, 'elapsed_cycles') / hz
        z['row_valid'] = _boolean(f, 'row_valid')
        z['frequency_valid'] = _boolean(f, 'frequency_valid')
        z['raw_frequency_cycles'] = _number(f, 'frequency_offset_cycles', 'offset_cycles')
        z['diagnostic_normalized_cycles'] = _number(f, 'diagnostic_adjusted_offset_cycles', 'diagnostic_offset_cycles')
        z['offline_residual_cycles'] = _number(f, 'offline_pps_adjusted_residual_cycles')
        for name in ['edge_tcb0', 'latency16', 'cap16', 'gps_status', 'holdover_age_ms', 'drop_pps', 'pps_jitter_ticks']:
            z[name] = _number(f, name)
        z['since_edge4_us'] = _number(f, 'since_edge4_us')
        z['large_latency_threshold_cycles'] = part['settings'].get('large_latency_cycles',485)
        if not np.isfinite(z.since_edge4_us).any():
            association = part.get('summary',{}).get('swing_association',{})
            notices.append(f"{part['id']}: local PPS/period-record association unavailable: " +
                str(association.get('reason') or 'no precomputed since_edge4_us channel') + '.')
        # Even a finite optional channel must belong to a valid spot capture.
        z['spot_latency_valid'] = z.row_valid & z.latency16.between(0, 65535) & z.latency16.eq(np.floor(z.latency16))
        z['spot_phase_valid'] = z.row_valid & z.cap16.between(0, 65535) & z.cap16.eq(np.floor(z.cap16))
        if 'capture_witness_status' in f:
            z['capture_witness_status'] = f.capture_witness_status
            z['spot_latency_valid'] &= f.capture_witness_status.eq('consistent')
            z['spot_phase_valid'] &= f.capture_witness_status.eq('consistent')
            unavailable = int(f.capture_witness_status.eq('unavailable').sum())
            if unavailable:
                notices.append(f"{part['id']}: capture witness unavailable on {unavailable:,} PPS records. They can contribute to timing, and are excluded from capture latency and timer-phase checks.")
        # Raw edge_tcb0 and captured cap16 are independent counter phases.
        z['spot_raw_edge_valid'] = (z.row_valid & z.edge_tcb0.between(0, 2**32-1)
            & z.edge_tcb0.eq(np.floor(z.edge_tcb0)))
        z['raw_edge_wrap_phase_cycles'] = ((z.edge_tcb0 + 32768) % 65536 - 32768).where(z.spot_raw_edge_valid)
        if 'edge_tcb0' not in f:
            notices.append(f"{part['id']}: raw edge_tcb0 unavailable; capture overview cannot use cap16 as a substitute.")
        step = z.seq.diff() % 2**32
        boundary = (z.analysis_epoch.ne(z.analysis_epoch.shift()) | step.ne(1)
                    | z.source_row.diff().ne(1))
        if 'boundary' in f:
            boundary |= _boolean(f, 'boundary')
        z['capture_run'] = boundary.cumsum()
        # Original phase runs are additional witnesses; they are never joined.
        if 'phase_run' in f:
            boundary |= f.phase_run.ne(f.phase_run.shift())
        z['sequence_step'] = _number(f, 'seq_step', 'seq_delta')
        if not z.sequence_step.notna().any():
            z['sequence_step'] = step.where(z.analysis_epoch.eq(z.analysis_epoch.shift()))
        for channel, column in CHANNELS.items():
            eligible = z.frequency_valid & np.isfinite(z[column])
            starts = boundary | ~eligible | ~eligible.shift(fill_value=False)
            z[channel + '_run'] = starts.cumsum()
            z[channel + '_eligible'] = eligible
            if not eligible.any():
                notices.append(f"{part['id']}: {LABELS[channel]} unavailable in the derived interval export.")
        if 'row_valid' not in f:
            notices.append(f"{part['id']}: spot-capture validity unavailable; latency, phase and state populations excluded.")
        for channel in ['gps_status', 'holdover_age_ms', 'drop_pps', 'pps_jitter_ticks']:
            if channel not in f:
                notices.append(f"{part['id']}: optional {channel} channel unavailable.")
        frames.append(z)
    return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()), notices



def _capture_overview_tables(frame):
    """Full spot-capture counts; display cuts never change exported populations."""
    valid = frame.spot_raw_edge_valid & frame.spot_latency_valid
    f = frame.loc[valid].copy()
    left, right = -150, 180
    near = f.raw_edge_wrap_phase_cycles.between(left, right)
    baseline = int(f.latency16.mode().iloc[0]) if len(f) else None
    ceiling = max(250, baseline + 100) if baseline is not None else 250
    low = baseline + 5 if baseline is not None else None
    away = f.loc[~near, 'latency16']
    high = min(int(away.max()), baseline + 100) if len(away) else low
    f['near_wrap'] = near
    histogram = (f.groupby(['latency16', 'near_wrap']).size().unstack(fill_value=0)
        .reindex(columns=[False, True], fill_value=0)
        .rename(columns={False:'away_from_wrap_records', True:'near_wrap_records'})
        .rename_axis('latency_cycles').reset_index())
    histogram.columns.name = None
    coordinates = (f.loc[near].groupby(['raw_edge_wrap_phase_cycles', 'latency16'])
        .size().reset_index(name='records'))
    coordinates['counter_sample_phase_cycles'] = coordinates.raw_edge_wrap_phase_cycles + coordinates.latency16
    coordinates['within_plot_latency_limit'] = coordinates.latency16.le(ceiling)
    exclusions = []
    for (report, epoch), group in frame.groupby(['source_report','analysis_epoch'], sort=False):
        selected = valid.loc[group.index]
        phase = group.raw_edge_wrap_phase_cycles.between(left, right)
        latency = group.latency16
        exclusions.append(dict(source_report=report, analysis_epoch=epoch, records=len(group),
            invalid_spot_records=int((~group.row_valid).sum()),
            valid_spots_invalid_raw_edge=int((group.row_valid & ~group.spot_raw_edge_valid).sum()),
            valid_spots_invalid_latency=int((group.row_valid & ~group.spot_latency_valid).sum()),
            overview_records=int(selected.sum()), near_wrap_records=int((selected & phase).sum()),
            away_from_wrap_records=int((selected & ~phase).sum()),
            above_plot_latency_limit=int((selected & latency.gt(ceiling)).sum()),
            near_wrap_above_plot_latency_limit=int((selected & phase & latency.gt(ceiling)).sum()),
            away_below_shoulder=int((selected & ~phase & latency.lt(low)).sum()) if low is not None else 0,
            away_above_shoulder=int((selected & ~phase & latency.gt(high)).sum()) if high is not None else 0,
            wrap_left_cycles=left, wrap_right_cycles=right, baseline_cycles=baseline,
            plot_latency_limit_cycles=ceiling, shoulder_low_cycles=low, shoulder_high_cycles=high))
    by_epoch = (f.groupby(['source_report', 'analysis_epoch', 'latency16', 'near_wrap'])
        .size().reset_index(name='records'))
    return f, dict(capture_overview_histogram=histogram,
        capture_overview_coordinates=coordinates, capture_overview_epoch_histogram=by_epoch,
        capture_overview_exclusions=pd.DataFrame(exclusions))


def pooled_allan(frame, channel, *, max_m=131072, min_disjoint=20):
    """Pool sums of squared within-run differences at common one-second taus.

    The input retains all rows and explicit channel eligibility/run identifiers.
    ``disjoint_pairs`` counts nonoverlapping 2m-sample windows in real runs;
    ``overlapping_pairs`` is the actual number of squared differences pooled.
    Large epoch offsets cannot create a difference across epoch boundaries.
    """
    contribution_columns = ['channel', 'analysis_epoch', 'source_report', 'run', 'tau_s', 'm',
        'first_source_row', 'last_source_row', 'first_seq', 'last_seq', 'samples',
        'overlapping_pairs', 'disjoint_pairs', 'sum_squared_fractional_differences']
    pooled_columns = ['channel', 'tau_s', 'm', 'adev_fractional', 'adev_ppm',
        'overlapping_pairs', 'disjoint_pairs', 'epochs', 'runs', 'status']
    rows = []
    if frame.empty:
        return pd.DataFrame(columns=contribution_columns), pd.DataFrame(columns=pooled_columns)
    eligible = frame[channel + '_eligible']
    # Only now select eligible rows; run ids were built on the full population.
    for (epoch, report, run), group in frame.loc[eligible].groupby(
            ['analysis_epoch', 'source_report', channel + '_run'], sort=False):
        values = (group[CHANNELS[channel]] / group.nominal_hz).to_numpy(float)
        sums = np.r_[0., np.cumsum(values)]
        m = 1
        while 2*m <= len(values) and m <= max_m:
            differences = (sums[2*m:] - 2*sums[m:-m] + sums[:-2*m]) / m
            rows.append(dict(channel=channel, analysis_epoch=epoch, source_report=report,
                run=int(run), tau_s=float(m), m=m,
                first_source_row=group.source_row.iloc[0], last_source_row=group.source_row.iloc[-1],
                first_seq=group.seq.iloc[0], last_seq=group.seq.iloc[-1], samples=len(group),
                overlapping_pairs=len(differences), disjoint_pairs=len(values)//(2*m),
                sum_squared_fractional_differences=float(np.sum(differences**2))))
            m *= 2
    contributions = pd.DataFrame(rows, columns=contribution_columns)
    pooled = []
    for m, group in contributions.groupby('m', sort=True):
        pairs, disjoint = int(group.overlapping_pairs.sum()), int(group.disjoint_pairs.sum())
        adev = float(np.sqrt(group.sum_squared_fractional_differences.sum()/pairs/2))
        pooled.append(dict(channel=channel, tau_s=float(m), m=int(m), adev_fractional=adev,
            adev_ppm=adev*1e6, overlapping_pairs=pairs, disjoint_pairs=disjoint,
            epochs=int(group.analysis_epoch.nunique()), runs=len(group),
            status='available' if disjoint >= min_disjoint else 'limited support'))
    return contributions, pd.DataFrame(pooled, columns=pooled_columns)


def _table(frame):
    if frame.empty:
        return '<p>Unavailable for this population.</p>', 'Unavailable for this population.\n'
    view = frame.copy()
    for col in view:
        view[col] = view[col].map(lambda v: '' if pd.isna(v) else f'{v:.6g}' if isinstance(v, float) else str(v))
    rows = [list(view.columns)] + view.values.tolist()
    rows = [[v.replace('|', '\\|').replace('\n', ' ') for v in row] for row in rows]
    widths = [max(3, max(len(row[i]) for row in rows)) for i in range(len(rows[0]))]
    def line(row):
        return '| ' + ' | '.join(v.ljust(w) for v, w in zip(row, widths)) + ' |'
    markdown = '\n'.join([line(rows[0]), line(['-'*w for w in widths])] + [line(row) for row in rows[1:]]) + '\n'
    return view.to_html(index=False, escape=True), markdown


def _characteristics(frame):
    rows = []
    for channel, column in CHANNELS.items():
        mask = frame[channel + '_eligible']
        values = frame.loc[mask, column]
        for unit, factor in [('cycles/s', 1.), ('ppm', 1e6/frame.loc[mask, 'nominal_hz'])]:
            rows.append(dict(channel=channel, label=LABELS[channel], population='Eligible local one-second intervals',
                             unit=unit, **stats(values*factor)))
    for name, mask in [('spot_capture_latency', frame.spot_latency_valid),
                       ('frequency_endpoint_latency', frame.spot_latency_valid & frame.frequency_valid)]:
        rows.append(dict(channel=name, label='Capture/ISR latency',
            population='Valid spot captures' if name.startswith('spot') else 'Eligible frequency endpoints',
            unit='cycles', **stats(frame.loc[mask, 'latency16'])))
    rows.append(dict(channel='reported_pps_jitter',label='Reported PPS jitter',
        population='Valid spot captures with finite optional jitter channel',unit='ticks',
        **stats(frame.loc[frame.row_valid & np.isfinite(frame.pps_jitter_ticks),'pps_jitter_ticks'])))
    return pd.DataFrame(rows)


def render(parts, stage, metadata):
    """Return report fragments and write reusable pooled PPS products in stage."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    stage = Path(stage)
    csv, plots = stage/'csv', stage/'plots'
    csv.mkdir(exist_ok=True); plots.mkdir(exist_ok=True)
    frame, notices = _collect(parts)
    html, markdown = ['<!-- shared-pps:start -->', '<h2>Shared PPS analysis</h2>'], ['## Shared PPS analysis\n']
    description = ('Independent local calculations are pooled without recalibrating captures. '
        'Spot latency and timer-phase coverage use valid captures, including captures that do not end an eligible frequency interval. '
        'Raw frequency, timer-projection normalization and previous-window residuals remain separate channels. '
        'All time-series lines and Allan windows stop at exclusions, sequence gaps and epoch boundaries. '
        'Receipt UTC is a capture witness; no observations are synthesized across gaps.')
    html.append('<p>'+description+'</p>'); markdown.append(description+'\n')
    if frame.empty:
        for notice in notices:
            html.append('<p>'+escape(notice)+'</p>'); markdown.append(notice+'\n')
        html.append('<!-- shared-pps:end -->')
        return dict(html='\n'.join(html), markdown='\n'.join(markdown),
                    summary=dict(status='unavailable', notices=notices))
    frame.to_csv(csv/'combined_pps_intervals.csv.gz', index=False)
    characteristics = _characteristics(frame)
    quality = frame.groupby(['source_report', 'analysis_epoch'], sort=False).agg(
        records=('seq', 'size'), valid_spot_records=('row_valid', 'sum'),
        spot_latency_records=('spot_latency_valid', 'sum'), spot_phase_records=('spot_phase_valid', 'sum'),
        eligible_frequency_intervals=('raw_eligible', 'sum'),
        normalized_intervals=('normalized_eligible', 'sum'), offline_residual_intervals=('offline_residual_eligible', 'sum'),
        receipt_utc_records=('receipt_utc', 'count')).reset_index()
    health = []
    for (report, epoch), group in frame.groupby(['source_report', 'analysis_epoch'], sort=False):
        state_valid = group.row_valid & group.gps_status.isin([0,1,2,3])
        adjacent = (state_valid & state_valid.shift(fill_value=False)
                    & group.capture_run.eq(group.capture_run.shift()))
        ages = group.holdover_age_ms.where(group.row_valid & group.holdover_age_ms.ge(0)
            & group.holdover_age_ms.lt(2**32) & group.holdover_age_ms.eq(np.floor(group.holdover_age_ms)))
        drops = group.drop_pps.where(group.row_valid & group.drop_pps.ge(0)
            & group.drop_pps.lt(2**32) & group.drop_pps.eq(np.floor(group.drop_pps)))
        drop_pair = (drops.notna() & drops.shift().notna()
                     & group.capture_run.eq(group.capture_run.shift()))
        sequence_gap = group.sequence_step.gt(1)
        health.append(dict(source_report=report, analysis_epoch=epoch,
            valid_state_captures=int(state_valid.sum()),
            locked_percent=100*int((state_valid & group.gps_status.eq(2)).sum())/state_valid.sum() if state_valid.any() else None,
            lock_unlock_transitions=int((adjacent & group.gps_status.eq(2).ne(group.gps_status.shift().eq(2))).sum()) if adjacent.any() else None,
            sequence_gaps=int(sequence_gap.sum()), missing_sequence_records=int((group.sequence_step[sequence_gap]-1).sum()),
            positive_holdover_captures=int(ages.gt(0).sum()) if ages.notna().any() else None,
            maximum_holdover_age_ms=ages.max() if ages.notna().any() else None,
            new_drop_counter_changes=int((drop_pair & (drops.diff()%2**32).gt(0)).sum()) if drop_pair.any() else None))
    health = pd.DataFrame(health)
    states = frame.copy()
    valid_state = states.row_valid & states.gps_status.isin([0, 1, 2, 3])
    states['state'] = states.gps_status.map({0:'Free run', 1:'Acquiring', 2:'Locked', 3:'Holdover'}).where(valid_state, 'Unavailable/invalid')
    gps = states.groupby('state', sort=False).size().rename('records').reset_index()
    gps['percent_all_captures'] = gps.records/len(frame)*100
    phase = frame.loc[frame.spot_phase_valid].copy()
    phase['phase_bin'] = (phase.cap16//256).astype(int)
    counts = phase.groupby('phase_bin').size().reindex(range(256), fill_value=0)
    phase_latency = phase.loc[phase.spot_latency_valid].groupby('phase_bin').latency16.agg(['count', 'median', 'mean', 'max'])
    bins = pd.DataFrame(dict(cap16_start=np.arange(256)*256, cap16_end=np.arange(256)*256+255,
        records=counts.to_numpy())).join(phase_latency.rename(columns={'count':'latency_records', 'median':'latency_median_cycles',
            'mean':'latency_mean_cycles', 'max':'latency_max_cycles'}))
    bins['latency_records'] = bins.latency_records.fillna(0).astype(int)
    if phase.empty:
        bins = bins.iloc[:0]
    unique = np.sort(phase.cap16.unique())
    coverage = pd.DataFrame([dict(valid_spot_captures=len(phase), unique_cap16=len(unique),
        coverage_percent=100*len(unique)/65536 if len(phase) else np.nan,
        largest_circular_empty_gap_ticks=int(np.diff(np.r_[unique, unique[0]+65536]).max()-1) if len(unique) else np.nan)])
    latency = frame.loc[frame.spot_latency_valid, 'latency16'].value_counts().sort_index().rename_axis('latency_cycles').reset_index(name='records')
    runs = []
    for channel in CHANNELS:
        for (report, epoch, run), group in frame.loc[frame[channel+'_eligible']].groupby(
                ['source_report','analysis_epoch',channel+'_run'], sort=False):
            runs.append(dict(channel=channel, source_report=report, analysis_epoch=epoch, run=int(run),
                samples=len(group), first_source_row=group.source_row.iloc[0], last_source_row=group.source_row.iloc[-1],
                first_seq=group.seq.iloc[0], last_seq=group.seq.iloc[-1],
                first_receipt_utc=group.receipt_utc.iloc[0], last_receipt_utc=group.receipt_utc.iloc[-1]))
    run_table = pd.DataFrame(runs)
    contributions, allan = [], []
    for channel in CHANNELS:
        c, a = pooled_allan(frame, channel)
        contributions.append(c); allan.append(a)
    contributions, allan = pd.concat(contributions, ignore_index=True), pd.concat(allan, ignore_index=True)
    overview, overview_tables = _capture_overview_tables(frame)
    tables = dict(quality=quality, health=health, characteristics=characteristics, gps_states=gps, cap16_coverage=coverage,
        cap16_bins=bins, latency_histogram=latency, runs=run_table,
        allan_contributions=contributions, allan=allan)
    tables.update(overview_tables)
    associated = frame.spot_latency_valid & np.isfinite(frame.since_edge4_us) & frame.since_edge4_us.ge(0)
    association_bins = pd.DataFrame()
    if associated.any():
        association = frame.assign(associated=associated).groupby(['source_report','analysis_epoch'],sort=False).agg(
            valid_spot_captures=('spot_latency_valid','sum'), associated_spot_captures=('associated','sum')).reset_index()
        association['unmatched_spot_captures'] = association.valid_spot_captures-association.associated_spot_captures
        exposure = frame.loc[associated]
        # Local association is already resolved. These are descriptive shared
        # bins, never a new cross-file counter alignment.
        edges = np.r_[np.arange(0.,2050.,50.),max(2001.,exposure.since_edge4_us.max()+1)]
        counts,_ = np.histogram(exposure.since_edge4_us,edges)
        large = exposure.latency16.gt(exposure.large_latency_threshold_cycles)
        spikes,_ = np.histogram(exposure.loc[large,'since_edge4_us'],edges)
        association_bins = pd.DataFrame(dict(since_edge4_us_start=edges[:-1],since_edge4_us_end=edges[1:],
            associated_valid_spot_captures=counts,large_latency_captures=spikes,
            large_per_million=np.divide(spikes*1e6,counts,out=np.full(len(counts),np.nan),where=counts>0)))
        tables.update(swing_association_coverage=association,swing_association_bins=association_bins)
    for name, table in tables.items():
        table.to_csv(csv/f'combined_pps_{name}.csv', index=False)

    def section(title, description, table=None):
        html.append('<h3>'+escape(title)+'</h3><p>'+escape(description)+'</p>')
        markdown.append('### '+title+'\n\n'+description+'\n')
        if table is not None:
            h, m = _table(table); html.append(h); markdown.append(m)

    def save(fig, name, caption):
        if not fig.get_constrained_layout():
            fig.tight_layout()
        fig.savefig(plots/(name+'.png'), dpi=135); plt.close(fig)
        path = 'plots/'+name+'.png'
        html.append(f'<figure><img src="{path}" alt="{escape(caption, quote=True)}"><figcaption>{escape(caption)}</figcaption></figure>')
        markdown.append(f'![{caption}]({path})\n')

    section('Capture overview', 'Valid spot captures are pooled across all source epochs without requiring consecutive records. Raw edge_tcb0 modulo 65536 supplies wrap phase; cap16 is a separate timer phase. Near wrap means −150 through +180 cycles. The four panels show the stacked latency histogram, background shoulder, wrap-phase latency counts and counter sample phase (raw edge wrap phase plus latency16). Pooling is descriptive and may include differences between epochs. Dashed curves show observed per-phase minima, not a firmware timing model. Plot limits and excluded tails are counted in the exports; all outliers remain in the full histograms and coordinate counts.', overview_tables['capture_overview_exclusions'])
    if overview.empty:
        message = 'Capture overview unavailable: no valid spot captures with both raw edge_tcb0 and latency16.'
        html.append('<p>'+message+'</p>'); markdown.append(message+'\n')
    else:
        from .pps.core import PpsConfig, PpsResult
        from .pps.report import capture_overview
        result = PpsResult(overview, {}, {}, [], PpsConfig())
        fig = capture_overview(result)
        for ax in fig.axes:
            for annotation in ax.texts:
                annotation.set_text(annotation.get_text().replace('latency_histogram.csv', 'combined_pps_capture_overview_histogram.csv'))
        save(fig, 'combined_pps_capture_overview', 'PPS capture overview: raw TCB0 wrap phase and uncorrected latency16; full populations and display-tail counts are exported.')
    section('PPS populations and capture quality', 'Counts preserve original interval eligibility and exact source-row identities; full rows and channel run boundaries are exported.', quality)
    h,m=_table(gps);html.append(h);markdown.append(m)
    h,m=_table(health);html.append(h);markdown.append(m)
    fig, ax = plt.subplots(figsize=(9,3.5))
    ax.bar(gps.state, gps.records, color='#557fa6'); ax.set_ylabel('Captures'); ax.set_title('GPS state of valid spot captures; unavailable shown explicitly')
    save(fig,'combined_pps_states','GPS state counts are capture-weighted, not elapsed-time-weighted.')
    if not latency.empty or not phase.empty:
        section('Spot latency and timer-phase coverage', 'Valid capture witnesses contribute independently of frequency eligibility.', coverage)
    if not latency.empty:
        fig, ax = plt.subplots(figsize=(9,3.5))
        ax.bar(latency.latency_cycles, latency.records, width=1.0); ax.set_yscale('log')
        ax.set_xlabel('Capture/ISR latency (cycles)'); ax.set_ylabel('Spot captures (log scale)')
        save(fig,'combined_pps_latency','Exact pooled spot-latency counts; unavailable captures are excluded.')
    if not phase.empty:
        fig, axes = plt.subplots(2,1,figsize=(10,6),sharex=True)
        axes[0].bar(bins.cap16_start, bins.records, width=256, align='edge'); axes[0].set_ylabel('Spot captures')
        axes[1].plot(bins.cap16_start+127.5,bins.latency_median_cycles,label='Median')
        axes[1].plot(bins.cap16_start+127.5,bins.latency_max_cycles,alpha=.6,label='Maximum')
        axes[1].set_ylabel('Latency (cycles)'); axes[1].set_xlabel('Captured cap16 timer phase (ticks)'); axes[1].legend()
        save(fig,'combined_pps_cap16','256 equal timer-phase bins; empty phase bins remain visible.')
    if not association_bins.empty:
        section('Available local PPS/period-record associations', 'Only existing local since_edge4_us values are pooled; no streams are rematched. Exposure is associated valid spot captures, including frequency-ineligible endpoints. Large-latency events use each source analysis threshold. Original counter-alignment assumptions remain in force; unmatched captures stay explicit.', association)
        fig,axes=plt.subplots(2,1,figsize=(10,5),sharex=True)
        view=association_bins.loc[association_bins.since_edge4_us_start.lt(2000)]
        axes[0].bar(view.since_edge4_us_start,view.associated_valid_spot_captures,width=50,align='edge')
        axes[0].set_ylabel('Associated captures')
        axes[1].plot(view.since_edge4_us_start+25,view.large_per_million,'o-',markersize=3)
        axes[1].set_ylabel('Large latency per million');axes[1].set_xlabel('Time since locally associated period completion (µs)')
        save(fig,'combined_pps_swing_association','First 2 ms after locally associated period completion; all broader matches and exposure counts are exported.')
    section('Local frequency and diagnostic distributions', 'Raw values are primary. Normalized values retain each source analysis modal-projection calculation. Previous-window residuals use only precomputed local outputs; an absent output stays unavailable.', characteristics)
    fig, axes = plt.subplots(1,3,figsize=(13,3.5))
    for ax, (channel,column) in zip(axes,CHANNELS.items()):
        group=frame.loc[frame[channel+'_eligible']]
        values=group[column]/group.nominal_hz*1e6
        if len(values): ax.hist(values,bins=min(100,max(1,int(np.sqrt(len(values))))))
        else: ax.text(.5,.5,'Unavailable',ha='center',transform=ax.transAxes)
        ax.set_title(LABELS[channel],fontsize=9);ax.set_xlabel('ppm');ax.set_ylabel('Intervals')
    save(fig,'combined_pps_frequency','Each frequency channel uses its own retained local eligibility; epoch offsets are preserved.')
    section('Diagnostic timelines with retained gaps', 'Each line stays inside one uninterrupted eligible channel run and analysis epoch. Minute means are display summaries within runs. Recorded receipt UTC is used where available; records without a UTC witness have a separate local-elapsed panel. Display lines also stop at missing receipt witnesses and receipt jumps greater than five seconds. Receipt gaps do not establish a physical PPS outage.')
    display=[]
    for channel in ['normalized','offline_residual']:
        for (report,epoch,run), group in frame.loc[frame[channel+'_eligible']].groupby(['source_report','analysis_epoch',channel+'_run'],sort=False):
            group=group.copy()
            witnessed=np.isfinite(group.receipt_utc)
            receipt_step=group.receipt_utc.diff()
            group['display_run']=(witnessed.ne(witnessed.shift()) | receipt_step.gt(5) | receipt_step.le(0)).cumsum()
            for display_run, rows in group.groupby('display_run',sort=False):
                basis='receipt' if np.isfinite(rows.receipt_utc.iloc[0]) else 'elapsed'
                rows=rows.copy();rows['minute']=np.floor(rows['receipt_utc' if basis=='receipt' else 'elapsed_s']/60)
                z=rows.groupby('minute',sort=False).agg(elapsed_s=('elapsed_s','mean'),receipt_utc=('receipt_utc','mean'),
                    value_cycles=(CHANNELS[channel],'mean'),samples=('seq','size'),nominal_hz=('nominal_hz','first'),
                    first_source_row=('source_row','first'),last_source_row=('source_row','last')).reset_index()
                z['analysis_epoch']=epoch;z['source_report']=report;z['run']=run;z['display_run']=display_run
                z['channel']=channel;z['time_basis']=basis;display.append(z)
    for basis in ['receipt','elapsed']:
        population=[z for z in display if z.time_basis.iloc[0]==basis]
        if not population and (display or basis=='elapsed'):
            continue
        fig, axes=plt.subplots(2,1,figsize=(11,6))
        palette=plt.rcParams['axes.prop_cycle'].by_key()['color']
        epoch_colors={epoch:palette[i%len(palette)] for i,epoch in enumerate(frame.analysis_epoch.unique())}
        for ax,channel in zip(axes,['normalized','offline_residual']):
            labelled=set()
            for z in population:
                if z.channel.iloc[0]!=channel:continue
                x=pd.to_datetime(z.receipt_utc,unit='s',utc=True) if basis=='receipt' else z.elapsed_s/3600
                epoch=z.analysis_epoch.iloc[0]
                ax.plot(x,z.value_cycles/z.nominal_hz*1e6,'.-',markersize=3,
                    color=epoch_colors[epoch],label=epoch if epoch not in labelled else None)
                labelled.add(epoch)
            ax.set_ylabel('ppm');ax.set_xlabel('Recorded receipt UTC' if basis=='receipt' else 'Source analysis elapsed hours')
            ax.set_title(LABELS[channel],fontsize=10)
            if not len(ax.lines):ax.text(.5,.5,'Unavailable',ha='center',transform=ax.transAxes)
            elif len(labelled)<=16:ax.legend(fontsize=7)
        name='combined_pps_diagnostics' if basis=='receipt' else 'combined_pps_diagnostics_elapsed'
        save(fig,name,'Diagnostic minute summaries retain channel and receipt-witness gaps; '+('recorded UTC witnesses only.' if basis=='receipt' else 'local elapsed coordinates only; UTC unavailable.'))
    timeline = (pd.concat(display,ignore_index=True) if display else
        pd.DataFrame(columns=['analysis_epoch','run','channel','elapsed_s','receipt_utc','value_cycles','samples']))
    timeline.to_csv(csv/'combined_pps_diagnostic_timeline.csv',index=False)
    section('Gap-aware pooled PPS Allan deviation', 'At each common power-of-two tau, squared differences of adjacent equal-length one-second frequency averages are pooled by actual overlapping-pair count. Every 2m window lies within one uninterrupted local run. The table reports real disjoint support; fewer than 20 disjoint pairs is labeled limited support. No uncertainty interval or independence claim is made.', allan)
    fig,ax=plt.subplots(figsize=(9,4))
    for channel in CHANNELS:
        group=allan.loc[allan.channel.eq(channel)]
        if not group.empty:ax.loglog(group.tau_s,group.adev_fractional,'o-',label=LABELS[channel])
    ax.set_xlabel('Averaging time τ (s)');ax.set_ylabel('Fractional Allan deviation');ax.grid(True,which='both',alpha=.2)
    if len(ax.lines):ax.legend(fontsize=8)
    else:ax.text(.5,.5,'Insufficient uninterrupted pairs',ha='center',transform=ax.transAxes)
    save(fig,'combined_pps_allan','Pooled within-run PPS stability, with common tau coordinates and explicit pair support in CSV.')
    if notices:
        section('Unavailable PPS channels', 'Missing channels are retained as notices, without manufacturing substitute measurements.')
        for notice in notices:
            html.append('<p>'+escape(notice)+'</p>');markdown.append(notice+'\n')
    html.append('<!-- shared-pps:end -->')
    return dict(html='\n'.join(html),markdown='\n'.join(markdown),summary=dict(
        status='available',records=len(frame),epochs=int(frame.analysis_epoch.nunique()),
        spot_latency_records=int(frame.spot_latency_valid.sum()),spot_phase_records=int(frame.spot_phase_valid.sum()),
        capture_overview_records=len(overview), capture_overview_status='available' if len(overview) else 'unavailable',
        eligible_frequency_intervals=int(frame.raw_eligible.sum()),characteristics=characteristics.to_dict('records'),
        quality=quality.to_dict('records'),stability=allan.to_dict('records'),notices=notices,
        gap_policy='No cross-run, cross-epoch or excluded-row Allan windows; original local calculations retained.',
        products=['csv/combined_pps_intervals.csv.gz', 'csv/combined_pps_diagnostic_timeline.csv']+
                 [f'csv/combined_pps_{name}.csv' for name in tables]))
