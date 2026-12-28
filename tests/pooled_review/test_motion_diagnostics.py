"""Native optical evidence stays local before observation-weighted display."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.motion_diagnostics import (
    _phase_panel, _profile, motion_diagnostics, optical_complete_passages, split_coverage)
from pendulum_analysis.pooled_swing import _collect
from test_pooled_swing import part


def test_profiles_weight_individual_pairs_not_equal_record_means():
    rows = pd.DataFrame(dict(phase=[0]*5, pair_speed_mm_s=[1., 2., 3., 4., 100.],
                             report_id=['a']*4+['b']))
    summary = _profile(rows, ['pair_speed_mm_s']).iloc[0]
    assert summary['count'] == 5
    assert summary['mean'] == 22
    assert summary['median'] == 3
    assert summary.p05 == pytest.approx(1.2)
    assert summary.p95 == pytest.approx(80.8)
    assert summary['mean'] != (2.5+100)/2


def test_half_phase_direction_legend_keeps_metric_units_on_axis():
    from matplotlib import pyplot as plt
    rows = pd.DataFrame(dict(phase=np.repeat(np.arange(30), 3),
                             velocity_mm_s=np.tile([10., 11., 12.], 30)))
    stats = _profile(rows, ['velocity_mm_s'])
    fig, ax = plt.subplots()
    _phase_panel(ax, stats, 'velocity_mm_s', 'Passage speed (mm/s)', 30)
    assert ax.get_ylabel() == 'Passage speed (mm/s)'
    assert ax.get_legend_handles_labels()[1] == ['Aligned tick · median', 'Aligned tock · median']
    assert [line.get_linestyle() for line in ax.lines if line.get_marker() == 'o'] == ['-', '--']
    plt.close(fig)


def test_complete_passage_join_keeps_source_pair_and_record_identity():
    data = _collect([part('a', n=45), part('b', n=30, offset=500),
                     part('unanchored', n=30, aligned=False)])
    before = {name: frame.copy(deep=True) for name, frame in data.items()}
    passages = optical_complete_passages(data['motion_observations'], data['motion_pairs'])
    assert len(passages) == 150
    assert set(passages.report_id) == {'a', 'b'}
    assert passages.groupby(['report_id', 'cycle', 'phase']).size().eq(1).all()
    # Each row names the existing native half owner, even when local cycle and
    # source numbers collide between recordings.
    native = data['motion_observations'].set_index(['report_id', 'cycle', 'source_row'])
    for row in passages.itertuples():
        original = native.loc[(row.report_id, row.cycle, row.source_row)]
        assert row.passage_source_row == original[row.aligned_direction+'_source_row']
        assert row.velocity_mm_s == original[row.aligned_direction+'_velocity_mm_s']
    assert passages.groupby(['report_id', 'cycle']).speed_pct.mean().abs().lt(1e-12).all()
    for name in data:
        pd.testing.assert_frame_equal(data[name], before[name])


def test_boundaries_and_timing_zero_never_construct_cross_gap_pairs():
    a = part('gap', n=120)
    a['frame'] = a['frame'].drop(index=22)
    a['frame'].loc[38, 'full_pps_s'] = 0.
    a['frame'].loc[38, 'calibrated_valid'] = False
    data = _collect([a, part('short', n=8)])
    pairs = data['motion_pairs']
    assert set(pairs.cycle) == {0, 3, 4, 5, 6, 7}
    assert set(pairs.report_id) == {'gap'}
    assert pairs.groupby(['analysis_epoch', 'pair_run', 'cycle']).size().eq(15).all()
    passages = optical_complete_passages(data['motion_observations'], pairs)
    assert len(passages) == 180
    assert np.isfinite(passages.speed_pct).all()
    assert set(passages.cycle) == set(pairs.cycle)


def test_actual_partial_24_hour_split_support_is_not_assumed_full_day():
    splits = pd.DataFrame(dict(analysis_epoch='a:e0', pair_run=1, split_bin=[0, 1],
        start_s=[14., 86414.], end_s=[86414., 172814.],
        first_cycle_s=[14., 86414.], last_cycle_s=[86384., 87014.],
        cycles=[2880, 21], requested_seconds=86400., bin_seconds=86400.))
    coverage = split_coverage(splits)
    assert coverage.window_hours.tolist() == [24., 24.]
    assert coverage.observed_midpoint_span_s.tolist() == [86370., 600.]
    assert coverage.cycles.tolist() == [2880, 21]
    assert '21 cycles; 24 h window' in coverage.coverage_description.iloc[1]
    pd.testing.assert_frame_equal(splits, coverage[splits.columns])


def test_render_uses_only_selected_native_products_and_exports_every_split(tmp_path):
    inputs = [part('a', n=60, motion_distributions=True, motion_split_hours=30/3600),
              part('b', n=30, aligned=False, motion_distributions=True)]
    data = _collect(inputs)
    # A small elapsed native split makes every actual interval visible in a
    # compact synthetic report while preserving genuine native construction.
    halves = pd.DataFrame(dict(part=['a', 'b'], phase=[0, 0], side=['tick', 'tick'],
                               speed_mm_s=[1., 2.], amplitude_deg=[.1, .2]))
    html = motion_diagnostics(inputs, data, tmp_path, 'a', halves)
    base = tmp_path / 'assets/charts/a/motion_diagnostics'
    exported = pd.read_csv(base / 'motion_pairs.csv.gz')
    assert len(exported) == 60 and set(exported.report_id) == {'a'}
    assert {'tick_source_row', 'tock_source_row', 'analysis_epoch', 'pair_run_key'} <= set(exported)
    optical = pd.read_csv(base / 'complete_passages.csv.gz')
    assert len(optical) == 120
    assert '<div id="motion-by-phase"><h3>Motion by phase</h3>' in html
    assert 'data-chart-view="aligned:speed">' in html
    assert 'data-chart-view="cycles:amplitude" hidden>' in html
    assert '<img loading="lazy" src="assets/charts/a/motion_diagnostics/optical_profile.png"' not in html
    assert (base / 'optical_profile.png').is_file()
    assert (base / 'complete_cycle_speed.png').is_file()
    assert (base / 'complete_cycle_amplitude.png').is_file()
    assert (base / 'section_000_interval_boxes.png').is_file()
    splits = pd.read_csv(base / 'motion_pair_splits.csv.gz')
    distributions = pd.read_csv(base / 'motion_pair_distributions.csv.gz')
    assert splits.split_bin.tolist() == [0, 1, 2, 3]
    assert set(distributions.loc[distributions.split_bin.ge(0), 'split_bin']) == set(splits.split_bin)
    assert splits.cycles.sum() == exported.cycle.nunique()
    assert all(f'<td>{n}</td><td>' in html for n in splits.split_bin)
    assert 'Recording a · segment 1' in html and 'Recording b' not in html
    assert 'Continuous segment<select data-chart-select>' not in html
    assert '<summary>Recording a · segment 1' not in html
    assert 'a:e0' not in html and 'b:e0' not in html
    assert 'href="#swing-history"' in html
    assert 'Observed cycle-midpoint days' in html
    assert '120 rows' in html
    assert '<details open' not in html


def test_unanchored_source_differences_are_local_and_never_shared(tmp_path):
    inputs = [part('unknown', n=30, aligned=False)]
    data = _collect(inputs)
    html = motion_diagnostics(inputs, data, tmp_path, 'all')
    assert 'No accepted aligned complete cycles' in html
    assert 'recorded tick − recorded tock; mechanical phase unassigned' in html
    base = tmp_path / 'assets/charts/all/motion_diagnostics'
    assert not (base / 'paired_profile.csv.gz').exists()
    assert (base / 'section_000_asymmetry.png').exists()
    assert (base / 'section_000_source_profile.png').exists()
    exported = pd.read_csv(base / 'motion_pairs.csv.gz')
    pd.testing.assert_series_equal(exported.speed_difference_mm_s, data['motion_pairs'].speed_difference_mm_s,
                                   check_names=False, atol=1e-12)


def test_optical_half_profiles_preserve_tick_solid_tock_dashed_and_median_iqr():
    from matplotlib import pyplot as plt
    from pendulum_analysis.review.motion_diagnostics import _phase_panel
    rows=pd.DataFrame([dict(phase=phase, velocity_mm_s=float(phase+level))
                       for phase in range(30) for level in (0,2,4)])
    stats=_profile(rows,['velocity_mm_s'])
    fig,ax=plt.subplots()
    _phase_panel(ax,stats,'velocity_mm_s','Speed (mm/s)',30)
    tick,tock=ax.containers
    assert tick.lines[0].get_linestyle()=='-'
    assert tock.lines[0].get_linestyle()=='--'
    assert tick.lines[0].get_xdata().tolist()==list(range(0,30,2))
    assert tock.lines[0].get_xdata().tolist()==list(range(1,30,2))
    assert tick.lines[0].get_ydata()[0]==2
    np.testing.assert_allclose(tick.lines[2][0].get_segments()[0],[[0,1],[0,3]])
    plt.close(fig)
