"""Shared diagnostics retain timing choice, source ownership and local boundaries."""
import numpy as np
import pandas as pd
import json
import pytest

from pendulum_analysis.review.diagnostic_products import DiagnosticStore, diagnostic_part, scoped_products


def sample():
    n=30
    f=pd.DataFrame(dict(epoch=0,source_row=np.arange(n)+2,seq=np.arange(n),sequence_extended=np.arange(n),
        phase15=np.arange(n)%15,impulse_aligned=True,calibrated_valid=True,boundary=False,
        tick_phase30=2*(np.arange(n)%15)+1,tock_phase30=2*(np.arange(n)%15),
        tick_half_pps_s=1.1,tock_half_pps_s=.9,exit_tick_half_pps_s=1.11,exit_tock_half_pps_s=.89,
        tick_source_row=np.arange(n)+3,tock_source_row=np.arange(n)+2,
        tick_blocked_pps_s=.02,tock_blocked_pps_s=.03,full_pps_s=2.,full_s=2.,
        elapsed_cycles=np.arange(n)*32_000_000,receipt_utc=1000+np.arange(n)*2))
    return dict(id='part-0007',frame=f,settings=dict(timing_reference='midpoint'),summary={})


def test_aligned_copy_swaps_every_side_field_and_keeps_original_owners():
    part=sample();original=part['frame'].copy(deep=True)
    result=diagnostic_part(part)['frame']
    assert result.tick_phase30.mod(2).eq(0).all()
    assert result.tock_phase30.mod(2).eq(1).all()
    np.testing.assert_array_equal(result.tick_source_row,original.tock_source_row)
    np.testing.assert_array_equal(result.tock_source_row,original.tick_source_row)
    np.testing.assert_array_equal(result.exit_tick_half_pps_s,original.exit_tock_half_pps_s)
    np.testing.assert_array_equal(result.tick_half_pps_s+result.tock_half_pps_s,original.full_pps_s)
    pd.testing.assert_frame_equal(part['frame'],original)


def test_unanchored_captures_keep_recorded_sides_and_do_not_gain_alignment():
    part=sample();part['frame']['impulse_aligned']=False
    result=diagnostic_part(part)
    np.testing.assert_array_equal(result['frame'].tick_source_row,part['frame'].tick_source_row)
    assert result['summary']['swings']['impulse_alignment']['epochs'][0]['status']=='fallback'


def test_calibration_domain_or_boundary_splits_local_math_without_changing_capture_epoch():
    part=sample();part['frame']['calibration_counter_segment']=np.r_[np.zeros(15),np.ones(15)]
    part['frame'].loc[25,'boundary']=True
    result=diagnostic_part(part)['frame']
    assert result.capture_epoch.eq(0).all()
    assert result.epoch.nunique()==3
    assert result.loc[14,'analysis_epoch']!=result.loc[15,'analysis_epoch']
    assert result.loc[24,'analysis_epoch']!=result.loc[25,'analysis_epoch']


def test_local_calculation_cache_is_per_recording_and_timing_not_selection(monkeypatch):
    from pendulum_analysis.review import diagnostic_products as module
    calls=[]
    def collect(parts):
        calls.append(parts[0]['id'])
        return {'spots':pd.DataFrame(dict(report_id=[parts[0]['id']],eligible=[True]))}
    monkeypatch.setattr(module,'_collect',collect)
    store=DiagnosticStore();a=sample();b=dict(sample(),id='part-0008')
    store.products([a,b]);store.products([b]);store.products([a])
    assert calls==['part-0007','part-0008']
    changed=dict(a,settings=dict(a['settings'],timing_reference='exit'))
    store.products([changed]);assert len(calls)==3


def test_scoping_preserves_original_ids_and_has_no_unselected_observations():
    products={'spots':pd.DataFrame(dict(report_id=['part-0007','part-0008'],source_row=[5,9]))}
    result=scoped_products(products,['part-0008'])
    assert result['spots'].to_dict('records')==[dict(report_id='part-0008',source_row=9)]


def test_dedicated_clock_inventory_requires_a_complete_witness_for_each_source(tmp_path):
    folder=tmp_path/'pps_analysis';folder.mkdir()
    (folder/'summary.json').write_text(json.dumps(dict(complete=True,reports=[dict(path='part-0007')],
                                                    provenance=dict(independent_reports=[]))))
    with pytest.raises(ValueError, match='inventory is incomplete'):
        DiagnosticStore().with_clocks(tmp_path,[sample()])
    part=folder/'part-0007';part.mkdir();(part/'summary.json').write_text('{}')
    (folder/'summary.json').write_text(json.dumps(dict(complete=True,reports=[dict(path='part-0007')],
                                                    provenance=dict(independent_reports=[{}]))))
    with pytest.raises(ValueError, match='lacks pooled verification'):
        DiagnosticStore().with_clocks(tmp_path,[sample()])


