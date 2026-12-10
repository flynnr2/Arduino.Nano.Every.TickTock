"""Independent edge arithmetic for optical midpoint intervals and provenance."""
import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.suite.common import Settings, U32
from pendulum_analysis.suite.timing import select_timing_reference


def source_frame(n=75):
    seq = np.arange(n, dtype=np.int64) + U32 - 10
    # Constant exit periods with changing beam traversal times; timestamps wrap.
    start = (U32 - 10_000_000 + np.arange(n, dtype=np.int64) * 32_000_000) % U32
    tick_block = 320_000 + np.arange(n) * 160
    tock_block = 400_000 + np.arange(n) * 320
    f = pd.DataFrame(dict(source_row=np.arange(n)+2, seq=seq % U32,
        sequence_extended=seq, epoch=0, phase15=np.arange(n)%15,
        elapsed_cycles=np.arange(n)*32_000_000., raw_valid=True,
        calibrated_valid=True, calibration_counter_segment=0))
    edges = [start, (start+16_000_000-tick_block)%U32,
             (start+16_000_000)%U32, (start+32_000_000-tock_block)%U32,
             (start+32_000_000)%U32]
    for i, values in enumerate(edges):
        f[f"edge{i}_tcb0"] = values
    for side, blocked in (("tick", tick_block), ("tock", tock_block)):
        for suffix, hz in (("_s", 16e6), ("_pps_s", 16_000_016.)):
            f[side+"_blocked"+suffix] = blocked / hz
            f[side+"_open"+suffix] = (16_000_000-blocked) / hz
            f[side+"_half"+suffix] = 16_000_000 / hz
    for suffix in ("_s", "_pps_s"):
        f["full"+suffix] = f["tick_half"+suffix] + f["tock_half"+suffix]
    return f


def test_default_and_validation():
    assert Settings().timing_reference == "midpoint"
    with pytest.raises(ValueError, match="timing_reference"):
        Settings(timing_reference="BDC")


def test_midpoints_match_independent_unwrapped_edge_means_across_wrap():
    source = source_frame()
    before = source.copy(deep=True)
    f = select_timing_reference(source, source)
    # Independently reconstruct entry/exit passage midpoints in timer cycles.
    end_tick = np.arange(len(source))*32e6 + 16e6 - source.tick_blocked_s*16e6/2
    end_tock = np.arange(len(source))*32e6 + 32e6 - source.tock_blocked_s*16e6/2
    start_tick = end_tock.shift()
    for suffix, hz in (("_s", 16e6), ("_pps_s", 16_000_016.)):
        np.testing.assert_allclose(f["tick_half"+suffix], (end_tick-start_tick)/hz, equal_nan=True)
        np.testing.assert_allclose(f["tock_half"+suffix], (end_tock-end_tick)/hz)
        np.testing.assert_allclose(f["full"+suffix], (end_tock-start_tick)/hz, equal_nan=True)
        for side in ("tick", "tock"):
            np.testing.assert_array_equal(f[side+"_blocked"+suffix], source[side+"_blocked"+suffix])
            np.testing.assert_array_equal(f[side+"_open"+suffix], source[side+"_open"+suffix])
    assert not f.raw_valid.iloc[0] and f.raw_valid.iloc[1:].all()
    assert not f.calibrated_valid.iloc[0] and f.calibrated_valid.iloc[1:].all()
    np.testing.assert_allclose(f.midpoint_elapsed_cycles.iloc[1:], start_tick.iloc[1:])
    for col in ("source_row", "seq", "phase15", *[f"edge{i}_tcb0" for i in range(5)]):
        pd.testing.assert_series_equal(f[col], source[col])
    pd.testing.assert_frame_equal(source, before)


