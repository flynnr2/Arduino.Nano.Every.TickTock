"""Synthetic step/transient, fixed-reference, receipt identity and seam regressions."""
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import pytest

from pendulum_pi.config import Settings
from pendulum_pi.protocol import CSW_FIELDS
from pendulum_pi.response import response_statistics, receipt_tail, MODEL


def population(n=900):
    sequence=np.arange(n)
    period=2+(sequence%15-7)*10e-6
    period[450:]+=30e-6
    period[620]-=.004  # One actual disturbance, not an estimator state change.
    starts=16_000_000+np.r_[0,np.cumsum(np.round(period*16_000_000).astype('int64'))]
    frame=pd.DataFrame(dict(seq=sequence,sequence_extended=sequence,source_row=sequence+2,epoch=0,
        phase15=sequence%15,full_pps_s=period,calibrated_valid=True,drop_ir=0,drop_pps=0,drop_swing=0,
        edge0_tcb0=starts[:-1]%2**32,edge1_tcb0=(starts[:-1]+14_400_000)%2**32,
        edge2_tcb0=(starts[:-1]+15_000_000)%2**32,edge3_tcb0=(starts[1:]-600_000)%2**32,edge4_tcb0=starts[1:]%2**32))
    receipts=[]
    for row in frame.to_dict('records'):
        raw=('CSW,'+','.join(str(int(row[k])) for k in CSW_FIELDS)+'\n').encode()
        receipts.append(dict(raw_hex=raw.hex(),fragment=False,epoch=1794132000+row['seq']*2,
                             ts_ms=row['seq']*2000,byte_offset=row['seq']*300))
    return frame,receipts


def test_independent_cycles_show_step_and_one_transient_without_ten_minute_ramp():
    frame,receipts=population();before=frame.copy(deep=True)
    result,state=response_statistics(frame,receipts,'synthetic')
    assert len(result['cycles'])==60
    assert all(c['count']==15 for c in result['cycles'])
    periods=np.array([c['period_s'] for c in result['cycles']])
    assert periods[:30]==pytest.approx(np.full(30,2.))
    assert periods[30:41]==pytest.approx(np.full(11,2.000030))
    assert periods[41]==pytest.approx(2.000030-.004/15)
    assert periods[42:]==pytest.approx(np.full(18,2.000030))
    assert len(result['swings'])==900  # Historical display backfills every eligible source swing.
    assert sum(p['reference_training'] for p in result['swings'])==300
    assert result['swings'][0]['time']==receipts[0]['epoch']
    corrected={p['seq']:p for p in result['swings']}
    assert corrected[449]['period_s']==pytest.approx(2.)
    assert corrected[450]['period_s']==pytest.approx(2.000030)
    assert corrected[620]['period_s']==pytest.approx(1.996030)
    for cycle in result['cycles']:
        samples=[corrected[i]['period_s'] for i in range(cycle['first_seq'],cycle['last_seq']+1)]
        assert np.mean(samples)==pytest.approx(cycle['period_s'],abs=1e-14)
    assert sum(state['runs'][0]['offsets_s'])==pytest.approx(0,abs=1e-15)
    pd.testing.assert_frame_equal(frame,before)
    json.dumps(result,allow_nan=False);json.dumps(state,allow_nan=False)


def test_reference_is_frozen_across_rolling_tail_and_restart():
    frame,receipts=population()
    first,state=response_statistics(frame.iloc[:600],receipts[:600],'synthetic')
    # Load the saved JSON as a new worker would. New points may not refit offsets.
    state=json.loads(json.dumps(state));reference=state['runs'][0]['offsets_s'][:]
    later,newstate=response_statistics(frame.iloc[150:],receipts[150:],'synthetic',state)
    assert later['references'][0]['training_end_sequence']==299
    assert newstate['runs'][0]['offsets_s']==reference
    assert first['cycles'][0]['run']==later['cycles'][0]['run']
    reset,_=response_statistics(frame.iloc[150:],receipts[150:],'other-source',state)
    assert reset['references'][0]['training_end_sequence']!=299


def test_existing_reference_backfills_training_points_without_refitting():
    frame,receipts=population();_,saved=response_statistics(frame,receipts,'synthetic')
    # References installed before the display-backfill change lack this field.
    saved['runs'][0].pop('training_start_sequence',None)
    original=saved['runs'][0]['offsets_s'][:]
    result,state=response_statistics(frame,receipts,'synthetic',saved)
    assert state['runs'][0]['offsets_s']==original
    assert len(result['swings'])==int(frame.calibrated_valid.sum())
    assert [p['seq'] for p in result['swings'] if p['reference_training']]==list(range(300))


