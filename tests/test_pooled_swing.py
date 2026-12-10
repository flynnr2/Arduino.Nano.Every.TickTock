"""Synthetic shared populations retain local calibration and continuity."""
from dataclasses import asdict
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_swing import _collect, _phase_statistics, render
from pendulum_analysis.suite.common import Settings
from pendulum_analysis.swing_components import core


def part(identifier='a', *, n=1200, aligned=True, odd=False, offset=0., **options):
    cfg = Settings(impulse_alignment=True, **options)
    sequence = np.arange(n)
    phase = sequence % 15
    rng = np.random.default_rng(42)
    error = offset + phase*4 + 5*np.sin(sequence*.07) + rng.normal(0, .4, n)
    full = 2 + error/1e6
    tick_blocked = .04*(1+.008*np.sin(sequence*.11))
    tock_blocked = .041*(1+.007*np.cos(sequence*.13))
    frame = pd.DataFrame(dict(epoch=0, local_epoch=0, source_row=sequence+2,
        seq=sequence, sequence_extended=sequence, phase15=phase,
        analysis_cycle=sequence//15, elapsed_cycles=sequence*32_000_000.,
        full_pps_s=full, full_s=full, calibrated_valid=True,
        raw_valid=True, impulse_aligned=aligned,
        tick_half_pps_s=1+error/2e6, tock_half_pps_s=1+error/2e6,
        tick_blocked_pps_s=tick_blocked, tock_blocked_pps_s=tock_blocked,
        tick_open_pps_s=1+error/2e6-tick_blocked,
        tock_open_pps_s=1+error/2e6-tock_blocked,
        tick_phase30=2*phase+int(odd), tock_phase30=2*phase+1-int(odd),
        tick_source_row=sequence+2+int(odd), tock_source_row=sequence+2,
        tick_source_sequence=sequence+int(odd), tock_source_sequence=sequence,
        receipt_utc=1_790_000_000.+sequence*2,
        utc_basis='recorded receipt UTC', source_session=identifier,
        analysis_epoch=identifier+':e0'))
    summary = dict(swings=dict(impulse_alignment=dict(epochs=[dict(epoch=0,
        status='aligned' if aligned else 'fallback', anchor_phase30=3 if odd else 16)])))
    return dict(id=identifier, package='swing', settings=asdict(cfg), summary=summary, frame=frame)


def test_every_rolling_window_is_local_and_fresh_after_exclusion():
    a, b = part('a'), part('b', offset=10000)
    a['frame'].loc[300, 'calibrated_valid'] = False
    products = _collect([a, b])
    rolling = products['rolling']
    assert not set(rolling.loc[rolling.analysis_epoch.eq('a:e0'), 'valid_run_key']) & set(
        rolling.loc[rolling.analysis_epoch.eq('b:e0'), 'valid_run_key'])
    for epoch, local in rolling.groupby('analysis_epoch'):
        source = (a if epoch == 'a:e0' else b)['frame'].set_index('sequence_extended')
        dense = local.loc[local.sampling.eq('dense')]
        for row in dense.itertuples():
            support = source.loc[row.end_seq-14:row.end_seq]
            assert len(support) == 15 and support.calibrated_valid.all()
            assert row.mean_period_minus_nominal_us == pytest.approx(
                ((support.full_pps_s-2)*1e6).mean(), abs=1e-8)
        for (sampling, run), section in local.groupby(['sampling', 'valid_run']):
            assert section.loc[section.elapsed_end_s-section.elapsed_end_s.min() < 120,
                               'trailing_range_us'].isna().all()
            for row in section.loc[section.range_available].itertuples():
                window = section.loc[section.elapsed_end_s.gt(row.elapsed_end_s-120)
                                     & section.elapsed_end_s.le(row.elapsed_end_s)]
                assert row.trailing_range_us == pytest.approx(
                    np.ptp(window.mean_period_minus_nominal_us), abs=1e-8)
                assert row.trailing_sd_us == pytest.approx(
                    np.std(window.mean_period_minus_nominal_us), abs=1e-8)


