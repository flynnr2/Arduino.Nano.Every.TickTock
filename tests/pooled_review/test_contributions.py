"""Signed panels must conserve real sums and retain unanchored timing data."""
from pathlib import Path

import numpy as np
import pandas as pd

from pendulum_analysis.review.contributions import contribution_charts, contribution_cycles


def fixture_part(anchored=False):
    n = 60
    phase = np.arange(n) % 15
    # Distinct phase shapes and cycle offsets make references nontrivial.
    error = phase*11.-70.+np.repeat([0., 23., -31., 7.], 15)
    frame = pd.DataFrame(dict(sequence_extended=np.arange(n), phase15=phase,
        epoch=0, source_row=np.arange(1, n+1), calibrated_valid=True,
        full_pps_s=2.+error/1e6, elapsed_cycles=np.arange(n)*2e6,
        impulse_aligned=anchored))
    return dict(id="part-0006", frame=frame, settings=dict(swing_period_s=2., nominal_hz=1e6))


def test_signed_values_use_epoch_phase_medians_and_real_cycle_sums():
    part = fixture_part()
    result, = contribution_cycles(part)
    table, a = result["table"], result["cycle"]["phases"]
    np.testing.assert_allclose(table.cycle_error_vs_nominal_us, a.sum(axis=1))
    np.testing.assert_allclose(result["departures"], a-np.median(a, axis=0))
    np.testing.assert_allclose(table.cycle_error_vs_phase_medians_us,
                               a.sum(axis=1)-np.median(a, axis=0).sum(), atol=1e-10)
    assert not result["anchored"]
    assert len(table) == 4


def test_cycle_exclusions_and_source_gaps_break_runs_without_loss_of_valid_cycles():
    part = fixture_part(True)
    # Invalidate the second 15-period group; the later two stay eligible.
    part["frame"].loc[20, "calibrated_valid"] = False
    # A source break must also split the two later consecutive-sequence cycles.
    part["frame"].loc[45:, "source_row"] += 3
    result, = contribution_cycles(part)
    assert result["table"].start_seq.tolist() == [0, 30, 45]
    assert result["table"].continuity_run.tolist() == [0, 1, 2]
    assert result["anchored"]


def test_separate_epochs_get_their_own_phase_reference():
    part = fixture_part()
    part["frame"].loc[30:, "epoch"] = 1
    results = contribution_cycles(part)
    assert [r["epoch"] for r in results] == [0, 1]
    for result in results:
        np.testing.assert_allclose(result["departures"].sum(axis=0), np.zeros(15), atol=1e-9)


def test_both_distinct_panels_are_written_without_optional_native_products(tmp_path):
    part = fixture_part()
    html = contribution_charts(part, tmp_path)
    folder = tmp_path/"assets/charts/part-0006"
    nominal = folder/"signed_cycle_e0_nominal.png"
    comparison = folder/"signed_cycle_e0_comparison.png"
    assert nominal.is_file() and comparison.is_file()
    assert nominal.read_bytes() != comparison.read_bytes()
    assert "Signed contributions vs nominal" in html
    assert "Signed contributions vs segment phase medians" in html
    assert "Sequence-based phases only" in html
    assert "cannot locate the mechanical impulse" in html
    exported = pd.read_csv(folder/"signed_cycle_e0_values.csv.gz")
    assert len(exported) == 4
    assert len(list(folder.glob("*.png"))) == 2
