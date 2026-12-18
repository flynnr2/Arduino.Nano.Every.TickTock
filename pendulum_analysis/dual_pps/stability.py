"""Separate count-lattice scatter from ordered, GNSS-relative rate stability.

The minimum integer-count variance is a mathematical bound at the observed
mean, not an independent model of oscillator noise. Event exclusions are
descriptive sensitivity checks and never replace the whole-window results.
"""
from numbers import Integral
import math

import numpy as np
import pandas as pd

TAUS = (1, 10, 60, 100, 128, 300, 1000, 3600)
MOD32 = 2**32


def _bool(values):
    return values.fillna(False).map(lambda value: value in (True, 1, 'True', 'true', '1'))


def _stamp(value):
    if value is None or pd.isna(value):
        return None
    return value.isoformat().replace('+00:00', 'Z')


def _timestamps(values):
    text = values.fillna('').astype(str).str.strip()
    aware = text.str.contains(r'(?:Z|[+-]\d\d:\d\d)$', regex=True)
    kwargs = dict(utc=True, errors='coerce')
    if int(pd.__version__.split('.')[0]) >= 2:
        kwargs['format'] = 'mixed'
    return pd.to_datetime(text.where(aware), **kwargs)


def _prepare(intervals):
    required = {'qualified', 'interval_ticks', 'start_seq', 'end_seq', 'elapsed_midpoint_seconds'}
    if not required <= set(intervals):
        return pd.DataFrame(), 'Required qualified one-second counter intervals unavailable'
    frame = intervals.copy().reset_index(drop=True)
    frame['_position'] = np.arange(len(frame))
    for name in required - {'qualified'}:
        frame[name] = pd.to_numeric(frame[name], errors='coerce')
    valid = _bool(frame.qualified).to_numpy(copy=True)
    for name in ('interval_ticks', 'start_seq', 'end_seq', 'elapsed_midpoint_seconds'):
        valid &= np.isfinite(frame[name].to_numpy(float))
    valid &= (frame.interval_ticks.gt(0).to_numpy() & frame.interval_ticks.lt(MOD32).to_numpy()
              & frame.interval_ticks.mod(1).eq(0).to_numpy())
    for name in ('start_seq', 'end_seq'):
        valid &= frame[name].ge(0).to_numpy() & frame[name].lt(MOD32).to_numpy() & frame[name].mod(1).eq(0).to_numpy()
    valid &= (frame.end_seq-frame.start_seq).mod(MOD32).eq(1).to_numpy()
    if 'sequence_step' in frame:
        valid &= pd.to_numeric(frame.sequence_step, errors='coerce').eq(1).to_numpy()
    frame['_utc'] = (_timestamps(frame.end_pps_utc) if 'end_pps_utc' in frame
                     else pd.Series(pd.NaT, index=frame.index, dtype='datetime64[ns, UTC]'))
    boundaries = np.ones(len(frame), dtype=bool)
    if len(frame) > 1:
        same_counter = frame.start_seq.to_numpy()[1:] == frame.end_seq.to_numpy()[:-1]
        same_time = np.isclose(np.diff(frame.elapsed_midpoint_seconds.to_numpy(float)), 1., rtol=0, atol=1e-6)
        boundaries[1:] = ~valid[1:] | ~valid[:-1] | ~same_counter | ~same_time
        utc_delta = frame['_utc'].diff().dt.total_seconds().to_numpy()
        utc_known = frame['_utc'].notna().to_numpy()
        boundaries[1:] |= utc_known[1:] & utc_known[:-1] & ~np.isclose(utc_delta[1:], 1., rtol=0, atol=1e-6)
    frame['_segment'] = np.cumsum(boundaries)
    frame['_valid'] = valid
    return frame, None


def _segments(frame):
    """Preserve source breaks and any intervals removed by a selection."""
    if frame.empty:
        return []
    boundary = np.r_[True, (np.diff(frame['_position']) != 1)
                     | (np.diff(frame['_segment']) != 0)]
    return [group for _, group in frame.groupby(np.cumsum(boundary), sort=False)]


