"""Synthetic metrology checks for adjacent-pair diagnostics and report options."""
import json
import re
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.suite.common import Settings
from pendulum_analysis.suite.motion_pairs import _decay_check
from test_swing_motion import frame, analyze


def test_shared_normalization_preserves_difference_and_cancels_common_scale():
    f = frame(60)
    f['tick_blocked_pps_s'] = .02 + f.phase15*.0001
    f['tock_blocked_pps_s'] = .021 + f.phase15*.0001
    tables, meta = analyze(f)
    p = tables['swing_motion_pairs']
    tick, tock = 3.79/f.tick_blocked_pps_s, 3.79/f.tock_blocked_pps_s
    np.testing.assert_allclose(p.pair_speed_mm_s, (tick+tock)/2)
    np.testing.assert_allclose(p.speed_difference_mm_s, tick-tock)
    base = ((tick+tock)/2).groupby(np.arange(len(f))//15).transform('mean')
    np.testing.assert_allclose(p.pair_speed_pct, 100*((tick+tock)/2/base-1))
    np.testing.assert_allclose(p.speed_difference_pct, 100*(tick-tock)/base)
    assert p.blocked_difference_s.lt(0).all()  # Duration and speed differences have opposite signs.
    scaled = f.copy()
    for col in scaled:
        if col.endswith('_pps_s'):
            scaled[col] *= 1.03
    other, _ = analyze(scaled, Settings(optical_path_mm=7.58))
    q = other['swing_motion_pairs']
    for col in ('pair_speed_pct', 'speed_difference_pct', 'blocked_difference_fraction'):
        np.testing.assert_allclose(p[col], q[col], atol=1e-12)
    np.testing.assert_allclose(p.groupby('cycle').pair_speed_pct.mean(), 0, atol=1e-12)
    assert meta['adjacent_pairs']['complete_pairs'] == 60
    assert not any('residual' in c for c in p)
    assert 'swing_motion_pair_distributions' not in tables


def test_gap_invalid_cycle_epoch_and_partial_ends_do_not_bridge_or_pool():
    f = frame(120).drop(index=22)
    f.loc[38, 'calibrated_valid'] = False
    f.loc[90:, 'epoch'] = 1
    tables, _ = analyze(f, Settings(motion_pairing_checks=True, motion_distributions=True))
    p, s = (tables['swing_motion_'+name] for name in ('pairs', 'pair_shifted'))
    assert sorted(p.cycle.unique()) == [0, 3, 4, 5, 6, 7]
    runs = tables['swing_motion_pair_runs']
    assert sorted(runs.cycles) == [1, 2, 3]
    assert len(s) == 14*6
    assert s.following_source_row.sub(s.source_row).eq(1).all()
    assert s.phase.max() == 13
    assert p.groupby(['epoch','pair_run','cycle']).size().eq(15).all()
    profile = tables['swing_motion_pair_phase']
    assert profile.groupby(['epoch','pair_run']).size().eq(60).all()
    for name in ('phase', 'evolution', 'timeline', 'distributions'):
        assert len(tables['swing_motion_pair_'+name].groupby(['epoch','pair_run'])) == 3


@pytest.mark.parametrize('reverse', [False, True])
def test_shifted_pairs_keep_source_tick_minus_tock_when_chronology_reverses(reverse):
    f = frame(30)
    f.tick_blocked_pps_s = .02 + np.arange(30)*.00001
    f.tock_blocked_pps_s = .025 + np.arange(30)*.00002
    f['tick_source_row'], f['tock_source_row'] = f.source_row+100, f.source_row+200
    f['tick_source_sequence'], f['tock_source_sequence'] = f.sequence_extended+1000, f.sequence_extended+2000
    f['tick_phase30'] = 2*f.phase15+int(reverse)
    f['tock_phase30'] = 2*f.phase15+int(not reverse)
    f['tock_half_pps_s'] = 1.
    tables, _ = analyze(f, Settings(motion_pairing_checks=True))
    s = tables['swing_motion_pair_shifted'].iloc[0]
    tick_index, tock_index = (0, 1) if reverse else (1, 0)
    tick = 3.79/f.tick_blocked_pps_s.iloc[tick_index]
    tock = 3.79/f.tock_blocked_pps_s.iloc[tock_index]
    assert s.pair_speed_mm_s == pytest.approx((tick+tock)/2)
    assert s.speed_difference_mm_s == pytest.approx(tick-tock)
    assert s.tick_source_row == f.tick_source_row.iloc[tick_index]
    assert s.tock_source_row == f.tock_source_row.iloc[tock_index]
    assert s.tick_source_sequence == f.tick_source_sequence.iloc[tick_index]


def test_explicit_line_reference_retains_unadjusted_profile_and_linear_shape():
    f = frame(60)
    a = 170 - f.phase15*.2
    d = 1 + f.phase15*.01
    f.tick_blocked_pps_s, f.tock_blocked_pps_s = 3.79/(a+d/2), 3.79/(a-d/2)
    tables, _ = analyze(f, Settings(motion_tail_pairs=(8,14)))
    p = tables['swing_motion_pairs']
    np.testing.assert_allclose(p.pair_speed_mm_s, a)
    np.testing.assert_allclose(p.speed_difference_mm_s, d)
    np.testing.assert_allclose(p[['pair_speed_residual_pct','speed_difference_residual_pct']], 0, atol=1e-12)
    # Add an early phase response: a tail fit must leave it visible.
    f.loc[f.phase15.eq(2), 'tick_blocked_pps_s'] *= 1.02
    changed, _ = analyze(f, Settings(motion_tail_pairs=(8,14)))
    p = changed['swing_motion_pairs']
    assert p.loc[p.phase.eq(2), 'pair_speed_residual_pct'].abs().gt(.5).all()
    assert p.loc[p.phase.ge(8), 'pair_speed_residual_pct'].abs().lt(1e-12).all()


@pytest.mark.parametrize('reverse', [False, True])
def test_interpolation_removes_known_linear_evolution_but_preserves_direction_offset(reverse):
    # Direct calibrated passage fixture: width = linear drift + fixed directional offset.
    p = pd.DataFrame(dict(epoch=0, pair_run=1, cycle=0, phase=np.arange(15),
        cycle_time_s=15., time_bin=0, first_side='tock' if reverse else 'tick',
        source_row=np.arange(15)+2, sequence_extended=np.arange(15),
        tick_time_s=2*np.arange(15)+int(reverse),
        tock_time_s=2*np.arange(15)+int(not reverse)))
    p['tick_blocked_ms'] = 20 + p.tick_time_s*.001 + .015
    p['tock_blocked_ms'] = 20 + p.tock_time_s*.001
    p['blocked_difference_s'] = (p.tick_blocked_ms-p.tock_blocked_ms)/1000
    p['blocked_mean_s'] = (p.tick_blocked_ms+p.tock_blocked_ms)/2000
    d = _decay_check(p, (4,13))
    assert len(d) == 10
    np.testing.assert_allclose(d.interpolation_weight, .5)
    np.testing.assert_allclose(d.corrected_difference_s, 15e-6, atol=1e-17)
    assert d.following_source_row.sub(d.source_row).eq(1).all()
    p.loc[8, 'tick_time_s'] = -100
    assert len(_decay_check(p, (4,13))) < 10


def test_splits_keep_complete_cycles_and_use_fixed_absolute_density_bandwidth():
    rng = np.random.default_rng(54)
    f = frame(15*20)
    cycle = np.arange(len(f))//15
    # The later narrower sample must not acquire a narrower KDE bandwidth.
    f.tick_blocked_pps_s = .02 + np.where(cycle < 10, .0002, .00002)*rng.normal(size=len(f))
    tables, _ = analyze(f, Settings(motion_distributions=True, motion_split_hours=300/3600))
    p = tables['swing_motion_pairs']
    assert p.groupby('cycle').split_bin.nunique().eq(1).all()
    splits = tables['swing_motion_pair_splits']
    assert splits.cycles.tolist() == [10,10]
    d = tables['swing_motion_pair_distributions']
    for _, g in d.groupby(['epoch','pair_run','phase','metric']):
        assert g.bandwidth.nunique() == 1
        assert g.density_grid.nunique() == 1
        assert g.loc[g.split_bin.ge(0), 'count'].sum() == g.loc[g.split_bin.eq(-1), 'count'].iloc[0]
        assert all(len(json.loads(row.density)) == 128 for row in g.itertuples())
    constant, _ = analyze(frame(30), Settings(motion_distributions=True))
    d = constant['swing_motion_pair_distributions']
    assert d.density.eq('[]').all()
    assert d.outliers.eq(0).all()


@pytest.mark.parametrize('name,value', [('motion_split_hours',0), ('motion_split_hours',np.nan),
    ('motion_tail_pairs',(13,14)), ('motion_tail_pairs',(0,15)), ('motion_tail_pairs',5),
    ('motion_decay_pairs',(5,14)), ('motion_decay_pairs',(7,4)), ('motion_decay_pairs',(True,3))])
def test_invalid_options_fail_explicitly(name,value):
    with pytest.raises(ValueError, match=name):
        Settings(**{name:value})


def test_empty_population_with_all_diagnostics_has_explicit_empty_tables(tmp_path):
    from pendulum_analysis.swing_components.motion_pairs import render
    cfg = Settings(motion_distributions=True, motion_tail_pairs=(8,14), motion_pairing_checks=True,
                   motion_decay_pairs=(8,13))
    f = frame(10)
    tables, meta = analyze(f,cfg)
    assert meta['adjacent_pairs']['complete_pairs'] == 0
    assert all(t.empty for k,t in tables.items() if k.startswith('swing_motion_pair'))
    spec = render(tables,0,cfg,tmp_path)
    assert spec['plots'] == [] and '<script' not in spec['html']


def test_all_optional_views_render_with_unique_ids_and_retained_tables(tmp_path):
    from pendulum_analysis.swing_components.motion import render
    from pendulum_analysis.suite.report import _table
    cfg=Settings(motion_distributions=True,motion_tail_pairs=(8,14),motion_pairing_checks=True,
                 motion_decay_pairs=(8,13),motion_split_hours=.02)
    f=frame(180)
    f.tick_blocked_pps_s += np.sin(np.arange(len(f)))*.0001
    tables,_=analyze(f,cfg)
    spec=render(SimpleNamespace(tables=tables),0,cfg,tmp_path,_table)
    html=spec['html']
    ids=re.findall(r'\bid="([^"]+)"',html)
    assert len(ids)==len(set(ids))
    assert html.count('data:image/png;base64,') == len(spec['plots']) == 13
    assert all((tmp_path/p).is_file() for p in spec['plots'])
    raw=re.search(r'<script id="motion-pairs-e0--plot-data" type="application/json">(.*?)</script>',html)[1]
    payload=json.loads(raw)
    assert len(payload['distributions']) > 0
    assert payload['tail']==[8,14]
    assert 'No mode counts are inferred' in html


def test_cli_options_reach_settings_and_invalid_ranges_fail_before_analysis(tmp_path,monkeypatch):
    from pendulum_analysis.suite import __main__ as cli
    calls=[]
    monkeypatch.setattr(cli,'run',lambda source,out,cfg,*args,**kwargs:calls.append(cfg))
    args=[str(tmp_path),'--motion-distributions','--motion-split-hours','12',
          '--motion-tail-pairs','5','14','--motion-pairing-checks','--motion-decay-pairs','5','13']
    assert cli.main(args)==0
    cfg=calls[0]
    assert cfg.motion_distributions and cfg.motion_pairing_checks
    assert cfg.motion_split_hours==12 and cfg.motion_tail_pairs==(5,14) and cfg.motion_decay_pairs==(5,13)
    with pytest.raises(SystemExit) as error:
        cli.main([str(tmp_path),'--motion-decay-pairs','5','14'])
    assert error.value.code==2 and len(calls)==1
