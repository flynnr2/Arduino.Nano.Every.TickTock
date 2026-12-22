"""Resolve review windows against the audited UTC cutoff and select their source rows."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re


_DAYS = {"24h": 1, "48h": 2, "7d": 7, "30d": 30}
PRESETS = tuple(_DAYS)


def _epoch(value):
    if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    if not isinstance(value, str):
        raise ValueError("A UTC window bound must be a finite timestamp or an ISO date with timezone")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid UTC window bound") from exc
    if dt.utcoffset() is None:
        raise ValueError("UTC window bounds require an explicit timezone")
    return dt.timestamp()


def _custom_bound(value, *, closing=False):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        midnight = datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()
        return midnight + (86400 if closing else 0)
    return _epoch(value)


@dataclass(frozen=True)
class TimeWindow:
    preset: str
    start: float
    end: float

    def as_dict(self):
        return dict(preset=self.preset, start=self.start, end=self.end)


def latest_rating_utc(events, end):
    """Use only identified rating adjustments before the report cutoff."""
    cutoff = _epoch(end)
    eligible = []
    for event in events:
        kind = event.get("type") or event.get("kind")
        if kind != "rating" and not (kind == "adjustment" and
                re.search(r"\brating adjustment\b", event.get("event", ""), re.I)):
            continue
        when = event.get("occurred_at", event.get("receipt_utc"))
        if when is not None and (stamp := _epoch(when)) < cutoff:
            eligible.append(stamp)
    return max(eligible, default=None)


def resolve_window(audit, preset="7d", *, start=None, end=None, events=()):
    if not isinstance(preset, str):
        raise ValueError("Unknown time window")
    first = _epoch(audit["requested_start_utc"])
    cutoff = _epoch(audit["requested_end_utc_exclusive"])
    if preset == "custom":
        start, end = _custom_bound(start), _custom_bound(end, closing=True)
        if end <= first or start >= cutoff:
            raise ValueError("Custom bounds must overlap the audited UTC interval")
    elif preset in _DAYS:
        start, end = cutoff - _DAYS[preset] * 86400, cutoff
    elif preset == "all":
        start, end = first, cutoff
    elif preset == "since-rating":
        start, end = latest_rating_utc(events, cutoff), cutoff
        if start is None:
            raise ValueError("No recorded rating adjustment precedes this report cutoff")
    else:
        raise ValueError("Unknown time window")
    if start >= end:
        raise ValueError("The window start must precede its exclusive end")
    return TimeWindow(preset, start, end)


def clip_parts(parts, window):
    """Clip before projecting timing. Keep acquisition identity, order and invalid rows.

    Source frames may have a different UTC basis from the audited receipt table.
    Select by audited source row and exclude a re-pair whose other owner is outside.
    """
    selected = []
    for part in parts:
        original = part["frame"]
        keep = original.receipt_utc.ge(window.start) & original.receipt_utc.lt(window.end)
        if not keep.any():
            continue
        if keep.all():
            selected.append(part)
            continue
        frame = original.loc[keep].copy().reset_index(drop=True)
        frame["_review_row_index"] = keep.to_numpy().nonzero()[0]
        source = part.get("source_frame", original)
        if source.source_row.equals(original.source_row):
            source = source.iloc[keep.to_numpy()].copy().reset_index(drop=True)
        else:
            source = source.set_index("source_row", drop=False).loc[frame.source_row].reset_index(drop=True)
        for side in ("tick", "tock"):
            owner = side + "_source_row"
            if owner not in frame:
                continue
            outside = ~frame[owner].isin(source.source_row)
            if not outside.any():
                continue
            # Missing owners were already excluded in the archive. Record only
            # owners lost specifically at this review window's boundary.
            frame.loc[outside & frame[owner].notna(), "window_owner_excluded"] = True
            validity = [prefix + name for prefix in ("", "exit_", "midpoint_")
                        for name in ("raw_valid", "calibrated_valid")]
            frame.loc[outside, frame.columns.intersection(validity)] = False
            prefixes = (side + "_", "exit_" + side + "_", "midpoint_" + side + "_",
                        "full_", "exit_full_", "midpoint_full_")
            measurements = [name for name in frame if name.startswith(prefixes) and name.endswith("_s")]
            frame.loc[outside, measurements] = float("nan")
        selected.append(dict(part, frame=frame, source_frame=source))
    return selected
