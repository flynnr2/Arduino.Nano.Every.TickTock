"""Render retained UTC labels and host receipt timing without controlling capture."""
from pathlib import Path

from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
from matplotlib.figure import Figure
import numpy as np
import pandas as pd

from .report import _details, _figure, _style, _table


def _dates(axis):
    locator = AutoDateLocator(minticks=4, maxticks=9)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(ConciseDateFormatter(locator))


def _numbers(rows, key):
    if key not in rows:
        return pd.Series(np.nan, index=rows.index, dtype=float)
    return pd.to_numeric(rows[key], errors="coerce")


def _booleans(rows, key):
    if key not in rows:
        return pd.Series(False, index=rows.index)
    return rows[key].fillna(False).map(lambda value: value in (True, 1, "True", "true", "1"))


def _timestamps(values):
    options = dict(utc=True, errors="coerce")
    if int(pd.__version__.split(".")[0]) >= 2:
        options["format"] = "mixed"
    return pd.to_datetime(values, **options)


def _prepare_rows(frame):
    rows = frame.copy()
    # A reset on a row with unavailable UTC still breaks the source clock.
    # Keep those source segment boundaries before removing excluded values.
    rows["monotonic_segment"] = _booleans(rows, "monotonic_reset").cumsum()
    if "analysis_included" in rows:
        rows = rows.loc[_booleans(rows, "analysis_included")].copy()
    if rows.empty or "pps_utc" not in rows:
        return pd.DataFrame()
    rows["pps_utc"] = _timestamps(rows["pps_utc"])
    rows["apparent_lag_ms"] = _numbers(rows, "receipt_minus_pps_ms")
    rows["is_new"] = _booleans(rows, "is_new")
    rows["wall_minus_mono_cumulative_ms"] = np.nan
    if "receipt_utc" in rows:
        rows["receipt_utc"] = _timestamps(rows["receipt_utc"])
        mono = _numbers(rows, "receipt_mono_ms")
        for _, group in rows.groupby("monotonic_segment", sort=False):
            usable = group.loc[group.receipt_utc.notna() & mono.loc[group.index].notna()]
            if usable.empty:
                continue
            anchor = usable.iloc[0]
            rows.loc[group.index, "wall_minus_mono_cumulative_ms"] = (
                (group.receipt_utc - anchor.receipt_utc).dt.total_seconds() * 1000
                - (mono.loc[group.index] - mono.loc[anchor.name])
            )
    return rows


def _recent_title(seconds):
    if seconds == 3600:
        return "Latest retained hour"
    return f"Latest retained {seconds:g} {'second' if seconds == 1 else 'seconds'}"


def _current_rows(rows, recent_seconds):
    """Select novel rows, or an actual elapsed-time window rather than N rows."""
    selected = rows.loc[rows.is_new].copy()
    if not selected.empty:
        return selected, "New data since baseline"
    stamps = rows.pps_utc.dropna()
    if stamps.empty:
        return rows.iloc[:0], "Recent retained data"
    cutoff = stamps.max() - pd.Timedelta(seconds=recent_seconds)
    selected = rows.loc[rows.pps_utc > cutoff].copy()
    return selected, _recent_title(recent_seconds)


def _timeline(output, rows, *, selected_period=False):
    good = rows.pps_utc.notna() & rows.apparent_lag_ms.notna()
    if not good.any():
        return ""
    fig = Figure(figsize=(9.1, 6.2), constrained_layout=True)
    axes = fig.subplots(2, 1, sharex=True)
    axes[0].scatter(rows.loc[good, "pps_utc"], rows.loc[good, "apparent_lag_ms"],
                    s=1.1, alpha=.16, color="#176686", rasterized=True)
    axes[0].axhline(0, color="#536674", linewidth=.8)
    period = "selected period" if selected_period else "full history"
    axes[0].set(ylabel="Receipt − GNSS UTC (ms)", title=f"UTC labels and host receipt: {period}")
    for _, group in rows.groupby("monotonic_segment", sort=False):
        valid = group.pps_utc.notna()
        axes[1].plot(group.loc[valid, "pps_utc"], group.loc[valid, "wall_minus_mono_cumulative_ms"],
                     linewidth=.8, color="#a55220")
    axes[1].set(ylabel="Wall − monotonic change (ms)", xlabel="GNSS label (UTC)")
    _style(axes)
    _dates(axes[1])
    return _figure(output, "utc-receipt-history.png", fig,
        ("Selected UTC analysis period. Earlier raw rows are retained but excluded from this figure. "
         if selected_period else "Full retained history. ")
        + "Negative apparent lag can reflect host-clock error or incorrect UTC "
        "association; the plot alone does not identify its cause. The lower panel measures receipt "
        "wall-clock change relative to the host monotonic clock, anchored separately within each "
        "monotonic segment. Steps and slow rate differences change it. Neither panel measures physical PPS jitter.")