def _coverage(frame, requested=None):
    n = len(frame)
    first = frame['_utc'].iloc[0] if n else None
    return dict(n=n, qualified_seconds=n, requested_intervals=requested,
        comparison_complete=(n == requested and requested > 0) if requested is not None else None,
        first_utc=_stamp(frame['_utc'].iloc[0]) if n else None,
        interval_start_utc=_stamp(first-pd.Timedelta(seconds=1)) if n and first is not None and not pd.isna(first) else None,
        last_utc=_stamp(frame['_utc'].iloc[-1]) if n else None,
        first_end_seq=int(frame.end_seq.iloc[0]) if n else None,
        last_end_seq=int(frame.end_seq.iloc[-1]) if n else None,
        elapsed_span_seconds=float(frame.elapsed_midpoint_seconds.iloc[-1]-frame.elapsed_midpoint_seconds.iloc[0]+1) if n else 0.,
        continuity_segments=len(_segments(frame)))


def _count_mix(frame, nominal_hz):
    n = len(frame)
    if not n:
        return dict(n=0, mean_error_hz=None, sample_sd_hz=None, minimum_integer_sd_hz=None,
            excess_variance_hz2=None, adjacent_counts_only=None, lower_count=None,
            upper_count=None, upper_fraction=None), []
    counts = frame.interval_ticks.to_numpy(np.int64)
    total = sum(map(int, counts))
    lower, remainder = divmod(total, n)
    p = remainder/n
    offsets = counts-lower
    variance = float(np.sum((offsets-p)**2)/(n-1)) if n > 1 else None
    minimum = p*(1-p)*n/(n-1) if n > 1 else None
    excess = max(0., variance-minimum) if n > 1 else None
    upper = lower + int(remainder > 0)
    histogram = [dict(count=int(count), error_hz=float(count-nominal_hz), n=int(number), percent=100*number/n)
                 for count, number in zip(*np.unique(counts, return_counts=True))]
    return dict(n=n, mean_error_hz=float(lower-nominal_hz+p),
        sample_sd_hz=math.sqrt(variance) if variance is not None else None,
        minimum_integer_sd_hz=math.sqrt(minimum) if minimum is not None else None,
        excess_variance_hz2=excess,
        adjacent_counts_only=bool(np.all((counts == lower) | (counts == upper))),
        lower_count=lower, upper_count=upper, upper_fraction=p), histogram


def _longer(frame, nominal_hz):
    segments = _segments(frame)
    results = []
    for tau in TAUS:
        squared, terms, disjoint, gates = 0., 0, 0, []
        for segment in segments:
            counts = segment.interval_ticks.to_numpy(np.int64)
            # Remove an exact integer rate before accumulation; neither this
            # constant nor the nominal frequency changes Allan differences.
            origin = int(counts[0])
            phase = np.r_[0, np.cumsum(counts-origin)]
            delta = phase[2*tau:]-2*phase[tau:-tau]+phase[:-2*tau] if len(counts) >= 2*tau else np.empty(0)
            squared += float(np.sum(delta.astype(float)**2))
            terms += len(delta)
            disjoint += len(counts)//(2*tau)
            n = len(counts)//tau
            if n:
                grouped = (counts[:n*tau]-origin).reshape(n,tau).sum(axis=1)/tau
                gates.extend((grouped+(origin-nominal_hz)).tolist())
        results.append(dict(tau_seconds=tau,
            allan_deviation_hz=math.sqrt(squared/(2*terms))/tau if terms else None,
            gate_sd_hz=float(np.std(gates,ddof=1)) if len(gates)>1 else None,
            gate_count=len(gates), overlapping_pairs=terms,
            disjoint_two_tau_windows=disjoint, adequate_support=disjoint>=20))
    return results


def _utc_at(frame, elapsed, segment):
    anchors = frame.loc[(frame['_segment']==segment) & frame['_utc'].notna()]
    if anchors.empty:
        return None
    anchor = anchors.iloc[0]
    return _stamp(anchor['_utc'] + pd.Timedelta(seconds=elapsed-anchor.elapsed_midpoint_seconds-.5))


