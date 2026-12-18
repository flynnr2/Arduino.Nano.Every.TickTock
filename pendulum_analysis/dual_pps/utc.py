"""GNSS PPS UTC labels and original measurement host receipt timing.

Reads immutable PCPS rows only. UTC labels do not timestamp RMC arrival: the
capture tool retains CPS receipt time before a later supplementary UTC join.
"""
from __future__ import annotations
import csv
from io import StringIO
from numbers import Integral, Real
from pathlib import Path
import numpy as np
import pandas as pd

from ..measurement_csv import capture_columns
from ..pps.witness import capture_witness_status

UINT32 = 2**32


def stats(values):
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    if not len(x):
        return dict(n=0, minimum=None, p01=None, p05=None, median=None, p95=None,
                    p99=None, maximum=None, mean=None, sd=None)
    q = np.percentile(x, [1, 5, 50, 95, 99])
    return dict(n=int(len(x)), minimum=float(x.min()), p01=float(q[0]), p05=float(q[1]),
                median=float(q[2]), p95=float(q[3]), p99=float(q[4]), maximum=float(x.max()),
                mean=float(x.mean()), sd=float(x.std(ddof=1)) if len(x)>1 else None)


def _utc(series):
    text = series.fillna('').astype(str).str.strip()
    aware = text.str.contains(r'(?:Z|[+-]\d\d:\d\d)$', regex=True)
    options=dict(utc=True, errors='coerce')
    if int(pd.__version__.split('.')[0])>=2:
        options['format']='mixed'
    parsed = pd.to_datetime(text.where(aware), **options)
    return text, parsed


def _utc_text(value):
    return value.isoformat().replace('+00:00','Z') if not pd.isna(value) else None


def read_pcps(source, *, byte_limit=None):
    """Read only complete rows from an optionally committed byte prefix.

    Original source size and the excluded partial row are retained as evidence.
    A committed prefix can end inside a row; no bytes beyond it are parsed.
    """
    path=Path(source)
    if path.is_dir():
        path=path/'PCPS.CSV'
    raw=path.read_bytes()
    if byte_limit is not None:
        if isinstance(byte_limit, bool) or not isinstance(byte_limit, Integral) or byte_limit < 0:
            raise ValueError('byte_limit must be a nonnegative integer or None')
        if byte_limit > len(raw):
            raise ValueError('PCPS.CSV is shorter than its committed byte limit')
        byte_limit=int(byte_limit)
    selected=raw if byte_limit is None else raw[:byte_limit]
    complete=selected[:selected.rfind(b'\n')+1]
    if complete:
        text=complete.decode('utf-8-sig')
        try:
            reader=csv.reader(StringIO(text),strict=True)
            header=next(reader, [])
            if not header or len(header)!=len(set(header)):
                raise ValueError('PCPS.CSV must have distinct column names')
            if any(row and len(row)!=len(header) for row in reader):
                raise ValueError('PCPS.CSV row has an incorrect field count')
            frame=pd.read_csv(StringIO(text),dtype=str,keep_default_na=False)
        except (pd.errors.ParserError,csv.Error) as exc:
            raise ValueError('PCPS.CSV contains malformed CSV rows') from exc
    else:
        frame=pd.DataFrame()
    return frame,dict(source=str(path.resolve()),source_bytes=len(raw),complete_bytes=len(complete),
                      selected_bytes=len(selected),byte_limit=byte_limit,
                      bytes_after_committed=len(raw)-len(selected),
                      trailing_partial_bytes=len(selected)-len(complete))


