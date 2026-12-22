"""Evidence from individual exported observations; no mechanical pass/fail limits.

All reference fits are frozen on the caller's UTC reference interval. Companion
JavaScript chunks intentionally work when the report is opened through file://.
"""
from pathlib import Path
import hashlib
import json
import numpy as np
import pandas as pd
from pendulum_analysis.profile import load_profile


CHUNK_ROWS = 5000
MIN_REFERENCE = 30


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if value is pd.NA:
        return None
    return value


def _flag(frame, name, default=False):
    if name not in frame:
        return pd.Series(default, index=frame.index)
    return frame[name].map(lambda x: str(x).lower() in ('true', '1', '1.0'))


def _number(frame, name, default=np.nan):
    return pd.to_numeric(frame[name], errors='coerce') if name in frame else pd.Series(default, index=frame.index)


def _group(settings, aligned, profile):
    # Distinct geometries, nominal periods and phase conventions cannot share a
    # fixed phase/direction reference. Epochs retain identity inside every group.
    key = dict(profile=settings.get('profile', profile), nominal_s=settings.get('swing_period_s', 2.),
               optical_path_mm=settings.get('optical_path_mm'), pivot_to_beam_mm=settings.get('pivot_to_beam_mm'),
               phase='impulse-aligned' if aligned else 'sequence-based',
               phase_origin=None if aligned else settings.get('phase_origin', 0),
               pps_window_seconds=settings.get('pps_window_seconds'),
               timing_reference=settings.get('timing_reference', 'exit'))
    if key['profile'] != 'synchronome':
        key.update(phase='phase-free by acquisition direction',phase_origin=None)
    ident = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12]
    return 'g-' + ident, key


def _write_chunk(out, ident, payload):
    relative = 'observation_chunks/' + ident + '.js'
    path = out / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(_clean(payload), separators=(',', ':'), allow_nan=False)
    path.write_text('window.POOLED_CHUNKS=window.POOLED_CHUNKS||{};window.POOLED_CHUNKS['
                    + json.dumps(ident) + ']=' + text + ';\n')
    return relative


def _cycles(frame):
    """Only genuine contiguous eligible phase-0..14 groups; never bridge epochs."""
    results = []
    for (part, epoch), data in frame.groupby(['part_id', 'epoch'], sort=False):
        data = data.sort_values('row_index')
        phase = data.phase.to_numpy()
        seq = data.seq.to_numpy()
        valid = data.valid.to_numpy(bool)
        generic = data.profile.iloc[0] != 'synchronome'
        starts = np.arange(len(data)) if generic else np.flatnonzero(phase == 0)
        errors = data.period_error_us.to_numpy()
        width = 1 if generic else load_profile('synchronome').cycle_events
        starts = starts[starts+width<=len(data)]
        if not len(starts): continue
        positions=starts[:,None]+np.arange(width)
        ok=valid[positions].all(axis=1)
        if width>1:
            ok &= (phase[positions]==np.arange(width)).all(axis=1)
            ok &= (np.diff(seq[positions],axis=1)==1).all(axis=1)
            ok &= ~data.continuity_boundary.to_numpy(bool)[positions[:,1:]].any(axis=1)

        positions=positions[ok];starts=starts[ok]
        if len(starts):
            result=data.iloc[starts][['group','session','regime','nominal_s','source_row']].copy().reset_index(drop=True)
            result=result.rename(columns={'source_row':'source_start'})
            same_setting = (data.regime.to_numpy()[positions] == data.regime.to_numpy()[starts, None]).all(axis=1)
            same_setting &= data.half_regime_consistent.to_numpy()[positions].all(axis=1)
            result.loc[~same_setting, 'regime'] = 'crossing or unassigned'
            result['part_id'],result['epoch'],result['width']=part,epoch,width
            result['seq']=seq[starts]
            result['continuity_boundary']=data.continuity_boundary.to_numpy()[starts]
            result['utc']=data.utc.to_numpy()[positions].mean(axis=1)
            result['mean_us']=errors[positions].mean(axis=1)
            result['cycle_error_us']=errors[positions].sum(axis=1)
            result['cycle_residual_us']=data.full_residual_us.to_numpy()[positions].sum(axis=1)
            results.extend(result.to_dict('records'))
    return pd.DataFrame(results)