def test_gap_and_cross_epoch_cycle_keys_do_not_create_complete_support():
    a, b = part('a', n=120), part('b', n=120)
    # Sequence and source-row gaps inside a phase group reject that cycle.
    a['frame'] = a['frame'].drop(index=37)
    data = _collect([a, b])
    cycles = data['cycles']
    assert len(cycles.loc[cycles.analysis_epoch.eq('a:e0')]) == 7
    assert len(cycles.loc[cycles.analysis_epoch.eq('b:e0')]) == 8
    assert cycles.loc[cycles.analysis_epoch.eq('a:e0'), 'run'].nunique() == 2
    pairs = data['motion_pairs']
    assert pairs.groupby('cycle_key').size().eq(15).all()
    assert pairs.cycle_key.nunique() == 15
    assert pairs.groupby('pair_run_key').analysis_epoch.nunique().eq(1).all()
    assert not cycles.loc[cycles.analysis_epoch.eq('a:e0'), 'start_seq'].eq(30).any()
    # Two short independent epochs cannot manufacture a 15-period mean/cycle.
    short = _collect([part('short-a', n=8), part('short-b', n=8)])
    assert 'cycles' not in short and 'rolling' not in short and 'motion_pairs' not in short


def test_unaligned_spots_keep_absolute_and_local_analysis_but_no_shared_phase():
    a = part('aligned', swing_pca=True, swing_spectra=True)
    b = part('unknown', aligned=False, offset=900, swing_pca=True, swing_spectra=True)
    data = _collect([a, b])
    phase = _phase_statistics(data['spots'])
    assert set(phase.loc[phase.scope.eq('epoch'), 'analysis_epoch']) == {'aligned:e0'}
    full = phase.loc[phase.scope.eq('pooled') & phase.metric.eq('full')]
    assert full['count'].sum() == len(a['frame'])
    assert set(data['rolling'].analysis_epoch) == {'aligned:e0', 'unknown:e0'}
    assert set(data['spectra'].analysis_epoch) == {'aligned:e0', 'unknown:e0'}
    assert set(data['motion_pairs'].analysis_epoch) == {'aligned:e0', 'unknown:e0'}
    support = data['support'].set_index('analysis_epoch')
    assert support.loc['unknown:e0', 'phase_excluded_unaligned'] == len(b['frame'])
    assert support.loc['unknown:e0', 'complete_cycles'] == len(b['frame'])//15


def test_odd_anchor_ownership_and_actual_contributing_receipt_are_retained():
    p = part('odd', n=150, odd=True)
    # Last reconstructed period is unsupported when its next source is absent.
    p['frame'].loc[149, 'calibrated_valid'] = False
    data = _collect([p])
    spots = data['spots']
    np.testing.assert_array_equal(spots.tick_phase30, 2*spots.phase15+1)
    np.testing.assert_array_equal(spots.tock_phase30, 2*spots.phase15)
    np.testing.assert_array_equal(spots.tick_source_row, spots.source_row+1)
    phases = _phase_statistics(spots)
    for side, parity in (('tick', 1), ('tock', 0)):
        assert phases.loc[phases.side.eq(side), 'phase'].mod(2).eq(parity).all()
    cycle = data['cycles'].iloc[0]
    assert cycle.receipt_end_utc == p['frame'].iloc[15].receipt_utc
    pairs = data['motion_pairs']
    assert pairs.first_side.eq('tock').all()
    np.testing.assert_array_equal(pairs.tick_source_row, pairs.source_row+1)
    obs = data['motion_observations'].set_index('source_row').loc[pairs.source_row]
    np.testing.assert_allclose(pairs.speed_difference_mm_s,
                              obs.tick_velocity_mm_s-obs.tock_velocity_mm_s)


