"""Physical estimates, cycle coverage, additive upgrades and capture validity."""
import math
import sqlite3
from copy import deepcopy
import json

import pytest

from pendulum_pi.motion import MotionEstimator, FIELDS, MODEL
from pendulum_pi.history import _connect, SCHEMA_VERSION, HistoryWriter, query_history
from pendulum_pi.analysis import Analysis
from pendulum_pi.config import Settings


def parts(tick_ms=20, tock_ms=25):
    return [(1000-tick_ms)*1000, tick_ms*1000, (1000-tock_ms)*1000, tock_ms*1000]


def phase_spread(point, metric, unit):
    return [point[f'{metric}_p{percentile:02d}_{unit}'] for percentile in (5, 25, 75, 95)]


def test_speed_magnitude_harmonic_amplitude_and_mean_of_individual_inverses():
    motion = MotionEstimator()
    motion.observe(0, parts())
    first = motion.snapshot(True)
    assert first['latest']['tick_velocity_mm_s'] == pytest.approx(189.5)
    assert first['latest']['tock_velocity_mm_s'] == pytest.approx(151.6)
    assert first['latest']['tick_amplitude_deg'] == pytest.approx(math.degrees(189.5 / (math.pi * 1242)))
    motion.observe(1, parts(40, 50))
    result = motion.snapshot(True)
    assert result['mean']['tick_velocity_mm_s'] == pytest.approx((189.5 + 94.75) / 2)
    assert result['mean']['tick_velocity_mm_s'] != pytest.approx(3.79 / .030)
    assert result['count'] == 2 and result['learning']
    assert all(v is None for v in motion.snapshot(True, True)['mean'].values())
    assert motion.snapshot(False)['latest']['tick_velocity_mm_s'] is None


def test_station_geometry_supports_one_second_period_and_velocity_without_radius():
    intervals = [480000, 20000, 475000, 25000]
    motion = MotionEstimator()
    motion.observe(100, intervals)
    assert not motion.snapshot(True)['available']
    motion.configure((5.2, None))
    motion.observe(101, intervals)
    speed_only = motion.snapshot(True)
    assert speed_only['mean']['tick_velocity_mm_s'] == pytest.approx(260)
    assert speed_only['mean']['tick_amplitude_deg'] is None
    motion.configure((5.2, 248.5))
    assert not motion.snapshot(True)['available']
    motion.observe(102, intervals)
    calibrated = motion.snapshot(True)
    assert motion.extended == 102
    assert calibrated['count'] == 1
    assert calibrated['mean']['tick_amplitude_deg'] == pytest.approx(math.degrees(260 / (2 * math.pi * 248.5)))


def test_cycle_medians_use_latest_window_and_compare_like_directions():
    motion = MotionEstimator()
    for seq in range(4, 65):
        # Tock is always faster: an alternating baseline must not be identified
        # as the impulse. The true repeating increase is at tick phase ten.
        phase = seq % 15
        motion.observe(seq, parts(18 if phase >= 5 else 20, 10))
    state = motion.snapshot(True)
    assert state['cycle']['complete_cycles'] == 4
    assert state['cycle']['candidate_phase'] == 10
    assert {point['count'] for point in state['cycle']['points']} == {4, 5}
    assert state['cycle']['points'][10]['side'] == 'tick'
    assert state['cycle']['points'][11]['side'] == 'tock'
    for seq in range(65, 700):
        motion.observe(seq, parts())
    state = motion.snapshot(True)
    assert len(motion.samples) == 300 and state['count'] == 300
    assert state['cycle']['complete_cycles'] == 20
    assert state['cycle']['candidate_phase'] is None
    assert not state['learning']