def _assessment(data, cycles, events, scope, ident, label, group):
    eligible = data.loc[data.valid]
    errors = eligible.period_error_us.dropna()
    cs = cycles.loc[cycles.group.eq(group)] if len(cycles) else cycles
    if len(cs):
        if scope == 'session': cs = cs.loc[cs.session.eq(ident)]
        if scope == 'regime': cs = cs.loc[cs.regime.eq(ident)]
    diffs = []
    if len(cs):
        for _, run in cs.groupby(['part_id', 'epoch']):
            run = run.sort_values('seq')
            x = run.mean_us.to_numpy() / (run.nominal_s.to_numpy() * 1e6)
            joined=(np.diff(run.seq.to_numpy()) == run.width.to_numpy()[1:]) & ~run.continuity_boundary.to_numpy(bool)[1:]
            diffs.extend(np.diff(x)[joined])
    ids = set(data.part_id.astype(str) + ':' + data.row_index.astype(str))
    selected = [e for e in events if e['record_id'] in ids and e['type'] == 'half_excursion']
    full_events=[e for e in events if e['record_id'] in ids and e['type']=='full_excursion' and e['after_reference']]
    full_held=eligible.loc[eligible.full_screening_available & eligible.after_reference]
    held=eligible.loc[eligible.screening_available & eligible.after_reference]
    held_events=[e for e in selected if e['after_reference']]
    event_rows=set(e['record_id'] for e in held_events)
    episodes=0
    for _,run in held.groupby(['part_id','epoch','regime']):
        flagged=(run.part_id.astype(str)+':'+run.row_index.astype(str)).isin(event_rows).to_numpy()
        previous=np.r_[False,flagged[:-1]] & np.r_[False,np.diff(run.seq.to_numpy())==1]
        episodes+=int((flagged & ~previous).sum())
    phase_counts = pd.Series([e['phase'] for e in selected]).value_counts()
    side_counts = pd.Series([e['side'] for e in selected]).value_counts()
    phase_rates=[]
    for phase,sample in held.groupby('phase'):
        ids_phase=set(sample.part_id.astype(str)+':'+sample.row_index.astype(str))
        count=len(ids_phase & event_rows)
        phase_rates.append(dict(phase=phase,rows=len(sample),event_rows=count,event_fraction=count/len(sample)))
    dominant=max(phase_rates,key=lambda x:x['event_fraction']) if phase_rates and event_rows else None
    speeds = np.r_[eligible.tick_speed_mm_s.to_numpy(), eligible.tock_speed_mm_s.to_numpy()]
    amps = np.r_[eligible.tick_amplitude_deg.to_numpy(), eligible.tock_amplitude_deg.to_numpy()]
    return dict(scope=scope, id=ident, label=label, group=group, rows=len(data), valid_rows=len(eligible),
                excluded_rows=len(data)-len(eligible), exposure_hours=float(eligible.nominal_s.sum()/3600),
                mean_period_error_us=errors.mean(), rate_s_day=86400*(1/(1+cs.mean_us.mean()/(cs.nominal_s.iloc[0]*1e6))-1) if len(cs) else (86400*(1/(1+(errors/eligible.loc[errors.index,'nominal_s']).mean()/1e6)-1) if len(errors) else None),
                balanced_mean_period_error_us=cs.mean_us.mean() if len(cs) else None,
                rate_basis='complete balanced cycles' if len(cs) and cs.width.iloc[0]>1 else 'individual periods',
                complete_cycles=len(cs), cycle_sd_us=cs.mean_us.std(ddof=0) if len(cs) else None,
                adjacent_cycle_adev_fraction=float(np.sqrt(np.mean(np.square(diffs))/2)) if diffs else None,
                cycle_pairs=len(diffs), median_speed_mm_s=float(np.nanmedian(speeds)) if np.isfinite(speeds).any() else None,
                median_amplitude_deg=float(np.nanmedian(amps)) if np.isfinite(amps).any() else None,
                screened_events=len(selected), screened_rows=len(set(e['record_id'] for e in selected)),
                screening_available_rows=int(eligible.screening_available.sum()),held_out_rows=len(held),
                full_held_out_rows=len(full_held),full_held_out_event_rows=len(full_events),
                full_event_fraction=len(full_events)/len(full_held) if len(full_held) else None,
                held_out_exposure_hours=float(held.nominal_s.sum()/3600),held_out_event_rows=len(event_rows),held_out_episodes=episodes,
                event_fraction=len(event_rows)/len(held) if len(held) else None,
                phase_event_rates=phase_rates,dominant_phase=int(dominant['phase']) if dominant else None,
                dominant_side=str(side_counts.index[0]) if len(side_counts) else None,
                cancelled_events=sum(e['cancellation_fraction'] >= .8 for e in selected),
                follow_through_events=sum(e['follow_through_screened'] for e in selected),
                status='descriptive; reference-screened excursions are not inferred faults' if len(eligible) else 'no eligible calibrated observations')


