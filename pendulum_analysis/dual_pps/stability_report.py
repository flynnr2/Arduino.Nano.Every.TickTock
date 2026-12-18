"""Display count-mix arithmetic separately from ordered PPS stability evidence."""
from html import escape
from pathlib import Path

from matplotlib.figure import Figure
import numpy as np
import pandas as pd


_POPULATIONS = {
    "full": "Full capture",
    "previous_full": "Previous full baseline",
    "previous_equal_length": "Preceding comparison window",
    "new": "New since baseline",
}
_ORDER = ("previous_full", "full", "previous_equal_length", "new")
_COLORS = {"previous_full": "#176686", "full": "#697e8b",
           "previous_equal_length": "#15705c", "new": "#a55220"}


def _label(value):
    return _POPULATIONS.get(str(value), str(value).replace("_", " "))


def _records(tables, key, fallback):
    frame = tables.get(key)
    if isinstance(frame, pd.DataFrame) and not frame.empty:
        return frame.to_dict("records")
    if isinstance(fallback, dict):
        return [dict(value, population=key) for key, value in fallback.items()]
    return list(fallback or [])


def _finite(value):
    try:
        return value is not None and bool(np.isfinite(float(value)))
    except (TypeError, ValueError):
        return False


def _support(value):
    if value is True or isinstance(value, np.bool_) and bool(value):
        return "Adequate coverage"
    if value is False or isinstance(value, np.bool_) and not bool(value):
        return "Limited coverage"
    return "Unavailable"


def _figure(output, mix, longer):
    from .report import _figure as save_figure, _style

    mixing = [row for row in mix if _finite(row.get("sample_sd_hz"))
              and _finite(row.get("minimum_integer_sd_hz"))]
    temporal = [row for row in longer if _finite(row.get("tau_seconds"))
                and float(row["tau_seconds"]) > 0 and _finite(row.get("allan_deviation_hz"))
                and float(row["allan_deviation_hz"]) > 0]
    if not mixing and not temporal:
        return ""
    fig = Figure(figsize=(9.1, 4.1), constrained_layout=True)
    axes = np.atleast_1d(fig.subplots(1, int(bool(mixing)) + int(bool(temporal))))
    if mixing:
        order = {name: index for index, name in enumerate(_ORDER)}
        mixing.sort(key=lambda row: order.get(row.get("population"), 99))
        axis = axes[0]
        x = np.arange(len(mixing))
        axis.plot(x, [row["sample_sd_hz"] for row in mixing], "o", color="#176686",
                  label="Observed one-second SD", markersize=6)
        axis.plot(x, [row["minimum_integer_sd_hz"] for row in mixing], "x", color="#a55220",
                  label="Integer-count minimum", markersize=7)
        short_names = {"previous_full": "Previous\nfull", "full": "Full\ncapture",
                       "previous_equal_length": "Preceding\nmatched", "new": "New"}
        names = [short_names.get(row.get("population"), _label(row.get("population", ""))) for row in mixing]
        axis.set(xticks=x, xticklabels=names, ylabel="One-second SD (Hz)",
                 title="Histogram arithmetic")
        axis.tick_params(axis="x", labelsize=8)
        axis.legend(fontsize=8)
    if temporal:
        axis = axes[-1]
        populations = list(dict.fromkeys(row.get("population", "") for row in temporal))
        for population in populations:
            rows = sorted([row for row in temporal if row.get("population", "") == population],
                          key=lambda row: float(row["tau_seconds"]))
            color = _COLORS.get(population, "#176686")
            axis.loglog([row["tau_seconds"] for row in rows],
                        [row["allan_deviation_hz"] for row in rows], "-", color=color,
                        linewidth=.9, alpha=.75, label=_label(population))
            for supported, fill in ((True, color), (False, "white")):
                selected = [row for row in rows if _support(row.get("adequate_support"))
                            == ("Adequate coverage" if supported else "Limited coverage")]
                if selected:
                    axis.loglog([row["tau_seconds"] for row in selected],
                                [row["allan_deviation_hz"] for row in selected], "o",
                                color=color, markerfacecolor=fill, markersize=4)
        axis.set(xlabel="Averaging time τ (s)", ylabel="Allan deviation (Hz)",
                 title="Whole-window ordered stability")
        axis.legend(fontsize=8)
    _style(axes)
    return save_figure(Path(output), "count-mix-and-stability.png", fig,
        "Left: the observed one-second histogram spread and the minimum possible sample SD for "
        "integer counts at its measured mean. Coincident symbols describe count occupancy, not an "
        "independent physical-noise measurement. Right: Allan deviation retains temporal order, "
        "rate drift and the shared GNSS reference. Hollow markers have limited coverage; the "
        "disjoint-window heuristic is not a confidence interval. Whole-window results are shown "
        "without excluding flagged excursions.")