def _current(output, rows, recent_seconds):
    selected, title = _current_rows(rows, recent_seconds)
    selected = selected.loc[selected.pps_utc.notna() & selected.apparent_lag_ms.notna()]
    if selected.empty:
        return ""
    last_minute = selected.loc[selected.pps_utc > selected.pps_utc.max() - pd.Timedelta(seconds=60)]
    fig = Figure(figsize=(9.1, 6.6), constrained_layout=True)
    axes = fig.subplots(2, 2)
    axes[0, 0].scatter(selected.pps_utc, selected.apparent_lag_ms, s=1.4, alpha=.2, color="#176686")
    axes[0, 0].set(title=title, ylabel="Receipt − GNSS UTC (ms)")
    axes[0, 1].hist(selected.apparent_lag_ms, bins=55, color="#176686", alpha=.85)
    axes[0, 1].set(title="Apparent delivery-lag distribution", xlabel="Receipt − GNSS UTC (ms)", ylabel="Rows")
    axes[1, 0].plot(last_minute.pps_utc, last_minute.apparent_lag_ms, ".-", markersize=4,
                    linewidth=.8, color="#176686", alpha=.8)
    axes[1, 0].set(title="Latest 60 seconds: receipt timing", ylabel="Receipt − GNSS UTC (ms)", xlabel="GNSS label (UTC)")
    valid = (_numbers(selected, "seq_delta").eq(1)
             & ~_booleans(selected, "host_clock_step") & ~_booleans(selected, "monotonic_reset"))
    if "interval_analysis_included" in selected:
        valid &= _booleans(selected, "interval_analysis_included")
    error = _numbers(selected, "mono_interval_minus_utc_ms").loc[valid].dropna()
    if not error.empty:
        axes[1, 1].hist(error, bins=65, color="#a55220", alpha=.85)
    axes[1, 1].set(title="Monotonic receipt-interval variation",
                   xlabel="Receipt interval − GNSS interval (ms)", ylabel="Intervals")
    _style(axes.flat)
    _dates(axes[0, 0])
    _dates(axes[1, 0])
    return _figure(output, "utc-receipt-current.png", fig,
        "Host delivery timing includes host-clock error, transmission, buffering and recorder read "
        "completion. Read batching can produce repeating receipt-phase patterns. Original measurement "
        "receipt timestamps need not be the arrival times of later UTC annotations. These distributions "
        "describe delivery timing, not oscillator stability or physical PPS jitter.")


