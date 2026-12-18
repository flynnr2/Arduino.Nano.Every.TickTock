"""UTC association and host receipt timing, using synthetic records only."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.dual_pps.utc import analyze_utc_receipts as analyze

def frame(seqs,seconds,lag_ms,mono_ms=None):
    epoch=pd.Timestamp('2020-01-01T00:00:00Z')
    stamps=[epoch+pd.Timedelta(seconds=t) for t in seconds]
    receipts=[t+pd.Timedelta(milliseconds=l) for t,l in zip(stamps,lag_ms)]
    return pd.DataFrame(dict(seq=seqs,pps_utc=[t.isoformat() for t in stamps],
        pps_utc_source=['nmea_rmc']*len(seqs),receipt_utc=[t.isoformat() for t in receipts],
        receipt_mono_ms=mono_ms if mono_ms is not None else [(t-seconds[0])*1000+l for t,l in zip(seconds,lag_ms)]))

def test_integer_second_cadence_and_exact_receipt_lag():
    f=frame([10,11,12,13],[0,1,2,3],[10,20,30,40])
    r=analyze(f,after_seq=11)
    assert r['summary']['cadence']['consistent_label_pairs']==3
    assert r['summary']['cadence']['label_minus_sequence_seconds']['maximum']==0
    assert np.isclose(r['summary']['full']['apparent_lag_ms']['mean'],25)
    assert np.isclose(r['summary']['full']['apparent_lag_ms']['sd'],np.std([10,20,30,40],ddof=1))
    assert r['summary']['new']['rows']==2
    assert r['summary']['new']['apparent_lag_ms']['median']==35

def test_count_estimates_are_excluded_from_utc_audit():
    f=frame([1,2,3,4],[0,30,2,3],[10,10000,30,20000])
    f.loc[[1,3],'pps_utc_source']='pps_count'
    r=analyze(f)
    assert r['summary']['coverage']['estimated_labels']==2
    assert r['summary']['coverage']['valid_labels']==2
    assert r['summary']['coverage']['malformed_nonblank_labels']==0
    assert r['summary']['cadence']['consistent_label_pairs']==1
    assert r['summary']['cadence']['mismatched_label_pairs']==0
    assert r['summary']['full']['apparent_lag_ms']['mean']==20
    assert r['tables']['rows'].loc[[1,3],'pps_utc'].isna().all()
    selected=analyze(f,analysis_start_utc='2020-01-01T00:00:01Z')['summary']
    assert selected['selection']['included_rows']==1
    assert selected['source_coverage']['estimated_labels']==2

def test_sequence_wrap_and_missing_rows_are_not_bad_labels():
    f=frame([2**32-2,2**32-1,0,2],[0,1,2,4],[100]*4)
    r=analyze(f)['summary']
    assert r['cadence']['sequence_wrap_pairs']==1
    assert r['cadence']['sequence_gap_pairs']==1 and r['cadence']['missing_sequence_values']==1
    assert r['cadence']['consistent_label_pairs']==3 and r['cadence']['mismatched_label_pairs']==0

def test_one_second_label_slip_is_detected():
    f=frame([1,2,3,4],[0,1,3,4],[100]*4,mono_ms=[100,1100,2100,3100])
    r=analyze(f)['summary']
    assert r['cadence']['mismatched_label_pairs']==1
    assert r['cadence']['label_minus_sequence_seconds']['maximum']==1

def test_blank_bad_and_naive_timestamps_are_not_labels():
    f=frame([1,2,3,4,5],[0,1,2,3,4],[100]*5)
    f.loc[1,'pps_utc']=''
    f.loc[2,'pps_utc']='garbage'
    f.loc[3,'pps_utc']='2020-01-01T00:00:03'
    r=analyze(f)['summary']
    assert r['coverage']['valid_labels']==2
    assert r['coverage']['blank_labels']==1
    assert r['coverage']['malformed_nonblank_labels']==2
    assert r['cadence']['consistent_label_pairs']==1

def test_clock_step_and_external_regime_boundary():
    f=frame([1,2,3,4,5],[0,1,2,3,4],[-900,-900,100,100,100],[100,1100,2100,3100,4100])
    r=analyze(f,clock_boundaries=[dict(utc='2020-01-01T00:00:03.5Z',label='Declared slew service')])
    assert r['summary']['clock_steps']['count']==1
    assert len(r['summary']['regimes'])==3
    assert r['tables']['clock_steps']['wall_minus_monotonic_delta_ms'].iloc[0]==1000
    assert r['summary']['regimes'][0]['apparent_lag_ms']['median']==-900
    assert r['summary']['regimes'][1]['apparent_lag_ms']['median']==100
    assert r['summary']['regimes'][2]['rows']==1

def test_fractional_labels_and_duplicate_delivery():
    f=frame([1,2,3],[0,1,2],[100,100,-900],mono_ms=[100,1100,1100])
    f.loc[0,'pps_utc']='2020-01-01T00:00:00.5Z'
    r=analyze(f)['summary']
    assert r['coverage']['fractional_second_labels']==1
    assert r['full']['zero_mono_interarrival_pairs']==1
    assert r['full']['zero_wall_interarrival_pairs']==1

def test_mono_reset_not_falsely_called_wall_clock_step():
    f=frame([1,2,3],[0,1,2],[100]*3,mono_ms=[1100,2100,100])
    r=analyze(f)['summary']
    assert r['clock_steps']['count']==0 and r['clock_steps']['monotonic_resets']==1

def test_empty_data_and_missing_optional_fields():
    f=pd.DataFrame(columns=['seq'])
    r=analyze(f)['summary']
    assert r['coverage']['rows']==0 and r['full']['apparent_lag_ms']['n']==0
    assert r['cadence']['label_pairs']==0


@pytest.mark.parametrize('setting', ['recent_seconds', 'step_threshold_ms'])
@pytest.mark.parametrize('value', [0, -1, float('nan'), float('inf'), True, '100'])
def test_invalid_settings_fail_clearly(setting, value):
    with pytest.raises(ValueError,match='finite and positive'):
        analyze(pd.DataFrame(),**{setting:value})


def test_committed_prefix_excludes_complete_misleading_later_rows(tmp_path):
    f=frame([1,2,3],[0,1,20],[100]*3)
    path=tmp_path/'PCPS.CSV'
    original=f.to_csv(index=False).encode()
    prefix=f.iloc[:2].to_csv(index=False).encode()
    path.write_bytes(original)
    r=analyze(path,byte_limit=len(prefix))
    assert r['summary']['coverage']['rows']==2
    assert r['summary']['cadence']['mismatched_label_pairs']==0
    assert r['summary']['inventory']['source_bytes']==len(original)
    assert r['summary']['inventory']['selected_bytes']==len(prefix)
    assert r['summary']['inventory']['bytes_after_committed']==len(original)-len(prefix)


def test_partial_final_csv_row_preserved_but_not_calculated(tmp_path):
    f=frame([1,2],[0,1],[10,20])
    good=f.to_csv(index=False).encode()
    path=tmp_path/'PCPS.CSV';path.write_bytes(good+b'3,2020-01')
    r=analyze(path)
    assert r['summary']['coverage']['rows']==2
    assert r['summary']['inventory']['trailing_partial_bytes']==len(b'3,2020-01')
    assert r['summary']['full']['apparent_lag_ms']['mean']==15


def test_new_intervals_include_baseline_left_endpoint_and_recent_is_strict():
    f=frame([10,11,12,13],[0,1,2,3],[10,20,40,70])
    r=analyze(f,after_seq=11,recent_seconds=2)['summary']
    assert r['new']['rows']==2
    assert r['new']['wall_interarrival_ms']['n']==2
    assert r['new']['wall_interarrival_ms']['mean']==1025
    assert r['recent']['rows']==2
    assert r['recent']['first_pps_utc']=='2020-01-01T00:00:02Z'


def test_all_missing_labels_keep_receipt_timing_without_inventing_utc():
    f=frame([1,2,3],[0,1,2],[100]*3).drop(columns=['pps_utc','pps_utc_source'])
    f.loc[1,'receipt_utc']='2020-01-01T00:00:01'
    r=analyze(f)['summary']
    assert r['coverage']['blank_labels']==3
    assert r['coverage']['valid_labels']==0
    assert r['coverage']['malformed_nonblank_receipts']==1
    assert r['full']['apparent_lag_ms']['n']==0
    assert r['recent']['rows']==0


def test_missing_monotonic_receipts_still_measure_wall_lag():
    f=frame([1,2,3],[0,1,2],[10,20,30]).drop(columns='receipt_mono_ms')
    r=analyze(f)['summary']
    assert r['coverage']['valid_labels']==3
    assert r['coverage']['invalid_monotonic_receipts']==3
    assert r['full']['apparent_lag_ms']['mean']==20
    assert r['full']['wall_interarrival_ms']['n']==2
    assert r['full']['mono_interarrival_ms']['n']==0
    assert r['clock_steps']['count']==0


def test_numeric_sequences_with_blank_labels_and_missing_receipts():
    f=pd.DataFrame({'seq':[1,2],'pps_utc':['','']})
    r=analyze(f)['summary']
    assert r['coverage']['blank_labels']==2
    assert r['coverage']['invalid_monotonic_receipts']==2
    assert r['full']['apparent_lag_ms']['n']==0
    assert r['clock_steps']['count']==0


@pytest.mark.parametrize('value',[-1,2**32,1.5,True])
def test_invalid_baseline_sequences(value):
    with pytest.raises(ValueError,match='uint32'):
        analyze(pd.DataFrame(),after_seq=value)


def test_reset_and_duplicate_sequences_break_label_reference_epochs():
    f=frame([100,101,101,1,2],[0,1,100,200,201],[100]*5)
    r=analyze(f)['summary']
    assert r['cadence']['duplicate_sequence_pairs']==1
    assert r['cadence']['backwards_or_reset_sequence_pairs']==1
    assert r['cadence']['label_pairs']==2
    assert r['cadence']['mismatched_label_pairs']==0


@pytest.mark.parametrize('limit',[-1,1.5,True,100000])
def test_invalid_committed_limits(tmp_path,limit):
    path=tmp_path/'PCPS.CSV';path.write_text('seq\n1\n')
    with pytest.raises(ValueError):
        analyze(path,byte_limit=limit)


def test_structurally_malformed_csv_is_rejected(tmp_path):
    path=tmp_path/'PCPS.CSV';path.write_text('seq,pps_utc\n1,,extra\n')
    with pytest.raises(ValueError,match='field count'):
        analyze(path)


def test_analysis_start_keeps_source_rows_but_excludes_bad_clock_and_boundary_interval():
    f=frame([10,11,12,13,14],[0,1,2,3,4],[-900,-900,100,100,100],
            mono_ms=[100,1100,2100,3100,4100])
    original=f.copy(deep=True)
    result=analyze(f,analysis_start_utc='2020-01-01T00:00:02Z')
    summary,tables=result['summary'],result['tables']
    pd.testing.assert_frame_equal(f,original)
    assert summary['selection']['source_rows']==5
    assert summary['selection']['included_rows']==3
    assert summary['selection']['excluded_rows']==2
    assert summary['selection']['first_included_seq']==12
    assert summary['coverage']['rows']==3
    assert summary['source_coverage']['rows']==5
    assert summary['full']['apparent_lag_ms']['mean']==100
    assert summary['full']['wall_interarrival_ms']['n']==2
    assert summary['clock_steps']['count']==0
    assert summary['cadence']['consistent_label_pairs']==2
    assert tables['rows']['analysis_included'].tolist()==[False,False,True,True,True]
    assert tables['rows']['interval_analysis_included'].tolist()==[False,False,False,True,True]
    assert tables['rows']['host_clock_step'].tolist()==[False,False,True,False,False]
    assert len(tables['rows'])==5 and len(tables['intervals'])==2
    assert tables['clock_steps'].empty
    assert len(summary['regimes'])==1 and summary['regimes'][0]['first_seq']==12


def test_excluded_label_slip_does_not_poison_selected_cadence_anchor():
    f=frame([1,2,3,4,5],[0,2,3,4,5],[100]*5)
    result=analyze(f,analysis_start_utc='2020-01-01T00:00:03Z')
    summary=result['summary']
    assert summary['cadence']['label_pairs']==2
    assert summary['cadence']['mismatched_label_pairs']==0
    assert summary['cadence']['label_minus_sequence_seconds']['maximum']==0
    assert summary['cadence']['label_minus_sequence_seconds']['minimum']==0
    assert result['tables']['labeled_cadence']['previous_seq'].tolist()==[3,4]


def test_boundary_crossing_interval_is_excluded_even_without_detected_clock_step():
    f=frame([1,2,3],[0,1,2],[10,20,40])
    result=analyze(f,analysis_start_utc='2020-01-01T00:00:01Z')
    assert result['summary']['clock_steps']['count']==0
    assert result['summary']['full']['wall_interarrival_ms']['n']==1
    assert result['summary']['full']['wall_interarrival_ms']['mean']==1020
    assert result['tables']['intervals']['seq'].tolist()==[3]


def test_analysis_cutoff_new_and_recent_populations_intersect_selected_period():
    f=frame([10,11,12,13,14],[0,1,2,3,4],[100]*5)
    r=analyze(f,after_seq=10,recent_seconds=2,analysis_start_utc='2020-01-01T00:00:02Z')['summary']
    assert r['new']['rows']==3 and r['new']['wall_interarrival_ms']['n']==2
    assert r['recent']['rows']==2 and r['recent']['wall_interarrival_ms']['n']==2
    r=analyze(f,after_seq=13,analysis_start_utc='2020-01-01T00:00:02Z')['summary']
    assert r['new']['rows']==1 and r['new']['wall_interarrival_ms']['n']==1


def test_start_after_last_label_has_empty_analysis_and_preserved_original_rows():
    f=frame([1,2],[0,1],[100]*2)
    result=analyze(f,analysis_start_utc='2020-01-02T00:00:00Z')
    summary=result['summary']
    assert summary['selection']['excluded_rows']==2
    assert summary['selection']['first_included_pps_utc'] is None
    assert summary['coverage']['rows']==summary['cadence']['label_pairs']==0
    assert summary['full']['apparent_lag_ms']['n']==0
    assert summary['recent']['rows']==0
    assert summary['regimes']==[]
    assert len(result['tables']['rows'])==2
    for key in ['intervals','labeled_cadence','clock_steps','regimes','minute_lag']:
        assert result['tables'][key].empty


def test_cutoff_uses_gnss_timezone_and_excludes_unplaceable_labels():
    f=frame([1,2,3,4],[0,1,2,3],[100]*4)
    f.loc[1,'pps_utc']=''
    result=analyze(f,analysis_start_utc='2020-01-01T01:00:02+01:00')
    selection=result['summary']['selection']
    assert selection['analysis_start_utc']=='2020-01-01T00:00:02Z'
    assert selection['excluded_rows']==2 and selection['excluded_unknown_utc_rows']==1
    assert result['tables']['rows']['analysis_included'].tolist()==[False,False,True,True]


@pytest.mark.parametrize('start',['2020-01-01T00:00:00','garbage','NaT',123,True])
def test_invalid_analysis_start_requires_explicit_timezone(start):
    with pytest.raises(ValueError,match='analysis_start_utc'):
        analyze(pd.DataFrame(),analysis_start_utc=start)