def analyze_utc_receipts(source, *, after_seq=None, clock_boundaries=(), recent_seconds=3600,
                         step_threshold_ms=5.0, byte_limit=None, analysis_start_utc=None):
    """Return JSON-compatible summary and exact CSV/plot tables.

    `after_seq` marks rows after the baseline sequence, using uint32 forward
    ordering. Baseline must independently have been proved an unchanged prefix.
    Clock boundaries are operator/evidence declarations, not inferred settings.
    Timestamp cells lacking timezone are invalid, never silently called UTC.
    DataFrame input must contain the original timestamp strings, not numeric
    receipt epochs produced by measurement normalization. Path input accepts
    ``byte_limit`` to match the capture manifest's committed prefix.
    ``analysis_start_utc`` is an optional inclusive GNSS-label boundary. Earlier
    or unplaceable rows remain in the raw row table and input inventory, while
    every UTC statistic and derived table uses the selected period only.
    """
    if any(isinstance(value,bool) or not isinstance(value,Real) or not np.isfinite(value) or value<=0
           for value in (recent_seconds,step_threshold_ms)):
        raise ValueError('recent_seconds and step_threshold_ms must be finite and positive')
    if after_seq is not None and (isinstance(after_seq,bool) or not isinstance(after_seq,Integral)
                                  or not 0<=after_seq<UINT32):
        raise ValueError('after_seq must be a uint32 sequence or None')
    after_seq=int(after_seq) if after_seq is not None else None
    recent_seconds=float(recent_seconds)
    step_threshold_ms=float(step_threshold_ms)
    analysis_start=None
    if analysis_start_utc is not None:
        try:
            analysis_start=pd.Timestamp(analysis_start_utc)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError('analysis_start_utc must be a valid timezone-aware timestamp') from exc
        if pd.isna(analysis_start) or analysis_start.tzinfo is None:
            raise ValueError('analysis_start_utc must be a valid timezone-aware timestamp')
        analysis_start=analysis_start.tz_convert('UTC')
    try:
        recent_span=pd.Timedelta(seconds=recent_seconds)
    except (OverflowError, ValueError) as exc:
        raise ValueError('recent_seconds is outside the supported timestamp range') from exc
    if isinstance(source,pd.DataFrame):
        if byte_limit is not None:
            raise ValueError('byte_limit applies to path input only')
        if source.columns.duplicated().any():
            raise ValueError('PCPS DataFrame must have distinct column names')
        frame=source.copy(); inventory=dict(source='DataFrame',source_bytes=None,complete_bytes=None,trailing_partial_bytes=None)
    else:
        frame,inventory=read_pcps(source,byte_limit=byte_limit)
    frame=frame.reset_index(drop=True)
    n=len(frame)
    get=lambda col:frame[col] if col in frame else pd.Series(['']*n)
    utc_raw,recorded_utc=_utc(get('pps_utc'))
    source_text=get('pps_utc_source').fillna('').astype(str).str.strip()
    estimated=source_text.eq('pps_count')
    witness = capture_witness_status(frame.set_axis(capture_columns(frame.columns), axis='columns'))
    invalid_witness = witness.isin(['invalid_fields', 'inconsistent'])
    utc=recorded_utc.mask(estimated | invalid_witness)
    receipt_raw,receipt=_utc(get('receipt_utc'))
    included=(np.ones(n,dtype=bool) if analysis_start is None else
              (utc>=analysis_start).fillna(False).to_numpy())
    pair_included=included & np.r_[False,included[:-1]] if n else np.zeros(0,dtype=bool)
    seq_num=pd.to_numeric(get('seq'),errors='coerce').to_numpy(dtype=float)
    seq_valid=np.isfinite(seq_num)&(seq_num>=0)&(seq_num<UINT32)&(np.floor(seq_num)==seq_num)
    seq=np.where(seq_valid,seq_num,np.nan)
    mono=pd.to_numeric(get('receipt_mono_ms'),errors='coerce').to_numpy(dtype=float,copy=True)
    mono[(mono<0)|~np.isfinite(mono)]=np.nan
    whole=(utc.notna() & utc.dt.microsecond.eq(0) & utc.dt.nanosecond.eq(0)).to_numpy()
    direct_seq_delta=np.full(n,np.nan)
    if n>1:
        direct_seq_delta[1:]=np.mod(seq[1:]-seq[:-1],UINT32)
    forward=np.isfinite(direct_seq_delta)&(direct_seq_delta>0)&(direct_seq_delta<2**31)
    # Invalid/backward/duplicate sequence breaks reference epochs; valid gaps
    # remain represented by their number of elapsed pulse sequence values.
    epoch=np.zeros(n,dtype=int)
    seq_elapsed=np.full(n,np.nan)
    epoch_id=-1
    for i in range(n):
        if not seq_valid[i]:
            continue
        if i==0 or not seq_valid[i-1] or not forward[i]:
            epoch_id+=1
            seq_elapsed[i]=0.
        else:
            seq_elapsed[i]=seq_elapsed[i-1]+direct_seq_delta[i]
        epoch[i]=epoch_id
    elapsed_label_error=np.full(n,np.nan)
    elapsed_label_seconds=np.full(n,np.nan)
    last_label=None
    anchors={}
    cadence=[]
    for i in range(n):
        if not included[i] or not seq_valid[i] or pd.isna(utc.iloc[i]):
            continue
        key=int(epoch[i])
        if key not in anchors:
            anchors[key]=(seq_elapsed[i],utc.iloc[i])
        count0,utc0=anchors[key]
        elapsed_label_seconds[i]=(utc.iloc[i]-utc0).total_seconds()
        elapsed_label_error[i]=elapsed_label_seconds[i]-(seq_elapsed[i]-count0)
        if last_label is not None and epoch[last_label]==epoch[i]:
            dt=(utc.iloc[i]-utc.iloc[last_label]).total_seconds()
            ds=seq_elapsed[i]-seq_elapsed[last_label]
            cadence.append(dict(previous_row=last_label+1,row=i+1,previous_seq=int(seq[last_label]),seq=int(seq[i]),
                skipped_rows=i-last_label-1,sequence_delta=ds,utc_delta_seconds=dt,
                utc_minus_sequence_seconds=dt-ds,consistent=abs(dt-ds)<1e-9))
        last_label=i
    lag=np.full(n,np.nan)
    both=utc.notna().to_numpy()&receipt.notna().to_numpy()
    if both.any():
        lag[both]=(receipt[both]-utc[both]).dt.total_seconds().to_numpy()*1000.
    wall_delta=np.full(n,np.nan);mono_delta=np.full(n,np.nan);utc_delta=np.full(n,np.nan)
    if n>1:
        wall_delta[1:]=receipt.diff().dt.total_seconds().to_numpy()[1:]*1000
        mono_delta[1:]=np.diff(mono)
        utc_delta[1:]=utc.diff().dt.total_seconds().to_numpy()[1:]
    wall_minus_mono=wall_delta-mono_delta
    step=np.isfinite(wall_minus_mono)&(np.abs(wall_minus_mono)>=step_threshold_ms)
    # Differences across a host monotonic reset cannot certify a wall step.
    step &= np.isfinite(mono_delta)&(mono_delta>=0)
    monotonic_reset=np.isfinite(mono_delta)&(mono_delta<0)
    wall_jitter=wall_delta-1000*utc_delta
    mono_jitter=mono_delta-1000*utc_delta
    rows=pd.DataFrame(dict(row=np.arange(1,n+1),seq=seq,sequence_epoch=epoch,
        seq_delta=direct_seq_delta,seq_forward=forward,pps_utc=utc,receipt_utc=receipt,
        receipt_mono_ms=mono,pps_utc_source=source_text,whole_second=whole,capture_witness_status=witness,
        label_elapsed_seconds=elapsed_label_seconds,label_minus_sequence_seconds=elapsed_label_error,
        receipt_minus_pps_ms=lag,wall_interarrival_ms=wall_delta,mono_interarrival_ms=mono_delta,
        utc_interval_seconds=utc_delta,wall_interval_minus_utc_ms=wall_jitter,
        mono_interval_minus_utc_ms=mono_jitter,wall_minus_monotonic_delta_ms=wall_minus_mono,
        host_clock_step=step,monotonic_reset=monotonic_reset))
    rows['analysis_included']=included
    rows['interval_analysis_included']=pair_included
    starts={0:'Recording start'} if n else {}
    for i in np.flatnonzero(step): starts[int(i)]='Detected host wall/monotonic discontinuity'
    for i in np.flatnonzero(monotonic_reset): starts[int(i)]='Detected host monotonic reset'
    if analysis_start is not None and included.any():
        starts[int(np.flatnonzero(included)[0])]='UTC analysis start'
    declared=[]
    for boundary in clock_boundaries:
        if not isinstance(boundary,dict) or 'utc' not in boundary or not isinstance(boundary.get('label'),str) or not boundary['label'].strip():
            raise ValueError('Each clock boundary needs timezone-aware utc and a nonempty label')
        try:
            t=pd.Timestamp(boundary['utc'])
        except (TypeError, ValueError) as exc:
            raise ValueError('Declared clock boundary has invalid UTC') from exc
        if t.tzinfo is None: raise ValueError('Declared clock boundary must include timezone')
        t=t.tz_convert('UTC')
        # Prefer GNSS-labelled pulse epochs so a bad host clock cannot move a
        # declared boundary. A boundary between pulses starts at the next edge.
        candidates=np.flatnonzero((utc>=t).fillna(False).to_numpy())
        if len(candidates):
            i=int(candidates[0]);starts[i]=str(boundary['label'])
            if included[i]:
                declared.append(dict(utc=_utc_text(t),label=str(boundary['label']),first_row=i+1,first_seq=int(seq[i]) if seq_valid[i] else None))
    regimes=[]
    sorted_starts=sorted(starts)
    regime_ids=np.zeros(n,dtype=int)
    def population(mask):
        # Jitter population excludes clock steps and broken sequence support.
        support=mask & pair_included & forward & (direct_seq_delta==1) & ~step & ~monotonic_reset
        return dict(rows=int(mask.sum()),valid_labels=int(utc[mask].notna().sum()),
            first_pps_utc=_utc_text(utc[mask].dropna().iloc[0]) if utc[mask].notna().any() else None,
            last_pps_utc=_utc_text(utc[mask].dropna().iloc[-1]) if utc[mask].notna().any() else None,
            apparent_lag_ms=stats(lag[mask]),
            wall_interarrival_ms=stats(wall_delta[support]),mono_interarrival_ms=stats(mono_delta[support]),
            wall_interval_minus_utc_ms=stats(wall_jitter[support]),mono_interval_minus_utc_ms=stats(mono_jitter[support]),
            wall_minus_monotonic_delta_ms=stats(wall_minus_mono[support]),
            host_clock_steps=int((mask&pair_included&step).sum()),monotonic_resets=int((mask&pair_included&monotonic_reset).sum()),
            negative_apparent_lags=int((mask&np.isfinite(lag)&(lag<0)).sum()),
            apparent_lags_above_one_second=int((mask&np.isfinite(lag)&(lag>=1000)).sum()),
            zero_mono_interarrival_pairs=int((support & (mono_delta==0)).sum()),
            zero_wall_interarrival_pairs=int((support & (wall_delta==0)).sum()),
            mono_interarrival_below_100ms=int((support & (mono_delta<100)).sum()),
            mono_interarrival_above_1500ms=int((support & (mono_delta>1500)).sum()))
    for k,start in enumerate(sorted_starts):
        stop=sorted_starts[k+1] if k+1<len(sorted_starts) else n
        source_mask=(np.arange(n)>=start)&(np.arange(n)<stop)
        regime_ids[source_mask]=k
        mask=source_mask & included
        if not mask.any():
            continue
        selected_indices=np.flatnonzero(mask)
        selected_start,selected_stop=int(selected_indices[0]),int(selected_indices[-1])
        # Do not include the interarrival crossing into the regime.
        rows.loc[selected_start,'regime_start']=True
        m=mask.copy();m[selected_start]=False
        result=population(mask)
        # Explicitly replace cross-boundary-dependent metrics with internal pairs.
        internal=population(m)
        for key in ['wall_interarrival_ms','mono_interarrival_ms','wall_interval_minus_utc_ms','mono_interval_minus_utc_ms','wall_minus_monotonic_delta_ms','zero_mono_interarrival_pairs','zero_wall_interarrival_pairs','mono_interarrival_below_100ms','mono_interarrival_above_1500ms']:
            result[key]=internal[key]
        regimes.append(dict(regime=k,label=starts[start],first_row=selected_start+1,last_row=selected_stop+1,
            first_seq=int(seq[selected_start]) if seq_valid[selected_start] else None,
            last_seq=int(seq[selected_stop]) if seq_valid[selected_stop] else None,**result))
    rows['regime']=regime_ids
    finite_utc=utc[included].dropna()
    recent=np.zeros(n,dtype=bool)
    if len(finite_utc): recent=included & (utc>finite_utc.max()-recent_span).fillna(False).to_numpy()
    new_mask=np.zeros(n,dtype=bool)
    if after_seq is not None:
        d=np.mod(seq-float(after_seq),UINT32)
        new_mask=included & np.isfinite(d)&(d>0)&(d<2**31)
    rows['is_new']=new_mask
    cadence_frame=pd.DataFrame(cadence,columns=['previous_row','row','previous_seq','seq','skipped_rows','sequence_delta','utc_delta_seconds','utc_minus_sequence_seconds','consistent'])
    minute=[]
    good=rows[included&utc.notna()&np.isfinite(lag)].copy()
    if len(good):
        good['minute']=good['pps_utc'].dt.floor('min')
        for (regime,stamp),group in good.groupby(['regime','minute'],sort=True):
            s=stats(group['receipt_minus_pps_ms'])
            minute.append(dict(regime=int(regime),utc=stamp,**s))
    selected_steps=step & pair_included
    step_frame=rows.loc[selected_steps,['row','seq','pps_utc','receipt_utc','receipt_mono_ms','wall_interarrival_ms','mono_interarrival_ms','wall_minus_monotonic_delta_ms']].copy()
    step_frame['previous_seq']=[int(seq[i-1]) if seq_valid[i-1] else None for i in np.flatnonzero(selected_steps)]
    step_frame['previous_receipt_utc']=[receipt.iloc[i-1] for i in np.flatnonzero(selected_steps)]
    def coverage(mask):
        return dict(rows=int(mask.sum()),valid_labels=int((mask&utc.notna()).sum()),
            blank_labels=int((mask&utc_raw.eq('')).sum()),
            estimated_labels=int((mask&estimated&recorded_utc.notna()).sum()),
            malformed_nonblank_labels=int((mask&utc_raw.ne('')&recorded_utc.isna()).sum()),
            whole_second_labels=int((mask&whole).sum()),
            fractional_second_labels=int((mask&utc.notna().to_numpy()&~whole).sum()),
            valid_receipts=int((mask&receipt.notna()).sum()),blank_receipts=int((mask&receipt_raw.eq('')).sum()),
            malformed_nonblank_receipts=int((mask&receipt_raw.ne('')&receipt.isna()).sum()),
            source_counts={str(k):int(v) for k,v in source_text[mask&recorded_utc.notna()].value_counts().items()},
            labels_without_source=int((mask&utc.notna()&source_text.eq('')).sum()),
            source_without_label=int((mask&recorded_utc.isna()&source_text.ne('')).sum()),
            valid_sequences=int((mask&seq_valid).sum()),invalid_sequences=int((mask&~seq_valid).sum()),
            invalid_monotonic_receipts=int((mask&~np.isfinite(mono)).sum()))
    selected_indices=np.flatnonzero(included)
    first_selected=int(selected_indices[0]) if len(selected_indices) else None
    summary=dict(schema='pendulum-dual-pps-utc.v1',inventory=inventory,
        selection=dict(analysis_start_utc=_utc_text(analysis_start),source_rows=n,
            included_rows=int(included.sum()),excluded_rows=int((~included).sum()),
            excluded_unknown_utc_rows=int((~included&utc.isna()).sum()),
            first_included_pps_utc=_utc_text(finite_utc.iloc[0]) if len(finite_utc) else None,
            last_included_pps_utc=_utc_text(finite_utc.iloc[-1]) if len(finite_utc) else None,
            first_included_row=first_selected+1 if first_selected is not None else None,
            first_included_seq=int(seq[first_selected]) if first_selected is not None and seq_valid[first_selected] else None,
            method='Inclusive GNSS-label cutoff; original rows retained with analysis_included flags; every analyzed interval has both endpoints included'),
        coverage=coverage(included),source_coverage=coverage(np.ones(n,dtype=bool)),
        cadence=dict(label_pairs=len(cadence),consistent_label_pairs=int(cadence_frame['consistent'].sum()) if len(cadence_frame) else 0,
            mismatched_label_pairs=int((~cadence_frame['consistent']).sum()) if len(cadence_frame) else 0,
            duplicate_utc_pairs=int((cadence_frame['utc_delta_seconds']==0).sum()),
            backwards_utc_pairs=int((cadence_frame['utc_delta_seconds']<0).sum()),
            sequence_gap_pairs=int((pair_included&forward&(direct_seq_delta>1)).sum()),
            missing_sequence_values=int(np.sum(direct_seq_delta[pair_included&forward&(direct_seq_delta>1)]-1)),
            duplicate_sequence_pairs=int((pair_included&(direct_seq_delta==0)).sum()),
            backwards_or_reset_sequence_pairs=int((pair_included&np.isfinite(direct_seq_delta)&(direct_seq_delta>=2**31)).sum()),
            sequence_wrap_pairs=int((pair_included&forward&(np.r_[np.nan,seq[:-1]]>seq)).sum()) if n else 0,
            label_minus_sequence_seconds=stats(elapsed_label_error[included])),
        clock_steps=dict(threshold_ms=step_threshold_ms,count=int(selected_steps.sum()),monotonic_resets=int((pair_included&monotonic_reset).sum()),
            explanation='Adjacent receipt wall-clock interval minus host monotonic interval. Isolated thresholds do not identify a clock service; timestamp granularity and feed scheduling also contribute.'),
        declared_clock_boundaries=declared,regimes=regimes,full=population(included),
        new=population(new_mask) if after_seq is not None else None,
        recent=dict(seconds=recent_seconds,**population(recent)),baseline_cutoff_seq=after_seq,
        interpretation=[
            'pps_utc is a whole-second GNSS/RMC label joined to the Nano-captured PPS by sequence and edge counter; it is not measured host arrival time.',
            'PPS-count estimates remain source evidence and are excluded from UTC selection, cadence and lag calculations.',
            'UTC selection uses captures with a consistent witness where provided. Compact captures can supply GNSS labels.',
            'For recordings made with tools/nano_capture.py, serial reads use a 0.2-second timeout and each returned byte chunk receives one timestamp before line parsing. Other recorders may use different conventions; receipt/read-phase variation is not physical PPS edge jitter.',
            'receipt_utc and receipt_mono_ms timestamp original CPS feed receipt. Python may append the RMC-derived label later; these columns do not reveal RMC transmission or arrival delay.',
            'receipt_utc minus pps_utc is apparent delivery lag: host clock offset plus Nano foreground/USB transmission, buffering and host read scheduling. It is not an isolated firmware processing or ISR service latency.',
            'UTC label timestamps are quantised to whole seconds. Their zero cadence residual is association consistency, not a nanosecond-level measurement of GNSS PPS jitter or independent proof of the absolute UTC second.',
            'Receipt lag can mix host-clock regimes within the selected period; use declared boundaries and latest-hour statistics for current delivery timing. Excluded source rows remain retained evidence and do not contribute to analyzed populations.',
            'Receipt interval jitter measures delivery/read timing, not oscillator stability. Monotonic timing avoids wall-clock steps but still includes host monotonic rate error.',
            'Nonzero percentiles and standard deviations describe finite observations; sample standard deviation uses ddof=1.'
        ])
    return dict(summary=summary,tables=dict(rows=rows,intervals=rows.loc[pair_included].copy(),labeled_cadence=cadence_frame,
        clock_steps=step_frame,regimes=pd.DataFrame(regimes),minute_lag=pd.DataFrame(minute)))