def write_utc_section(output, result, *, context=None):
    """Render analyzer output, preserving unavailable evidence as unavailable.

    ``context`` can retain explicitly supplied recorder settings or clock-service
    evidence. The renderer never infers a read timeout from a CSV timestamp.
    """
    output = Path(output)
    summary = result["summary"]
    tables = result.get("tables", {})
    rows = _prepare_rows(tables.get("rows", pd.DataFrame()))
    recent_seconds = (summary.get("recent") or {}).get("seconds", 3600)
    recent_name = _recent_title(recent_seconds)
    selection = summary.get("selection") or {}
    selected_period = selection.get("analysis_start_utc") is not None
    parts = [
        '<div id="utc-receipt-analysis"><h3>GNSS UTC labels and host receipt timing</h3>',
        "<p><code>pps_utc</code> is the recorded UTC label for a captured PPS edge; "
        "<code>pps_utc_source=nmea_rmc</code> identifies GNSS RMC date/time. "
        "<code>receipt_utc</code> records the receiving host's wall clock. With the Nano capture "
        "logger, a later UTC annotation retains the original CPS measurement receipt time.</p>",
        "<p><strong>Apparent delivery lag = receipt_utc − pps_utc.</strong> It combines host-clock "
        "error, device foreground work, transmission, buffering and recorder read completion. "
        "It does not isolate RMC delay, CSV write delay, ISR latency or absolute PPS phase accuracy.</p>",
    ]
    if selected_period:
        selection_rows = [
            ("Configured UTC analysis start (inclusive)", selection.get("analysis_start_utc")),
            ("First included GNSS UTC", selection.get("first_included_pps_utc")),
            ("Last included GNSS UTC", selection.get("last_included_pps_utc")),
            ("Included rows", selection.get("included_rows")),
            ("Rows excluded from UTC timing", selection.get("excluded_rows")),
            ("Original source rows retained", selection.get("source_rows")),
        ]
        parts.append("<p>The UTC and receipt-timing analysis starts at the declared UTC analysis boundary. "
            "Earlier measurements remain in the original capture and the row-level CSV export, marked "
            "as excluded. They do not contribute to the UTC plots, lag statistics or receipt intervals below.</p>"
            + _table(["UTC analysis selection", "Value"], selection_rows, "UTC analysis selection"))
    checks = [(key.replace("_", " "), value) for key, value in summary.get("coverage", {}).items()
              if not isinstance(value, (dict, list))]
    cadence = summary.get("cadence", {})
    checks.extend((key.replace("_", " "), value) for key, value in cadence.items()
                  if not isinstance(value, (dict, list)))
    label_error = cadence.get("label_minus_sequence_seconds", {})
    checks.extend((f"Label − PPS sequence elapsed time, {label} (s)", label_error.get(key))
                  for key, label in (("sd", "SD"), ("minimum", "minimum"), ("maximum", "maximum")))
    parts.append(_table(["UTC-label check", "Result"], checks, "UTC label cadence"))
    populations = [("Selected UTC analysis period" if selected_period else "Full history (mixed clock regimes)", summary.get("full")),
                   ("New data since baseline", summary.get("new")), (recent_name, summary.get("recent"))]
    populations.extend((f"Regime {regime['regime']}: {regime['label']}", regime)
                       for regime in summary.get("regimes", []))
    lag_columns = [("mean", "Mean"), ("median", "Median"), ("sd", "SD"), ("p01", "p1"),
                   ("p95", "p95"), ("p99", "p99"), ("minimum", "Minimum"), ("maximum", "Maximum")]
    lag_rows = [(name, value.get("rows"), value.get("valid_labels"),
                 *(value.get("apparent_lag_ms", {}).get(key) for key, _ in lag_columns))
                for name, value in populations if value]
    parts.append(_table(["Population", "Rows", "UTC labels", *(f"{label} lag (ms)" for _, label in lag_columns)],
                        lag_rows, "UTC label receipt populations"))
    if not rows.empty:
        parts.extend([_timeline(output, rows, selected_period=selected_period), _current(output, rows, recent_seconds)])
    steps = tables.get("clock_steps", pd.DataFrame())
    if not steps.empty:
        keys = [("seq", "PPS sequence"), ("pps_utc", "GNSS UTC"),
                ("wall_minus_monotonic_delta_ms", "Wall − monotonic interval (ms)")]
        parts.append("<h3>Detected host-clock discontinuities</h3>" + _table(
            [label for _, label in keys], [[row.get(key) for key, _ in keys] for row in steps.to_dict("records")],
            "Host clock steps"))
    interval_rows = []
    for name, value in populations[:3]:
        if not value:
            continue
        for key, label in (("wall_interarrival_ms", "Wall-clock receipt intervals"),
                           ("mono_interarrival_ms", "Monotonic receipt intervals"),
                           ("wall_interval_minus_utc_ms", "Wall receipt interval − UTC interval"),
                           ("mono_interval_minus_utc_ms", "Monotonic receipt interval − UTC interval"),
                           ("wall_minus_monotonic_delta_ms", "Wall interval − monotonic interval")):
            data = value.get(key, {})
            interval_rows.append((name, label, *(data.get(k) for k in ("n", "median", "sd", "minimum", "maximum"))))
    parts.append("<h3>Receipt interval timing</h3>" + _table(
        ["Population", "Measure", "Intervals", "Median (ms)", "SD (ms)", "Minimum (ms)", "Maximum (ms)"],
        interval_rows, "Receipt interval timing"))
    parts.append("<p>Whole-second labels can have exactly zero cadence residual by construction. "
        "That establishes calendar-label consistency, not nanosecond PPS stability. A consistently "
        "shifted UTC second requires independent timing evidence; ordinary current receipt offsets "
        "support rough alignment but cannot certify absolute UTC phase. "
        + ("All UTC timing populations shown here exclude rows before the declared analysis start.</p>"
           if selected_period else "Full-history lag can mix different host-clock regimes; use separated "
           "regimes and recent populations for current delivery timing.</p>"))
    if context:
        parts.append(_details("Declared recorder and host-clock context", context))
    parts.extend([_details("UTC timing methods and complete results", summary), "</div>"])
    return "".join(parts)