def _excursions(gates, frame, padding=300.):
    required = {'gate_seconds', 'elapsed_midpoint_seconds', 'direct_error_hz'}
    if not required <= set(gates) or frame.empty:
        return [], dict(available=False, evaluated_gate_bins=0, unavailable_edge_bins=0)
    minute = gates.copy()
    for key in required:
        minute[key] = pd.to_numeric(minute[key], errors='coerce')
    minute = minute.loc[minute.gate_seconds.eq(60) & np.isfinite(minute.elapsed_midpoint_seconds) & np.isfinite(minute.direct_error_hz)]
    minute = minute.sort_values('elapsed_midpoint_seconds').reset_index(drop=True)
    if minute.empty:
        return [], dict(available=False, evaluated_gate_bins=0, unavailable_edge_bins=0)
    t = minute.elapsed_midpoint_seconds.to_numpy(float)
    boundaries = np.r_[True, ~np.isclose(np.diff(t),60.,rtol=0,atol=.1)]
    if 'run' in minute:
        boundaries |= minute.run.ne(minute.run.shift()).to_numpy()
    events, evaluated = [], 0
    for run_id, d in minute.groupby(np.cumsum(boundaries),sort=False):
        d = d.reset_index(drop=True)
        x = d.direct_error_hz.to_numpy(float)
        departure = np.full(len(d),np.nan)
        for i in range(20,len(d)-20):
            neighbours = np.r_[x[i-20:i-2],x[i+3:i+21]]
            departure[i] = x[i]-np.median(neighbours)
        evaluated += int(np.isfinite(departure).sum())
        for direction in (-1,1):
            flagged = np.flatnonzero(direction*departure >= 3/60-1e-12)
            groups = []
            for i in flagged:
                if not groups or i-groups[-1][-1]>3:
                    groups.append([i])
                else:
                    groups[-1].append(i)
            for group in groups:
                peak = max(group,key=lambda i:abs(departure[i]))
                start = float(d.elapsed_midpoint_seconds.iloc[group[0]]-30)
                end = float(d.elapsed_midpoint_seconds.iloc[group[-1]]+30)
                midpoint = float(d.elapsed_midpoint_seconds.iloc[peak])
                closest = frame.iloc[int(np.argmin(np.abs(frame.elapsed_midpoint_seconds.to_numpy()-midpoint)))]
                segment = int(closest['_segment'])
                events.append(dict(event_id=len(events)+1, run=int(run_id), direction='higher' if direction>0 else 'lower',
                    elapsed_start_seconds=start, elapsed_end_seconds=end, elapsed_peak_seconds=midpoint,
                    start_utc=_utc_at(frame,start,segment), end_utc=_utc_at(frame,end,segment),
                    peak_utc=_utc_at(frame,midpoint,segment), departure_hz=float(departure[peak]),
                    flagged_minute_bins=len(group), padding_seconds=padding,
                    sensitivity_start_seconds=start-padding,sensitivity_end_seconds=end+padding,
                    sensitivity_start_utc=_utc_at(frame,start-padding,segment),
                    sensitivity_end_utc=_utc_at(frame,end+padding,segment)))
    events.sort(key=lambda event:event['elapsed_start_seconds'])
    for i,event in enumerate(events,1):event['event_id']=i
    return events, dict(available=evaluated>0,evaluated_gate_bins=evaluated,
        unavailable_edge_bins=len(minute)-evaluated,threshold_hz=3/60,
        method='Absolute departure from ±20-minute local median, omitting central ±2 minutes; opposite directions grouped separately, up to two unflagged bins within a cluster')