def test_cycle_velocity_and_amplitude_percentiles_interpolate_individual_measurements():
    motion = MotionEstimator()
    measurements = {1: (40, 1100000), 16: (20, 1000000), 31: (10, 900000)}
    for seq in range(32):
        tick_ms, half_us = measurements.get(seq, (30, 1000000))
        motion.observe(seq, [half_us - tick_ms * 1000, tick_ms * 1000,
                             half_us - 25000, 25000])

    points = motion.snapshot(True)['cycle']['points']
    tick, tock = points[2:4]
    assert tick['count'] == 3
    assert tick['velocity_mm_s'] == pytest.approx(189.5)
    assert phase_spread(tick, 'velocity', 'mm_s') == pytest.approx(
        [104.225, 142.125, 284.25, 360.05])

    # The full periods differ, so scaling velocity percentiles by the median
    # period would give different bounds from the individual amplitudes.
    amplitude_unit = math.degrees(94.75 / (2 * math.pi * 1242))
    assert tick['amplitude_deg'] == pytest.approx(4.0 * amplitude_unit)
    assert phase_spread(tick, 'amplitude', 'deg') == pytest.approx(
        [value * amplitude_unit for value in (2.38, 3.1, 5.6, 6.88)])
    assert phase_spread(tock, 'velocity', 'mm_s') == pytest.approx([151.6] * 4)

    for available, stale in ((False, False), (True, True)):
        for point in motion.snapshot(available, stale)['cycle']['points']:
            assert point['count'] == point['half_period_count'] == 0
            assert phase_spread(point, 'velocity', 'mm_s') == [None] * 4
            assert phase_spread(point, 'amplitude', 'deg') == [None] * 4
            assert phase_spread(point, 'half_period', 'us') == [None] * 4


def test_cycle_starts_at_fifteen_swings_for_any_sequence_origin_and_rolls_at_three_hundred():
    for start in range(15):
        motion = MotionEstimator()
        for seq in range(start, start + 14):
            motion.observe(seq, parts())
        assert not motion.snapshot(True)['cycle']['ready']
        motion.observe(start + 14, parts())
        cycle = motion.snapshot(True)['cycle']
        assert cycle['ready'] and cycle['sample_count'] == 15 and cycle['learning']
        assert all(point['count'] == 1 for point in cycle['points'])
        assert cycle['timing_counts'] == {'tick': 14, 'tock': 15}
        assert cycle['points'][(start % 15) * 2]['half_period_count'] == 0
        for point in cycle['points']:
            assert point['velocity_mm_s'] is not None and point['amplitude_deg'] is not None
            assert (point['half_period_us'] is not None) == (point['half_period_count'] == 1)
            assert phase_spread(point, 'velocity', 'mm_s') == [None] * 4
            assert phase_spread(point, 'amplitude', 'deg') == [None] * 4
            assert phase_spread(point, 'half_period', 'us') == [None] * 4
        for seq in range(start + 15, start + 301):
            motion.observe(seq, parts())
        cycle = motion.snapshot(True)['cycle']
        assert cycle['sample_count'] == 300 and not cycle['learning']
        assert cycle['timing_counts'] == {'tick': 300, 'tock': 300}
        assert all(point['count'] == point['half_period_count'] == 20 for point in cycle['points'])


