"""Static period report pages from a saved and verified report scope."""

from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re

from .layout import Page, Report, figure, table


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _text(markup):
    parser = _Text()
    parser.feed(markup)
    return " ".join("".join(parser.parts).split())


def _utc(value):
    if isinstance(value, (int, float)):
        instant = datetime.fromtimestamp(value, timezone.utc)
    else:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return instant.strftime("%d %b %Y %H:%M")


def _scope_data(path):
    # The saved report starts with a JSON assignment to window.REVIEW.
    assignment = path.read_text(encoding="utf-8").strip()
    target, _separator, data = assignment.partition("=")
    if target.strip() != "window.REVIEW" or not data.endswith(";"):
        raise ValueError("Saved timing report scope data has an unsupported format")
    return json.loads(data[:-1])


def _metric_rows(view):
    fields = re.findall(r"<span>(.*?)</span><strong>(.*?)</strong><small>(.*?)</small>",
                        view["metrics"], re.DOTALL)
    return [tuple(map(_text, row)) for row in fields]


def _coverage_rows(recordings):
    for recording in recordings:
        observed = (f'{_utc(recording["start_utc"])} to {_utc(recording["end_utc"])}')
        yield (recording["label"].split(" · ", 1)[0], observed, f'{recording["rows"]:,}',
               f'{recording["valid_rows"]:,}', f'{recording["rows"]-recording["valid_rows"]:,}')