def _coverage_rows(populations):
    rows = []
    for key in _ORDER:
        if key not in populations:
            continue
        population = populations[key]
        n = population.get("n", population.get("intervals"))
        first = population.get("first_utc", population.get("first_pps_utc"))
        last = population.get("last_utc", population.get("last_pps_utc"))
        complete = population.get("comparison_complete", population.get("complete"))
        requested = population.get("requested_intervals")
        status = ("Complete comparison" if complete is True else
                  "Shorter available comparison" if complete is False else "Recorded support")
        rows.append((_label(key), n, first, last, population.get("elapsed_span_seconds"),
                     population.get("continuity_segments"), requested, status))
    return rows


def write_stability_section(output, summary, tables):
    """Render count-mix, ordered stability and separately labelled event sensitivity.

    ``summary`` is the direct stability summary. ``tables`` uses unprefixed
    names from ``analyze_stability``; the pipeline may store CSVs with a
    ``stability_`` prefix. No metrics or event exclusions are recomputed here.
    """
    from .report import _details, _table

    if not summary:
        return ""
    tables = {key.removeprefix("stability_"): value for key, value in tables.items()}
    parts = [
        '<section id="count-mix-stability"><h3>Count mix and longer-timescale stability</h3>',
        "<p><strong>One-second count scatter and longer-timescale stability answer different "
        "questions.</strong> Integer-count occupancy determines a minimum possible histogram "
        "spread at the measured mean. Allan deviation and gate averages also depend on the "
        "order of those counts; identical histograms can have different temporal stability.</p>",
    ]
    if not summary.get("available", True):
        parts.append("<p>" + escape(summary.get("reason", "Insufficient qualified data for this diagnostic.")) + "</p></section>")
        return "".join(parts)
    populations = summary.get("populations", {})
    if populations:
        parts.append(_table(["Population", "Qualified intervals", "First interval end (UTC)",
                             "Last interval end (UTC)", "Elapsed span (s)", "Qualified segments",
                             "Requested comparison intervals", "Comparison support"],
                            _coverage_rows(populations), "Count-mix comparison populations"))
    mix = _records(tables, "count_mix", summary.get("count_mix", {}))
    if mix:
        parts.append("<h3>Count-mix contribution to one-second scatter</h3>" + _table(
            ["Population", "Intervals", "Mean error (Hz)", "Observed SD (Hz)",
             "Integer-count minimum SD (Hz)", "Excess variance above minimum (Hz²)",
             "Only adjacent counts"],
            [(_label(row.get("population", "")), row.get("n"), row.get("mean_error_hz"),
              row.get("sample_sd_hz"), row.get("minimum_integer_sd_hz"), row.get("excess_variance_hz2"),
              row.get("adjacent_counts_only")) for row in mix], "Count-mix scatter"))
        parts.append("<p>For a fraction p in the upper of two adjacent integer counts, the minimum "
            "sample variance is p × (1 − p) × N / (N − 1). Matching this minimum explains the "
            "one-second marginal spread through count occupancy. It does not prove that all physical "
            "variation is quantisation, or that the TCXO has no unresolved noise. Excess variance "
            "above this minimum is additional histogram spread, not an estimate of intrinsic TCXO noise.</p>")
    histogram = _records(tables, "count_histogram", [])
    if histogram:
        parts.append("<details><summary>Observed integer-count populations</summary>" + _table(
            ["Population", "Interval count", "Error (Hz)", "Intervals", "Share (%)"],
            [(_label(row.get("population", "")), row.get("count"), row.get("error_hz"),
              row.get("n"), row.get("percent")) for row in histogram], "Observed count mix") + "</details>")
    longer = _records(tables, "longer_stability", summary.get("longer_stability", []))
    parts.append(_figure(output, mix, longer))
    if longer:
        parts.append("<h3>Whole-window longer-timescale measurements</h3>" + _table(
            ["Population", "τ / gate (s)", "Allan deviation (Hz)", "Gate-mean SD (Hz)",
             "Overlapping Allan terms", "Disjoint 2τ windows", "Complete gates", "Coverage"],
            [(_label(row.get("population", "")), row.get("tau_seconds"), row.get("allan_deviation_hz"),
              row.get("gate_sd_hz"), row.get("overlapping_pairs"), row.get("disjoint_two_tau_windows"),
              row.get("gate_count"), _support(row.get("adequate_support"))) for row in longer],
            "Ordered stability by timescale"))
    excursions = _records(tables, "excursions", summary.get("excursions", []))
    parts.append("<h3>Localised relative-rate excursions</h3><p>Flags describe local changes in "
        "averaged frequency relative to neighbouring data. Quantisation fixes the count steps, "
        "but does not automatically explain away changes in averaged rate. Flags are descriptive, "
        "not significance tests or diagnoses of a progressively less stable oscillator.</p>")
    if excursions:
        parts.append(_table(["Event", "First flagged bound (UTC)", "Last flagged bound (UTC)",
                             "Peak (UTC)", "Elapsed bounds (s)", "Departure (Hz)",
                             "Padding per side (s)", "Overlaps new data"],
            [(row.get("event_id"), row.get("start_utc"), row.get("end_utc"), row.get("peak_utc"),
              f"{row.get('elapsed_start_seconds')} – {row.get('elapsed_end_seconds')}",
              row.get("departure_hz"), row.get("padding_seconds"), row.get("overlaps_new"))
             for row in excursions], "Localised rate excursions"))
    else:
        parts.append("<p>No localised excursions were flagged by the available detector. "
                     "This is not proof that all rate variation is absent.</p>")
    detection = summary.get("excursion_detection", {})
    if detection:
        parts.append(_details("Excursion detection coverage and method", detection))
    sensitivity = _records(tables, "excursion_sensitivity", summary.get("excursion_sensitivity", []))
    if sensitivity:
        brackets = _table(["Event", "Excluded UTC bracket start", "Excluded UTC bracket end", "Elapsed bracket (s)"],
            [(row.get("event_id"), row.get("sensitivity_start_utc"), row.get("sensitivity_end_utc"),
              f"{row.get('sensitivity_start_seconds')} – {row.get('sensitivity_end_seconds')}")
             for row in excursions], "Diagnostic exclusion brackets")
        parts.append("<details><summary>Diagnostic excursion sensitivity — whole-window results remain primary</summary>"
            "<p>This calculation omits explicitly bracketed event periods only to assess their "
            "contribution. It does not replace the whole-window stability result or justify deleting "
            "data. Contributions are pooled within separate retained continuity segments; gaps are "
            "never stitched together.</p>" + brackets + _table(
            ["Population", "Event", "τ (s)", "Whole-window Allan (Hz)", "Diagnostic Allan (Hz)",
             "Retained intervals", "Excluded intervals", "Diagnostic terms", "Disjoint 2τ windows", "Coverage"],
            [(_label(row.get("population", "")), row.get("event_id"), row.get("tau_seconds"),
              row.get("whole_allan_deviation_hz"), row.get("diagnostic_allan_deviation_hz"),
              row.get("retained_intervals"), row.get("excluded_intervals"), row.get("diagnostic_terms"),
              row.get("diagnostic_disjoint_two_tau_windows"), _support(row.get("adequate_support")))
             for row in sensitivity], "Diagnostic event sensitivity") + "</details>")
    parts.append("<p><strong>Attribution limit:</strong> both capture paths share the GNSS source "
        "and timer. Agreement between them does not distinguish TCXO rate changes from GNSS timing "
        "variation. A local excursion or a short window with larger Allan deviation is not, by itself, "
        "evidence of sustained TCXO deterioration. No intrinsic oscillator-noise estimate is inferred here.</p>")
    parts.append(_details("Count-mix and stability methods", summary.get("methods")))
    parts.append(_details("Stability diagnostic limitations", summary.get("limitations")))
    parts.append("</section>")
    return "".join(parts)
