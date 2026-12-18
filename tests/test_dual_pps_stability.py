"""Synthetic counter lattices and ordered stability; no recorded evidence."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.dual_pps.stability import analyze_stability


def intervals(counts, first_seq=100):
    n = len(counts)
    utc = pd.date_range('2033-01-01T00:00:01Z',periods=n,freq='s')
    return pd.DataFrame(dict(qualified=True,interval_ticks=counts,
        start_seq=(first_seq+np.arange(n))%(2**32),end_seq=(first_seq+np.arange(n)+1)%(2**32),
        sequence_step=1,elapsed_midpoint_seconds=np.arange(n)+.5,end_pps_utc=[t.isoformat() for t in utc]))


def analyze(frame, **kwargs):
    return analyze_stability(frame,pd.DataFrame(),{},100.,**kwargs)


def population(result,name='full'):
    return result['summary']['count_mix'][name]


def metric(result,tau,name='full'):
    return next(row for row in result['summary']['longer_stability']
                if row['population']==name and row['tau_seconds']==tau)


def test_binary_count_mix_is_the_minimum_integer_variance_at_its_mean():
    result = analyze(intervals([100,100,101,100,101]))
    row = population(result)
    assert row['upper_fraction']==.4
    assert row['mean_error_hz']==pytest.approx(.4)
    assert row['sample_sd_hz']==pytest.approx(np.sqrt(.3))
    assert row['minimum_integer_sd_hz']==pytest.approx(np.sqrt(.3))
    assert row['excess_variance_hz2']==pytest.approx(0,abs=1e-15)
    assert row['adjacent_counts_only']
    histogram = result['tables']['count_histogram']
    assert histogram['n'].tolist()==[3,2]
    assert histogram.percent.tolist()==[60.,40.]
    json.dumps(result['summary'],allow_nan=False)


def test_fractional_nominal_frequency_does_not_move_the_raw_integer_lattice():
    result = analyze_stability(intervals([100,100,101,100,101]),pd.DataFrame(),{},100.5)
    row = population(result)
    assert row['lower_count']==100 and row['upper_count']==101
    assert row['mean_error_hz']==pytest.approx(-.1)
    assert row['minimum_integer_sd_hz']==pytest.approx(np.sqrt(.3))


def test_nonadjacent_counts_have_excess_variance_but_no_intrinsic_noise_claim():
    result = analyze(intervals([99,100,101]))
    row = population(result)
    assert row['sample_sd_hz']==1 and row['minimum_integer_sd_hz']==0
    assert row['excess_variance_hz2']==1 and not row['adjacent_counts_only']
    assert any('not an intrinsic TCXO noise estimate' in text for text in result['summary']['limitations'])


def test_order_changes_allan_deviation_without_changing_the_histogram():
    alternating = analyze(intervals([100,101]*100))
    grouped = analyze(intervals([100]*100+[101]*100))
    assert population(alternating)==population(grouped)
    assert metric(alternating,1)['allan_deviation_hz'] > metric(grouped,1)['allan_deviation_hz']
    assert metric(alternating,100)['allan_deviation_hz']==0
    assert metric(grouped,100)['allan_deviation_hz']>0


def test_unqualified_interval_splits_allan_windows_and_complete_gates():
    frame = intervals([100]*150)
    frame.loc[75,'qualified']=False
    result = analyze(frame)
    assert result['summary']['populations']['full']['continuity_segments']==2
    assert metric(result,60)['overlapping_pairs']==0
    assert metric(result,60)['gate_count']==2
    assert metric(result,60)['gate_sd_hz']==0


def test_missing_source_row_is_not_stitched_even_when_qualification_is_true():
    frame = intervals([100]*150).drop(index=75)
    result = analyze(frame)
    assert result['summary']['populations']['full']['continuity_segments']==2
    assert metric(result,60)['overlapping_pairs']==0


def test_wrap_aware_cutoff_and_short_preceding_comparison_are_explicit():
    frame = intervals([100,101]*4,first_seq=2**32-3)
    result = analyze(frame,after_seq=2**32-1)
    coverage = result['summary']['populations']
    assert coverage['new']['n']==6 and coverage['previous_full']['n']==2
    assert coverage['previous_equal_length']['n']==2
    assert coverage['previous_equal_length']['requested_intervals']==6
    assert not coverage['previous_equal_length']['comparison_complete']


def test_equal_qualified_seconds_discloses_longer_elapsed_span_across_gaps():
    frame = intervals([100]*30)
    frame.loc[10,'qualified']=False
    result = analyze(frame,after_seq=120)
    comparison=result['summary']['populations']['previous_equal_length']
    assert comparison['n']==10 and comparison['comparison_complete']
    # The last ten qualified baseline seconds span the excluded source second.
    assert comparison['elapsed_span_seconds']==11
    assert comparison['continuity_segments']==2
    assert not comparison['matches_new_elapsed_span']


def test_single_and_empty_populations_do_not_invent_scatter_or_stability():
    one = analyze(intervals([100]))
    assert population(one)['sample_sd_hz'] is None
    assert population(one)['minimum_integer_sd_hz'] is None
    assert metric(one,1)['allan_deviation_hz'] is None
    empty = analyze(intervals([]))
    assert not empty['summary']['available'] and population(empty)['n']==0
    missing = analyze(pd.DataFrame())
    assert not missing['summary']['available'] and missing['tables']=={}


def event_data(direction=-1):
    frame=intervals(np.full(7200,100))
    t=np.arange(120)*60+30.
    x=np.zeros(120);x[55:60]=direction*.1
    gates=pd.DataFrame(dict(gate_seconds=60,run=0,elapsed_midpoint_seconds=t,
                            direct_error_hz=x,ir_error_hz=x))
    return frame,gates


@pytest.mark.parametrize('direction',[-1,1])
def test_local_excursion_flags_both_directions_with_derived_utc_bounds(direction):
    frame,gates=event_data(direction)
    result=analyze_stability(frame,gates,{},100.,after_seq=3550)
    events=result['summary']['excursions']
    assert len(events)==1
    event=events[0]
    assert event['direction']==('lower' if direction<0 else 'higher')
    assert event['flagged_minute_bins']==5 and event['departure_hz']==direction*.1
    assert event['start_utc']=='2033-01-01T00:55:00Z'
    assert event['end_utc']=='2033-01-01T01:00:00Z'
    assert event['sensitivity_start_utc']=='2033-01-01T00:50:00Z'
    assert event['sensitivity_end_utc']=='2033-01-01T01:05:00Z'
    assert event['overlaps_new']
    assert result['summary']['excursion_detection']['unavailable_edge_bins']==40


def test_diagnostic_exclusion_does_not_join_phases_across_the_omitted_period():
    frame,gates=event_data()
    # A rate step inside the excluded bracket cannot enter a difference whose
    # two retained segments are on opposite sides of that bracket.
    frame.loc[3300:3599,'interval_ticks']=101
    result=analyze_stability(frame,gates,{},100.)
    row=next(r for r in result['summary']['excursion_sensitivity'] if r['tau_seconds']==100)
    assert row['whole_allan_deviation_hz']>0
    assert row['diagnostic_allan_deviation_hz']==0
    assert row['excluded_intervals']==902
    assert row['retained_intervals']==6298
    assert row['diagnostic_terms']==5900
    assert metric(result,100)['allan_deviation_hz']==row['whole_allan_deviation_hz']


def test_sensitivity_padding_does_not_relabel_an_earlier_event_as_new():
    frame,gates=event_data()
    # The event ends at elapsed3600; cutoff elapsed3700 leaves it earlier,
    # while its padded sensitivity bracket continues through elapsed3900.
    result=analyze_stability(frame,gates,{},100.,after_seq=3800)
    event=result['summary']['excursions'][0]
    assert not event['overlaps_new']
    assert event['sensitivity_overlaps_new']


def test_short_gate_record_cannot_establish_absence_of_excursions():
    frame,gates=event_data()
    result=analyze_stability(frame,gates.iloc[:30],{},100.)
    assert result['summary']['excursions']==[]
    detection=result['summary']['excursion_detection']
    assert not detection['available'] and detection['unavailable_edge_bins']==30


def test_missing_utc_keeps_elapsed_event_bounds_without_fabricating_dates():
    frame,gates=event_data()
    frame=frame.drop(columns='end_pps_utc')
    result=analyze_stability(frame,gates,{},100.)
    event=result['summary']['excursions'][0]
    assert event['start_utc'] is None and event['end_utc'] is None
    assert event['elapsed_start_seconds']==3300


@pytest.mark.parametrize('nominal',[0,-1,np.inf,np.nan,True])
def test_invalid_nominal_frequency_rejected(nominal):
    with pytest.raises(ValueError,match='nominal_hz'):
        analyze_stability(intervals([100]),pd.DataFrame(),{},nominal)


def test_unknown_or_ambiguous_baseline_cutoff_rejected():
    frame=intervals([100]*4)
    with pytest.raises(ValueError,match='uniquely'):
        analyze(frame,after_seq=99)
    frame.loc[3,'end_seq']=101
    with pytest.raises(ValueError,match='uniquely'):
        analyze(frame,after_seq=101)