@pytest.mark.parametrize("kind", ["gap", "reset", "chain", "invalid", "pps_segment", "pps_missing"])
def test_boundary_support_never_crosses_missing_or_unsupported_passage(kind):
    source = source_frame()
    if kind == "gap":
        source = source.drop(index=20).reset_index(drop=True)
        affected = 20
    else:
        affected = 21
        if kind == "reset": source.loc[21:, "epoch"] = 1
        if kind == "chain": source.loc[21, "edge0_tcb0"] += 1
        if kind == "invalid": source.loc[20, "raw_valid"] = False
        if kind == "pps_segment": source.loc[21:, "calibration_counter_segment"] = 1
        if kind == "pps_missing":
            source.loc[20, "calibrated_valid"] = False
            source.loc[20, "tock_blocked_pps_s"] = np.nan
    f = select_timing_reference(source, source)
    if kind in ("pps_segment", "pps_missing"):
        assert f.raw_valid.iloc[affected]
    else:
        assert not f.raw_valid.iloc[affected]
    if kind != "invalid": assert not f.calibrated_valid.iloc[affected]
    assert f.raw_valid.iloc[affected+1]
    assert f.calibrated_valid.iloc[affected+1]


def test_exit_is_exact_and_switching_is_idempotent():
    source = source_frame()
    midpoint = select_timing_reference(source, source)
    exit_frame = select_timing_reference(midpoint, source, "exit")
    for col in ("raw_valid", "calibrated_valid", "elapsed_cycles", "full_s", "full_pps_s", "tick_half_s", "tock_half_pps_s"):
        pd.testing.assert_series_equal(exit_frame[col], source[col])
    pd.testing.assert_frame_equal(midpoint, select_timing_reference(exit_frame, source))


def odd_pair(source):
    f = source.copy()
    f["tick_source_row"] = source.source_row.shift(-1)
    f["tock_source_row"] = source.source_row
    f["tick_phase30"] = 2*f.phase15+1
    f["tock_phase30"] = 2*f.phase15
    f["elapsed_cycles"] += source.tick_half_s*16e6
    for suffix in ("_s", "_pps_s"):
        for component in ("half", "open", "blocked"):
            f["tick_"+component+suffix] = source["tick_"+component+suffix].shift(-1)
        f["full"+suffix] = f["tick_half"+suffix]+f["tock_half"+suffix]
    f.loc[len(f)-1, ["raw_valid", "calibrated_valid"]] = False
    return f


def test_odd_pair_uses_its_own_boundary_blocks_and_frozen_phases():
    source = source_frame()
    f = odd_pair(source)
    m = select_timing_reference(f, source)
    assert m.calibrated_valid.iloc[:-1].all()  # first start block is in this source row
    assert not m.calibrated_valid.iloc[-1]
    expected = f.exit_full_pps_s if "exit_full_pps_s" in f else f.full_pps_s
    expected = expected - (f.tick_blocked_pps_s-source.tick_blocked_pps_s)/2
    np.testing.assert_allclose(m.full_pps_s, expected, equal_nan=True)
    pd.testing.assert_series_equal(m.tick_phase30, f.tick_phase30)
    pd.testing.assert_series_equal(m.tock_phase30, f.tock_phase30)
    np.testing.assert_allclose(m.elapsed_cycles, f.elapsed_cycles-source.tick_blocked_s*16e6/2)


@pytest.mark.parametrize("odd", [False, True])
def test_motion_passage_times_do_not_move_when_interval_reference_changes(odd):
    from pendulum_analysis.suite.time_series import cycle_series
    from pendulum_analysis.suite.motion import motion_analysis
    source = source_frame()
    paired = odd_pair(source) if odd else source
    frames = [select_timing_reference(paired, source, ref) for ref in ("midpoint", "exit")]
    results = []
    for f in frames:
        blocks, _, meta = cycle_series(f, Settings())
        tables, _ = motion_analysis(f, blocks, Settings(), meta["evolution_bin_seconds"])
        results.append(tables["swing_motion_observations"])
    shared = frames[0].calibrated_valid & frames[1].calibrated_valid
    for side in ("tick", "tock"):
        np.testing.assert_allclose(results[0].loc[shared, side+"_time_s"], results[1].loc[shared, side+"_time_s"])
        np.testing.assert_allclose(results[0].loc[shared, side+"_velocity_mm_s"], results[1].loc[shared, side+"_velocity_mm_s"])