def test_midpoint_pattern_uses_pooled_direction_medians_and_linear_percentiles():
    motion = MotionEstimator()
    # Fixed blocks but different exit-half baselines and 15-position patterns.
    for seq in range(31):
        phase = seq % 15
        drift = (seq // 15) * 12
        motion.observe(seq, [980000 + phase * 100 + drift, 20000,
                             975000 - phase * 30 + drift, 25000])
    cycle = motion.snapshot(True)['cycle']
    # tick midpoint adds 2.5 ms; tock subtracts 2.5 ms.
    assert motion.samples[1][5] == pytest.approx(1002600)
    assert motion.samples[1][6] == pytest.approx(997470)
    assert motion.samples[0][5] is None
    ticks = [row[5] for row in motion.samples if row[5] is not None]
    tocks = [row[6] for row in motion.samples]
    from statistics import median
    assert cycle['direction_medians_us'] == {'tick': median(ticks), 'tock': median(tocks)}
    phase_one_tick = cycle['points'][2]
    assert phase_one_tick['half_period_deviation_us'] == pytest.approx(1002606 - median(ticks))
    assert phase_spread(phase_one_tick, 'half_period', 'us') == pytest.approx(
        [value - median(ticks) for value in (1002600.6, 1002603, 1002609, 1002611.4)])
    assert phase_spread(cycle['points'][3], 'half_period', 'us') == pytest.approx(
        [value - median(tocks) for value in (997470.6, 997473, 997479, 997481.4)])
    # The first tick has no midpoint, even when optical speeds are available.
    phase_zero_tick = cycle['points'][0]
    assert phase_zero_tick['count'] == 3 and phase_zero_tick['half_period_count'] == 2
    # A new window excludes old ends, including their contribution to baseline.
    for seq in range(31, 350):
        motion.observe(seq, parts())
    cycle = motion.snapshot(True)['cycle']
    assert cycle['direction_medians_us'] == {'tick': 1002500, 'tock': 997500}
    assert all(point['half_period_deviation_us'] == 0 for point in cycle['points'])
    assert all(phase_spread(point, 'half_period', 'us') == [0] * 4 for point in cycle['points'])
    assert all(point['half_period_us'] is None for point in motion.snapshot(True, True)['cycle']['points'])
    motion.observe(351, parts())
    assert motion.samples[0][5] is None
    assert not motion.snapshot(True)['cycle']['ready']


def test_midpoint_pattern_never_invents_old_checkpoint_timing():
    from collections import deque
    motion = MotionEstimator()
    # A legacy row stores only sequence, two speeds and two amplitudes.
    legacy_rows = deque(maxlen=315)
    for seq in range(315):
        motion.observe(seq, parts(40, 50) if seq < 15 else parts())
        legacy_rows.append(motion.samples[-1][:5])
    motion.samples = legacy_rows
    state = motion.snapshot(True)
    assert state['cycle']['timing_counts'] == {'tick': 0, 'tock': 0}
    assert all(point['half_period_deviation_us'] is None for point in state['cycle']['points'])
    for point in state['cycle']['points']:
        assert point['count'] == 20
        assert phase_spread(point, 'half_period', 'us') == [None] * 4
        speed = 189.5 if point['side'] == 'tick' else 151.6
        assert phase_spread(point, 'velocity', 'mm_s') == pytest.approx([speed] * 4)
        assert phase_spread(point, 'amplitude', 'deg') == pytest.approx(
            [math.degrees(speed / (math.pi * 1242))] * 4)
    assert set(state['latest']) == set(FIELDS)
    motion.observe(315, parts())
    assert len(motion.samples) == 300
    assert motion.snapshot(True)['cycle']['timing_counts'] == {'tick': 1, 'tock': 1}


def test_wrap_duplicate_and_gaps_do_not_rotate_or_bridge_cycle():
    motion = MotionEstimator()
    for seq in range(2**32-5, 2**32+40):
        motion.observe(seq & 0xffffffff, parts())
    assert motion.extended == 2**32+39
    before = deepcopy(motion.__dict__)
    motion.observe(39, parts(30))
    assert motion.__dict__ == before
    motion.observe(41, parts())
    assert motion.snapshot(True)['count'] == 1
    assert motion.snapshot(True)['cycle']['complete_cycles'] == 0
    motion.observe(42, [0, 1, 1, 1])
    assert not motion.snapshot(True)['available']
    assert motion.snapshot(True)['revision'] == 1


@pytest.mark.parametrize('bad', [[-1, 1, 1, 1], [1, float('nan'), 1, 1],
                                 [1, 1, 1, 1], [700000, 300000, 980000, 20000]])
def test_unsupported_passages_are_unavailable(bad):
    motion = MotionEstimator()
    motion.observe(0, parts())
    motion.observe(1, bad)
    assert not motion.snapshot(True)['available']


def test_schema_three_migration_preserves_old_history_and_leaves_motion_missing(tmp_path):
    path = tmp_path / 'observatory-history.sqlite3'
    connection = _connect(path)
    old = dict(time=1800000000., session='s', segment='s', source='serial', quality={},
               window_period_s=2.)
    connection.execute('INSERT INTO observations(time,session,segment,source,payload) VALUES(?,?,?,?,?)',
                       (old['time'], 's', 's', 'serial', json.dumps(old)))
    # Recreate a genuine schema-three database, without new motion columns.
    for field in FIELDS:
        connection.execute(f'ALTER TABLE observations DROP COLUMN {field}')
        for prefix in ('min', 'max'):
            connection.execute(f'ALTER TABLE minutes DROP COLUMN {prefix}_{field}')
            connection.execute(f'ALTER TABLE minutes DROP COLUMN {prefix}_{field}_id')
    connection.execute('PRAGMA user_version=3')
    connection.commit(); connection.close()
    connection = _connect(path)
    assert connection.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    connection.close()
    points = query_history(tmp_path, old['time']-1, old['time']+1)['points']
    assert points[0]['window_period_s'] == 2.
    assert all(points[0][field] is None for field in FIELDS)
    assert points[0]['quality']['motion_learning']


def test_old_analysis_checkpoint_adds_motion_without_replaying_or_resetting_clock(tmp_path):
    config = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run', min_free_mb=0)
    worker = Analysis(config)
    try:
        worker.display.clock.blended_hz = 15999999.5
        old = worker.state()
        old['history']['_health']['schema_version'] = 3
        del old['models']['motion']; del old['models']['motion_model']
        worker.restore(old)
        assert worker.history.snapshot()['schema_version'] == SCHEMA_VERSION
        assert worker.display.clock.blended_hz == 15999999.5
        assert not worker.display.motion.samples
        worker.display.motion.observe(15, parts())
        saved = worker.state()
        worker.restore(saved)
        assert worker.state() == saved
        saved['models']['motion_model'] = 'unknown'
        with pytest.raises(ValueError, match='motion model'):
            worker.restore(saved)
    finally:
        worker.close()


def test_common_timebase_scale_cancels_from_amplitude_but_not_speed():
    a, b = MotionEstimator(), MotionEstimator()
    a.observe(0, parts())
    b.observe(0, [part * 1.001 for part in parts()])
    first, second = a.snapshot(True)['latest'], b.snapshot(True)['latest']
    assert second['tick_velocity_mm_s'] == pytest.approx(first['tick_velocity_mm_s'] / 1.001)
    assert second['tick_amplitude_deg'] == pytest.approx(first['tick_amplitude_deg'])


def test_motion_history_persists_and_uses_independent_gaps(tmp_path):
    config = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run', min_free_mb=0)
    config.data_dir.mkdir()
    writer = HistoryWriter(config, sample_interval_seconds=1)
    connection = _connect(writer.path)
    motion = MotionEstimator()
    def point(seq):
        return dict(updated_monotonic=seq+1., observed_epoch=1800000000.+seq, source='demo',
                    ready=True, capture_stale=False, logging=dict(active=True, enabled=True, session='a'),
                    display=dict(available=True, stale=False, timebase='PPS',
                                 window=dict(period_us=2e6, elapsed_seconds=seq*2, learning=False),
                                 motion=motion.snapshot(True)))
    try:
        motion.observe(0, parts()); writer._write(connection, point(0), config)
        motion.observe(1, parts()); writer._write(connection, point(1), config)
        motion.observe(2, [0,1,1,1]); writer._write(connection, point(2), config)
        motion.observe(3, parts()); writer._write(connection, point(3), config)
        points = query_history(config.data_dir, 1799999999., 1800000004.)['points']
        assert points[0]['tick_velocity_mm_s'] == pytest.approx(189.5)
        assert points[0]['motion_geometry']['model'] == MODEL
        assert points[0]['quality']['motion_count'] == 1
        assert points[0]['continuity']['motion'] == points[1]['continuity']['motion']
        assert points[1]['continuity']['motion'] != points[3]['continuity']['motion']
        assert points[1]['continuity']['timing'] == points[3]['continuity']['timing']
        assert points[2]['tick_velocity_mm_s'] is None
    finally:
        connection.close()