def test_stability_uses_only_existing_differences_and_support_counts():
    a, b = part('a'), part('b', offset=100)
    a['frame'].loc[450:479, 'calibrated_valid'] = False
    products = _collect([a, b])
    local, pooled = products['stability_local'], products['stability_pooled']
    for row in pooled.itertuples():
        group = local.loc[local.averaging_cycles.eq(row.averaging_cycles)]
        assert row.allan_pairs == group.allan_pairs.sum()
        assert row.hadamard_triples == group.hadamard_triples.sum()
        assert row.adev_ppm == pytest.approx(np.sqrt(np.average(
            group.adev_ppm**2, weights=group.allan_pairs)))
        assert row.hdev_ppm == pytest.approx(np.sqrt(np.average(
            group.hdev_ppm**2, weights=group.hadamard_triples)))


def test_source_only_boundary_between_complete_cycles_splits_all_local_runs():
    p = part(n=600, swing_spectra=True)
    # Both 20-cycle halves remain complete. The missing source record is
    # evidence of a break even though mechanical sequence happens to continue.
    frame = p['frame']
    frame.loc[300:, 'source_row'] += 1
    frame.loc[300:, 'tick_source_row'] += 1
    frame.loc[300:, 'tock_source_row'] += 1
    data = _collect([p])
    assert data['cycles'].run.nunique() == 2
    assert data['motion_pairs'].pair_run_key.nunique() == 2
    assert 'spectra' not in data  # Neither 20-cycle run supports a 32-cycle Welch segment.
    stable = data['stability_local'].set_index('averaging_cycles')
    assert stable.loc[1, 'allan_pairs'] == 2*19
    assert stable.loc[1, 'hadamard_triples'] == 2*18
    rolling = data['rolling'].loc[data['rolling'].sampling.eq('cycle')]
    assert rolling.valid_run.nunique() == 2


def test_optional_requests_stay_local_and_do_not_enable_other_inputs():
    requested = part('yes', n=600, swing_pca=True, swing_spectra=True,
        motion_distributions=True, motion_pairing_checks=True,
        motion_tail_pairs=(4, 14), motion_decay_pairs=(4, 10))
    ordinary = part('no', n=600)
    data = _collect([requested, ordinary])
    assert set(data['spectra'].analysis_epoch) == {'yes:e0'}
    assert set(data['motion_pair_shifted'].analysis_epoch) == {'yes:e0'}
    assert set(data['motion_pair_decay'].analysis_epoch) == {'yes:e0'}
    assert set(data['motion_pair_distributions'].analysis_epoch) == {'yes:e0'}
    pairs = data['motion_pairs']
    assert pairs.loc[pairs.analysis_epoch.eq('no:e0'), 'pair_speed_residual_pct'].isna().all()
    assert pairs.loc[pairs.analysis_epoch.eq('yes:e0'), 'pair_speed_residual_pct'].notna().all()
    shifted = data['motion_pair_shifted']
    assert shifted.groupby('cycle_key').size().eq(14).all()
    assert shifted.following_source_row.sub(shifted.source_row).eq(1).all()


def test_render_shared_optional_panels_and_pca_match_retained_population(tmp_path):
    (tmp_path/'csv').mkdir()
    (tmp_path/'plots').mkdir()
    inputs = [part('a', n=600, swing_pca=True, swing_spectra=True, motion_distributions=True,
        motion_pairing_checks=True, motion_tail_pairs=(4, 14), motion_decay_pairs=(4, 10)),
        part('unknown', n=600, aligned=False, offset=500, swing_pca=True),
        part('disabled', n=120, swing_components=False, swing_pca=True)]
    inputs[0]['frame']['receipt_utc'] = np.nan
    result = render(inputs, tmp_path, {})
    summary = result['summary']
    assert summary['pca']['eligible_aligned_cycles'] == 40
    assert summary['eligible_spots'] == 1200
    assert summary['excluded_unaligned_spots'] == 600
    assert summary['pca']['status'] == 'available'
    assert summary['stability']
    json.dumps(summary, allow_nan=False)
    names = [p.name for p in (tmp_path/'plots').iterdir()]
    assert len(names) == len(set(names))
    for name in ('phase_distributions', 'phase_contributions', 'rolling_variation',
                 'pca', 'spectra', 'motion', 'motion_pairs', 'motion_pair_options',
                 'motion_pair_distributions'):
        assert 'shared_swing_'+name+'.png' in names
    scores = pd.read_csv(tmp_path/'csv/shared_swing_pca_scores.csv')
    assert set(scores.analysis_epoch) == {'a:e0'}
    assert scores.receipt_end_utc.isna().all()
    covariance = pd.read_csv(tmp_path/'csv/shared_swing_pca_covariance.csv')
    expected = ((inputs[0]['frame'].full_pps_s.to_numpy()-2)*1e6).reshape(-1, 15)
    np.testing.assert_allclose(covariance.covariance_us2.to_numpy().reshape(15, 15),
                               np.cov(expected, rowvar=False), atol=1e-10)
    assert 'Shared pendulum analysis panels' in result['html']
    table = [line for line in result['markdown'].splitlines() if line.startswith('|')]
    # Each support table has the same number and positions of raw separators.
    first = table[:5]
    assert len({tuple(i for i, c in enumerate(row) if c == '|') for row in first}) == 1


