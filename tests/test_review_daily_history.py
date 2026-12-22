"""Synthetic midnight boundaries and evidence-based daily statistic reuse."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review import daily_history as history
from pendulum_analysis.review.inputs import timing_parts


def recording(stamps, reference="exit"):
    n = len(stamps)
    frame = pd.DataFrame(dict(source_row=np.arange(n), seq=np.arange(n), epoch=0,
        sequence_extended=np.arange(n), phase15=np.arange(n) % 15, raw_valid=True,
        calibrated_valid=True, elapsed_cycles=np.arange(n)*32000000,
        edge0_tcb0=np.arange(n), edge4_tcb0=np.arange(1,n+1), receipt_utc=stamps,
        temperature_C=20. + np.arange(n)))
    for suffix in ("_s", "_pps_s"):
        for side in ("tick", "tock"):
            frame[side + "_half" + suffix] = 1.
            frame[side + "_blocked" + suffix] = .02
        frame["full" + suffix] = 2.
    return timing_parts([dict(id="part-0001", session="synthetic", frame=frame,
                        settings=dict(swing_period_s=2.))], reference)


def test_completed_days_reuse_across_extended_audit_and_regime():
    day = history.DAY
    profile = SimpleNamespace(name="generic", cycle_events=None)
    def build(stamps, end, previous=None, setting="A"):
        return history.build_daily_history(recording(stamps), profile,
            [dict(id=setting, start_utc=0, end_utc=end)], 0, end, previous=previous)
    first = build([1., 3., day+1.], day+60)
    final = build([1., 3., day+1., day+3.], day*2, first)
    assert final["reused_days"] == 1
    assert final["latest"] == final["days"][-1]
    assert final["latest"]["by_regime"]["A"] == dict(periods=2, measured_seconds=4., rate_s_day=0.)
    assert final["latest"]["temperature_C"] == 22.5
    assert build([1., 4., day+1., day+3.], day*2, final)["reused_days"] == 1
    assert build([1., 3., day+1., day+3.], day*2, final, "B")["reused_days"] == 0


def test_midpoint_boundary_and_rolling_window():
    day = history.DAY
    profile = SimpleNamespace(name="generic", cycle_events=None)
    result = history.build_daily_history(recording([1., 3., day-1., day+1., day+3.], "midpoint"),
                                        profile, [], 0., day+2.)
    assert result["days"][1]["recorded_rows"] == 1
    assert result["days"][1]["periods"] == 0
    assert result["latest"]["start_utc"] == 2.
    assert result["latest"]["periods"] == 2
    assert result["latest"]["rate_s_day"] == pytest.approx(0.)


def test_cycles_crossing_midnight_or_setting_change():
    day = history.DAY
    stamps = day - 8 + 2 * np.arange(30)
    regimes = [dict(id="A", start_utc=0., end_utc=day+30.),
               dict(id="B", start_utc=day+30., end_utc=2.*day)]
    result = history.build_daily_history(recording(stamps), SimpleNamespace(name="synchronome", cycle_events=15),
                                         regimes, 0., 2.*day)
    first, second = result["days"]
    assert first["recorded_rows"] == 4 and first["periods"] == 0
    assert second["eligible_rows"] == 26 and second["periods"] == 15
    assert set(second["by_regime"]) == {"unclassified"}
    assert second["arc_periods"] == 15 and second["arc_deg"] > 0
