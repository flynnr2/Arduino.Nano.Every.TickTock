"""Recalculate a chosen group of already verified recordings for local review."""
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from pendulum_analysis.profile import load_profile
from .contributions import contribution_charts
from .diagnostic_products import DiagnosticStore, scoped_products
from .half_phase_chart import _render_phase_points
from .half_phase_distributions import distribution_data, half_phase_distributions, shared_distribution_spec
from .inputs import load_run, read_json, timing_parts, label_exports
from .motion_history import individual_passages, motion_over_time
from .motion_diagnostics import motion_diagnostics
from .observations import _clean, build_observations
from .phase_history import build_phase_history
from .phase_diagnostics import eligible_spots, full_phase_distribution_ranges, phase_diagnostics, phase_history_exports
from .quality import _exclusions_section, exclusion_evidence
from .sections import aligned_profile_section, half_phase_profiles, table
from .thermal_residuals import ThermalComparison
from .time_windows import _epoch, clip_parts
from .trends import local_trends, trend_section
from .variation_diagnostics import variation_diagnostics

DIAGNOSTIC_SECTIONS = (
    "individual_swings_and_halves", "local_variation", "optical_motion_and_pairs",
    "allan_and_hadamard", "environmental_models", "amplitude_squared_models",
    "phase_pattern_and_contributions", "pps_clock_environment", "data_quality",
)


def _payload(path):
    return json.loads(Path(path).read_text().partition("=")[2].removesuffix(";\n"))


def _utc(text):
    return _epoch(text)


def _date(value):
    return datetime.fromtimestamp(float(value), timezone.utc).strftime("%d %b %Y %H:%M")


def _base_links(fragment):
    return re.sub(r'((?:href|src)=")(?!(?:[a-z]+:|/|#))([^\"]+)"',
                  lambda m: m[1] + "/base/" + m[2] + '"', fragment)


def _pattern_chart(halves, out, scope, display_scales):
    selected, data = distribution_data(halves, scope, display_scales)
    if data is None:
        return ""
    groups = selected.groupby("phase").deviation_us
    points = groups.agg(count="size", median_us="median")
    points["p25_us"], points["p75_us"] = groups.quantile(.25), groups.quantile(.75)
    points = points.reset_index()
    points["aligned_direction"] = np.where(points.phase.mod(2).eq(0), "tick", "tock")
    relative = Path("assets/charts") / scope
    directory = Path(out) / relative
    directory.mkdir(parents=True, exist_ok=True)
    chart, export = relative / "mechanical_half_phase_pattern.png", relative / "mechanical_half_phase_pattern.csv"
    points.to_csv(Path(out) / export, index=False)
    _render_phase_points(points, Path(out) / chart, "us", "Half-period minus selected direction median (µs)", zero=True)
    return (f'<figure><img loading="lazy" src="{chart.as_posix()}" '
            'alt="Median half-period pattern with interquartile whiskers at each aligned swing position">'
            '<figcaption>Dots are medians and whiskers contain the middle 50% of individual swings. '
            'Each aligned direction has one median across the selected recordings subtracted for display. '
            'Solid tick and dashed tock retain the same aligned positions. '
            f'<a href="{export.as_posix()}">Pattern values (CSV)</a>.</figcaption></figure>')


def timing_note(parts, reference):
    """Expose the selected calculation basis and a direct exit/midpoint comparison."""
    rows = []
    for label in ("midpoint", "exit"):
        values = []
        for part in parts:
            f = part["frame"]
            key, valid = label + "_full_pps_s", label + "_calibrated_valid"
            if key in f and valid in f:
                values.extend(f.loc[f[valid].astype(bool), key].dropna().to_numpy())
        rows.append([label.title(), len(values), f"{np.mean(values):.9f}" if values else "Unavailable"])
    return (f'<p><strong>Timing reference: optical {escape(reference)}.</strong> Midpoint is halfway in time between beam entry and exit. '
            'It removes changes in the exit delay as passage speed varies. Mechanical phase assignments stay aligned.</p>'
            + '<details><summary>Compare midpoint and exit timing</summary>'
            + '<p>Midpoint half-period = half the preceding blocked duration + open duration + half the following blocked duration. '
            'This is an optical crossing estimate; it does not correct an off-centre sensor to bottom dead centre. '
            'Original edges and blocked durations are preserved. Unsupported boundary intervals are excluded.</p>'
            + table(["Timing reference", "Eligible periods", "Mean calibrated period (s)"], rows)
            + '</details>')


