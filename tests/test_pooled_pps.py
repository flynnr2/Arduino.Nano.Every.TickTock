"""Synthetic pooled PPS populations and within-run stability witnesses."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_pps import _collect, pooled_allan, render


def part(identity='group-0001', offset=0., n=81, *, suite=False):
    f = pd.DataFrame(dict(source_row=np.arange(n)+2, seq=np.arange(n)+1,
        analysis_epoch=identity+':e0', local_epoch=0, source_session=identity,
        receipt_utc=1793540000.+np.arange(n), elapsed_cycles=np.arange(n)*16000000,
        row_valid=True, frequency_valid=np.arange(n)>0,
        frequency_offset_cycles=offset+np.arange(n)%2,
        diagnostic_adjusted_offset_cycles=offset+np.arange(n)%2-.25,
        offline_pps_adjusted_residual_cycles=np.where(np.arange(n)>10,np.arange(n)%2-.5,np.nan),
        cap16=np.arange(n)*256%65536, latency16=150+np.arange(n)%3,
        gps_status=2, holdover_age_ms=0, drop_pps=0))
    p=dict(id=identity,package='swing' if suite else 'pps',settings={'nominal_hz':16000000},
           summary={},folder=None,frame=f)
    if suite:
        p['clock_frame']=f.rename(columns={'frequency_offset_cycles':'offset_cycles',
            'diagnostic_adjusted_offset_cycles':'diagnostic_offset_cycles'}).drop(columns=['offline_pps_adjusted_residual_cycles'])
    return p


def test_allan_pools_actual_support_without_between_epoch_offset_step():
    parts=[part(offset=0),part('group-0002',offset=1000000)]
    f,_=_collect(parts)
    contributions, pooled=pooled_allan(f,'raw')
    first=pooled.loc[pooled.m.eq(1)].iloc[0]
    assert first.overlapping_pairs==2*79
    assert first.disjoint_pairs==2*40
    assert first.epochs==2
    assert first.runs==2
    assert first.adev_fractional==pytest.approx(np.sqrt(.5)/16000000)
    assert contributions.groupby('analysis_epoch').first().first_source_row.tolist()==[3,3]
    # Every tau is one physical second times an integer, independent of receipt gaps.
    assert (pooled.tau_s==pooled.m).all()


def test_allan_retains_invalid_holes_sequence_gaps_and_source_row_gaps():
    p=part(n=15)
    f=p['frame']
    f.loc[5,'frequency_valid']=False
    f.loc[9:,'seq']+=2
    f.loc[12:,'source_row']+=1
    combined,_=_collect([p])
    contributions,pooled=pooled_allan(combined,'raw')
    m1=contributions.loc[contributions.m.eq(1)]
    assert m1.samples.tolist()==[4,3,3,3]
    assert m1.overlapping_pairs.tolist()==[3,2,2,2]
    assert m1.first_source_row.tolist()==[3,8,11,15]
    assert pooled.iloc[0].overlapping_pairs==9
    assert pooled.iloc[0].disjoint_pairs==5
    assert pooled.iloc[0].status=='limited support'
    # No long tau is recovered by deleting invalid rows and compacting the rest.
    assert pooled.m.max()==2


def test_channel_missing_values_break_only_the_affected_allan_population():
    p=part(n=9)
    p['frame'].loc[4,'diagnostic_adjusted_offset_cycles']=np.nan
    f,_=_collect([p])
    _,raw=pooled_allan(f,'raw')
    normalized_runs,normalized=pooled_allan(f,'normalized')
    assert raw.iloc[0].overlapping_pairs==7
    assert normalized.iloc[0].overlapping_pairs==5
    assert normalized_runs.loc[normalized_runs.m.eq(1),'samples'].tolist()==[3,4]
    assert f.raw_frequency_cycles.iloc[4]==0


def test_allan_support_threshold_uses_all_independent_epochs():
    f,_=_collect([part(n=25),part('group-0002',n=25)])
    contributions,pooled=pooled_allan(f,'raw')
    assert contributions.loc[contributions.m.eq(1),'disjoint_pairs'].tolist()==[12,12]
    assert pooled.iloc[0].disjoint_pairs==24
    assert pooled.iloc[0].status=='available'


def test_render_spot_populations_are_distinct_and_source_identities_retained(tmp_path):
    p=part(n=24)
    p['frame'].loc[1,'frequency_valid']=False
    p['frame'].loc[2,'row_valid']=False
    p['frame'].loc[2,'frequency_valid']=False
    p['frame'].loc[1,'latency16']=65000
    result=render([p],tmp_path,{})
    assert result['summary']['spot_latency_records']==23
    assert result['summary']['eligible_frequency_intervals']==21
    intervals=pd.read_csv(tmp_path/'csv/combined_pps_intervals.csv.gz')
    assert intervals.source_row.tolist()==p['frame'].source_row.tolist()
    assert intervals.seq.tolist()==p['frame'].seq.tolist()
    assert intervals.receipt_utc.tolist()==p['frame'].receipt_utc.tolist()
    histogram=pd.read_csv(tmp_path/'csv/combined_pps_latency_histogram.csv')
    assert histogram.records.sum()==23
    assert histogram.loc[histogram.latency_cycles.eq(65000),'records'].iloc[0]==1
    bins=pd.read_csv(tmp_path/'csv/combined_pps_cap16_bins.csv')
    assert len(bins)==256 and bins.records.sum()==23
    assert bins.latency_records.sum()==23
    assert (tmp_path/'plots/combined_pps_allan.png').is_file()
    assert 'Previous-window residual' in result['html']
    assert 'report.html' not in result['html']
    # Markdown source tables must have vertically aligned separators.
    blocks=result['markdown'].split('\n\n')
    for block in blocks:
        lines=[line for line in block.splitlines() if line.startswith('|')]
        if lines:
            assert len({tuple(i for i,c in enumerate(line) if c=='|') for line in lines})==1


def test_suite_native_aliases_and_missing_channels_stay_unavailable(tmp_path):
    p=part(suite=True,n=12)
    p['clock_frame']=p['clock_frame'].drop(columns=['gps_status','holdover_age_ms','drop_pps'])
    f,notices=_collect([p])
    assert f.raw_eligible.sum()==11
    assert f.normalized_eligible.sum()==11
    assert not f.offline_residual_eligible.any()
    assert any('Previous-window residual' in n for n in notices)
    result=render([p],tmp_path,{})
    assert any('gps_status' in n for n in result['summary']['notices'])
    states=pd.read_csv(tmp_path/'csv/combined_pps_gps_states.csv')
    assert states.state.tolist()==['Unavailable/invalid']
    assert states.records.iloc[0]==12
    assert 'unavailable' in result['html'].lower()


def test_allan_uses_existing_boundaries_and_allows_valid_counter_wrap():
    p=part(n=8)
    p['frame']['seq']=[2**32-4,2**32-3,2**32-2,2**32-1,0,1,2,3]
    p['frame']['boundary']=[True,False,False,False,False,True,False,False]
    f,_=_collect([p])
    c,a=pooled_allan(f,'raw')
    assert c.loc[c.m.eq(1),'samples'].tolist()==[4,3]
    assert a.iloc[0].overlapping_pairs==5


def test_no_suite_pps_export_returns_notice_without_substitute_measurements(tmp_path):
    p=part(suite=True)
    del p['clock_frame']
    result=render([p],tmp_path,{})
    assert result['summary']['status']=='unavailable'
    assert 'PPS interval export unavailable' in result['html']


def test_diagnostic_display_keeps_receipt_gaps_and_missing_utc_separate(tmp_path):
    p=part(n=40)
    p['frame'].loc[10:,'receipt_utc']+=3600
    p['frame'].loc[20:24,'receipt_utc']=np.nan
    result=render([p],tmp_path,{})
    timeline=pd.read_csv(tmp_path/'csv/combined_pps_diagnostic_timeline.csv')
    normalized=timeline.loc[timeline.channel.eq('normalized')]
    assert normalized.display_run.nunique()==4
    assert set(normalized.time_basis)=={'receipt','elapsed'}
    assert normalized.samples.sum()==39
    assert (tmp_path/'plots/combined_pps_diagnostics_elapsed.png').is_file()
    # Display-only receipt breaks do not discard physically consecutive PPS windows.
    assert result['summary']['stability'][0]['overlapping_pairs']==38


def test_existing_local_swing_association_uses_spot_exposure(tmp_path):
    p=part(n=12)
    p['frame']['since_edge4_us']=100.
    p['frame'].loc[0,'latency16']=1000
    p['frame'].loc[5,'since_edge4_us']=np.nan
    result=render([p],tmp_path,{})
    coverage=pd.read_csv(tmp_path/'csv/combined_pps_swing_association_coverage.csv')
    assert coverage.associated_spot_captures.iloc[0]==11
    assert coverage.unmatched_spot_captures.iloc[0]==1
    bins=pd.read_csv(tmp_path/'csv/combined_pps_swing_association_bins.csv')
    assert bins.associated_valid_spot_captures.sum()==11
    assert bins.large_latency_captures.sum()==1  # First capture is frequency-ineligible.
    assert 'no streams are rematched' in result['html']


def test_health_transitions_do_not_disappear_at_frequency_exclusions(tmp_path):
    p=part(suite=True,n=12)
    f=p['clock_frame']
    f.loc[2:3,'gps_status']=3
    f.loc[2:4,'frequency_valid']=False
    f['phase_run']=(~f.frequency_valid).cumsum()
    f.loc[3:,'drop_pps']=1
    render([p],tmp_path,{})
    health=pd.read_csv(tmp_path/'csv/combined_pps_health.csv')
    assert health.lock_unlock_transitions.iloc[0]==2
    assert health.new_drop_counter_changes.iloc[0]==1


def test_capture_overview_raw_edge_populations_and_tail_exports(tmp_path):
    p=part(n=10)
    f=p['frame']
    # cap16 deliberately disagrees with raw edge phase on every row.
    f['cap16']=30000
    f['edge_tcb0']=[65535,65536,65537,1000,1001,65538,65539,65540,np.nan,2**32]
    f['latency16']=[150,150,65000,150,400,151,152,153,150,150]
    f.loc[5,'row_valid']=False
    f.loc[2:4,'frequency_valid']=False
    f.loc[3:,'analysis_epoch']='second:e0'
    f.loc[3:,'seq']+=20
    f.loc[6:,'source_row']+=5
    result=render([p],tmp_path,{})
    assert result['summary']['capture_overview_records']==7
    assert result['summary']['spot_latency_records']==9
    assert (tmp_path/'plots/combined_pps_capture_overview.png').is_file()
    intervals=pd.read_csv(tmp_path/'csv/combined_pps_intervals.csv.gz')
    assert intervals.raw_edge_wrap_phase_cycles.iloc[:3].tolist()==[-1,0,1]
    assert intervals.cap16.eq(30000).all()
    hist=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_histogram.csv')
    assert hist.near_wrap_records.sum()==5
    assert hist.away_from_wrap_records.sum()==2
    assert hist.loc[hist.latency_cycles.eq(65000),'near_wrap_records'].iloc[0]==1
    coords=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_coordinates.csv')
    assert coords.records.sum()==5
    tail=coords.loc[coords.latency16.eq(65000)].iloc[0]
    assert tail.raw_edge_wrap_phase_cycles==1
    assert tail.counter_sample_phase_cycles==65001
    assert not tail.within_plot_latency_limit
    exclusions=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_exclusions.csv')
    assert exclusions.analysis_epoch.tolist()==['group-0001:e0','second:e0']
    assert exclusions.overview_records.tolist()==[3,4]
    assert exclusions.invalid_spot_records.sum()==1
    assert exclusions.valid_spots_invalid_raw_edge.sum()==2
    assert exclusions.above_plot_latency_limit.sum()==2
    assert exclusions.near_wrap_above_plot_latency_limit.sum()==1
    assert exclusions.away_below_shoulder.sum()==1
    assert exclusions.away_above_shoulder.sum()==1
    by_epoch=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_epoch_histogram.csv')
    assert by_epoch.records.sum()==7
    assert 'not a firmware timing model' in result['html']


def test_suite_capture_overview_uses_optional_clock_frame_raw_edges(tmp_path):
    p=part(suite=True,n=4)
    p['clock_frame']['edge_tcb0']=[2**32-1,65536,1000,1001]
    p['clock_frame']['cap16']=[1000,1001,0,1]
    result=render([p],tmp_path,{})
    assert result['summary']['capture_overview_records']==4
    coords=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_coordinates.csv')
    assert coords.raw_edge_wrap_phase_cycles.tolist()==[-1,0]
    assert coords.records.sum()==2


def test_capture_overview_missing_raw_edges_is_explicit_without_changing_spots(tmp_path):
    result=render([part(n=4)],tmp_path,{})
    assert result['summary']['capture_overview_status']=='unavailable'
    assert result['summary']['spot_latency_records']==4
    assert result['summary']['spot_phase_records']==4
    assert 'Capture overview unavailable' in result['html']
    assert not (tmp_path/'plots/combined_pps_capture_overview.png').exists()
    hist=pd.read_csv(tmp_path/'csv/combined_pps_capture_overview_histogram.csv')
    assert hist.empty


def test_capture_coordinate_counts_combine_epochs_and_exclude_invalid_latency():
    from pendulum_analysis.pooled_pps import _capture_overview_tables
    a=part(n=4)
    b=part('group-0002',n=4)
    for p in [a,b]:
        p['frame']['edge_tcb0']=[2**32-1,65535,0,1]
        p['frame']['latency16']=[150,150,1.5,65536]
    frame,_=_collect([a,b])
    population,tables=_capture_overview_tables(frame)
    assert len(population)==4
    coords=tables['capture_overview_coordinates']
    assert len(coords)==1
    assert coords.iloc[0].records==4
    assert coords.iloc[0].raw_edge_wrap_phase_cycles==-1
    assert coords.iloc[0].counter_sample_phase_cycles==149
    assert tables['capture_overview_exclusions'].valid_spots_invalid_latency.tolist()==[2,2]
    assert tables['capture_overview_epoch_histogram'].records.tolist()==[2,2]