def test_borrowed_owner_crossings_are_explicit_without_changing_values_or_source():
    """An odd pair before a real source boundary needs its own exclusion."""
    for domain in ('calibration_counter_segment', 'boundary'):
        part=sample()
        if domain=='boundary':
            part['frame'].loc[15,'boundary']=True
        else:
            part['frame'][domain]=np.r_[np.zeros(15),np.ones(15)]
        before=part['frame'].copy(deep=True)
        result=diagnostic_part(part)['frame']
        assert not result.loc[14,'calibrated_valid']
        assert result.loc[15,'calibrated_valid']
        assert result.loc[14,'diagnostic_exclusion_reason']
        assert result.loc[15,'diagnostic_exclusion_reason']==''
        np.testing.assert_allclose(result.full_pps_s,before.full_pps_s)
        np.testing.assert_allclose(result.tick_half_pps_s+result.tock_half_pps_s,before.full_pps_s)
        assert result.loc[14,'analysis_epoch']!=result.loc[15,'analysis_epoch']
        pd.testing.assert_frame_equal(part['frame'],before)


def test_original_acquisition_domain_is_used_and_epoch_only_is_not_an_owner_exclusion():
    part=sample()
    part['frame']['calibration_counter_segment']=0
    part['source_frame']=part['frame'].copy()
    part['source_frame'].loc[15:,'calibration_counter_segment']=1
    assert not diagnostic_part(part)['frame'].loc[14,'calibrated_valid']
    part=sample()
    part['frame'].loc[15:,'epoch']=1
    result=diagnostic_part(part)['frame']
    assert result.calibrated_valid.all()
    assert result.diagnostic_exclusion_reason.eq('').all()
    assert result.epoch.nunique()==2


def test_alignment_state_change_separates_source_and_mechanical_labels():
    part=sample();part['frame'].loc[15:,'impulse_aligned']=False
    result=diagnostic_part(part)
    frame=result['frame']
    assert frame.epoch.nunique()==2
    assert frame.loc[:14,'tick_phase30'].mod(2).eq(0).all()
    assert frame.loc[15:,'tick_phase30'].mod(2).eq(1).all()
    assert [e['status'] for e in result['summary']['swings']['impulse_alignment']['epochs']]==['aligned','fallback']


def test_exit_products_do_not_accept_cycle_with_borrowed_cross_domain_half():
    from test_pooled_swing import part
    from pendulum_analysis.pooled_swing import _collect
    original=part('odd',n=60,odd=True)
    original['frame']['calibration_counter_segment']=(original['frame'].index>=15).astype(int)
    original['frame'].loc[59,'calibrated_valid']=False
    prepared=diagnostic_part(original)
    pairs=_collect([prepared])['motion_pairs']
    assert not pairs.source_row.eq(16).any()
    assert pairs.groupby(['analysis_epoch','cycle']).size().eq(15).all()
    assert pairs.cycle.nunique()==2
    assert original['frame'].loc[14,'calibrated_valid']



def test_verified_rotation_and_receipt_basis_change_preserve_cycles_and_rolling():
    """File names/host receipt labels do not break the proven Nano chain."""
    from test_pooled_swing import part
    from pendulum_analysis.pooled_swing import _collect
    original=part('rotation',n=600,odd=True)
    frame=original['frame']
    frame['source_segment']=(frame.index>=307).astype(int)+1
    frame['utc_basis']=np.where(frame.index<200,'inferred receipt UTC','recorded receipt UTC')
    frame['calibration_counter_segment']=0
    frame.loc[599,'calibrated_valid']=False  # Original unsupported borrowed end.
    before=frame.copy(deep=True)
    prepared=diagnostic_part(original)
    selected=prepared['frame']
    assert selected.epoch.nunique()==1
    assert selected.loc[[199,306],'calibrated_valid'].all()
    assert selected.diagnostic_exclusion_reason.eq('').all()
    pd.testing.assert_series_equal(selected.calibrated_valid,frame.calibrated_valid)
    products=_collect([prepared])
    pairs=products['motion_pairs']
    assert pairs.cycle.nunique()==39
    assert pairs.loc[pairs.cycle.eq(20),'source_row'].tolist()==list(range(302,317))
    assert pairs.pair_run_key.nunique()==1
    dense=products['rolling'].loc[products['rolling'].sampling.eq('dense')]
    assert len(dense)==585
    assert dense.valid_run_key.nunique()==1
    assert dense.loc[dense.end_seq.eq(320),'points_in_range_window'].iloc[0]>=60
    assert dense.loc[dense.end_seq.eq(320),'range_available'].iloc[0]
    pd.testing.assert_frame_equal(original['frame'],before)
