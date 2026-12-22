import numpy as np
import pandas as pd
import pytest
from pendulum_analysis.pps.timescale import TimescaleConfig, build_timescale, U32


def pps(t, hz=16_000_016., start=1000, seq=None):
    tick = np.rint(start+np.asarray(t)*hz).astype(np.int64)%U32
    return pd.DataFrame(dict(seq=np.arange(len(t)) if seq is None else seq, edge_tcb0=tick,
        cap16=(tick+8)%65536, latency16=97, now32=(tick+97)%U32, gps_status=2, drop_pps=0))


def edges(t, hz=16_000_016., start=1000):
    return np.rint(start+np.asarray(t)[:, None]*hz+np.arange(5)*hz/2)%U32


@pytest.mark.parametrize('start', [1000, U32-20_000_000])
@pytest.mark.parametrize('swing_start', [-4, 4])
def test_alignment_uses_hardware_overlap_and_wrap(start, swing_start):
    scale = build_timescale(pps(np.arange(100), start=start))
    t = np.arange(swing_start, 105, 2)
    out = scale.calibrate_ticks(edges(t, start=start))
    expected = (t >= 0) & (t+2 <= 99)
    assert out.calibration_valid.tolist() == expected.tolist()
    np.testing.assert_allclose(out.loc[expected, 'period_s'], 2, atol=1e-10)


@pytest.mark.parametrize("extra", [.0002, .002, .998])
@pytest.mark.parametrize("start", [1000, U32 - 80 * 16_000_000])
def test_locked_extra_does_not_bias_calibration_or_bridge_candidates(extra, start):
    times = np.insert(np.arange(160, dtype=float), 80, 79 + extra)
    frame = pps(times, hz=16_000_000, start=start)
    scale = build_timescale(frame)
    # Every raw row has LOCKED state before capture, even the rejected extra.
    assert scale.observations.locked.all() and len(scale.observations) == len(frame)
    assert np.flatnonzero(~scale.observations.calibration_interval_valid).tolist() == [0, 80, 81]
    assert len(scale.runs) == 2
    periods = scale.calibrate_ticks(edges([76, 78, 80], hz=16_000_000, start=start))
    assert periods.calibration_valid.tolist() == [True, False, True]
    np.testing.assert_allclose(periods.period_s.iloc[[0, 2]], 2., atol=1e-12)
    np.testing.assert_allclose(scale.observations.frequency_hz.dropna(), 16_000_000, atol=1e-7, rtol=0)


@pytest.mark.parametrize("error", [-20_001, -20_000, 20_000, 20_001])
def test_interval_gate_uses_learned_clock_inclusive_limits(error):
    # Late attachment to a stable offset oscillator, then one phase step.
    frame = pps(np.arange(80), hz=16_025_000)
    for name in ("edge_tcb0", "now32"):
        frame.loc[40:, name] = (frame.loc[40:, name] + error) % U32
    scale = build_timescale(frame)
    assert scale.observations.calibration_interval_valid.iloc[1:40].all()
    assert bool(scale.observations.calibration_interval_valid.iloc[40]) == (abs(error) <= 20_000)


def test_missing_pulses_keep_counter_continuity_but_exclude_gap():
    t = np.r_[np.arange(30), np.arange(33, 80)]
    scale = build_timescale(pps(t))
    assert scale.observations.counter_segment.nunique() == 1
    assert not scale.observations.cadence_valid.iloc[30]
    out = scale.calibrate_ticks(edges([26, 28, 30, 32, 34, 36]))
    assert out.calibration_valid.tolist() == [True, False, False, False, True, True]


def test_lock_and_drop_failures_never_bridged():
    d = pps(np.arange(100))
    d.loc[:9, 'gps_status'] = 1
    d.loc[50:, 'drop_pps'] = 1
    scale = build_timescale(d)
    out = scale.calibrate_ticks(edges([4, 12, 48, 50, 54]))
    assert out.calibration_valid.tolist() == [False, True, False, True, True]


def test_reset_epochs_are_not_local_parser_keys():
    d = pd.concat([pps(np.arange(80)), pps(np.arange(80))], ignore_index=True)
    d['epoch'] = 100  # deliberately useless parser metadata
    scale = build_timescale(d)
    assert scale.observations.counter_segment.nunique() == 2
    out = scale.calibrate_ticks(edges([4, 6, 8]))
    assert not out.calibration_valid.any()
    assert out.alignment_reason.eq('ambiguous_hardware_overlap').all()


def test_unequal_reset_coverage_cannot_establish_counter_epoch_identity():
    # The old boot covers one more complete swing than the new boot. Choosing
    # the maximum overlap would incorrectly calibrate the new boot from the old
    # clock, including the new boot's unlocked acquisition period.
    old = pps(np.arange(120))
    new = pps(np.arange(80))
    new.loc[:9, 'gps_status'] = 1
    scale = build_timescale(pd.concat([old, new], ignore_index=True))
    out = scale.calibrate_ticks(edges(np.arange(0, 80, 2)))
    assert not out.calibration_valid.any()
    assert out.alignment_reason.eq('ambiguous_hardware_overlap').all()


