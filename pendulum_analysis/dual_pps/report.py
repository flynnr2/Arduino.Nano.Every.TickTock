"""Portable report for a Nano dual-path GNSS PPS capture."""
from html import escape
import json
from pathlib import Path
from urllib.parse import quote

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator
import numpy as np
import pandas as pd

from ..report_assets import png_data_uri

_BLUE = "#176686"
_ORANGE = "#a55220"
_TEAL = "#15705c"
_GRAY = "#536674"

_TABS = (
    ("pps", "Direct PPS & TCXO"),
    ("widths", "Sensor PPS & pulse widths"),
    ("paths", "PPS path comparison"),
    ("health", "Health & evidence"),
)
_CSS = """
:root{color-scheme:light;--ink:#172e3b;--muted:#4b6270;--line:#d3dfe6;--paper:#fff;--accent:#15556e}
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1160px;margin:auto;padding:32px}
h1,h2,h3{line-height:1.2}h1{font-size:clamp(1.9rem,4vw,2.7rem);margin:0 0 .6rem}
h2{font-size:1.6rem;margin:.1rem 0 1rem}h3{font-size:1.14rem;margin:2rem 0 .5rem}
p{max-width:98ch;margin:.65rem 0 1rem}a{color:#155774;overflow-wrap:anywhere}
header{border-bottom:1px solid var(--line);padding-bottom:1rem}
[role=tablist]{display:flex;flex-wrap:wrap;gap:.5rem;margin:1.3rem 0}
button{font:inherit;color:var(--accent);cursor:pointer;border:1px solid #a9c0cb;border-radius:.45rem;padding:.6rem .82rem;background:var(--paper)}
[role=tab][aria-selected=true]{background:var(--accent);color:white;border-color:var(--accent)}
:focus-visible{outline:3px solid #aa511f;outline-offset:3px}
[role=tabpanel]{padding:1.45rem;border:1px solid var(--line);border-radius:.6rem;background:var(--paper);min-width:0}
[hidden]{display:none!important}figure{margin:1.5rem 0}img{display:block;width:100%;height:auto}
.plot{overflow:auto}
figcaption{font-size:.9rem;color:var(--muted);margin:.5rem 0}
.scroll{overflow:auto;margin:.6rem 0 1.1rem}
table{border-collapse:collapse;width:100%;font-size:.88rem;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:.45rem .7rem;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#edf4f7;min-width:5.3em}td{overflow-wrap:anywhere}tbody tr:nth-child(even){background:#f7fafb}
details{margin:1rem 0}summary{color:var(--accent);cursor:pointer;font-weight:600}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:.55rem 0;font-size:.82rem;color:var(--muted)}
ul{padding-left:1.3rem}footer{color:var(--muted);font-size:.88rem;margin:1.2rem 0}
@media(max-width:640px){main{padding:14px}[role=tabpanel]{padding:14px}
[role=tab]{flex:1 1 44%;font-size:.9rem}th,td{padding:.4rem .55rem}img{min-width:550px}}
"""
_JS = """
const tabs = [...document.querySelectorAll('[role="tab"]')];
function activate(current) {
  for (const tab of tabs) {
    const selected = tab === current;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    document.getElementById(tab.getAttribute('aria-controls')).hidden = !selected;
  }
}
if (tabs.length) activate(tabs[0]);
tabs.forEach((tab, index) => {
  tab.addEventListener('click', () => activate(tab));
  tab.addEventListener('keydown', event => {
    const last = tabs.length - 1;
    const destinations = {
      ArrowLeft: (index + last) % tabs.length,
      ArrowRight: (index + 1) % tabs.length,
      Home: 0,
      End: last
    };
    if (!Object.hasOwn(destinations, event.key)) return;
    event.preventDefault();
    const next = tabs[destinations[event.key]];
    activate(next);
    next.focus();
  });
});
"""


def _value(value):
    if value is None or value is pd.NA:
        return "—"
    if isinstance(value, (bool, np.bool_)):
        return "Yes" if value else "No"
    if isinstance(value, (float, np.floating)):
        if not np.isfinite(value):
            return "—"
        if abs(value) >= 1e6:
            return f"{value:,.3f}".rstrip('0').rstrip('.')
        return f"{value:,.6g}"
    if isinstance(value, (int, np.integer)):
        return f"{value:,}"
    return str(value)


