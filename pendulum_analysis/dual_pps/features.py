"""Descriptive rate transients and recurrence, separate from clock metrology.

No result here identifies an oscillator or GNSS cause, or constitutes a
statistical significance test. Five-minute gate sampling is not recurrence.
"""
import numpy as np
import pandas as pd


def _runs(frame, cadence):
    """Never smooth or correlate across a missing gate or capture segment."""
    if frame.empty:
        return []
    frame = frame.sort_values('elapsed_midpoint_seconds').reset_index(drop=True)
    t = frame.elapsed_midpoint_seconds.to_numpy(float)
    boundary = np.r_[True, np.abs(np.diff(t)-cadence) > max(.1, cadence*.001)]
    for key in ('segment', 'run', 'run_id'):
        if key in frame:
            boundary |= frame[key].ne(frame[key].shift()).to_numpy()
    return [g.reset_index(drop=True) for _, g in frame.groupby(np.cumsum(boundary), sort=False)]


def analyze_features(gates, nominal_hz):
    """Describe coarse-gate excursions and one-minute recurrence evidence."""
    required = {'gate_seconds', 'elapsed_midpoint_seconds', 'direct_error_hz'}
    if gates.empty or not required.issubset(gates):
        return {'summary': {'available': False, 'reason': 'No complete frequency gates'}, 'tables': {}}
    events, acf, phase = [], [], []
    five = gates.loc[gates.gate_seconds.eq(300)]
    for run_id, d in enumerate(_runs(five, 300)):
        trend = d.direct_error_hz.rolling(11, center=True, min_periods=11).median()
        deviation = d.direct_error_hz-trend
        chosen = []
        for i in deviation.sort_values().index:
            if not np.isfinite(deviation.iloc[i]) or deviation.iloc[i] >= 0:
                continue
            if any(abs(i-j) < 6 for j in chosen):
                continue
            chosen.append(i)
            r = d.iloc[i]
            cycles = float(deviation.iloc[i]*300)
            events.append(dict(run=run_id, elapsed_midpoint_seconds=float(r.elapsed_midpoint_seconds),
                gate_seconds=300, error_hz=float(r.direct_error_hz), nearby_median_error_hz=float(trend.iloc[i]),
                departure_hz=float(deviation.iloc[i]), departure_ppb=float(deviation.iloc[i]/nominal_hz*1e9),
                extra_cycles=cycles, equivalent_phase_ns=cycles/nominal_hz*1e9,
                ir_minus_direct_hz=float(r.ir_error_hz-r.direct_error_hz) if 'ir_error_hz' in d else None))
            if len(chosen) == 3:
                break
    minute = gates.loc[gates.gate_seconds.eq(60)]
    clusters = []
    for run_id, d in enumerate(_runs(minute, 60)):
        x = d.direct_error_hz.to_numpy(float)
        y = np.full(len(d), np.nan)
        for i in range(20, len(d)-20):
            neighbours = np.r_[x[i-20:i-2], x[i+3:i+21]]
            y[i] = x[i]-np.median(neighbours)
        finite = np.isfinite(y)
        if finite.sum() < 20:
            continue
        centred = y-np.nanmean(y)
        denominator = float(np.nansum(centred**2))
        for lag in range(1, 16):
            valid = finite[:-lag] & finite[lag:]
            correlation = float(np.sum(centred[:-lag][valid]*centred[lag:][valid])/denominator) if denominator else None
            acf.append(dict(run=run_id, lag_minutes=lag, pairs=int(valid.sum()), correlation=correlation))
        t = d.elapsed_midpoint_seconds.to_numpy(float)
        flagged = np.flatnonzero(y <= -3/60+1e-12)
        groups = []
        for i in flagged:
            if not groups or i-groups[-1][-1] > 3:
                groups.append([i])
            else:
                groups[-1].append(i)
        previous = None
        for group in groups:
            i = min(group, key=lambda j: y[j])
            clusters.append(dict(run=run_id, elapsed_midpoint_seconds=float(t[i]),
                first_flagged_seconds=float(t[group[0]]), last_flagged_seconds=float(t[group[-1]]),
                flagged_minute_bins=len(group), departure_hz=float(y[i]),
                minutes_since_previous=None if previous is None else float((t[i]-previous)/60)))
            previous = t[i]
        for k in range(5):
            take = finite & (np.arange(len(d)) % 5 == k)
            phase.append(dict(run=run_id, sampling_phase=k, n=int(take.sum()),
                              mean_departure_hz=float(y[take].mean()) if take.any() else None))
    return dict(summary=dict(available=bool(events or acf), selected_dips=events, minute_clusters=clusters,
        method='Five-minute dips use an eleven-gate centred median and at least thirty minutes between selections. One-minute residuals use a ±20-minute median excluding the central ±2 minutes; gaps split all operations.',
        recurrence_method='Biased autocorrelation within continuous one-minute gate runs. A downward departure of three counts per minute flags a descriptive cluster; it is not a missing-capture count or a significance threshold.',
        limitations=['The five-minute gate grid is imposed by averaging and is not evidence of physical recurrence.',
                     'Both paths share their GNSS signal and timer; this cannot identify TCXO versus GNSS phase changes.',
                     'No environmental cause or confidence interval is inferred. Correlated or sparse evidence needs later recordings.']),
        tables={'frequency_dips': pd.DataFrame(events), 'dip_clusters': pd.DataFrame(clusters),
                'rate_autocorrelation': pd.DataFrame(acf), 'five_minute_phase': pd.DataFrame(phase)})
