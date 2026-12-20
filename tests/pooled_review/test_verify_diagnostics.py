"""Independent archived-row checks reject internally consistent wrong products."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.diagnostic_products import DiagnosticStore, scoped_products
from pendulum_analysis.review.verify_review import (
    _has_motion_timeline, _verify_nullable_values, independent_diagnostic_cycles,
    independent_diagnostic_frames, independent_diagnostic_rolling, verify_diagnostic_exports,
    verify_diagnostic_inventory, verify_motion_charts,
)
from tests.test_pooled_swing import part


def test_an_all_null_record_chunk_matches_unavailable_source_periods():
    chunk = pd.DataFrame(json.loads('[[null, null], [null, null]]'),
                         columns=['full_period_ms', 'acquisition_full_ms'])
    for periods in (chunk.full_period_ms, chunk.acquisition_full_ms):
        _verify_nullable_values(periods, [np.nan, np.nan])
        with pytest.raises(AssertionError):
            _verify_nullable_values(periods, [np.nan, 2000.0])
    with pytest.raises(AssertionError):
        _verify_nullable_values(pd.Series([2001.0]), [2000.0])


def test_motion_timeline_depends_on_calibration_and_receipts_not_alignment(tmp_path):
    intervals = pd.DataFrame(dict(calibrated_valid=[False], impulse_aligned=[False], full_pps_s=[2.0],
                                  tick_blocked_pps_s=[0.01], tock_blocked_pps_s=[0.02]), index=[2])
    receipts = pd.Series([100.0], index=[2])
    assert not _has_motion_timeline(intervals, receipts, 1.0, 1000.0)
    view = {'recording': dict(mechanical='', general='No calibrated optical passages are available in this view.')}
    motion = [pd.DataFrame(columns=['part', 'speed_mm_s', 'amplitude_deg'])]
    assert verify_motion_charts(tmp_path, view, motion, set()) == 0

    intervals.loc[2, 'calibrated_valid'] = True
    assert _has_motion_timeline(intervals, receipts, 1.0, 1000.0)
    with pytest.raises(AssertionError):
        verify_motion_charts(tmp_path, view, motion, {'recording'})
    assert not _has_motion_timeline(intervals, receipts.rename(index={2: 3}), 1.0, 1000.0)


def fixture():
    a, b = part('a', n=300, timing_reference='exit'), part('b', n=240, aligned=False, timing_reference='exit')
    a['frame'].loc[91, 'calibrated_valid'] = False
    a['frame']['calibration_counter_segment'] = np.arange(300)//150
    a['frame']['boundary'] = False
    a['frame'].loc[151, 'boundary'] = True
    b['frame'].loc[100:, 'source_row'] += 2
    prepared, products = DiagnosticStore().products([a, b])
    cycles, rolling = [], []
    for original in (a, b):
        frame = original['frame']
        receipts = frame.set_index('source_row').receipt_utc.to_frame('selection_epoch')
        cycles.append(independent_diagnostic_cycles(original['id'], frame, original['settings']))
        rolling.append(independent_diagnostic_rolling(original['id'], frame, original['settings'], receipts))
    return products, pd.concat(cycles, ignore_index=True), pd.concat(rolling, ignore_index=True)


def write_exports(root, products):
    scopes = {}
    for scope in ('all', 'a', 'b'):
        local = products if scope == 'all' else scoped_products(products, [scope])
        base = root/'assets/charts'/scope
        base.mkdir(parents=True)
        view = dict(general='', mechanical='Full-period phase pattern')
        for key, filename, section, figures in (
            ('cycles', 'pooled_signed_cycle_values.csv.gz', 'mechanical',
             ['pooled_signed_cycle_nominal.png', 'pooled_signed_cycle_comparison.png']),
            ('rolling', 'local_variation_values.csv.gz', 'general',
             ['local_variation_central98.png', 'local_variation_full.png'])):
            frame = local.get(key, pd.DataFrame())
            if key == 'cycles' and not frame.empty:
                frame = frame.loc[frame.accepted_alignment]
            if frame.empty:
                continue
            path = base/filename
            frame.to_csv(path, index=False)
            view[section] += path.relative_to(root).as_posix()
            for figure in figures:
                image = base/figure
                image.write_bytes(b'synthetic image witness')
                view[section] += image.relative_to(root).as_posix()
        scopes[scope] = view
    return scopes


def test_independent_cycles_and_rolling_match_native_sources_across_gaps_and_segments(tmp_path):
    products, cycles, rolling = fixture()
    scopes = write_exports(tmp_path, products)
    result = verify_diagnostic_exports(tmp_path, scopes, cycles, rolling, 'exit')
    assert result['pooled_contribution_scope_cycles'] == 2*len(cycles)
    assert result['local_variation_scope_points'] == 2*len(rolling)
    assert set(cycles.report_id) == {'a'}
    assert set(rolling.report_id) == {'a', 'b'}
    assert set(cycles.analysis_epoch) == {'a:e0', 'a:e2'}, 'The one-row middle segment cannot invent a complete cycle'


def test_compensating_phase_corruption_fails_even_when_the_cycle_sum_is_unchanged(tmp_path):
    products, cycles, rolling = fixture()
    scopes = write_exports(tmp_path, products)
    path = tmp_path/'assets/charts/all/pooled_signed_cycle_values.csv.gz'
    saved = pd.read_csv(path)
    saved.loc[0, 'phase0_us'] += 10
    saved.loc[0, 'phase1_us'] -= 10
    saved.to_csv(path, index=False)
    with pytest.raises(AssertionError):
        verify_diagnostic_exports(tmp_path, scopes, cycles, rolling, 'exit')


def test_rolling_source_corruption_and_missing_section_fail(tmp_path):
    products, cycles, rolling = fixture()
    scopes = write_exports(tmp_path, products)
    path = tmp_path/'assets/charts/a/local_variation_values.csv.gz'
    saved = pd.read_csv(path)
    saved.loc[0, 'mean_period_minus_nominal_us'] += 1
    saved.to_csv(path, index=False)
    with pytest.raises(AssertionError):
        verify_diagnostic_exports(tmp_path, scopes, cycles, rolling)
    path.unlink()
    with pytest.raises(AssertionError, match='Missing restored'):
        verify_diagnostic_exports(tmp_path, scopes, cycles, rolling)


def test_owner_crossings_use_original_acquisition_domains_and_preserve_originals():
    a = part('a', n=45)
    capture = a['frame'].copy()
    capture['calibration_counter_segment'] = 0
    capture.loc[10, 'tick_source_row'] = capture.loc[11, 'source_row']
    acquisition = capture.copy()
    acquisition.loc[11, 'calibration_counter_segment'] = 1
    prepared = independent_diagnostic_frames(capture, acquisition)
    assert not prepared.loc[10, 'calibrated_valid']
    assert capture.loc[10, 'calibrated_valid']
    assert prepared.diagnostic_epoch.nunique() == 1, 'Owner rejection does not invent a capture metadata transition'
    capture.loc[20:, 'impulse_aligned'] = False
    assert independent_diagnostic_frames(capture, acquisition).diagnostic_epoch.nunique() == 2


def test_proven_continuous_file_rotation_and_receipt_labels_preserve_mathematical_support():
    a = part('rotation', n=240, timing_reference='exit')
    frame = a['frame']
    frame['source_segment'] = np.where(np.arange(len(frame)) < 110, 'file-a', 'file-b')
    frame['utc_basis'] = np.where(np.arange(len(frame)) < 112, 'receipt-a', 'receipt-b')
    # A frozen borrowed half may cross this proven source-file join. No physical
    # acquisition or calibration boundary exists at either metadata change.
    frame.loc[109, 'tick_source_row'] = frame.loc[110, 'source_row']
    independent = independent_diagnostic_frames(frame)
    assert independent.diagnostic_epoch.nunique() == 1
    assert independent.calibrated_valid.all()
    receipts = frame.set_index('source_row').receipt_utc.to_frame('selection_epoch')
    cycles = independent_diagnostic_cycles(a['id'], frame, a['settings'])
    rolling = independent_diagnostic_rolling(a['id'], frame, a['settings'], receipts)
    assert len(cycles) == 16
    assert len(rolling.loc[rolling.sampling.eq('dense')]) == len(frame)-14
    assert rolling.groupby('sampling').valid_run.nunique().eq(1).all()
    _, products = DiagnosticStore().products([a])
    assert len(products['cycles']) == len(cycles)
    assert len(products['rolling']) == len(rolling)


def test_section_inventory_is_required_in_both_payload_and_manifest():
    names = ['individual_swings_and_halves', 'local_variation', 'optical_motion_and_pairs',
             'allan_and_hadamard', 'environmental_models', 'amplitude_squared_models',
             'phase_pattern_and_contributions', 'pps_clock_environment', 'data_quality']
    assert verify_diagnostic_inventory(dict(diagnostic_sections=names), dict(diagnostic_sections=names)) == 9
    with pytest.raises(AssertionError, match='Missing restored'):
        verify_diagnostic_inventory(dict(diagnostic_sections=names[:-1]), dict(diagnostic_sections=names))