def test_disabled_components_and_legacy_exports_report_clear_support(tmp_path):
    (tmp_path/'csv').mkdir()
    (tmp_path/'plots').mkdir()
    disabled = render([part(swing_components=False)], tmp_path, {})
    assert disabled['summary']['status'] == 'disabled or unavailable'
    assert not disabled['summary']['plots']
    legacy = part('legacy', n=30)
    legacy['frame'] = legacy['frame'].drop(columns=['sequence_extended', 'full_s'])
    data = _collect([legacy])
    assert len(data['spots']) == 30
    assert 'missing full_s, sequence_extended' in data['support'].local_status.iloc[0]
    assert 'rolling' not in data


@pytest.mark.parametrize('epochs,compressed', [(2, False), (9, True)])
def test_swing_presentation_links_actual_phase_export(tmp_path, monkeypatch, epochs, compressed):
    import re
    import pendulum_analysis.pooled_swing as pooled
    from pendulum_analysis.swing_presentation import render as present

    (tmp_path / 'csv').mkdir()
    (tmp_path / 'plots').mkdir()
    monkeypatch.setattr(pooled, '_draw', lambda *args: [])
    result = pooled.render([part(str(i), n=60) for i in range(epochs)], tmp_path, {})
    filename = 'csv/shared_swing_phase_statistics.csv' + ('.gz' if compressed else '')
    assert filename in result['summary']['exports']
    phase = pd.read_csv(tmp_path / filename)
    assert (len(phase) > 1000) == compressed
    before = {path: path.read_bytes() for path in (tmp_path / 'csv').iterdir()}

    page = present(tmp_path, {'shared_panels': {'swing': result['summary']}})

    assert f'href="{filename}"' in page['html']
    assert f']({filename})' in page['markdown']
    for target in re.findall(r'href="(csv/[^\"]+\.csv(?:\.gz)?)"', page['html']):
        assert (tmp_path / target).is_file()
    assert all(path.read_bytes() == content for path, content in before.items())


def test_swing_presentation_uses_declared_compressed_tables_over_stale_csv(tmp_path):
    from pendulum_analysis.swing_presentation import render as present

    folder = tmp_path / 'csv'
    folder.mkdir()
    exports = []
    for name in ('phase_statistics', 'motion_summary', 'rolling_offscale', 'stability_pooled'):
        stem = 'shared_swing_' + name + '.csv'
        (folder / stem).write_text('witness\nstale plain table\n')
        pd.DataFrame({'witness': ['current compressed ' + name]}).to_csv(folder / (stem + '.gz'), index=False)
        exports.append('csv/' + stem + '.gz')
    before = {path: path.read_bytes() for path in folder.iterdir()}

    page = present(tmp_path, {'shared_panels': {'swing': {
        'exports': exports, 'stability': [{'witness': 'fallback table'}]}}})

    for name in ('phase_statistics', 'motion_summary', 'rolling_offscale'):
        target = 'csv/shared_swing_' + name + '.csv.gz'
        assert f'href="{target}"' in page['html']
        assert f']({target})' in page['markdown']
    assert 'current compressed stability_pooled' in page['html']
    assert 'current compressed stability_pooled' in page['markdown']
    assert 'stale plain table' not in page['html']
    assert 'fallback table' not in page['html']
    assert all(path.read_bytes() == content for path, content in before.items())