def test_disjoint_reset_ranges_still_allow_unique_counter_epoch_alignment():
    old = pps(np.arange(80))
    new = pps(np.arange(80), start=2_000_000_000)
    scale = build_timescale(pd.concat([old, new], ignore_index=True))
    out = scale.calibrate_ticks(edges([4, 6, 8], start=2_000_000_000))
    assert out.calibration_valid.all()
    assert out.counter_segment.eq(1).all()
    np.testing.assert_allclose(out.period_s, 2, atol=1e-10)


def test_quadratic_phase_fit_recovers_drift_without_injecting_pulse_jitter():
    t = np.arange(200)
    d = pps(t)
    phase = np.rint(.1*t*t+20*(-1.)**t).astype(int)
    d.edge_tcb0 += phase
    d.now32 += phase
    scale = build_timescale(d)
    f = scale.observations.frequency_hz.to_numpy()
    np.testing.assert_allclose(f[30:-30], 16_000_016+.2*t[30:-30], atol=.01)
    assert np.std(np.diff(d.edge_tcb0)-16_000_016-.2*t[1:]) > 30
    assert scale.metadata['window_seconds'] == 61


def test_short_or_malformed_input_has_no_calibration():
    d = pps(np.arange(3))
    scale = build_timescale(d)
    assert not scale.calibrate_ticks(edges([0])).calibration_valid.any()
    d.loc[1, 'now32'] += 1
    assert not build_timescale(d).observations.calibration_interval_valid.any()


def test_config_rejects_invalid_window():
    with pytest.raises(ValueError):
        TimescaleConfig(window_seconds=2)


def test_diagnostic_timeline_missing_pulse_is_not_a_counter_reset():
    from pendulum_analysis.pps.core import reconstruct_timeline
    _, _, _, segment, ambiguous = reconstruct_timeline([1, 2, 3], [1000, 32_001_032, 48_001_048], 16_000_000)
    assert segment.tolist() == [0, 0, 0]
    assert not ambiguous.any()


def test_multiwrap_sequence_gap_is_unwrapped_but_not_calibrated():
    t = np.r_[np.arange(20), np.arange(620, 650)]
    scale = build_timescale(pps(t, seq=t))
    assert scale.observations.counter_segment.nunique() == 1
    assert scale.observations.interval_cycles.iloc[20] == 601*16_000_016
    assert not scale.observations.calibration_interval_valid.iloc[20]


def test_nonmonotonic_first_edge_cannot_corrupt_overlap_search():
    scale = build_timescale(pps(np.arange(80)))
    raw = edges([10, 12, 14, 16])
    # Ordered inside its row, but incorrectly starts behind the previous swing.
    raw[1, 0] = 1000+9*16_000_016
    out = scale.calibrate_ticks(raw)
    assert out.calibration_valid.tolist() == [True, False, True, True]
    assert out.alignment_reason.iloc[1] == 'invalid_swing_timestamp'
    np.testing.assert_allclose(out.loc[out.calibration_valid, 'period_s'], 2, atol=1e-10)


def test_empty_pps_has_explicit_error():
    with pytest.raises(ValueError, match='no data records'):
        build_timescale(pd.DataFrame())


def labelled_pps(t, **kwargs):
    frame = pps(t, **kwargs)
    frame['pps_utc'] = (pd.Timestamp('2026-11-02T00:00:00Z') +
                        pd.to_timedelta(t, unit='s')).strftime('%Y-%m-%dT%H:%M:%SZ')
    frame['pps_utc_source'] = 'nmea_rmc'
    return frame


def test_edge_utc_uses_all_five_existing_ticks_across_multiple_wraps():
    t = np.arange(700)
    scale = build_timescale(labelled_pps(t, start=U32-20_000_000))
    starts = np.arange(2.125, 696, 2)
    out = scale.calibrate_ticks(edges(starts, start=U32-20_000_000))
    assert out.utc_valid.all()
    assert out.utc_basis.eq('pps_utc:nmea_rmc').all()
    for j in range(5):
        expected = pd.Timestamp('2026-11-02T00:00:00Z') + pd.to_timedelta(starts+j*.5, unit='s')
        # Quantisation is at the original capture tick, around 62.5 ns.
        error_ns = (out[f'edge{j}_utc'].array.asi8 - expected.astype('datetime64[ns, UTC]').asi8)
        assert abs(error_ns).max() <= 32
    assert scale.metadata['utc_labelled_captures'] == 700
    assert scale.metadata['utc_valid_intervals'] == 699


def test_edge_utc_does_not_depend_on_pi_receipt_or_frequency_lock():
    frame = labelled_pps(np.arange(30))
    frame['gps_status'] = 1
    frame['receipt_utc'] = '1999-01-01T00:00:00Z'
    out = build_timescale(frame).calibrate_ticks(edges([4.25, 6.25]))
    assert not out.calibration_valid.any()
    assert out.utc_valid.all()
    assert out.edge0_utc.iloc[0] == pd.Timestamp('2026-11-02T00:00:04.250Z')