def passage_motion(blocked, period, settings):
    """Transform a calibrated passage using its own blocked time and paired full period."""
    path = float(settings.get('optical_path_mm', np.nan))
    radius = float(settings.get('pivot_to_beam_mm', np.nan))
    speed = (path/blocked.where(blocked.gt(0))).where(np.isfinite(blocked) & (path > 0))
    amplitude = np.rad2deg(speed * period.where(period.gt(0))/(2*np.pi*radius)) if radius > 0 else speed*np.nan
    return speed, amplitude


def build_observations(parts, out, regimes, reference, profile, *, shared_chunks=None,
                       row_sink=None, chunk_prefix=""):
    """Build compact overview, fixed-reference screens and lazy individual rows."""
    out = Path(out)
    groups, frames, part_meta = {}, [], []
    for part in parts:
        original = part['frame'].reset_index(drop=True)
        cfg = part.get('settings', {})
        f = pd.DataFrame(index=original.index)
        f['part_id'], f['session'] = str(part['id']), str(part['session'])
        f['row_index'] = original.get('_review_row_index', np.arange(len(f)))
        for name, src in [('source_row','source_row'), ('seq','sequence_extended'), ('epoch','epoch'), ('phase','phase15')]:
            f[name] = _number(original, src)
        f['utc'] = _number(original, 'receipt_utc')
        for edge in range(5):
            key = f'edge{edge}_tcb0'
            if key in original:
                f[key] = original[key]
        for key in ('pps_scale', 'pps_factor', 'calibration_counter_segment'):
            if key in original:
                f[key] = original[key]
        for name in ('utc_basis', 'source_segment', 'measurement_source_row'):
            if name in original:
                f[name] = original[name]
        f['timing_reference'] = cfg.get('timing_reference', 'exit')
        for timing in ('midpoint', 'exit'):
            for component in ('full', 'tick_half', 'tock_half'):
                for suffix, unit in (('_s', '_raw_ms'), ('_pps_s', '_ms')):
                    key = timing + '_' + component + suffix
                    f[timing + '_' + component + unit] = _number(original, key) * 1000
        f['nominal_s'] = float(cfg.get('swing_period_s', 2.))
        f['profile'] = str(cfg.get('profile',profile))
        f['valid'] = _flag(original, 'calibrated_valid') & np.isfinite(_number(original, 'full_pps_s'))
        f['raw_valid'] = _flag(original, 'raw_valid')
        f['optical_clearance_suspect'] = _flag(original, 'optical_clearance_suspect')
        f['impulse_aligned'] = _flag(original, 'impulse_aligned')
        f['period_error_us'] = (_number(original, 'full_pps_s') - f.nominal_s) * 1e6
        f['full_period_ms'] = _number(original,'full_pps_s')*1000
        f['full_raw_ms'] = _number(original,'full_s')*1000
        if 'source_calibrated_valid' in original:
            f['acquisition_pair_valid'] = original.source_calibrated_valid
            for name in ('tick_half', 'tock_half', 'full'):
                f['acquisition_' + name + '_ms'] = original['source_' + name + '_pps_s'] * 1000
        f['elapsed_s'] = _number(original, 'elapsed_cycles') / float(cfg.get('nominal_hz', 16000000))
        f['continuity_boundary'] = (_flag(original,'boundary') | _flag(original,'optical_clearance_suspect') |
            _number(original,'seq_step',1).fillna(1).ne(1))
        if 'calibration_counter_segment' in original:
            f['continuity_boundary'] |= original.calibration_counter_segment.ne(original.calibration_counter_segment.shift())
        f['continuity_boundary'] |= f.source_row.diff().ne(1)
        for metric in ('temperature_C','humidity_pct','pressure_hPa'):
            f[metric]=_number(original,metric)
        f['group'] = ''
        for epoch, block in f.groupby('epoch', dropna=False):
            aligned = bool(block.impulse_aligned.all())
            ident, key = _group(cfg, aligned, profile)
            # Sequence origins across independent captures are arbitrary; don't
            # infer comparability from matching modulo numbers alone.
            if not aligned and cfg.get('profile',profile)=='synchronome':
                ident += '-' + str(part['id']) + '-e' + str(epoch)
            groups[ident] = dict(id=ident, **key)
            f.loc[block.index, 'group'] = ident
        f['regime'] = 'unassigned'
        for regime in regimes:
            mask = f.utc.ge(regime['start_utc']) & f.utc.lt(regime['end_utc'])
            f.loc[mask, 'regime'] = str(regime['id'])
        for side, parity in [('tick', 0), ('tock', 1)]:
            f[side+'_half_error_us'] = (_number(original, side+'_half_pps_s') - f.nominal_s/2)*1e6
            for suffix, fallback in [('source_row', 'source_row'), ('source_sequence', 'sequence_extended')]:
                source = side+'_'+suffix
                f[source] = _number(original, source if source in original else fallback)
            source_key = 'source_row'
            source_times = pd.Series(f.utc.to_numpy(), index=_number(original, source_key)).groupby(level=0).first()
            f[side+'_utc'] = f[side+'_source_row'].map(source_times)
            f[side+'_phase30'] = _number(original, side+'_phase30', 0) if side+'_phase30' in original else 2*f.phase+parity
            blocked = _number(original, side+'_blocked_pps_s')
            f[side+'_blocked_ms'] = blocked*1000
            f[side+'_open_ms'] = _number(original,side+'_open_pps_s')*1000
            for component in ('half','open','blocked'):
                f[side+'_'+component+'_raw_ms']=_number(original,side+'_'+component+'_s')*1000
            f[side+'_speed_mm_s'], f[side+'_amplitude_deg'] = passage_motion(
                blocked.where(f.valid), _number(original, 'full_pps_s'), cfg)
        frames.append(f)
        part_meta.append(dict(timing_reference=cfg.get('timing_reference', 'exit'), id=str(part['id']), session=str(part['session']), label=str(part['id']), source_folder=str(part['folder'])))
    allrows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if allrows.empty:
        return dict(schema='pooled-observations.v1', parts=[], groups=[], assessments=[], events=[], thresholds=[], reference={})
    thresholds, refs = [], []
    allrows['full_residual_us'] = np.nan
    for side in ('tick', 'tock'):
        allrows[side+'_residual_us'] = np.nan
        allrows[side+'_threshold_us'] = np.nan
    refmask = allrows.utc.ge(reference[0]) & allrows.utc.lt(reference[1]) & allrows.valid
    refmask &= allrows.tick_utc.ge(reference[0]) & allrows.tick_utc.lt(reference[1]) & allrows.tock_utc.ge(reference[0]) & allrows.tock_utc.lt(reference[1])
    allrows['in_reference']=refmask
    allrows['after_reference']=allrows.tick_utc.ge(reference[1]) & allrows.tock_utc.ge(reference[1])
    allrows['screen_phase']=allrows.phase
    for side in ('tick','tock'):
        allrows.loc[allrows.profile.ne('synchronome'),side+'_phase30']=-1
    for group, rows in allrows.groupby('group', sort=False):
        ref = rows.loc[refmask.loc[rows.index]]
        refs.append(dict(id=group, rows=len(ref), status='pending phase coverage'))
        for side in ('tick', 'tock'):
            for phase, same in rows.groupby(side+'_phase30'):
                mechanically_aligned=(groups[group]['profile']=='synchronome' and groups[group]['phase']=='impulse-aligned')
                if mechanically_aligned:
                    # Mechanical phase is the alignment coordinate; acquisition
                    # tick/tock ownership may swap on an odd anchor or restart.
                    # Preserve the actual side in rows/events, but compare like
                    # mechanical phases using whichever source half owns them.
                    x=np.concatenate([ref.loc[ref[s+'_phase30'].eq(phase),s+'_half_error_us'].dropna().to_numpy()
                                      for s in ('tick','tock')])
                else:
                    x = ref.loc[ref[side+'_phase30'].eq(phase), side+'_half_error_us'].dropna().to_numpy()
                median = float(np.median(x)) if len(x) else np.nan
                sigma = float(np.median(abs(x-median))*1.4826) if len(x) else np.nan
                threshold = max(float(np.quantile(abs(x-median), .999)), 6*sigma) if len(x) >= MIN_REFERENCE else np.nan
                thresholds.append(dict(group=group, side=side, phase30=phase, n=len(x), median_us=median,
                                       robust_sigma_us=sigma, threshold_us=threshold,
                                       reference_basis='aligned mechanical swing position; source ownership retained' if mechanically_aligned else 'source direction within phase or phase-free generic profile',
                                       method='screening only: max(reference absolute residual P99.9, 6 reference MAD sigma); minimum 30 observations'))
                if np.isfinite(threshold):
                    allrows.loc[same.index, side+'_residual_us'] = same[side+'_half_error_us']-median
                    allrows.loc[same.index, side+'_threshold_us'] = threshold
        group_thresholds=[t for t in thresholds if t['group']==group]
        refs[-1]['status']='available' if group_thresholds and all(np.isfinite(t['threshold_us']) for t in group_thresholds) else 'limited or unavailable phase reference'
    allrows['full_residual_us'] = allrows.tick_residual_us + allrows.tock_residual_us
    allrows['full_screen_residual_us']=np.nan
    allrows['full_threshold_us']=np.nan
    for group,rows in allrows.groupby('group',sort=False):
        bins=rows.phase if rows.profile.iloc[0]=='synchronome' else pd.Series(-1,index=rows.index)
        for phase,indices in bins.groupby(bins).groups.items():
            sample=allrows.loc[indices]
            x=sample.loc[refmask.loc[indices],'period_error_us'].dropna().to_numpy()
            median=float(np.median(x)) if len(x) else np.nan
            sigma=float(np.median(abs(x-median))*1.4826) if len(x) else np.nan
            threshold=max(float(np.quantile(abs(x-median),.999)),6*sigma) if len(x)>=MIN_REFERENCE else np.nan
            thresholds.append(dict(group=group,side='full',phase30=phase,n=len(x),median_us=median,
                robust_sigma_us=sigma,threshold_us=threshold,method='independent full-period screening: max(reference absolute residual P99.9, 6 reference MAD sigma); minimum 30 observations'))
            if np.isfinite(threshold):
                allrows.loc[indices,'full_screen_residual_us']=sample.period_error_us-median
                allrows.loc[indices,'full_threshold_us']=threshold
    allrows['screening_available']=allrows.tick_threshold_us.notna() & allrows.tock_threshold_us.notna()
    # Half receipts must belong to the same caller-defined regime. A re-paired
    # interval straddling an intervention is retained, but not screened.
    half_regimes=[]
    for side in ('tick','tock'):
        mapped=pd.Series('unassigned',index=allrows.index)
        for regime in regimes:
            mapped.loc[allrows[side+'_utc'].ge(regime['start_utc']) & allrows[side+'_utc'].lt(regime['end_utc'])]=str(regime['id'])
        half_regimes.append(mapped)
    allrows['half_regime_consistent'] = half_regimes[0].eq(half_regimes[1]) & allrows.tick_utc.notna() & allrows.tock_utc.notna()
    allrows['screening_available'] &= allrows.half_regime_consistent
    allrows['full_screening_available']=allrows.full_threshold_us.notna() & allrows.half_regime_consistent
    # Next-three-observation follow-through is confined to contiguous, valid
    # observations in the same part, epoch and regime; no bridging an exclusion.
    allrows['follow_through_us'] = np.nan
    for _, rows in allrows.groupby(['part_id','epoch','regime'], sort=False):
        ix = rows.index.to_numpy()
        r = rows.full_residual_us.to_numpy()
        seq = rows.seq.to_numpy()
        v = (rows.valid & rows.half_regime_consistent).to_numpy()
        if len(rows) > 3:
            ok = (v[:-3] & v[1:-2] & v[2:-1] & v[3:] & (np.diff(seq)[:-2] == 1)
                  & (np.diff(seq)[1:-1] == 1) & (np.diff(seq)[2:] == 1))
            boundary=rows.continuity_boundary.to_numpy(bool)
            ok &= ~boundary[1:-2] & ~boundary[2:-1] & ~boundary[3:]
            future = (r[1:-2]+r[2:-1]+r[3:])/3
            allrows.loc[ix[:-3][ok], 'follow_through_us'] = future[ok]
    events = []
    for part, rows in allrows.groupby('part_id', sort=False):
        invalid = ~rows.valid
        for side in ('tick','tock'):
            residual = rows[side+'_residual_us']
            threshold = rows[side+'_threshold_us']
            screened = rows.valid & rows.screening_available & residual.abs().gt(threshold)
            for row in rows.loc[screened].to_dict('records'):
                denom = abs(row['tick_residual_us'])+abs(row['tock_residual_us'])
                cancellation = 1-abs(row['full_residual_us'])/denom if denom else 0.
                full_threshold = row['tick_threshold_us']+row['tock_threshold_us']
                follow = row['follow_through_us']
                aligned_side = None
                if row['impulse_aligned'] and row['profile']=='synchronome':
                    aligned_side = ('tick', 'tock')[int(row[side+'_phase30'])%2]
                label = 'Aligned '+aligned_side if aligned_side else 'Recorded '+side
                events.append(dict(id=f"{part}:{int(row['row_index'])}:{side}", record_id=f"{part}:{int(row['row_index'])}",
                    part_id=part, session=row['session'], utc=row['utc'], source_row=row['source_row'], seq=row['seq'],
                    epoch=row['epoch'], phase=row['phase'], group=row['group'], regime=row['regime'],
                    type='half_excursion', severity='screen', label=label+' outside its half-period threshold',
                    detail='Individual calibrated half-period exceeds a frozen empirical phase/direction reference screen; no fault inferred.',
                    side=side,aligned_side=aligned_side,in_reference=row['in_reference'],after_reference=row['after_reference'],
                    residual_us=row[side+'_residual_us'], threshold_us=row[side+'_threshold_us'],
                    mechanical_phase30=row[side+'_phase30'],source_half_row=row[side+'_source_row'],
                    source_half_sequence=row[side+'_source_sequence'],source_half_receipt_utc=row[side+'_utc'],
                    full_residual_us=row['full_residual_us'], cancellation_fraction=cancellation,
                    follow_through_us=follow, follow_through_screened=bool(np.isfinite(follow) and abs(follow)>full_threshold)))
        for row in rows.loc[invalid].to_dict('records'):
            events.append(dict(id=f"{part}:{int(row['row_index'])}:excluded", record_id=f"{part}:{int(row['row_index'])}",
                part_id=part, session=row['session'], utc=row['utc'], source_row=row['source_row'], seq=row['seq'],
                epoch=row['epoch'], phase=row['phase'], group=row['group'], regime=row['regime'],
                type='excluded', severity='quality', label='Excluded calibrated observation',
                detail='Optical-clearance screen' if row['optical_clearance_suspect'] else 'No eligible calibrated full period; inspect original source export.'))
        full_screen=rows.valid & rows.full_screening_available & rows.full_screen_residual_us.abs().gt(rows.full_threshold_us)
        for row in rows.loc[full_screen].to_dict('records'):
            events.append(dict(id=f"{part}:{int(row['row_index'])}:full",record_id=f"{part}:{int(row['row_index'])}",
                part_id=part,session=row['session'],utc=row['utc'],source_row=row['source_row'],seq=row['seq'],
                epoch=row['epoch'],phase=row['phase'],group=row['group'],regime=row['regime'],type='full_excursion',
                severity='screen',label='Full-period phase-reference excursion',
                detail='Independent frozen full-period empirical screen; coherent changes can appear without either half exceeding its wider screen.',
                side='full',in_reference=row['in_reference'],after_reference=row['after_reference'],
                residual_us=row['full_screen_residual_us'],threshold_us=row['full_threshold_us'],
                full_residual_us=row['full_residual_us'],follow_through_us=row['follow_through_us']))
    cycles = _cycles(allrows)
    cycle_by_start={(str(r.part_id),r.epoch,r.seq):(r.cycle_error_us,r.cycle_residual_us) for r in cycles.itertuples()} if len(cycles) else {}
    for event in events:
        is_synchronome=groups[event['group']]['profile']=='synchronome'
        start=event['seq']-event['phase'] if is_synchronome and event['phase'] is not None else event['seq']
        values=cycle_by_start.get((event['part_id'],event['epoch'],start))
        event['cycle_error_us']=values[0] if values else None
        event['cycle_residual_us']=values[1] if values else None
    assessments = []
    for group, rows in allrows.groupby('group', sort=False):
        assessments.append(_assessment(rows, cycles, events, 'pooled', group, 'All comparable observations', group))
        for scope in ('session','regime'):
            for ident, sample in rows.groupby(scope, sort=False):
                assessments.append(_assessment(sample, cycles, events, scope, ident, str(ident), group))
    for meta in part_meta:
        rows = allrows.loc[allrows.part_id.eq(meta['id'])].copy()
        meta.update(rows=len(rows), valid_rows=int(rows.valid.sum()), start_utc=rows.utc.min(), end_utc=rows.utc.max(),
                    groups=list(rows.group.unique()), chunks=[])
        # No event is dropped from the register or chunks; overview is only an
        # explicitly sampled navigation aid, never a source for statistics.
        indices = np.unique(np.linspace(0, len(rows)-1, min(len(rows),2500), dtype=int))
        meta['overview'] = _clean(rows.iloc[indices].to_dict('records'))
        if shared_chunks is not None and meta["id"] in shared_chunks:
            source = shared_chunks[meta["id"]]
            if source["rows"] != len(rows):
                raise ValueError("Shared source coverage does not match the selected recording")
            meta["chunks"] = [dict(chunk) for chunk in source["chunks"]]
        else:
            columns = list(rows.columns)
            for number, start in enumerate(range(0,len(rows),CHUNK_ROWS)):
                chunk = rows.iloc[start:start+CHUNK_ROWS]
                ident = chunk_prefix+meta['id']+'-'+str(number).zfill(5)
                url = _write_chunk(out, ident, dict(part_id=meta['id'], columns=columns, rows=chunk.to_numpy().tolist()))
                meta['chunks'].append(dict(id=ident,url=url,start_utc=chunk.utc.min(),end_utc=chunk.utc.max(),
                    first_source_row=chunk.source_row.iloc[0],last_source_row=chunk.source_row.iloc[-1],
                    start_row=start,end_row=start+len(chunk)-1,rows=len(chunk)))
    event_chunks=[]
    for start in range(0,len(events),CHUNK_ROWS):
        ident=chunk_prefix+'events-'+str(start//CHUNK_ROWS).zfill(5)
        url=_write_chunk(out,ident,dict(events=events[start:start+CHUNK_ROWS]))
        event_chunks.append(dict(id=ident,url=url,rows=min(CHUNK_ROWS,len(events)-start)))
    if row_sink is not None:
        row_sink(allrows)
    return _clean(dict(schema='pooled-observations.v1',parts=part_meta,groups=list(groups.values()),
        assessments=assessments,thresholds=thresholds,events=events,event_chunks=event_chunks,
        reference=dict(start_utc=reference[0],end_utc=reference[1],label='Frozen candidate pre-intervention reference; not a certified healthy target',groups=refs),
        notes=['Empirical reference screens flag unusual measurements, not mechanical defects or statistical significance.',
               'Aligned Synchronome half-period residuals subtract fixed mechanical-phase reference medians from whichever source half occupies each phase. Acquisition tick/tock ownership and source provenance remain in each event; physical left/right is unassigned. Unaligned references retain dataset and acquisition direction; generic references are phase-free by acquisition direction. Cancellation is 1-|tick+tock|/(|tick|+|tock|).',
               'Independent full-period screens use the frozen same-phase full-period median and scatter; full_screen_residual_us differs from the sum of separate half-median residuals.',
               'Follow-through is the mean residual of the next three contiguous eligible periods in the same regime. Its screen uses the sum of the two half thresholds, not an independently calibrated false-alarm rate.',
               'Cancelled-event count uses descriptive cancellation >=80%; this is an accounting convention, not a health threshold.',
               'Exposure counts nominal duration of eligible measured periods; unobserved gaps are not exposure. Positive rate_s_day means gaining.',
               'Cycle SD retains drift. Adjacent-cycle Allan deviation uses only contiguous complete 15-period cycles at one cycle averaging time; no confidence interval.',
               'Motion estimates use provisional optical geometry and harmonic semi-amplitude approximation; shared timing edges induce coupling.',
               'Overview rows are evenly sampled navigation aids; all valid and invalid rows remain in lazy chunks and all screens use the full population.',
               'UTC values are source receipt associations, not independently measured optical-edge UTC timestamps. Half UTC uses its original source row where available; missing associations remain unavailable.',
               'Sequence-based Synchronome captures are separate phase-reference groups. Generic profiles use phase-free direction references. Different geometry, nominal period, profile or calibration window never share a reference.']))
