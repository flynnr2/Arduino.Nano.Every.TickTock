"""Recent, independent 15-period measurements and a frozen phase reference.

Read-only metrology in the saved-view worker. No changes to the live estimator,
recordings, target, OLED or publisher. Receipt UTC is a plotting label only.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import time

from .common import atomic_json, read_json
from .exports import secure_open
from .phase import capture_tail, phase_statistics
from .protocol import CSW_FIELDS, decode, ProtocolError
from .storage import storage_lock

PERIODS = 3600
PPS = 7400
RAW_BYTES = 8 * 1024**2
TRAIN_CYCLES = 20
MODEL = 'independent_cycle_15_frozen_phase_v1'


def receipt_tail(root, segment, committed):
    """Bound complete RAW records and retain their original byte offsets."""
    with secure_open(root, segment+'/RAW.jsonl') as stream:
        size = os.fstat(stream.fileno()).st_size
        if committed is not None:
            if committed > size:
                raise ValueError('RAW committed frontier exceeds the retained file')
            size = committed
        start = max(0, size-RAW_BYTES)
        stream.seek(start)
        if start:
            stream.readline()
        rows = []
        while stream.tell() < size:
            offset = stream.tell()
            raw = stream.readline(min(65536, size-offset)+1)
            if not raw.endswith(b'\n') or stream.tell() > size or len(raw)>65536:
                raise ValueError('Incomplete committed RAW receipt')
            row = json.loads(raw)
            row['byte_offset'] = offset
            rows.append(row)
    return rows


def _identity(row):
    return [int(row[k]) for k in ('seq','edge0_tcb0','edge4_tcb0')]


def response_statistics(frame, receipts, source_key, previous=None, *, audited_receipts=None,
                        freeze_before_receipt=None):
    """Never fill a gap, fit a rolling template, or average partial cycles."""
    import numpy as np
    import pandas as pd
    from pendulum_analysis.suite.common import finite_json

    result = dict(model=MODEL, cycles=[], swings=[], references=[], records=len(frame),
                  unmatched=0, excluded=0, partial_cycle_periods=0, warnings=[],
                  time_semantics='RAW host receipt UTC, not independently verified Nano event UTC')
    state = dict(model=MODEL, source_key=source_key, runs=[])
    if frame.empty:
        result['warnings'].append('Waiting for PPS-calibrated captures.')
        return result, state
    match_fields = [field for field in CSW_FIELDS if field in frame]
    matched = {}
    for receipt in receipts:
        if receipt.get('fragment'):
            continue
        try:
            record = decode(bytes.fromhex(receipt['raw_hex']))
            if record.tag != 'CSW':
                continue
            key = tuple(record.values[k] for k in match_fields)
            epoch, mono = float(receipt['epoch']), float(receipt['ts_ms'])/1000
            if not (math.isfinite(epoch) and epoch>0 and math.isfinite(mono)):
                continue
            matched.setdefault(key, []).append((epoch, mono, receipt['byte_offset']))
        except (ValueError, KeyError, TypeError, ProtocolError):
            continue
    rows = []
    if audited_receipts is not None and len(audited_receipts) != len(frame):
        raise ValueError('Audited receipt population differs from calibrated captures')
    for i, row in enumerate(frame.to_dict('records')):
        candidates = ([audited_receipts[i]] if audited_receipts is not None else
                      matched.get(tuple(row[k] for k in match_fields), []))
        if len(candidates) != 1:
            result['unmatched'] += 1
            row.update(receipt=None, mono=None, raw_offset=None)
        else:
            row.update(zip(('receipt','mono','raw_offset'), candidates[0]))
        rows.append(row)
    f = pd.DataFrame(rows)
    valid = f.calibrated_valid & f.receipt.notna() & np.isfinite(f.full_pps_s)
    result['excluded'] = int((~valid).sum())
    # Include invalid rows in seam detection before selecting eligible points.
    consecutive = (valid & valid.shift(fill_value=False) & f.epoch.eq(f.epoch.shift()) &
                   f.sequence_extended.diff().eq(1) & f.edge0_tcb0.eq(f.edge4_tcb0.shift()) &
                   f.receipt.diff().gt(0) & f.receipt.diff().le(10) & f.mono.diff().gt(0) &
                   (f.receipt.diff()-f.mono.diff()).abs().le(.5))
    for name in ('drop_ir','drop_swing'):
        consecutive &= f[name].eq(f[name].shift())
    f['run'] = (~consecutive).cumsum()
    old = previous.get('runs', []) if previous and previous.get('model')==MODEL and previous.get('source_key')==source_key else []
    for _, group in f.loc[valid].groupby('run', sort=False):
        identities = [_identity(row) for row in group.to_dict('records')]
        saved = next((r for r in old if r.get('witness') in identities), None)
        if (saved and 'training_end_sequence' in saved and
                int(group.sequence_extended.iloc[0])>saved.get('training_start_sequence',
                    saved['training_end_sequence']-saved.get('training_cycles',TRAIN_CYCLES)*15+1) and
                valid.iloc[:group.index[0]].any()):
            # A newly discovered interior break also invalidates a previously
            # frozen reference. Leading calibration-support truncation alone
            # is not evidence of an interior recording gap.
            saved = None
        group = group.copy()
        group['cycle'] = np.floor((group.sequence_extended-group.phase15)/15).astype('int64')
        complete = []
        for _, cycle in group.groupby('cycle', sort=False):
            if len(cycle)!=15 or cycle.phase15.tolist()!=list(range(15)):
                result['partial_cycle_periods'] += len(cycle)
                continue
            complete.append(cycle)
        run_key = saved['run'] if saved else hashlib.sha256(json.dumps([source_key, identities[0]]).encode()).hexdigest()[:24]
        reference = json.loads(json.dumps(saved)) if saved else dict(run=run_key)
        if ('offsets_s' not in reference and len(complete)>=TRAIN_CYCLES and
                (freeze_before_receipt is None or
                 float(complete[TRAIN_CYCLES-1].receipt.iloc[-1])<=freeze_before_receipt)):
            train = complete[:TRAIN_CYCLES]
            profiles = np.array([c.full_pps_s.to_numpy()-c.full_pps_s.mean() for c in train])
            # A cycle's changing mean cannot leak into its phase template.
            offsets = profiles.mean(axis=0);offsets -= offsets.mean()
            difference = np.max(np.abs(profiles[:10].mean(axis=0)-profiles[10:].mean(axis=0)))
            tolerance = max(10e-6, 6*float(profiles.std(axis=0).max())/math.sqrt(10))
            if difference<=tolerance:
                reference.update(offsets_s=offsets.tolist(), training_cycles=TRAIN_CYCLES,
                    training_start_sequence=int(train[0].sequence_extended.iloc[0]),
                    training_end_sequence=int(train[-1].sequence_extended.iloc[-1]),
                    training_start_receipt=float(train[0].receipt.iloc[0]),
                    training_end_receipt=float(train[-1].receipt.iloc[-1]),
                    training_source_identities=[_identity(r) for c in train for r in c.to_dict('records')],
                    profile_half_difference_s=float(difference), profile_tolerance_s=tolerance)
        offsets = reference.get('offsets_s')
        if offsets is None:
            result['warnings'].append('Phase background waiting for 20 complete, stable training cycles in a continuous run.')
        for cycle in complete:
            result['cycles'].append(dict(time=float((cycle.receipt.iloc[0]+cycle.receipt.iloc[-1])/2),
                period_s=float(cycle.full_pps_s.mean()), duration_s=float(cycle.full_pps_s.sum()), count=15,
                run=run_key, first_seq=int(cycle.seq.iloc[0]), last_seq=int(cycle.seq.iloc[-1]),
                start_receipt=float(cycle.receipt.iloc[0]), end_receipt=float(cycle.receipt.iloc[-1])))
        if offsets is not None:
            training_start = reference.get('training_start_sequence',
                reference['training_end_sequence']-reference['training_cycles']*15+1)
            for row in group.to_dict('records'):
                result['swings'].append(dict(time=float(row['receipt']), raw_period_s=float(row['full_pps_s']),
                    period_s=float(row['full_pps_s']-offsets[int(row['phase15'])]), phase=int(row['phase15']),
                    reference_training=bool(training_start<=row['sequence_extended']<=reference['training_end_sequence']),
                    seq=int(row['seq']), run=run_key, raw_byte_offset=int(row['raw_offset']),
                    source_tail_row=int(row['source_row'])))
            result['references'].append({k:v for k,v in reference.items() if k not in ('witness','training_source_identities')})
        reference['witness'] = identities[-1]
        state['runs'].append(reference)
    state['runs'] = state['runs'][-16:]
    result['warnings'] = sorted(set(result['warnings']))
    return finite_json(result), finite_json(state)


def build_response_snapshot(settings, segment):
    with storage_lock(settings.data_dir, exclusive=False, blocking=False):
        with secure_open(settings.data_dir, segment+'/manifest.json') as stream:
            manifest = json.loads(stream.read(128*1024))
        committed = manifest.get('committed_bytes', {})
        period_records = capture_tail(settings.data_dir, segment+'/PCSW.CSV', PERIODS, committed.get('PCSW.CSV'))
        pps = capture_tail(settings.data_dir, segment+'/PCPS.CSV', PPS, committed.get('PCPS.CSV'))
        receipts = receipt_tail(settings.data_dir, segment, committed.get('RAW.jsonl'))
    nominal = float(manifest['contract']['cfg']['nhz'])
    frame, calibration = phase_statistics(period_records, pps, nominal, frame_only=True)
    key = hashlib.sha256(json.dumps([segment, manifest.get('contract')], sort_keys=True).encode()).hexdigest()
    path = settings.data_dir/'.response-reference.json'
    data, state = response_statistics(frame, receipts, key, read_json(path, {}))
    inputs = dict(source_segment=segment, committed_bytes=committed,
                  swing_tail_sha256=hashlib.sha256(json.dumps(period_records).encode()).hexdigest(),
                  pps_tail_sha256=hashlib.sha256(json.dumps(pps).encode()).hexdigest(),
                  model_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  calibration=calibration)
    for reference in state['runs']:
        if reference.get('offsets_s') and 'training_provenance' not in reference:
            reference['training_provenance'] = inputs
    atomic_json(path, state, durable=True)
    return dict(data, segment=segment, generated_at=time.time(), calibration=calibration,
                target_period_s=settings.target_period_s, charts=[], limited=period_records[2],
                source_frontier=manifest.get('committed_capture'),
                source_bytes={k:committed.get(k) for k in ('PCSW.CSV','PCPS.CSV','RAW.jsonl')})
