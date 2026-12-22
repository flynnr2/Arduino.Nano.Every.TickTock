"""Reusable UTC-day performance statistics from audited, reference-selected inputs."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from .inputs import timing_parts
from .time_windows import TimeWindow, clip_parts, latest_rating_utc
from .trends import local_trends, rate

DAY = 86400
SCHEMA = "pendulum-daily-history.v1"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _rows(frame):
    return pd.util.hash_pandas_object(frame, index=False).to_numpy()


def _inventory(parts):
    """Scan each recording once, including original and re-paired input evidence."""
    buckets = defaultdict(list)
    for part in parts:
        frame = part["frame"]
        source = part.get("source_frame", frame)
        if not source.source_row.equals(frame.source_row):
            source = source.set_index("source_row", drop=False).loc[frame.source_row]
        evidence = np.column_stack((_rows(frame), _rows(source)))
        recording = _digest([part["session"], part["settings"], list(frame.columns), list(source.columns)])
        stamps = frame.receipt_utc.to_numpy()
        for day, positions in frame.groupby(np.floor(stamps / DAY), sort=False).indices.items():
            buckets[int(day)].append((part, recording, stamps[positions], evidence[positions]))
    return buckets


def _metrics(series, target):
    periods = int(series.n.sum())
    duration = float(series.duration.sum())
    return dict(periods=periods, measured_seconds=duration,
                rate_s_day=float(rate(series, target)) if duration > 0 else None)


def _summarise(parts, profile, regimes, start, end, target):
    clipped = clip_parts(parts, TimeWindow("custom", start, end))
    series = []
    eligible = rows = temp_rows = 0
    temp_sum = 0.
    originals = {part["id"]: part for part in parts}
    for part in clipped:
        if part is not originals[part["id"]]:
            part, = timing_parts([part], part["settings"]["timing_reference"])
        frame = part["frame"]
        rows += len(frame)
        eligible += int(frame.calibrated_valid.sum())
        if "temperature_C" in frame:
            temperatures = frame.loc[frame.calibrated_valid, "temperature_C"].dropna()
            temperatures = temperatures[np.isfinite(temperatures)]
            temp_rows += len(temperatures)
            temp_sum += float(temperatures.sum())
        series.append(local_trends(part, profile, regimes))
    data = pd.concat(series, ignore_index=True) if series else pd.DataFrame(
        columns=["n", "duration", "arc", "regime"])
    arcs = data.loc[data.arc.notna() & np.isfinite(data.arc.astype(float))]
    arc_periods = int(arcs.n.sum())
    return dict(start_utc=start, end_utc=end,
                day=datetime.fromtimestamp(start, timezone.utc).date().isoformat(),
                recorded_rows=rows, eligible_rows=eligible, **_metrics(data, target),
                temperature_rows=temp_rows, temperature_C=temp_sum / temp_rows if temp_rows else None,
                arc_periods=arc_periods, arc_deg=float((arcs.arc * arcs.n).sum() / arc_periods) if arc_periods else None,
                by_regime={key: _metrics(group, target) for key, group in data.groupby("regime")})


def build_daily_history(parts, profile, regimes, start, end, *, previous=None, target=None):
    """Reuse matching day summaries from an authenticated prior history object."""
    if not start < end:
        raise ValueError("Daily history needs an increasing audited interval")
    target = float(parts[0]["settings"]["swing_period_s"] if target is None else target)
    directory = Path(__file__).parent
    sources = [Path(__file__), directory / "trends.py", directory / "inputs.py", directory / "time_windows.py",
               directory.parent / "suite/timing.py"]
    implementation = _digest([SCHEMA, pd.__version__, np.__version__, profile.name, profile.cycle_events,
                              target, [hashlib.sha256(path.read_bytes()).hexdigest() for path in sources]])
    previous = previous or {}
    prior = {day["evidence"]: day for day in previous.get("days", [])} if (
        previous.get("implementation") == implementation and previous.get("schema") == SCHEMA) else {}
    buckets = _inventory(parts)

    def calculate(left, right):
        left, right = float(left), float(right)
        active = {}
        evidence = []
        for day in range(math.floor(left / DAY), math.ceil(right / DAY)):
            for part, recording, stamps, hashes in buckets[day]:
                mask = (stamps >= left) & (stamps < right)
                if mask.any():
                    active[part["id"]] = part
                    evidence.append([day, recording, hashlib.sha256(hashes[mask].tobytes()).hexdigest()])
        applicable = [dict(id=r["id"], start_utc=max(left, r["start_utc"]), end_utc=min(right, r["end_utc"]))
                      for r in regimes if r["start_utc"] < right and r["end_utc"] > left]
        key = _digest([implementation, left, right, sorted(evidence), applicable])
        if key in prior:
            return prior[key], True
        return dict(_summarise(list(active.values()), profile, applicable, left, right, target), evidence=key), False

    days = []
    reused = 0
    for day in range(math.floor(start / DAY), math.ceil(end / DAY)):
        row, hit = calculate(max(start, day * DAY), min(end, (day + 1) * DAY))
        days.append(row)
        reused += hit
    latest_start = max(start, end - DAY)
    latest = days[-1] if days[-1]["start_utc"] == latest_start else calculate(latest_start, end)[0]
    return dict(schema=SCHEMA, implementation=implementation, days=days, latest=latest,
                reused_days=reused, computed_days=len(days) - reused)


def render_daily_history(history, events, destination):
    """Plot the measured daily means with gaps and rating changes visible."""
    import matplotlib.dates as mdates
    from matplotlib import pyplot as plt

    days = history["days"]
    timestamps = [datetime.fromtimestamp((d["start_utc"] + d["end_utc"]) / 2, timezone.utc) for d in days]
    start, end = days[0]["start_utc"], days[-1]["end_utc"]
    ratings = [stamp for e in events if (stamp := latest_rating_utc([e], end)) is not None and stamp >= start]
    fig, axes = plt.subplots(3, 1, figsize=(10, 5.4), sharex=True, layout="constrained")
    for axis, (key, title, colour) in zip(axes, (
        ("rate_s_day", "Rate (s/day)", "#006d77"),
        ("arc_deg", "Semi-amplitude (°)", "#684587"),
        ("temperature_C", "Temperature (°C)", "#965920"),
    )):
        values = [d[key] if d[key] is not None else np.nan for d in days]
        axis.plot(timestamps, values, "o-", color=colour, markersize=3, linewidth=1)
        axis.set_ylabel(title)
        axis.grid(axis="y", alpha=.25)
        for stamp in ratings:
            axis.axvline(datetime.fromtimestamp(stamp, timezone.utc), color="#6b7078", linestyle="--", linewidth=.8)
    locator = mdates.AutoDateLocator(minticks=3, maxticks=8, tz=timezone.utc)
    axes[-1].xaxis.set_major_locator(locator)
    axes[-1].xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator, tz=timezone.utc))
    axes[-1].set_xlabel("Receipt date (GMT)")
    axes[-1].set_xlim(datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc))
    fig.savefig(destination, dpi=135)
    plt.close(fig)
