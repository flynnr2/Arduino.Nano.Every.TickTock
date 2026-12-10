"""Gap-safe minute envelopes; descriptive screening, never earthquake attribution."""
from io import BytesIO
import hashlib
import math
import numpy as np
import pandas as pd
from .store import utc


def station_minutes(raw, response, start, end, provider, expected_id=None):
    from obspy import read, read_inventory
    if not raw or not response:raise ValueError('No archived waveform or response')
    stream=read(BytesIO(raw));inventory=read_inventory(BytesIO(response))
    if len({tr.id for tr in stream})!=1:raise ValueError('Ambiguous waveform channel')
    if expected_id is not None and stream[0].id!=expected_id:raise ValueError('Archive returned a different station/channel')
    for i,a in enumerate(stream):
        for b in stream[i+1:]:
            left=max(a.stats.starttime,b.stats.starttime);right=min(a.stats.endtime,b.stats.endtime)
            if right<left:continue
            aa=a.copy().trim(left,right);bb=b.copy().trim(left,right)
            if abs(aa.stats.starttime-bb.stats.starttime)>1e-6 or abs(aa.stats.endtime-bb.stats.endtime)>1e-6 or not np.array_equal(aa.data,bb.data):
                raise ValueError('Conflicting archive samples or overlapping clock epochs')
    # Cleanup identical overlaps only; never snap a later epoch onto a pre-gap clock.
    originals=stream.copy()
    stream.merge(method=-1,misalignment_threshold=.0001)
    for a in originals:
        okay=False
        for b in stream:
            k=round((a.stats.starttime-b.stats.starttime)*a.stats.sampling_rate)
            if 0<=k and k+len(a)<=len(b) and abs(b.stats.starttime+k/b.stats.sampling_rate-a.stats.starttime)<1e-6 and np.array_equal(a.data,b.data[k:k+len(a)]):okay=True
        if not okay:raise ValueError('Archive overlap changed sample identity or UTC')
    frames=[];intervals=[]
    band=(.02,.2) if provider=='bgs' else (.5,2)
    for tr in stream:
        rate=tr.stats.sampling_rate
        if rate<25 or len(tr)/rate<360:continue
        hi=min(end,tr.stats.endtime.timestamp+1/rate);lo=max(start,tr.stats.starttime.timestamp)
        if hi>lo:intervals.append((lo,hi))
        corrected=tr.copy().remove_response(inventory=inventory,output='VEL',
            pre_filt=(.004,.007,12,15) if provider=='bgs' else (.2,.35,12,15),water_level=60)
        corrected.filter('bandpass',freqmin=band[0],freqmax=band[1],corners=4,zerophase=True)
        t=tr.stats.starttime.timestamp+np.arange(len(tr))/rate
        valid=(t>=max(start,tr.stats.starttime.timestamp+180))&(t<min(end,tr.stats.endtime.timestamp-180))
        v=pd.DataFrame(dict(utc=pd.to_datetime(t[valid],unit='s',utc=True),energy=(corrected.data[valid]*1e6)**2)).set_index('utc')
        z=v.resample('1min').agg(energy=('energy','mean'),samples=('energy','size'))
        z['velocity_rms_um_s']=np.sqrt(z.energy).where(z.samples>=55*rate);frames.append(z[['velocity_rms_um_s']])
    if not frames:raise ValueError('Insufficient contiguous waveform after filter guards')
    frame=pd.concat(frames).sort_index()
    # Two disconnected fragments cannot jointly claim a complete minute.
    frame=frame.loc[~frame.index.duplicated(keep=False)]
    frame=frame.reindex(pd.date_range(pd.Timestamp(start,unit='s',tz='UTC').floor('min'),pd.Timestamp(end,unit='s',tz='UTC').floor('min'),freq='min'))
    frame.index.name='utc';union=[]
    for a,b in sorted(intervals):
        if union and a<=union[-1][1]+1e-6:union[-1][1]=max(b,union[-1][1])
        else:union.append([a,b])
    coverage=sum(b-a for a,b in union)/(end-start)
    if coverage<.95:raise ValueError('Archive returned incomplete coverage; comparison withheld')
    return frame,dict(raw_coverage_fraction=coverage,intervals_utc=[[utc(a),utc(b)] for a,b in union],band_hz=band,
                      response_sha256=hashlib.sha256(response).hexdigest(),waveform_sha256=hashlib.sha256(raw).hexdigest(),
                      channel=stream[0].id,edge_guard_seconds=180,utc='Archive sample UTC; station clock not independently audited')