def test_variation_display_flags_keep_epoch_offsets_and_raw_values(tmp_path, monkeypatch):
    from pendulum_analysis.pooled_swing import _draw_variation
    from matplotlib.figure import Figure
    rows = []
    for sampling in ('dense', 'cycle'):
        for epoch, offset in [('a:e0', 0.), ('b:e0', 100.)]:
            n = 202
            mean = offset+np.sin(np.arange(n)*.2); mean[0] = offset-1000; mean[-1] = offset+1000
            for i in range(n):
                rows.append(dict(sampling=sampling,analysis_epoch=epoch,report_id=epoch[0],local_epoch=0,
                    valid_run=int(i>=101),end_seq=14+i,elapsed_end_s=i*2,receipt_end_utc=1790000000+i*2,
                    mean_period_minus_nominal_us=mean[i],trailing_range_us=1000. if i==n-1 else 2.,
                    trailing_sd_us=100. if i==n-1 else .2))
    rolling = pd.DataFrame(rows); before = rolling.copy(deep=True)
    products = dict(rolling=rolling,stability_pooled=pd.DataFrame())
    scales = {}; colors = {}
    def capture(fig,path,*args,**kwargs):
        scales[path.name] = [ax.get_ylim() for ax in fig.axes]
        colors[path.name] = [line.get_color() for line in fig.axes[0].lines]
    monkeypatch.setattr(Figure,'savefig',capture)
    _draw_variation(products,tmp_path)
    central = scales['shared_swing_rolling_variation.png']
    full = scales['shared_swing_rolling_variation_full_range.png']
    epoch_colors = colors['shared_swing_rolling_variation.png']
    assert epoch_colors[0] == epoch_colors[1] and epoch_colors[2] == epoch_colors[3]
    assert epoch_colors[0] != epoch_colors[2]
    assert full[0][1] > 1000
    assert 100 < central[0][1] < 200  # The shorter/offset epoch stays visible.
    assert central[2][0] == 0 and central[2][1] < 3
    offscale = products['rolling_offscale']
    assert set(offscale.sampling) == {'dense','cycle'}
    assert set(offscale.analysis_epoch) == {'a:e0','b:e0'}
    assert {-1000.,1000.,-900.,1100.} <= set(offscale.value)
    pd.testing.assert_frame_equal(rolling,before)


def test_pooled_stability_open_markers_do_not_cover_filled_points(tmp_path, monkeypatch):
    from pendulum_analysis.pooled_swing import _draw_variation
    from matplotlib.figure import Figure
    table = pd.DataFrame(dict(tau_s=[30.,60.,120.],adev_ppm=[1.,.8,.6],hdev_ppm=[.9,.7,.5],
                              low_support=[False,False,True],status='available'))
    products = dict(stability_pooled=table,stability_local=table.assign(analysis_epoch='a:e0'))
    before = table.copy(deep=True); checked = []
    def capture(fig,path,*args,**kwargs):
        ax = fig.axes[0]
        assert all(line.get_linewidth() >= 1.8 for line in ax.lines)
        for points in ax.collections:
            x = points.get_offsets()[:,0]
            if 120. in x:
                assert x.tolist() == [120.]
                np.testing.assert_array_equal(points.get_facecolors()[0],[1.,1.,1.,1.])
            else:
                assert set(x) == {30.,60.}
        labels = [text.get_text() for text in ax.get_legend().get_texts()]
        assert any('Filled: ≥10' in label for label in labels)
        assert any('Open: <10' in label for label in labels)
        checked.append(True)
    monkeypatch.setattr(Figure,'savefig',capture)
    _draw_variation(products,tmp_path)
    assert checked
    pd.testing.assert_frame_equal(table,before)