def analyze_stability(intervals, gates, features, nominal_hz, after_seq=None):
    """Return count-mix and ordered stability on declared qualified support.

    A preceding comparison retains the same number of qualified one-second
    intervals as the new data when available. Its elapsed span is disclosed;
    gaps are not stitched to manufacture an equal wall-clock duration.
    ``features`` is accepted alongside the existing feature interface; this
    module independently flags both signs of local minute-gate departures.
    """
    if isinstance(nominal_hz,(bool,np.bool_)) or not isinstance(nominal_hz,(int,float,np.number)) or not np.isreal(nominal_hz) or not np.isfinite(nominal_hz) or nominal_hz<=0:
        raise ValueError('nominal_hz must be finite and positive')
    if after_seq is not None and (isinstance(after_seq,bool) or not isinstance(after_seq,Integral) or not 0<=after_seq<MOD32):
        raise ValueError('after_seq must be a uint32 sequence')
    source,reason = _prepare(intervals)
    if reason:
        return dict(summary=dict(available=False,reason=reason),tables={})
    frame = source.loc[source['_valid']].copy()
    populations = {'full':frame}
    if after_seq is not None:
        matches = source.index[source.end_seq.eq(after_seq)].to_numpy()
        if not len(matches) and len(source) and source.start_seq.iloc[0]==after_seq:
            cutoff = -1
        elif len(matches)==1:
            cutoff = int(matches[0])
        else:
            raise ValueError('after_seq must uniquely identify an interval endpoint in the source')
        new = frame.loc[frame['_position']>cutoff]
        previous = frame.loc[frame['_position']<=cutoff]
        populations.update(previous_full=previous,new=new,previous_equal_length=previous.tail(len(new)) if len(new) else previous.iloc[:0])
    coverage,mixtures,longer,histogram = {},{},[],[]
    for name,population in populations.items():
        coverage[name] = _coverage(population,len(populations['new']) if name=='previous_equal_length' else None)
        mixtures[name],bins = _count_mix(population,float(nominal_hz))
        histogram.extend(dict(population=name,**row) for row in bins)
        longer.extend(dict(population=name,**row) for row in _longer(population,float(nominal_hz)))
    if 'previous_equal_length' in coverage:
        comparison=coverage['previous_equal_length']
        comparison['comparison_basis']='Same qualified one-second interval count, not stitched wall-clock time'
        comparison['matches_new_elapsed_span']=bool(comparison['comparison_complete'] and
            abs(comparison['elapsed_span_seconds']-coverage['new']['elapsed_span_seconds'])<1e-6)
    events,detection = _excursions(gates,frame)
    sensitivities = []
    for event in events:
        new_population = populations.get('new',frame.iloc[:0])
        event['overlaps_new'] = bool((((new_population.elapsed_midpoint_seconds+.5)>event['elapsed_start_seconds'])
            & ((new_population.elapsed_midpoint_seconds-.5)<event['elapsed_end_seconds'])).any())
        event['sensitivity_overlaps_new'] = False
        for name,population in populations.items():
            lower,upper = event['sensitivity_start_seconds'],event['sensitivity_end_seconds']
            # Exclude every interval whose one-second span touches the padded bracket.
            excluded = ((population.elapsed_midpoint_seconds+.5)>=lower) & ((population.elapsed_midpoint_seconds-.5)<=upper)
            if not excluded.any():continue
            if name=='new':event['sensitivity_overlaps_new']=True
            diagnostic = population.loc[~excluded]
            whole = {row['tau_seconds']:row for row in longer if row['population']==name}
            for row in _longer(diagnostic,float(nominal_hz)):
                if row['tau_seconds']<60:continue
                tau=row['tau_seconds']
                sensitivities.append(dict(population=name,event_id=event['event_id'],tau_seconds=tau,
                    whole_allan_deviation_hz=whole[tau]['allan_deviation_hz'],
                    diagnostic_allan_deviation_hz=row['allan_deviation_hz'],
                    whole_terms=whole[tau]['overlapping_pairs'],diagnostic_terms=row['overlapping_pairs'],
                    diagnostic_disjoint_two_tau_windows=row['disjoint_two_tau_windows'],
                    adequate_support=row['adequate_support'],retained_intervals=len(diagnostic),
                    excluded_intervals=int(excluded.sum())))
    summary=dict(available=bool(len(frame)), populations=coverage,count_mix=mixtures,longer_stability=longer,
        excursions=events,excursion_sensitivity=sensitivities,excursion_detection=detection,
        baseline_cutoff_seq=after_seq,
        methods=[
            'Count-mix minimum sample variance is p(1−p)N/(N−1), where p is the fractional part of the mean raw integer count; exact integer sums determine p.',
            'Ordered stability retains frequency drift. Allan differences and complete disjoint gate means are pooled only within independent qualified segments.',
            'The preceding comparison matches qualified interval count when possible. Elapsed UTC spans and missing support are shown explicitly.',
            'Excursions are descriptive symmetric minute-gate flags, not significance tests. Five-minute padding is fixed before sensitivity calculation; diagnostic exclusions preserve gaps and never replace the whole-window values.'],
        limitations=[
            'Matching the integer-count minimum explains the marginal one-second scatter but does not prove that every underlying variation is quantisation or that the oscillator is noiseless.',
            'Excess variance above the integer-count minimum is not an intrinsic TCXO noise estimate.',
            'Allan deviation measures ordered relative-rate variability on its stated timescale. Twenty disjoint two-tau windows is a support heuristic, not a confidence interval.',
            'Both input paths share the same TCXO and GNSS reference; their agreement cannot identify whether a rate excursion originates in the oscillator or GNSS timing.',
            'Local flags need twenty minutes of context on each side. Unflagged edges and short records do not establish absence of excursions.'])
    tables=dict(populations=pd.DataFrame([dict(population=k,**v) for k,v in coverage.items()]),
        count_mix=pd.DataFrame([dict(population=k,**v) for k,v in mixtures.items()]),
        count_histogram=pd.DataFrame(histogram),longer_stability=pd.DataFrame(longer),
        excursions=pd.DataFrame(events),excursion_sensitivity=pd.DataFrame(sensitivities))
    return dict(summary=summary,tables=tables)