@pytest.mark.parametrize('bad_label', ['', 'invalid', '2026-11-02T00:00:10',
                                      '2026-11-02T00:00:10.500Z', '1234567890',
                                      '3000-01-01T00:00:10Z', '1600-01-01T00:00:10Z',
                                      '2026-11-02T00:00:60Z', '2026-11-02T00:00:61Z',
                                      '2026-02-30T00:00:10Z'])
def test_missing_or_malformed_utc_is_blank_without_bridging(bad_label):
    frame = labelled_pps(np.arange(30))
    frame.loc[10, 'pps_utc'] = bad_label
    out = build_timescale(frame).calibrate_ticks(edges([8.25, 10.25, 12.25]))
    assert out.utc_valid.tolist() == [False, False, True]
    assert pd.isna(out.edge2_utc.iloc[0])  # 9.25 s, before the missing label
    assert pd.isna(out.edge0_utc.iloc[1])  # 10.25 s, after the missing label
    assert out.edge0_utc.iloc[0] == pd.Timestamp('2026-11-02T00:00:08.250Z')
    assert out.calibration_valid.all()  # UTC absence does not remove metrology


def test_older_recordings_without_labels_keep_calibration_and_blank_utc():
    out = build_timescale(pps(np.arange(30))).calibrate_ticks(edges([4, 6]))
    assert out.calibration_valid.all()
    assert not out.utc_valid.any()
    assert out.filter(regex=r'^edge\d_utc$').isna().all().all()
    assert out.utc_reason.eq('no_utc_labels').all()


def test_compact_pps_keeps_calibration_and_utc():
    frame = labelled_pps(np.arange(30))
    reference = build_timescale(frame).calibrate_ticks(edges([4.25, 6.25]))
    frame = frame.assign(cap16='', latency16=None, now32=np.nan)
    scale = build_timescale(frame)
    assert scale.observations.capture_witness_status.eq('unavailable').all()
    pd.testing.assert_frame_equal(scale.calibrate_ticks(edges([4.25, 6.25])), reference)


@pytest.mark.parametrize('witness', [('1', '', ''), ('bad', '', ''), ('NaN', '', '')])
def test_present_invalid_pps_witness_blocks_both_adjacent_intervals(witness):
    frame = labelled_pps(np.arange(30)).assign(cap16='', latency16='', now32='')
    frame.loc[10, ['cap16', 'latency16', 'now32']] = witness
    scale = build_timescale(frame)
    assert scale.observations.capture_witness_status.iloc[10] == 'invalid_fields'
    assert not scale.observations.loc[10:11, 'calibration_interval_valid'].any()
    assert not scale.observations.loc[10:11, 'utc_interval_valid'].any()


@pytest.mark.parametrize('field,value', [('pps_utc_source', ''), ('pps_utc_source', 'unknown'),
                                        ('pps_utc', '2026-11-02T00:00:11Z'),
                                        ('now32', 0)])
def test_bad_pps_anchor_source_second_or_capture_blocks_utc(field, value):
    frame = labelled_pps(np.arange(30))
    frame.loc[10, field] = value
    out = build_timescale(frame).calibrate_ticks(edges([8.25, 10.25, 12.25]))
    assert out.utc_valid.tolist() == [False, False, True]


def test_utc_does_not_bridge_missing_pulse_or_capture_drops():
    frame = labelled_pps(np.r_[np.arange(10), np.arange(11, 30)])
    out = build_timescale(frame).calibrate_ticks(edges([8.25, 10.25, 12.25]))
    assert out.utc_valid.tolist() == [False, False, True]
    frame = labelled_pps(np.arange(30))
    frame.loc[10:, 'drop_pps'] = 1
    out = build_timescale(frame).calibrate_ticks(edges([8.25, 10.25, 12.25]))
    assert out.utc_valid.tolist() == [False, True, True]


def test_utc_has_no_extrapolation_or_ambiguous_reset_guess():
    frame = labelled_pps(np.arange(30))
    out = build_timescale(frame).calibrate_ticks(edges([-2, 28, 30]))
    assert not out.utc_valid.any()
    assert pd.isna(out.edge4_utc.iloc[1])
    repeated = pd.concat([frame, frame], ignore_index=True)
    out = build_timescale(repeated).calibrate_ticks(edges([4, 6]))
    assert not out.utc_valid.any()
    assert out.utc_reason.eq('ambiguous_hardware_overlap').all()


def test_exact_labelled_edge_can_use_preceding_supported_interval():
    frame = labelled_pps(np.arange(30))
    frame.loc[11, 'pps_utc'] = ''
    out = build_timescale(frame).calibrate_ticks(edges([8]))
    assert out.edge4_utc.iloc[0] == pd.Timestamp('2026-11-02T00:00:10Z')
    assert out.utc_valid.all()


def test_short_labelled_capture_can_supply_utc_without_a_frequency_fit():
    out = build_timescale(labelled_pps(np.arange(3))).calibrate_ticks(edges([0]))
    assert out.utc_valid.all()
    assert not out.calibration_valid.any()
    assert out.edge4_utc.iloc[0] == pd.Timestamp('2026-11-02T00:00:02Z')