def build(run: Path, scope: str = "all") -> Report:
    """Choose static figures and evidence from a verified pooled period dataset."""
    run = run.resolve()
    source = run / "analysis_report"
    manifest_path = source / "build.json"
    scope_path = source / "assets/scopes.js"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    audit = json.loads((run / "selection-audit.json").read_text(encoding="utf-8"))
    document = _scope_data(scope_path)
    if scope not in document["scopes"]:
        choices = ", ".join(document["scopes"])
        raise ValueError(f"Unknown timing report scope {scope!r}. Choose from {choices}.")
    view = document["scopes"][scope]
    recordings = [item for item in document["availableRecordings"] if scope in ("all", item["id"])]
    if not recordings:
        raise ValueError(f"Timing report scope {scope!r} contains no recordings")
    recorded = sum(item["rows"] for item in recordings)
    eligible = sum(item["valid_rows"] for item in recordings)
    if scope == "all" and (recorded != manifest["swing_rows"] or eligible != manifest["eligible"]):
        raise ValueError("Timing report counts disagree with the verified report")
    start = _utc(audit["requested_start_utc"])
    end = _utc(audit["requested_end_utc_exclusive"])
    if scope == "all":
        scope_name = f"Pooled view of {len(recordings)} recordings"
    else:
        scope_name = recordings[0]["label"].split(" · ", 1)[0]
    reference = {"midpoint": "optical midpoint", "exit": "optical exit"}.get(
        manifest["timing_reference"], manifest["timing_reference"])
    chart_path = Path("assets/charts") / scope
    assets = manifest["output_hashes"]

    def chart(name, caption, *, size="full", recording_scope=scope):
        path = Path("assets/charts") / recording_scope / name
        return figure(source / path, caption, size=size) if path.as_posix() in assets else ""

    pages = []
    coverage = (
        f'<p class="lede"><strong>{escape(scope_name)}</strong> · {recorded:,} recorded periods · '
        f'{eligible:,} eligible calibrated periods</p>'
        f'<p>Audited window {start} to {end} UTC, with an exclusive end. Timing reference is '
        f'{escape(reference)}. Times on the charts are source receipt labels.</p>'
    )
    if scope != "all":
        first = _utc(recordings[0]["start_utc"])
        last = _utc(recordings[0]["end_utc"])
        coverage += f"<p>Selected recording receipts span {first} to {last} UTC.</p>"
    metrics = _metric_rows(view)
    if metrics:
        coverage += table(("Measure", "Result", "Support"), metrics)
    rate = chart("rate_and_arc.png",
                 "Hourly PPS-calibrated gain or loss and estimated one-sided arc. "
                 "Hourly rate uses complete cycles within one run and at least 30 measured minutes. "
                 "Numbered chart markers refer to the operating log.")
    if not rate:
        rate = "<p>Sustained hourly rate is unavailable for this scope.</p>"
    pages.append(Page("Operating assessment", coverage + rate, "Window and rate"))

    allan = chart("selected_complete_cycle_stability.png",
                  "Allan stability of the complete-cycle rate across supported averaging times.", size="medium")
    hadamard = chart("selected_complete_cycle_hadamard_stability.png",
                     "Hadamard stability over the supported averaging times.", size="medium")
    if allan or hadamard:
        pages.append(Page("Stability across averaging times", allan + hadamard, "Timing stability"))

    history = chart("opening_swing_history.png",
                    "Five-minute median full-period error by mechanical phase, coloured by recording.",
                    size="small")
    variation = chart("local_variation_central98.png",
                      "Local variation of complete 15-period means and two-minute spread. "
                      "Display limits emphasise the central 98%; the companion export retains all values.",
                      size="medium")
    if history:
        pages.append(Page("Period history", history + variation, "Time history"))
    else:
        history = chart("full_phase_five_minute_history.png",
                        "Five-minute UTC bins show median and observed range. The triangles identify "
                        "values beyond each phase’s central display range.", size="tall")
        if history or variation:
            pages.append(Page("Period history", history or variation, "Time history"))

    profile = chart("full_phase_profile.png",
                    "Median and middle 50% for each period position. Phases 0 and 1 use separate vertical "
                    "scales, and phases 2 to 14 share one scale.", size="medium")
    for recording in sorted(recordings, key=lambda item: item["end_utc"], reverse=True):
        part = recording["id"]
        selected = recording["label"].split(" · ", 1)[0]
        label = (f"Contributions against the nominal full period in {selected}. "
                 "Each column is a complete anchored 15-period cycle. The line represents the signed sum.")
        contributions = chart("pooled_signed_cycle_nominal.png", label, size="medium",
                              recording_scope=part)
        if contributions:
            break
    if profile or contributions:
        phase_note = ("Each eligible aligned observation contributes to the selected phase profile. "
                      "The companion export includes every retained contribution in the scope.")
        pages.append(Page("Impulse phase pattern and cycle contributions",
                          f"<p>{phase_note}</p>" + profile + contributions, "Mechanical cycle"))

    motion = chart("motion_over_time.png",
                   "Passage speed and estimated one-sided semi-amplitude by hourly receipt bin. "
                   "Whiskers show the middle 50% of the individual passage measurements.", size="medium")
    speed = chart("mechanical_half_phase_speed.png",
                  "Passage speed at each mechanical swing position for all eligible aligned passages.",
                  size="medium")
    if motion or speed:
        pages.append(Page("Optical motion", motion + speed, "Speed and swing arc"))

    environment = chart("selected_environment_later_hours.png",
                        "A model fitted to earlier measured hours and evaluated against later full hours.",
                        size="medium")
    if not environment:
        environment = chart("selected_environment_temperature_density_full_hours.png",
                            "Selected hourly environmental measurements and period change.", size="medium")
    amplitude = chart("selected_amplitude_squared_period.png",
                      "Pendulum period and squared estimated semi-amplitude for complete selected hours.", size="small")
    if environment or amplitude:
        summary = re.findall(r"<p>(.*?)</p>", view["environment"], re.DOTALL)
        first_findings = "".join(f"<p>{escape(_text(line))}</p>" for line in summary[1:2])
        pages.append(Page("Environmental sensitivity", first_findings + environment + amplitude,
                          "Measured associations"))

    thermal = chart("selected_thermal_residuals.png",
                    "Hourly period residuals on identical matched cycles, with and without the fixed two-hour thermal term. "
                    "The chart identifies whether the slopes are pooled or fitted to this recording.")
    if thermal:
        pages.append(Page("Thermal lag and remaining period variation", thermal, "Environmental residuals"))

    exports = [
        ("Five-minute phase minima, maxima and receipt rows", "full_phase_five_minute_history.csv.gz"),
        ("Weekly phase minima, maxima and receipt rows", "full_phase_weekly_history.csv.gz"),
        ("Eligible periods by cycle position and source identity", "full_phase_observations.csv.gz"),
        ("All retained signed cycle contributions for this scope", "pooled_signed_cycle_values.csv.gz"),
        ("Hourly passage speed and amplitude", "motion_over_time.csv"),
        ("Matched hourly thermal predictions and residuals", "selected_thermal_residuals.csv"),
        ("Thermal fit support and coefficients", "selected_thermal_models.json"),
    ]
    entries = [(label, f"analysis_report/{(chart_path / name).as_posix()}")
               for label, name in exports if (chart_path / name).as_posix() in assets]
    event_register = "assets/event-register.csv.gz"
    if event_register in assets:
        entries.append(("Event register and period identifiers", f"analysis_report/{event_register}"))
    entries.append(("Capture selection, source ranges and verification", "selection-audit.json"))
    events = audit["operator_context"]["events"]
    if scope != "all":
        lower, upper = (recordings[0][field] for field in ("start_utc", "end_utc"))
        events = [event for event in events if lower <= datetime.fromisoformat(
            event["receipt_utc"].replace("Z", "+00:00")).timestamp() <= upper]
    for offset in range(0, len(recordings), 18):
        data = list(_coverage_rows(recordings[offset:offset + 18]))
        body = ("<p>Eligible means a calibrated full period. Recording boundaries remain separate in "
                "the calculations. Dates in the table indicate source receipts, in UTC.</p>"
                + table(("Recording", "First to last receipt", "Recorded", "Eligible", "Excluded"), data))
        if offset == 0:
            phase_limit = next((part for part in view["exceptionTitle"].split(" · ")
                                if "lack accepted mechanical phase" in part), "")
            if phase_limit:
                body += f"<p>{escape(phase_limit)}.</p>"
        if offset == 0 and events:
            body += "<h2>Operating log</h2>" + table(("Approximate receipt time (UTC)", "Operator observation"), [
                (_utc(event["receipt_utc"]), event["event"]) for event in events
            ])
        pages.append(Page("Recording coverage", body, "Sample counts and exclusions"))
    pages.append(Page("Source evidence and exports",
                      "<p>Paths are relative to the verified run directory. The CSVs retain source rows, "
                      "receipt labels and exact measurements for inspection.</p>"
                      + table(("Evidence", "Companion file"), entries), "Audit trail"))
    return Report(f"{document['title']} · {scope_name}", pages, (scope_path,))