def test_uint32_sequence_wrap_preserves_phase_and_cycle_membership():
    frame,_=population();extended=frame.sequence_extended+2**32-20
    frame['sequence_extended']=extended;frame['seq']=extended%2**32;frame['phase15']=extended%15
    receipts=[]
    for i,row in enumerate(frame.to_dict('records')):
        receipts.append(dict(raw_hex=('CSW,'+','.join(str(int(row[k])) for k in CSW_FIELDS)+'\n').encode().hex(),
            epoch=1794132000+i*2,ts_ms=i*2000,byte_offset=i*300))
    result,_=response_statistics(frame,receipts,'synthetic')
    assert result['unmatched']==0
    assert len({c['run'] for c in result['cycles']})==1
    assert any(c['first_seq']>c['last_seq'] for c in result['cycles'])


@pytest.mark.parametrize('break_kind',['missing','invalid','edge','reset','clock','drop','duplicate_receipt'])
def test_cycle_membership_and_reference_never_cross_breaks(break_kind):
    frame,receipts=population();cut=457
    if break_kind=='missing':frame=frame.drop(cut)
    elif break_kind=='invalid':frame.loc[cut,'calibrated_valid']=False
    elif break_kind=='edge':frame.loc[cut,'edge0_tcb0']+=1  # Also invalidates receipt identity.
    elif break_kind=='reset':frame.loc[cut:,'epoch']=1
    elif break_kind=='clock':
        for r in receipts[cut:]:r['epoch']+=3600
    elif break_kind=='drop':
        frame.loc[cut:,'drop_ir']=1
        for i,row in enumerate(frame.to_dict('records')):
            receipts[i]['raw_hex']=('CSW,'+','.join(str(int(row[k])) for k in CSW_FIELDS)+'\n').encode().hex()
    else:receipts.append(dict(receipts[cut]))
    result,state=response_statistics(frame,receipts,'synthetic')
    assert not any(c['first_seq']<cut<=c['last_seq'] for c in result['cycles'])
    assert len({c['run'] for c in result['cycles']})>=2
    assert len(state['runs'])>=2
    for r in state['runs']:
        if r.get('training_source_identities'):
            sequences=[p[0] for p in r['training_source_identities']]
            assert not min(sequences)<cut<=max(sequences)


def test_unmatched_or_ambiguous_receipts_are_not_fabricated():
    frame,receipts=population();receipts=receipts[10:];receipts.append(dict(receipts[10]))
    result,_=response_statistics(frame,receipts,'synthetic')
    assert result['unmatched']==11
    assert result['excluded']==11
    assert all(p['seq']>=10 and p['seq']!=20 for p in result['swings'])


@pytest.mark.parametrize('cut',[150,457])
def test_new_interior_exclusion_cannot_reuse_an_earlier_reference(cut):
    frame,receipts=population();_,state=response_statistics(frame,receipts,'synthetic')
    frame.loc[cut,'calibrated_valid']=False
    result,_=response_statistics(frame,receipts,'synthetic',state)
    late=[r for r in result['references'] if r['training_end_sequence']>cut]
    assert late and late[0]['training_start_sequence']>cut


def test_raw_tail_is_bounded_and_does_not_read_uncommitted_or_partial_bytes(tmp_path,monkeypatch):
    directory=tmp_path/'session/segment-000000';directory.mkdir(parents=True)
    raw=b''.join((json.dumps(dict(epoch=i))+'\n').encode() for i in range(20))
    path=directory/'RAW.jsonl';path.write_bytes(raw+b'{partial')
    monkeypatch.setattr('pendulum_pi.response.RAW_BYTES',100)
    rows=receipt_tail(tmp_path,'session/segment-000000',len(raw))
    assert 0<len(rows)<20 and rows[-1]['epoch']==19
    assert rows[0]['byte_offset']>0
    with pytest.raises(ValueError):receipt_tail(tmp_path,'session/segment-000000',len(raw)+100)


def test_reference_waits_for_committed_post_training_support():
    frame,receipts=population()
    result,state=response_statistics(frame.iloc[:450],receipts[:450],'support',freeze_before_receipt=receipts[250]['epoch'])
    assert not result['references'] and not result['swings']
    assert len(result['cycles'])==30
    ready,state=response_statistics(frame.iloc[:450],receipts[:450],'support',state,freeze_before_receipt=receipts[400]['epoch'])
    assert len(ready['references'])==1 and len(ready['swings'])==450