def _table(headers, rows, label):
    header = "".join(f'<th scope="col">{escape(col)}</th>' for col in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(_value(value))}</td>" for value in row) + "</tr>"
        for row in rows
    )
    if not body:
        return "<p>No measurements available for this population.</p>"
    return (
        f'<div class="scroll" role="region" aria-label="{escape(label)}" tabindex="0">'
        f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _records(rows, columns, title):
    columns = [(key, label) for key, label in columns if any(key in row for row in rows)]
    return _table([label for _, label in columns],
                  ([row.get(key) for key, _ in columns] for row in rows), title)


def _data(tables, name, *columns):
    frame = tables.get(name, pd.DataFrame())
    return frame if set(columns) <= set(frame.columns) else pd.DataFrame()


def _rows(tables, name, summary_rows):
    frame = tables.get(name)
    return frame.to_dict("records") if frame is not None and not frame.empty else summary_rows


def _details(title, data):
    if not data:
        return ""
    return (f"<details><summary>{escape(title)}</summary><pre>"
            f"{escape(json.dumps(data, indent=2, default=str))}</pre></details>")


def _figure(output, name, fig, caption):
    path = output / "plots" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    FigureCanvasAgg(fig)
    fig.savefig(path, dpi=138)
    return (f'<figure><div class="plot" role="region" aria-label="{escape(caption)}" tabindex="0">'
            f'<img src="{png_data_uri(path)}" alt="{escape(caption)}" loading="lazy"></div>'
            f"<figcaption>{escape(caption)}</figcaption></figure>")


def _style(axes):
    for ax in axes:
        ax.grid(alpha=.22)
        ax.set_axisbelow(True)
        ax.tick_params(labelsize=9)


def _frequency_figure(output, tables):
    from .frequency_visuals import write_frequency_figure
    return write_frequency_figure(output, tables)


def _stability_figure(output, tables):
    allan = _data(tables, "core_allan", "tau_seconds", "overlapping_allan_deviation_hz",
                  "adequate_support")
    if not allan.empty:
        allan = allan.loc[allan["overlapping_allan_deviation_hz"] > 0].sort_values("tau_seconds")
    if allan.empty:
        return ""
    fig = Figure(figsize=(9.1, 3.7), constrained_layout=True)
    ax = fig.subplots()
    for supported, label, color in [(True, "Adequate support", _BLUE), (False, "Limited support", _ORANGE)]:
        rows = allan.loc[allan["adequate_support"].eq(supported)]
        if not rows.empty:
            ax.loglog(rows["tau_seconds"], rows["overlapping_allan_deviation_hz"], "o",
                      ms=4, color=color, label=label)
    ax.legend(fontsize=8)
    ax.set(xlabel="Averaging time τ (s)", ylabel="Allan deviation (Hz)", title="Overlapping Allan deviation")
    _style([ax])
    return _figure(output, "stability.png", fig, "Qualified direct PPS intervals and Allan estimates. "
                   "The logarithmic plot shows positive deviations. The table also retains zero estimates.")


def _width_figure(output, tables, nominal_hz):
    from .width_visuals import write_width_figures
    return write_width_figures(output, tables, nominal_hz)


def _path_figure(output, tables, nominal_hz):
    pairs = _data(tables, "core_pairs", "pps_seq", "delta_ticks")
    if pairs.empty or not nominal_hz:
        return ""
    offset = pairs["delta_ticks"]
    counts = offset.value_counts().sort_index()
    sequence = pairs["pps_seq"].to_numpy(dtype=np.int64)
    elapsed_hours = np.r_[0, np.diff(sequence) % (1 << 32)].cumsum() / 3600
    fig = Figure(figsize=(9.1, 3.7), constrained_layout=True)
    axes = fig.subplots(1, 2)
    axes[0].scatter(elapsed_hours, offset, s=5, alpha=.22, color=_BLUE)
    axes[0].set(xlabel="Hours from first matched rise", ylabel="Sensor − direct PPS (capture ticks)",
                title="Matched physical rises")
    axes[0].yaxis.set_major_locator(MaxNLocator(integer=True))
    ns_per_cycle = 1e9 / nominal_hz
    axes[0].secondary_yaxis('right', functions=(lambda x:x*ns_per_cycle, lambda x:x/ns_per_cycle)).set_ylabel('Separation (ns)')
    axes[1].bar(counts.index, counts.to_numpy() / len(offset) * 100, width=.75,
                color=_TEAL)
    axes[1].set(xlabel="Sensor − direct PPS (capture ticks)", ylabel="Matched rises (%)", title="Capture separation")
    axes[1].xaxis.set_major_locator(MaxNLocator(integer=True))
    axes[1].secondary_xaxis('top', functions=(lambda x:x*ns_per_cycle, lambda x:x/ns_per_cycle)).set_xlabel('Separation (ns)')
    _style(axes)
    return _figure(output, "path-comparison.png", fig,
                   "Corrected, signed separation of the two hardware captures for every matched rising edge. "
                   f"One capture tick is {_value(ns_per_cycle)} ns at the recorded nominal frequency. "
                   "The canonical sensor capture compensation is already included.")


def _latency_figure(output, tables):
    latency = _data(tables, "core_latency", "elapsed_seconds", "pps_latency_us", "ir_latency_us")
    if latency.empty:
        return ""
    channels = [("pps_latency_us", "Direct PPS captures", _ORANGE),
                ("pps_trace_latency_us", "Matched direct PPS traces", _TEAL),
                ("ir_latency_us", "Matched sensor traces", _BLUE)]
    channels = [(key, label, color) for key, label, color in channels
                if key in latency and latency[key].notna().any()]
    if not channels:
        return ""
    fig = Figure(figsize=(9.1, 3.4), constrained_layout=True)
    ax = fig.subplots()
    for key, label, color in channels:
        rows = latency.dropna(subset=[key])
        if not rows.empty:
            ax.scatter(rows["elapsed_seconds"] / 3600, rows[key], label=label, s=5, alpha=.24,
                       color=color)
    ax.set(xlabel="Hours from first captured PPS", ylabel="Service latency (µs)", title="ISR service timing")
    if ax.has_data():
        ax.legend(fontsize=8)
    _style([ax])
    return _figure(output, "service-latency.png", fig,
                   "Available PPS capture measurements and matched service traces.")


_STAT_COLUMNS = (
    ("n", "Count"), ("mean", "Mean"), ("sd", "SD"), ("median", "Median"),
    ("rms", "RMS"), ("p95_absolute", "95th percentile |value|"),
    ("minimum", "Minimum"), ("maximum", "Maximum"), ("maximum_absolute", "Maximum |value|"),
)
_RESIDUAL_COLUMNS = (
    ("n", "Count"), ("mean_ns", "Mean (ns)"), ("sd_ns", "SD (ns)"), ("rms_ns", "RMS (ns)"),
    ("p95_absolute_ns", "95th percentile |residual| (ns)"),
    ("maximum_absolute_ns", "Maximum |residual| (ns)"),
)


def _stats(rows, title):
    return _records([{"measurement": label, **data} for label, data in rows if data],
                    (("measurement", "Measurement"),) + _STAT_COLUMNS, title)


def _residual_figure(output, tables, nominal_hz=None):
    frame = _data(tables, "metrology_interval_residuals", "segment", "elapsed_seconds",
                  "direct_corrected_residual_ns", "ir_corrected_residual_ns")
    if frame.empty:
        return ""
    fig = Figure(figsize=(9.1, 5.1), constrained_layout=True)
    axes = fig.subplots(2, 1, sharex=True)
    hours = frame["elapsed_seconds"] / 3600
    cycle_scale = nominal_hz / 1e9 if nominal_hz and np.isfinite(nominal_hz) and nominal_hz > 0 else None
    scale = cycle_scale if cycle_scale is not None else 1.
    for channel, color, label in (("direct", _BLUE, "Direct"), ("ir", _ORANGE, "Sensor")):
        residuals = frame[f"{channel}_corrected_residual_ns"] * scale
        axes[0].scatter(hours, residuals, s=5, alpha=.22, label=label, color=color)
        for index, (_, segment) in enumerate(frame.groupby("segment", sort=False)):
            residual = segment[f"{channel}_corrected_residual_ns"] * scale
            end_hours = hours.loc[segment.index].to_numpy()
            axes[1].plot(np.r_[end_hours[0] - 1 / 3600, end_hours], np.r_[0, residual.cumsum()],
                         color=color, lw=.9,
                         label=label if index == 0 else None)
    unit = 'equivalent cycles' if cycle_scale is not None else 'ns'
    axes[0].set(ylabel=f"Duration residual\n({unit})", title="Production-corrected one-second durations")
    axes[1].set(ylabel=f"Cumulative residual\n({unit})", xlabel="Hours from first captured PPS")
    if cycle_scale is not None:
        for axis in axes:
            axis.secondary_yaxis('right', functions=(lambda x:x/cycle_scale, lambda x:x*cycle_scale)).set_ylabel('Residual (ns)')
    axes[0].legend(fontsize=8)
    axes[1].legend(fontsize=8)
    _style(axes)
    return _figure(output, "production-residuals.png", fig,
                   "Every supported one-second residual is plotted. "
                   + (f"One nominal cycle is {_value(1/cycle_scale)} ns. Equivalent cycles are derived from the corrected duration, not rounded hardware counts. " if cycle_scale is not None else "")
                   + "The strong rails reflect the common integer interval-count totals; they occur in both capture paths. "
                   "Averaging or model correction can produce fractional cycles without improving individual capture resolution. "
                   "The lower panel sums the duration residuals separately within each continuity segment. "
                   "These curves show phase relative to the shared GNSS reference over the retained support.")


def _residual_count_table(tables, nominal_hz):
    frame = tables.get('metrology_interval_residuals', pd.DataFrame())
    if frame.empty or not nominal_hz:
        return ''
    rows = []
    for channel, label in [('direct','Direct'), ('ir','Sensor')]:
        count_key, residual_key = f'{channel}_interval_cycles', f'{channel}_corrected_residual_ns'
        if not {count_key,residual_key} <= set(frame.columns):
            continue
        data = frame[[count_key,residual_key]].apply(pd.to_numeric, errors='coerce')
        data = data.loc[np.isfinite(data).all(axis=1)]
        for count, group in data.groupby(count_key):
            rows.append((label, count, len(group), 100*len(group)/len(data),
                         group[residual_key].median()*nominal_hz/1e9, group[residual_key].median()))
    return ('<h3>Count totals behind the corrected bands</h3>' + _table(
        ['Path','Raw interval counts','Intervals','Share (%)','Median residual (equivalent cycles)','Median residual (ns)'],
        rows,'Count totals behind corrected duration bands')) if rows else ''


def _production_figure(output, gate_rows):
    frame = pd.DataFrame(gate_rows)
    required = {"gate_seconds", "method", "channel", "sd_ns", "rms_ns"}
    if not required <= set(frame.columns):
        return ""
    direct = frame.loc[frame["channel"].eq("direct")]
    if direct.empty:
        return ""
    fig = Figure(figsize=(9.1, 3.7), constrained_layout=True)
    axes = fig.subplots(1, 2, sharex=True)
    for (method, rows), color in zip(direct.groupby("method"), (_BLUE, _ORANGE, _TEAL)):
        rows = rows.sort_values("gate_seconds")
        for ax, field in zip(axes, ("sd_ns", "rms_ns")):
            plot = rows.loc[rows[field] > 0]
            if not plot.empty:
                ax.loglog(plot["gate_seconds"], plot[field], "o-", ms=4, label=str(method),
                          color=color)
    for ax, measure in zip(axes, ("SD", "RMS")):
        ax.set(xlabel="Complete gate length (s)", ylabel=f"{measure} (ns)",
               title=f"Direct duration residual {measure}")
        if ax.has_data():
            ax.legend(fontsize=8)
    _style(axes)
    return _figure(output, "production-residual-gates.png", fig,
                   "Direct PPS duration residuals over complete gates. SD describes spread and RMS includes bias.")


def _production(output, metrology, tables, nominal_hz=None):
    if not metrology:
        return ""
    gate_rows = _rows(tables, "metrology_gate_statistics", metrology.get("gate_statistics", []))
    windows = metrology.get("window_comparison") or {}
    window_rows = _rows(tables, "metrology_window_comparison", windows.get("results", []))
    residuals = []
    for channel, data in metrology.get("channels", {}).items():
        for method in ("nominal", "production"):
            residuals.append((f"{channel} · {method} (ns)", data.get(f"{method}_residual_ns")))
    html = (
        "<h3>Production timescale residuals</h3><p>"
        "Nominal conversion uses the configured timer frequency. Production conversion integrates "
        "the fitted local frequency. Both are compared with elapsed GNSS PPS seconds. Mean describes "
        "signed bias, SD describes observed spread, and RMS includes both.</p>"
        f'<p>Supported one-second intervals: {escape(_value(metrology.get("intervals")))}. '
        f'Continuity segments: {escape(_value(metrology.get("continuity_segments")))}.</p>'
        f'{_stats(residuals, "One-second duration residuals")}'
        "<p>The centered production fit shares GNSS observations with these in-sample residuals "
        "and uses future samples relative to each fit center. The residuals characterize this "
        "offline comparison and cannot establish independent timing accuracy or real-time performance.</p>"
        f'{_residual_figure(output, tables, nominal_hz)}'
        f'{_residual_count_table(tables, nominal_hz)}'
        f'{_production_figure(output, gate_rows)}'
    )
    if gate_rows:
        html += "<h3>Duration residuals by gate</h3>" + _records(gate_rows, (
            ("gate_seconds", "Gate (s)"), ("channel", "Channel"), ("method", "Conversion"),
            ("disjoint_complete_gates", "Complete gates"), ("unused_tail_seconds", "Unused tail (s)"),
            ("adequate_gate_count", "Adequate support"),
        ) + _RESIDUAL_COLUMNS, "Duration residuals by gate")
    if windows or window_rows:
        prediction = [row for row in window_rows if row.get("metric") == "held_out_phase_prediction"]
        duration = [row for row in window_rows if row.get("metric") == "production_duration_residual"]
        html += (
            "<h3>Production fit window comparison</h3>"
            f'<p>The fit windows share {escape(_value(windows.get("common_interval_count")))} intervals. '
            "The held-out phase prediction evaluates a separate prediction residual with the central three PPS "
            "observations withheld from each centered fit. Predictions overlap and share the GNSS reference.</p>"
            + _records(prediction, (("window_seconds", "Window (s)"),) + _RESIDUAL_COLUMNS,
                       "Held-out phase prediction")
            + "<details><summary>Duration residuals on common support</summary>"
            + _records(duration, (
                ("window_seconds", "Window (s)"), ("channel", "Channel"), ("metric", "Metric"),
                ("gate_seconds", "Gate (s)"), ("adequate_gate_count", "Adequate support"),
            ) + _RESIDUAL_COLUMNS, "Production fit window comparison") + "</details>"
        )
    html += _details("Production timescale method", metrology.get("timescale"))
    return html + _details("Metrology limitations", metrology.get("limitations"))


def _baseline(core, metrology, baseline):
    if not baseline:
        return ""
    rows = []
    for label, result in (
        ("Previous", baseline.get("previous") or {}),
        ("Full capture", {"core": core, "metrology": metrology}),
        ("New since cutoff", baseline.get("new") or {}),
    ):
        values = result.get("core") or {}
        production = (result.get("metrology") or {}).get("channels", {}).get("direct", {})
        residual = production.get("production_residual_ns", {})
        rows.append((
            label, values.get("coverage", {}).get("paired_rises"),
            values.get("path_difference_ns", {}).get("mean"),
            values.get("clock", {}).get("frequency_hz"),
            residual.get("n"), residual.get("sd"), residual.get("rms"),
        ))
    return (
        "<h3>Baseline comparison</h3>"
        f'<p>The previous capture ends at PPS sequence {escape(_value(baseline.get("cutoff_seq")))}. '
        "The new population selects rises and interval ends after that cutoff. "
        f'Input prefix verification: {escape(_value(baseline.get("prefix_verified")))}.</p>'
        + _table(("Population", "Matched rises", "Mean sensor − direct (ns)", "Direct frequency (Hz)",
                  "Production intervals", "Production SD (ns)", "Production RMS (ns)"),
                 rows, "Baseline comparison")
    )


def _frequency_features(output, features, tables):
    if not features:
        return ""
    if not features.get("available"):
        return (
            "<h3>Frequency excursions and recurrence</h3>"
            f'<p>{escape(features.get("reason", "Insufficient complete gates for this diagnostic."))}</p>'
        )
    recurrence = _data(tables, "feature_rate_autocorrelation", "lag_minutes", "correlation", "run")
    figure = ""
    if not recurrence.empty:
        fig = Figure(figsize=(9.1, 3.4), constrained_layout=True)
        axis = fig.subplots()
        for run, rows in recurrence.groupby("run", sort=False):
            axis.plot(rows["lag_minutes"], rows["correlation"], "o-", ms=4, label=f"Run {run}")
        axis.axhline(0, color=_GRAY, lw=.8)
        axis.set(xlabel="Lag (minutes)", ylabel="Autocorrelation",
                 title="One-minute rate residual recurrence")
        axis.legend(fontsize=8)
        _style([axis])
        figure = _figure(output, "rate-autocorrelation.png", fig,
                         "Rate residual autocorrelation within each continuous one-minute gate run.")
    notes = features.get("limitations", [])
    return (
        "<h3>Frequency excursions and recurrence</h3>"
        "<p>These flags describe averaged relative-rate variation, separately from capture gaps "
        "or receiver qualification. Counter quantisation explains the rail spacing; it does not "
        "establish that every change in averaged rate is an artefact.</p>"
        f'<p>{escape(features.get("method", ""))}</p>'
        + _records(features.get("selected_dips", []), (
            ("run", "Run"), ("elapsed_midpoint_seconds", "Gate midpoint (elapsed s)"),
            ("error_hz", "Error (Hz)"), ("nearby_median_error_hz", "Local median (Hz)"),
            ("departure_hz", "Departure (Hz)"), ("departure_ppb", "Departure (ppb)"),
            ("extra_cycles", "Additional cycles"), ("equivalent_phase_ns", "Phase equivalent (ns)"),
            ("ir_minus_direct_hz", "Sensor − direct (Hz)"),
        ), "Frequency excursions")
        + f'<p>{escape(features.get("recurrence_method", ""))}</p>'
        + figure
        + _records(features.get("minute_clusters", []), (
            ("run", "Run"), ("elapsed_midpoint_seconds", "Minimum (elapsed s)"),
            ("flagged_minute_bins", "Flagged minutes"), ("departure_hz", "Departure (Hz)"),
            ("minutes_since_previous", "Minutes since previous minimum"),
        ), "One-minute excursion clusters")
        + ("<ul>" + "".join(f"<li>{escape(note)}</li>" for note in notes) + "</ul>" if notes else "")
    )


def _frequency(output, summary, core, metrology, tables):
    from .stability_report import write_stability_section
    clock = core.get("clock", {})
    gates = clock.get("gates", [])
    allan = clock.get("allan", [])
    return (
        "<h3>Frequency relative to GNSS PPS</h3>"
        + _table(["Measurement", "Value"], (
            (label, clock[key]) for key, label in (
                ("frequency_hz", "Direct frequency (Hz)"), ("error_hz", "Error vs nominal (Hz)"),
                ("error_ppm", "Error vs nominal (ppm)"), ("qualified_seconds", "Qualified intervals (s)"),
                ("qualified_runs", "Qualified runs"), ("frequency_basis", "Qualification basis"),
            ) if key in clock
        ), "Frequency relative to GNSS PPS")
        + "<p>Frequency uses qualified Nano counter intervals and GNSS cadence.</p>"
        + _frequency_figure(output, tables)
        + (write_stability_section(output, summary['stability'], tables) if summary.get('stability') else '')
        + "<h3>GNSS averaging</h3>"
        + _records(gates, (
            ("gate_seconds", "Gate (s)"), ("complete_disjoint_gates", "Complete gates"),
            ("complete_ir_gates", "Complete sensor gates"),
            ("unused_tail_seconds", "Unused tail (s)"), ("direct_mean_error_hz", "Direct mean (Hz)"),
            ("direct_sd_hz", "Direct SD (Hz)"), ("ir_mean_error_hz", "Sensor mean (Hz)"),
            ("maximum_absolute_channel_difference_hz", "Maximum |sensor − direct| (Hz)"),
        ), "GNSS averaging")
        + "<p>Complete disjoint gates divide endpoint count differences by elapsed GNSS seconds. "
        "Each gate duration can leave a different unused tail. Gate SD describes observed spread.</p>"
        + "<h3>Allan stability</h3>"
        + _stability_figure(output, tables)
        + _records(allan, (
            ("tau_seconds", "τ (s)"), ("overlapping_allan_deviation_hz", "Allan deviation (Hz)"),
            ("fractional_allan_deviation", "Fractional Allan deviation"),
            ("equivalent_cycles_over_tau", "Equivalent cycles"),
            ("overlapping_pairs", "Overlapping pairs"),
            ("disjoint_two_tau_windows", "Disjoint 2τ windows"),
            ("adequate_support", "Adequate support"),
        ), "Allan stability")
        + "<p>Overlapping Allan deviation retains drift and includes GNSS reference noise, timer "
        "quantization and capture effects. The disjoint-window count indicates coverage. The cycle "
        "equivalent is τ × Allan deviation in Hz.</p>"
        + _production(output, metrology, tables, core.get('nominal_hz'))
        + _baseline(core, metrology, summary.get("baseline"))
        + _frequency_features(output, summary.get("features"), tables)
    )


def _pulse_widths(output, core, metrology, tables):
    widths = core.get("pulse_widths", {})
    rows = [
        (label, widths.get(key)) for key, label in (
            ("high_ns", "HIGH · nominal (ns)"), ("low_ns", "LOW · nominal (ns)"),
            ("high_calibrated_ns", "HIGH · local PPS (ns)"),
            ("low_calibrated_ns", "LOW · local PPS (ns)"), ("duty_percent", "Duty (%)"),
        )
    ]
    result = (
        "<h3>Physical high and low duration</h3>"
        "<p>HIGH spans the physical rise to fall, and LOW spans the fall to the next rise. "
        "Local PPS conversion scales each complete cycle by the surrounding direct PPS second. "
        "The data describe digital capture thresholds. Displayed means can have finer digits than "
        "the resolution of a single capture.</p>"
        + _stats(rows, "Sensor pulse widths")
        + _width_figure(output, tables, core.get('nominal_hz'))
    )
    production_widths = metrology.get("pulse_widths", {})
    if production_widths:
        rows = []
        for level, conversions in production_widths.items():
            for conversion in ("nominal", "local_pps", "production"):
                stats = conversions.get(conversion, {})
                label = f"{level.upper()} · {conversion.replace('_', ' ')}"
                rows += [(f"{label} duration (µs)", stats.get("duration_us")),
                         (f"{label} change from nominal counter conversion (ns)",
                          stats.get("change_from_nominal_counter_ns"))]
        result += "<h3>Pulse width by conversion</h3>" + _stats(rows, "Pulse width by conversion")
    return result


def _paths(output, core, tables):
    health = core.get("health", {})
    latency = health.get("latency", {})
    latency_evidence = _table(["Measurement", "Value"], (
        (label, latency[key]) for key, label in (
            ("trace_mode", "Sensor trace mode"), ("joined_ir_rows", "Matched sensor rising traces"),
            ("ambiguous_ir_rows", "Ambiguous sensor trace matches"),
            ("both_services_above_default_threshold", "Paired services above default threshold"),
            ("trace_threshold_cycles_default", "Default threshold (cycles)"),
            ("interval_summary_records", "Latency interval summaries"),
        ) if key in latency
    ), "Latency coverage")
    histogram = core.get("path_difference_tick_histogram", {})
    categories = _table(["Sensor − direct (ticks)", "Matched rises"], (
        (int(tick), count) for tick, count in histogram.items()
    ), "Exact capture separation categories") if histogram else ""
    return (
        "<h3>Signed capture separation</h3>"
        "<p>Each difference is the corrected sensor rising timestamp minus the direct PPS rising "
        "timestamp for the same reference edge. Negative values mean the sensor timestamp is earlier. "
        "The canonical sensor timestamps already include the firmware capture-filter compensation. "
        "The differential includes wiring, thresholds and MCU capture architecture.</p>"
        + _stats([("Sensor − direct PPS (ns)", core.get("path_difference_ns"))], "Path separation")
        + categories
        + _path_figure(output, tables, core.get("nominal_hz"))
        + "<h3>ISR service timing</h3>"
        "<p>Hardware latches the edge before firmware services the interrupt. Direct PPS service "
        "latency uses the capture witness where recorded. PPS and sensor trace statistics describe their traced populations, "
        "which can be threshold-selected. Interval summaries can include untraced measurements.</p>"
        + _stats([
            ("Direct PPS logged service (µs)", latency.get("pps_service_us")),
            ("Direct PPS trace service (µs)", latency.get("pps_trace_service_us")),
            ("Sensor rising trace service (µs)", latency.get("ir_rising_trace_service_us")),
        ], "ISR service timing")
        + latency_evidence
        + _latency_figure(output, tables)
        + _details("Latency evidence", latency)
    )


def _exports(output, tables):
    paths = [output / "summary.json", output / "provenance.json"]
    for name in sorted(tables):
        for stem in {name, name.replace("_", "-")}:
            paths.extend(output / "csv" / f"{stem}{ext}" for ext in (".csv", ".csv.gz"))
    links = []
    for path in sorted(set(paths)):
        if path.is_file():
            relative = path.relative_to(output).as_posix()
            links.append(f'<li><a href="{quote(relative)}">{escape(relative)}</a></li>')
    return "<h3>Result files</h3><ul>" + "".join(links) + "</ul>" if links else ""


def _health(output, summary, core, tables):
    # Import only after this module is initialized: the UTC renderer shares
    # its established table/figure helpers without a top-level import cycle.
    from .utc_report import write_utc_section
    from .disruption_report import write_disruption_section

    coverage = core.get("coverage", {})
    core_health = core.get("health", {})
    evidence = (
        ("Coverage and selection details", coverage),
        ("Continuity and recorder health", {key: value for key, value in core_health.items() if key != "latency"}),
        ("Input evidence", core.get("inputs")),
        ("Provenance", summary.get("provenance")),
    )
    drops = core_health.get("drops", {})
    buffers = core_health.get("buffers", {})
    buffer_rows = [
        (name, peak, buffers.get("capacities", {}).get(name))
        for name, peak in buffers.get("peaks", {}).items()
    ]
    buffer_fields = (
        ("rx_peak", "RX high-water mark"), ("tx_peak", "TX high-water mark"),
        ("sw", "Software overflow"), ("hw", "Hardware overflow"),
        ("fe", "Framing errors"), ("pe", "Parity errors"),
    )
    uart_rows = [
        (label, buffers.get("uart1", {}).get(key), buffers.get("uart3", {}).get(key))
        for key, label in buffer_fields
    ]
    reports = buffers.get("reports", 0)
    if reports:
        pressure = (
            "<h3>Buffer pressure and UART counters</h3>"
            f"<p>Decoded buffer reports: {escape(_value(reports))}. "
            "The queue high-water marks describe firmware and transport buffers.</p>"
            + _table(["Buffer", "High-water mark", "Capacity"], buffer_rows, "Buffer pressure")
            + _table(["Counter", "UART1", "UART3"], uart_rows, "UART counters")
        )
    else:
        pressure = ""
    utc = summary.get("utc_receipts")
    utc_section = write_utc_section(output, {
        "summary": utc,
        "tables": {name.removeprefix("utc_"): frame for name, frame in tables.items() if name.startswith("utc_")},
    }, context=(summary.get("provenance") or {}).get("utc_receipt_context")) if utc else ""
    return (
        write_disruption_section(summary.get('disruptions'), tables)
        + utc_section + "<h3>Measured population</h3>"
        + _table(["Measurement", "Value"], (
            (label, coverage[key]) for key, label in (
                ("pps_rows", "Direct PCPS rows"), ("pcsw_rows", "Sensor PCSW rows"),
                ("paired_rises", "Matched physical rises"), ("first_seq", "First PPS sequence"),
                ("last_seq", "Last PPS sequence"), ("first_pps_utc", "First retained GNSS UTC"),
                ("last_pps_utc", "Last retained GNSS UTC"), ("pps_counter_wraps", "PPS counter wraps"),
                ("unmatched_pps_endpoint", "Unmatched direct PPS endpoints"),
                ("unmatched_pps_internal", "Unmatched direct PPS rises within coverage"),
                ("unmatched_ir_endpoint", "Unmatched sensor PPS endpoints"),
                ("unmatched_ir_internal", "Unmatched sensor PPS rises within coverage"),
            ) if key in coverage
        ), "Measured population")
        + "<p>Recorder receipt timestamps describe host-side arrival. Frequency and path results "
        "use the Nano hardware counter and GNSS reference.</p>"
        + ("<h3>Recorder drop counters</h3>" + _records(
            [{"counter": key, **values} for key, values in drops.items()],
            (("counter", "Counter"), ("first", "First"), ("last", "Last"),
             ("change", "Increase"), ("transitions", "Transitions")), "Capture drop counters"
        ) if drops else "")
        + pressure
        + "".join(_details(title, data) for title, data in evidence)
        + _exports(output, tables)
    )


def write_report(output: Path, summary: dict, tables: dict[str, pd.DataFrame]) -> Path:
    """Write standalone HTML and the corresponding PNGs in the analysis output directory."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    core = summary.get("core") or {}
    metrology = summary.get("metrology") or {}
    pps, widths, paths, health = (
        _frequency(output, summary, core, metrology, tables),
        _pulse_widths(output, core, metrology, tables),
        _paths(output, core, tables),
        _health(output, summary, core, tables),
    )
    buttons = []
    panels = []
    for index, ((id_, title), body) in enumerate(zip(_TABS, (pps, widths, paths, health))):
        title = escape(title)
        selected = str(index == 0).lower()
        buttons.append(
            f'<button type="button" role="tab" id="tab-{id_}" aria-controls="panel-{id_}" '
            f'aria-selected="{selected}" tabindex="{0 if index == 0 else -1}">{title}</button>'
        )
        panels.append(
            f'<section id="panel-{id_}" role="tabpanel" aria-labelledby="tab-{id_}" tabindex="0">'
            f"<h2>{title}</h2>{body}</section>"
        )
    header = "<h1>Dual-PPS timing analysis</h1>"
    if core.get("nominal_hz"):
        header += f'<p>Nominal timer frequency {escape(_value(core["nominal_hz"]))} Hz.</p>'
    operator_notes = (summary.get("provenance") or {}).get("operator_notes")
    if operator_notes:
        header += _details("Operator notes", operator_notes)
    if summary.get('disruptions'):
        from .disruption_report import write_disruption_section
        header += write_disruption_section(summary['disruptions'], tables, compact=True)
    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Dual-PPS timing analysis</title><style>{_CSS}</style></head>"
        f"<body><main><header>{header}</header>"
        '<nav role="tablist" aria-label="Dual-PPS timing analysis">'
        + "".join(buttons) + "</nav>" + "".join(panels)
        + "<footer>Offline analysis of retained dual-path PPS captures.</footer>"
        f"</main><script>{_JS}</script></body></html>\n"
    )
    path = output / "report.html"
    path.write_text(document, encoding="utf-8")
    return path