class SelectionContext:
    """Keep checked source tables once; calculate only requested recording groups."""

    def __init__(self, run, base_root, *, loaded=None, shared_manifest=None, reference=None, native_window=False):
        self.run, self.base_root = Path(run).resolve(), Path(base_root).resolve()
        self.native_window = native_window
        self.audit, self.pooled, self.parts = loaded or load_run(self.run)
        self.by_id = {p["id"]: p for p in self.parts}
        if shared_manifest is None:
            shared_manifest = _payload(self.base_root / "assets/scopes.js")
            shared_manifest["observations"] = _payload(self.base_root / "assets/observations.js")
        self.base = shared_manifest
        self.profile = load_profile(self.pooled["shared_settings"]["profile"])
        self.context = read_json(self.run / "operator-context.json")["events"]
        end = _utc(self.audit["requested_end_utc_exclusive"])
        self.regimes = [dict(r, start_utc=_utc(r["start_utc"]),
                             end_utc=_utc(r["end_utc"]) if r.get("end_utc") else end)
                        for r in read_json(self.run / "operating-regimes.json")["regimes"]]
        clean = self.audit.get("operator_context", {}).get("clean_period_start_utc")
        clean = _utc(clean) if clean else None
        later = sorted(_utc(e["receipt_utc"]) for e in self.context
                       if clean is not None and _utc(e["receipt_utc"]) > clean)
        if reference is not None:
            if len(reference) != 2:
                raise ValueError("Historical comparison needs a start and an exclusive end")
            bounds = tuple(_utc(t) if isinstance(t, str) else float(t) for t in reference)
        else:
            bounds = (clean, later[0]) if clean is not None and later else None
        # Missing historical support must not prevent the ordinary assessment.
        start = _utc(self.audit.get("requested_start_utc", "1970-01-01T00:00:00Z"))
        self.reference_available = bool(bounds and start <= bounds[0] < bounds[1] <= end)
        if reference is not None and not self.reference_available:
            raise ValueError("Historical comparison bounds must lie within the selected recording span")
        self.reference = bounds if self.reference_available else (0., 1.)
        self.reference_label = (f"{_date(self.reference[0])} to {_date(self.reference[1])} GMT"
                                if self.reference_available else "Unavailable for this recording span")
        self.labels = {p["id"]: self.base["labels"].get(p["id"], p["id"])
                       for p in self.parts}
        self.colours = self.base["sessionColours"]
        self.shared_chunks = {}
        self.diagnostic_store = DiagnosticStore()
        for part in self.base["observations"]["parts"]:
            meta = dict(part, chunks=[dict(c, url="/base/" + c["url"].lstrip("/")) for c in part["chunks"]])
            self.shared_chunks[part["id"]] = meta
        self.available_recordings = [dict(id=p["id"], label=self.labels[p["id"]],
                                          rows=len(p["frame"]), valid_rows=int(p["frame"].calibrated_valid.sum()),
                                          start_utc=float(p["frame"].receipt_utc.min()),
                                          end_utc=float(p["frame"].receipt_utc.max())) for p in self.parts]

    def validate_selection(self, selected_ids):
        if not isinstance(selected_ids, (list, tuple)) or not selected_ids:
            raise ValueError("Choose at least one recording.")
        if any(not isinstance(key, str) or key not in self.by_id for key in selected_ids):
            raise ValueError("The selection contains an unknown recording.")
        if len(set(selected_ids)) != len(selected_ids):
            raise ValueError("Each recording can be selected only once.")
        chosen = set(selected_ids)
        return tuple(p["id"] for p in self.parts if p["id"] in chosen)

    def _quality(self, selected, key, out, *, window=None):
        records = [{"id": p["id"]} for p in selected]
        excluded = sum(int((~p["frame"].calibrated_valid).sum()) for p in selected)
        rows = [[self.labels[p["id"]].split(" · ")[0], len(p["frame"]),
                 int(p["frame"].calibrated_valid.sum()), int((~p["frame"].calibrated_valid).sum())]
                for p in selected]
        quality = table(["Recording", "Recorded periods", "Eligible calibrated periods", "Excluded"], rows)
        reasons = {p["id"]: exclusion_evidence(p, sealed_only=self.native_window) for p in selected}
        quality += _exclusions_section(key, records, reasons,
                                       {p["id"]: p for p in selected}, out)
        pps, exceptions = [], []
        for part in selected:
            if self.native_window:
                continue
            source = self.base["scopes"][part["id"]]
            title = escape(self.labels[part["id"]])
            suffix = " · full recording" if window else ""
            pps.append(f'<details><summary>{title}{suffix}</summary>{_base_links(source["pps"])}</details>')
            evidence = _base_links(source["quality"]).replace('id="exclusion-reasons"',
                                                               f'id="source-exclusions-{part["id"]}"')
            quality += f'<details><summary>Source checks and exports · {title}{suffix}</summary>{evidence}</details>'
            if not window:
                exceptions.extend(source["exceptions"])
        if excluded:
            exceptions.insert(0, f"{excluded:,} period records lack eligible calibrated timing; reasons are listed below.")
        pps_scope = ("Source PPS diagnostics cover the full recordings listed below."
                     if window else "PPS capture evidence is shown for each selected recording.")
        if self.native_window:
            pps_scope = "PPS calibration is reflected in the eligible optical periods."
        return dict(quality=quality, pps=f"<p>{pps_scope}</p>" + "".join(pps),
                    exceptions=list(dict.fromkeys(exceptions)))

    def _mechanical(self, selected, phase_data, display_halves, display_scales, out, scope, compare, reference_rows):
        if self.profile.name != "synchronome":
            return ""
        if compare and reference_rows:
            return aligned_profile_section(selected, phase_data, out, scope, self.colours, include_motion=False)
        halves = phase_data[1]
        if halves.empty:
            return "<p>No accepted impulse alignment is available for these recordings. Their calibrated full periods remain in rate and time-history results.</p>"
        view = halves if scope == "all" else halves.loc[halves.part.eq(scope)]
        if view.empty:
            return "<p>No accepted impulse alignment is available for these recordings. Their calibrated full periods remain in rate and time-history results.</p>"
        body = ""
        if compare:
            body += "<p>No selected readings fall in the historical comparison window. Historical changes and timing flags are unavailable.</p>"
        body += ('<h3>Half-period pattern</h3><p>This shows where the impulse cycle changes the timing of individual swings. '
                 'Zero is the selected recordings’ direction median for display. The pattern uses every verified half.</p>'
                 + _pattern_chart(display_halves, out, scope, display_scales)
                 + '<p><a href="#motion-by-phase">Explore optical motion by phase</a>.</p>'
                 + '<h3>Individual swing-duration distributions</h3>')
        distribution = half_phase_distributions(display_halves, out, scope, display_scales)
        distribution = distribution.replace("pooled reference median", "selected direction median for display")
        path = Path(out) / "assets/charts" / scope / "mechanical_half_phase_distributions.json"
        if path.is_file():
            data = read_json(path)
            data["centre_policy"] = "selected direction median for display"
            data["metric"] = "Half-period minus nominal half-period, minus the selected direction median for display (µs)"
            path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        return body + distribution

    def _diagnostic_evidence(self, prepared, originals, quality, out, scope, timing_reference):
        """Explain additional derived-product boundaries without changing rate eligibility."""
        rows, population = [], []
        for part in prepared:
            frame, original = part['frame'], originals[part['id']]['frame']
            reason = frame.get('diagnostic_exclusion_reason', pd.Series('', index=frame.index))
            excluded = frame.loc[reason.ne('') & original.calibrated_valid].copy()
            population.append(dict(recording=part['id'], recorded_rows=len(frame),
                                   eligible_source_swings=int(original.calibrated_valid.sum()),
                                   eligible_derived_swings=int(frame.calibrated_valid.sum()),
                                   additional_derived_exclusions=len(excluded)))
            if not excluded.empty:
                columns = [name for name in ('source_row', 'seq', 'receipt_utc', 'capture_epoch', 'analysis_epoch',
                           'tick_source_row', 'tock_source_row', 'diagnostic_exclusion_reason') if name in excluded]
                rows.append(excluded[columns].assign(recording=part['id']))
        relative = Path('assets/charts') / scope
        directory = Path(out) / relative
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'diagnostic_basis.json').write_text(json.dumps(dict(
            timing_reference=timing_reference, populations=population,
            alignment='Aligned tick swings occupy even positions and tock swings occupy odd positions. Unanchored labels remain recorded.',
            continuity='Recording, native capture epoch, calibration-counter domain, explicit acquisition boundary and alignment changes split local construction. Verified file rotations and receipt-labelling changes remain continuous.',
            owner_policy='A borrowed half crossing a calibration-counter domain or explicit acquisition boundary is excluded from derived diagnostics only.'), indent=2)+'\n')
        quality['quality'] += ('<details><summary>Derived diagnostic populations and boundaries</summary>'
                              '<p>Cycles, rolling means and paired motion require continuous, compatible constituent readings. '
                              'These checks are applied before pooling. Ordinary source rate and individual period inspection retain their own stated eligibility.</p>'
                              f'<p><a href="{relative.as_posix()}/diagnostic_basis.json">Timing, alignment, boundary policy and row counts (JSON)</a></p>')
        if rows:
            excluded = pd.concat(rows, ignore_index=True)
            excluded.to_csv(directory / 'diagnostic_exclusions.csv.gz', index=False)
            quality['quality'] += (f'<p>{len(excluded):,} otherwise eligible source periods are omitted from derived diagnostics because '
                                   'their paired halves cross a known capture or calibration boundary. '
                                   f'<a href="{relative.as_posix()}/diagnostic_exclusions.csv.gz">Each reading and exact reason (compressed CSV)</a>.</p>')
            quality['exceptions'].append(f'{len(excluded):,} source periods cannot support continuous paired diagnostics; see derived diagnostic populations in Data quality.')
        quality['quality'] += '</details>'

    def build(self, selected_ids, out, *, compare_reference=False, timing_reference="midpoint",
              row_sink=None, window=None, share_window_chunks=False):
        """Calculate a recording selection or the population inside a receipt-time window."""
        from .selection_environment import (amplitude_environment_for_selection, clock_environment_for_selection,
                                            environment_for_selection, stability_for_selection)

        ids = self.validate_selection(selected_ids)
        if compare_reference and not self.reference_available:
            raise ValueError("No supported historical comparison window is available for this recording span")
        source_parts = [self.by_id[key] for key in ids]
        clipped = clip_parts(source_parts, window) if window else source_parts
        if not clipped:
            raise ValueError("No pendulum observations fall within that time range.")
        parts = [
            p if p is self.by_id[p["id"]] and p["settings"].get("timing_reference") == timing_reference
            else timing_parts([p], timing_reference)[0]
            for p in clipped
        ]
        selected_by_id = {p["id"]: p for p in parts}
        print('Calculating continuous local diagnostics before pooling', flush=True)
        # Whole recordings share their local calculations. Keep partial
        # populations out of the recording cache and release them after use.
        if window:
            partial = {p["id"] for p in parts if len(p["frame"]) != len(self.by_id[p["id"]]["frame"])}
            diagnostic_parts, products = self.diagnostic_store.products(parts, partial=partial)
        else:
            diagnostic_parts, products = self.diagnostic_store.products(parts)
        full_phase_ranges = full_phase_distribution_ranges(eligible_spots(products))
        mapping = {key: key for key in ids} if self.native_window else None
        if not self.native_window:
            diagnostic_parts = self.diagnostic_store.with_clocks(self.run, diagnostic_parts)
        if window:
            diagnostic_parts = [dict(p, clock_frame=self._window_clock(p["clock_frame"], window))
                                for p in diagnostic_parts]
        diagnostics_by_id = {p["id"]: p for p in diagnostic_parts}
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "assets").mkdir(exist_ok=True)
        screening_reference = self.reference if compare_reference else (0., 1.)
        chunks = self.shared_chunks
        chunk_prefix = ""
        if window:
            identity = (ids, window.start, window.end, timing_reference, compare_reference)
            chunk_prefix = hashlib.sha256(repr(identity).encode()).hexdigest()[:16] + "-"
            chunks = ({p["id"]: chunks[p["id"]] for p in parts
                       if p["id"] not in partial}
                      if share_window_chunks and not compare_reference else None)
        observations = build_observations(parts, out, self.regimes, screening_reference, self.profile.name,
                                          shared_chunks=chunks, row_sink=row_sink, chunk_prefix=chunk_prefix)
        observations["reference"].update(start_utc=self.reference[0], end_utc=self.reference[1], enabled=bool(compare_reference))
        history = build_phase_history(parts, self.reference)
        observations["phase_history"] = history
        pd.DataFrame(observations["events"]).to_csv(out / "assets/event-register.csv.gz", index=False)
        passages = individual_passages(parts, screening_reference, self.regimes)
        phase_data = half_phase_profiles(passages, self.profile)
        reference_rows = sum(group["rows"] for group in observations["reference"].get("groups", []))
        display_halves = phase_data[1].copy()
        display_scales = None
        if not display_halves.empty and (not compare_reference or not reference_rows):
            display_halves["reference"] = True
            display_scales = shared_distribution_spec(display_halves)
        series = pd.concat([local_trends(p, self.profile, self.regimes) for p in parts], ignore_index=True)
        labels = {"all": "Selected time range" if window else "Selected recordings · pooled"}
        if not window:
            labels.update({key: self.labels[key] for key in ids})
        names = {regime["id"]: f"Setting {i}" for i, regime in enumerate(self.regimes, 1)}
        thermal = ThermalComparison(self.audit, diagnostic_parts)
        if window:
            thermal.spans.update({p["id"]: (p["frame"].receipt_utc.max() - p["frame"].receipt_utc.min()) / 3600
                                  for p in diagnostic_parts})
        scopes = {}
        events = ([e for e in self.context if window.start <= _utc(e["receipt_utc"]) < window.end]
                  if window else self.context)
        context = "<ol>" + "".join(f'<li>{escape(_date(_utc(e["receipt_utc"])))} GMT · {escape(e["event"])}</li>'
                                    for e in events) + "</ol>"
        for key in labels:
            print('Building diagnostic view · ' + labels[key], flush=True)
            selected = parts if key == "all" else [selected_by_id[key]]
            local_parts = diagnostic_parts if key == "all" else [diagnostics_by_id[key]]
            local_products = products if key == "all" else scoped_products(products, [key])
            metrics, trend = trend_section(series, key, self.pooled["shared_settings"]["swing_period_s"],
                                           out, events, names, self.colours, self.profile.cycle_events)
            quality = self._quality(selected, key, out, window=window)
            self._diagnostic_evidence(local_parts, selected_by_id, quality, out, key, timing_reference)
            unanchored = (sum(int((p["frame"].calibrated_valid & ~p["frame"].impulse_aligned).sum())
                              for p in selected) if window and self.profile.name == "synchronome"
                          else sum(int((p.get("alignment") or {}).get("unanchored", 0)) for p in selected))
            if compare_reference:
                ref_note = (f'<p><strong>Historical comparison</strong> · {_date(self.reference[0])} to {_date(self.reference[1])} GMT. '
                            'Only the selected recordings supply the reference readings.</p>')
                if not reference_rows:
                    ref_note += "<p>No selected readings fall in this window. Historical changes and timing flags are unavailable.</p>"
            else:
                ref_note = ""
            ref_note = timing_note(selected, timing_reference) + ref_note
            general = '<h3>Passage speed and estimated semi-amplitude over time</h3>' + motion_over_time(passages, out, key)
            general += '<details><summary>Local variation · 15-period means and two-minute spread</summary>' + variation_diagnostics(local_parts, local_products, out, key, self.colours) + '</details>'
            general += motion_diagnostics(local_parts, local_products, out, key, phase_data[1])
            # A short unanchored recording can support source-sequence accounting,
            # but cannot enter a shared mechanical-phase comparison.
            if key != "all" and self.profile.name == "synchronome" and unanchored:
                general += contribution_charts(selected_by_id[key], out)
            general += '<h3>Rate stability over different averaging times</h3>' + stability_for_selection(self.run, local_parts, out, mapping, scope=key, products=local_products)
            mechanical = self._mechanical(parts, phase_data, display_halves, display_scales,
                                          out, key, compare_reference, reference_rows)
            if self.profile.name == "synchronome":
                mechanical = ('<h3>Phase pattern and contributions</h3>'
                              + phase_diagnostics(local_parts, local_products, out, key, self.colours,
                                                  self.labels, full_phase_ranges)
                              + mechanical)
            environment = environment_for_selection(self.run, local_parts, out, mapping, scope=key, thermal=thermal)
            environment += amplitude_environment_for_selection(self.run, local_parts, local_products, out, scope=key)
            clock_parts = ([p for p in local_parts if p["clock_frame"] is not None and not p["clock_frame"].empty]
                           if window else local_parts)
            clock_environment = (clock_environment_for_selection(self.run, clock_parts, out, mapping, scope=key)
                                 if clock_parts else "<p>No matched capture-clock samples in this time range.</p>")
            quality["pps"] += ('<details><summary>Capture-clock environmental response</summary>'
                               + clock_environment + '</details>')
            span = _date(min(p["frame"].receipt_utc.min() for p in selected)) + " – " + _date(max(p["frame"].receipt_utc.max() for p in selected)) + " GMT"
            excluded = sum(int((~p["frame"].calibrated_valid).sum()) for p in selected)
            warnings = []
            if excluded:
                warnings.append(f"{excluded:,} periods excluded from calibrated results")
            if unanchored:
                warnings.append(f"{unanchored:,} calibrated periods lack accepted mechanical phase")
            scopes[key] = dict(**quality, exceptionTitle="Exceptions · " + (" · ".join(warnings) or "source recording context"),
                               span=span, metrics=metrics, trend=trend, context=context, referenceNote=ref_note,
                               general=general, historyExports=phase_history_exports(history, out, key, self.colours),
                               mechanical=mechanical, environment=environment)
        legend = '<strong>Recording colours</strong><ul>' + "".join(
            f'<li><i style="--swatch:{self.colours[key]}"></i>{escape(self.labels[key].split(" · ")[0])}</li>'
            for key in selected_by_id) + '</ul>'
        label_exports(out, timing_reference)
        return _clean(dict(title=f"{self.profile.display_name} pendulum report", labels=labels, scopes=scopes,
                           timing_reference=timing_reference,
                           diagnostic_sections=list(DIAGNOSTIC_SECTIONS),
                           coverage=f'{len(parts)} selected recordings · {sum(len(p["frame"]) for p in parts):,} recorded periods',
                           sessionColours=self.colours, legend=legend,
                           referenceLabel=self.reference_label, referenceAvailable=self.reference_available,
                           observations=observations, availableRecordings=self.available_recordings,
                           selection=dict(recordings=list(ids), compare_reference=bool(compare_reference), timing_reference=timing_reference,
                                          **({"time_window": window.as_dict()} if window else {}),
                                          reference_policy="selected recordings within fixed operator window" if compare_reference else "historical comparison disabled",
                                          reference_rows=reference_rows,
                                          distribution_centre="historical selected-recording direction median" if compare_reference and reference_rows else "selected direction median for display")))

    @staticmethod
    def _window_clock(clock, window):
        if clock is None:
            return None
        inside = clock.receipt_utc.ge(window.start) & clock.receipt_utc.lt(window.end)
        # Each PPS interval ends at the current row. Retain it only when
        # its preceding receipt witness is also inside the window.
        selected = clock.loc[inside].copy()
        selected["frequency_valid"] &= inside.shift(fill_value=False).loc[selected.index]
        return selected
