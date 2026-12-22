import numpy as np
import pytest

from pendulum_analysis.review.inputs import timing_parts
from pendulum_analysis.review.time_windows import TimeWindow, clip_parts, latest_rating_utc, resolve_window
from .test_alignment import odd_anchor_pair


AUDIT = dict(requested_start_utc="2024-02-01T00:00:00Z",
             requested_end_utc_exclusive="2024-03-02T00:00:00Z")


@pytest.mark.parametrize("preset, days", [("24h", 1), ("48h", 2), ("7d", 7), ("30d", 30), ("all", 30)])
def test_presets_anchor_at_audited_cutoff(preset, days):
    window = resolve_window(AUDIT, preset)
    assert window.end == 1709337600
    assert window.end - window.start == days * 86400


def test_custom_calendar_dates_include_last_day_and_timestamps_remain_exclusive():
    day = resolve_window(AUDIT, "custom", start="2024-02-29", end="2024-02-29")
    instant = resolve_window(AUDIT, "custom", start="2024-02-29T01:00+01:00", end="2024-03-01T00:00Z")
    assert day == instant
    overlapping = resolve_window(AUDIT, "custom", start="2024-01-31", end="2024-02-01")
    assert overlapping.end - overlapping.start == 2 * 86400
    with pytest.raises(ValueError, match="overlap"):
        resolve_window(AUDIT, "custom", start="2024-03-02", end="2024-03-02")
    with pytest.raises(ValueError):
        resolve_window(AUDIT, "custom", start="2024-02-29T12:00", end="2024-02-29")


def test_latest_rating_uses_identified_events_before_cutoff():
    events = [dict(kind="adjustment", event="Rating adjustment", receipt_utc=10),
              dict(kind="adjustment", event="Moved clock", receipt_utc=11),
              dict(type="rating", occurred_at=12)]
    assert latest_rating_utc(events, 12) == 10
    assert latest_rating_utc(events, 13) == 12


def test_clipped_borrowed_half_is_ineligible_even_for_exit_reference():
    frame, source = odd_anchor_pair()
    source["phase15"] = [0, 1]
    for data in (frame, source):
        data["raw_valid"] = data.calibrated_valid
        data["full_s"] = data.tick_half_s + data.tock_half_s
        data["elapsed_cycles"] = [0, 32_000_000]
    frame["receipt_utc"] = [100, 102]
    part = dict(id="test", settings={}, frame=frame, source_frame=source)
    clipped = clip_parts([part], TimeWindow("custom", 100, 102))
    for reference in ("midpoint", "exit"):
        result, = timing_parts(clipped, reference)
        f = result["frame"]
        assert f.source_row.tolist() == [2]
        assert not f.calibrated_valid.any()
        assert np.isnan(f.full_pps_s.iloc[0])
    assert frame.calibrated_valid.iloc[0]
    assert not clip_parts([part], TimeWindow("custom", 95, 100))


def test_midpoint_rechecks_preceding_passage_support_at_window_start():
    _, source = odd_anchor_pair()
    source["phase15"] = [0, 1]
    source["raw_valid"] = True
    source["full_s"] = source.tick_half_s + source.tock_half_s
    source["elapsed_cycles"] = [0, 32_000_000]
    # The acquisition file can carry different host labels from the matched
    # selection audit. Only the latter decides which source rows belong here.
    frame = source.assign(receipt_utc=[200, 202])
    part = dict(id="test", settings={}, frame=frame, source_frame=source.assign(receipt_utc=[100, 102]))
    clipped = clip_parts([part], TimeWindow("custom", 202, 204))
    midpoint, = timing_parts(clipped, "midpoint")
    exit_part, = timing_parts(clipped, "exit")
    assert midpoint["frame"].source_row.tolist() == [3]
    assert not midpoint["frame"].calibrated_valid.any()
    assert exit_part["frame"].calibrated_valid.all()