def clock_minutes(report):
    """Read source-proven receipt mappings from normal suite exports, without recalibration."""
    import json
    from pathlib import Path
    from pendulum_analysis.combined import _load
    root=Path(report);summary=json.loads((root/'summary.json').read_text())
    sources=[]
    if summary.get('schema')=='pendulum-combined-analysis.v1':
        # Reopen independently calibrated reports; their hashes are checked by _load.
        for entry in summary['provenance']['independent_reports']:
            path=Path(entry['summary']['path'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=entry['summary']['sha256']:
                raise ValueError('Independent report changed after combination')
            sources.append(path.parent)
    elif summary.get('schema')=='pendulum-recording-collection.v1':
        sources=[root/entry['path'] for entry in summary.get('reports',[])]
    else:sources=[root]
    frames=[];provenance=[]
    for i,source in enumerate(sources,1):
        part=_load(source,i)
        if part['package']!='swing':raise ValueError('Earthquake context needs pendulum reports')
        f=part['frame'];f=f.loc[f.calibrated_valid & f.receipt_utc.notna()].copy()
        # Source continuity is required even if invalid captures were removed above.
        discontinuity=f.seq.diff().ne(1)|f.local_epoch.ne(f.local_epoch.shift())|f.receipt_utc.diff().gt(10)|f.receipt_utc.diff().le(0)
        if {'edge0_tcb0','edge4_tcb0'}.issubset(f):discontinuity|=f.edge0_tcb0.ne(f.edge4_tcb0.shift())
        f['run']=discontinuity.cumsum()
        for run,g in f.groupby('run',sort=False):
            g=g.set_index(pd.to_datetime(g.receipt_utc,unit='s',utc=True)).copy()
            for phase,z in g.groupby('phase15'):
                values=(z.full_pps_s-2)*1e6
                g.loc[g.phase15.eq(phase),'residual']=(values-values.rolling('2h',center=True,min_periods=30).median()).to_numpy()
            rms=np.sqrt((g.residual**2).resample('min').mean());n=g.residual.resample('min').count()
            q=pd.DataFrame(dict(period_rms_us=rms.where(n>=25),n=n,run=f'{i}:{run}'))
            frames.append(q)
        provenance.append(part['provenance'])
    if not frames:return pd.DataFrame(columns=['period_rms_us','n','run']),provenance
    out=pd.concat(frames).sort_index();out.index.name='utc'
    if out.index.duplicated().any():
        # A minute containing a session boundary is not treated as one population.
        out=out.loc[~out.index.duplicated(keep=False)]
    return out,provenance


def compare(clock, station, windows, *, kind='individual period RMS'):
    merged=station.join(clock,how='outer').sort_index()
    rows=[];status='insufficient data'
    for w in windows:
        start=pd.Timestamp(w['start'],unit='s',tz='UTC');end=pd.Timestamp(w['end'],unit='s',tz='UTC')
        candidate=merged.loc[start:end]
        if candidate.empty or 'run' not in candidate:continue
        valid=candidate.dropna(subset=['period_rms_us','velocity_rms_um_s','run'])
        if len(valid)<3 or valid.run.nunique()!=1 or len(valid)!=len(candidate):continue
        run=valid.run.iloc[0];history=merged.loc[(merged.get('run')==run)&(merged.index<start)&(merged.index>=start-pd.Timedelta(hours=3)),'period_rms_us'].dropna()
        if len(history)<60:continue
        # Same-duration background windows, confined to the same receiver run.
        size=max(1,len(candidate));history=history.reindex(pd.date_range(history.index.min(),history.index.max(),freq='min'))
        null=history.rolling(size,min_periods=size).max().dropna()
        if len(null)<30:continue
        score=float(valid.period_rms_us.max());p=float((1+(null>=score).sum())/(len(null)+1))
        rows.append(dict(family=w['family'],clock_minutes=len(valid),peak_clock_metric_us=score,
                         p_background=p,background_windows=len(null),run=str(run)))
    if rows:
        best=min(x['p_background'] for x in rows)
        # At most five events/day and three tested arrival families. This is a
        # conservative descriptive screening flag, never a claimed detection.
        status='possible coincidence' if best*15<.05 else 'no clear clock response'
    chart=[]
    visible=merged.loc[station.index.min():station.index.max()]
    for t,row in visible.iterrows():
        if len(chart)>=240:break
        chart.append(dict(utc=t.isoformat(),station_um_s=number(row.get('velocity_rms_um_s')),
                          clock_us=number(row.get('period_rms_us')),run=str(row['run']) if pd.notna(row.get('run')) else None))
    return dict(status=status,tests=rows,chart=chart,clock_metric=kind,
                method='Phase-corrected minute RMS for individual periods, or explicitly labelled saved dashboard mean; comparison with preceding same-run, same-duration windows. Flag threshold uses 15-comparison correction.',
                limits='Exploratory coincidence only. Receipt UTC is not Nano event UTC. No calibration, phase pooling, interpolation or differences across resets. Nearby vertical motion does not measure local floor or horizontal motion.')


def number(value):
    return float(value) if type(value) in (float,int,np.float64,np.int64) and math.isfinite(value) else None
