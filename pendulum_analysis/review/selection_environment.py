"""Refit environmental checks and pool stability for an explicit recording subset."""
from datetime import timezone
from html import escape
import json
from pathlib import Path

import numpy as np
import pandas as pd

from pendulum_analysis.pooled_regression import THERMAL_LAG_COLUMN, build_hourly, fit_models, load_regimes
from pendulum_analysis.pooled_swing import _pool_stability, _settings
from pendulum_analysis.swing_components import core
from pendulum_analysis.swing_components.report import frame_events
from pendulum_analysis.suite.common import finite_json

from .inputs import read_json, sha256
from .sections import held_out_sessions, table
from .stability_chart import MIN_DISJOINT_SPANS, supported_points


FEATURES = ("temperature_C", "density_kg_m3")


def _selection(run, selected_parts, original_id_map):
    mapping = original_id_map
    if mapping is None:
        reports = read_json(Path(run) / "swing_analysis/summary.json")["reports"]
        mapping = {item["path"]: f"group-{i:04d}" for i, item in enumerate(reports, 1)}
    ids = [part["id"] for part in selected_parts]
    if not ids or len(set(ids)) != len(ids) or not set(ids).issubset(mapping):
        raise ValueError("Select distinct known recordings")
    return {ident: mapping[ident] for ident in ids}


def _recomputed_parts(parts, mapping):
    result = []
    for part in parts:
        frame = part["frame"].copy()
        frame["local_epoch"] = frame.epoch
        frame["analysis_epoch"] = mapping[part["id"]] + ":e" + frame.epoch.astype(str)
        result.append(dict(part, id=mapping[part["id"]], frame=frame, package="swing"))
    return result


def _timing_reference(parts):
    values = {p.get("settings", {}).get("timing_reference", "exit") for p in parts}
    if len(values) != 1:
        raise ValueError("Selected recordings have inconsistent timing references")
    return next(iter(values))


def _directory(out, scope):
    if not scope or Path(scope).name != scope or scope in {".", ".."}:
        raise ValueError("Invalid environmental chart scope")
    relative = Path("assets/charts") / scope
    (Path(out) / relative).mkdir(parents=True, exist_ok=True)
    return relative


def _equation_chart(model, predictions, destination):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as dates
    from matplotlib import pyplot as plt

    centres = {row["baseline_group"]: row for row in model["training_baselines"]}
    rows = predictions.loc[predictions.channel.eq("temperature_density")
                           & predictions.population.eq("chronological_holdout")].copy()
    rows["constant"] = rows.baseline_group.map({key: row["response_centre"] for key, row in centres.items()})
    estimate = rows.constant.copy()
    for feature in FEATURES:
        centre = rows.baseline_group.map({key: row["sensor_centres"][feature] for key, row in centres.items()})
        estimate += (rows[feature] - centre) * model["training_slopes"][feature]
    if not np.allclose(estimate, rows.fitted, rtol=1e-10, atol=1e-9):
        raise ValueError("Selected environmental equation disagrees with its predictions")
    fig, ax = plt.subplots(figsize=(11, 5.8))
    fig.subplots_adjust(left=.09, right=.98, bottom=.17, top=.65)
    fig.suptitle("Selected recordings · temperature and air-density prediction", x=.09, ha="left", y=.98, fontsize=14)
    slopes = model["training_slopes"]
    fig.text(.09, .90, f'Predicted ΔP − cᵍ = {slopes[FEATURES[0]]:+.6f} (T − Tᵍ) '
             f'{slopes[FEATURES[1]]:+.6f} (ρ − ρᵍ) [µs]', fontsize=11)
    fig.text(.09, .85, "Group centres cᵍ, Tᵍ and ρᵍ use the earlier training hours in each continuous segment and washer setting.", fontsize=9)
    fig.text(.09, .80, f'{model["train_hours"]} earlier hours fit the equation; {model["test_hours"]} later hours test it.', fontsize=10)
    fig.text(.09, .75, f'Later-hour RMSE · model {model["test_rmse"]:.3f} µs · matched constant '
             f'{model["test_baseline_rmse"]:.3f} µs', fontsize=10)
    labelled = False
    for _, run in rows.groupby(["baseline_group", "run"], sort=False):
        run = run.sort_values("hour")
        for _, group in run.groupby(run.hour.diff().ne(1).cumsum()):
            times = pd.to_datetime(group.receipt_utc, unit="s", utc=True)
            ax.plot(times, group.observed - group.constant, "o-", color="#253f52", lw=1, ms=3,
                    label="Observed later hours" if not labelled else None)
            ax.plot(times, group.fitted - group.constant, "s-", color="#c16a30", lw=1.3, ms=3,
                    label="Selected training fit" if not labelled else None)
            labelled = True
    ax.axhline(0, color="#74838c", ls="--", lw=1, label="Matched training constant")
    ax.set(xlabel="Source receipt time (GMT)", ylabel="Full-period deviation from\ngroup training constant (µs)")
    locator = dates.AutoDateLocator(minticks=4, maxticks=8)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(dates.ConciseDateFormatter(locator, tz=timezone.utc))
    ax.spines[["right", "top"]].set_visible(False)
    ax.grid(axis="y", alpha=.18)
    ax.legend(frameon=False, fontsize=8)
    fig.text(.09, .04, "Earlier 70% and later 30% are split within each group. Separate recordings, segments and gaps have separate traces.", fontsize=8)
    fig.savefig(destination, dpi=135)
    plt.close(fig)


def _number(value):
    return f"{value:.6g}" if isinstance(value, (int, float, np.number)) and np.isfinite(value) else "Unavailable"


def _model_details(models, sensitivity, predictions, out, relative, prefix, unit):
    """Readable diagnostics accompany the exact exported selected populations."""
    labels = {"temperature_density": "Temperature and air density", "temperature_C": "Temperature",
              "humidity_pct": "Humidity", "pressure_hPa": "Pressure", "joint_sensors": "All sensors",
              "density_kg_m3": "Air density", "amplitude": "Amplitude² only",
              "environment": "Environment only", "environment_amplitude": "Environment and amplitude²"}
    html = '<details><summary>Full-hour fits, residuals, coefficients and setting sensitivity</summary>'
    html += ('<p>Full-fit curves describe all supported selected hours; they are separate from later-hour prediction checks. '
             'Lines stop at missing hours, source runs and continuous-segment or setting boundaries. '
             'Shared slopes use sample-weighted departures from each segment × setting centre. '
             'Rank and condition measure whether predictors can be separated; unsupported slopes are withheld. '
             'These associations do not establish cause.</p>')
    html += table(["Model", "Hours", "Groups", f"Full-fit error ({unit})", "Within-group R²", "Rank", "Condition", "Fit status"],
                  [[labels.get(m["channel"], m["channel"]), m.get("hours", 0), m.get("baseline_groups", 0),
                    _number(m.get("fit_rmse")), _number(m.get("fit_r_squared")), m.get("predictor_rank", "Unavailable"),
                    _number(m.get("condition_number")), m.get("status", "Unavailable")] for m in models])
    coefficient_rows, centre_rows = [], []
    for model in models:
        label = labels.get(model["channel"], model["channel"])
        for population, slopes, centres in (("All supported hours", model.get("slopes", {}), model.get("baselines", [])),
                                             ("Earlier training hours", model.get("training_slopes", {}), model.get("training_baselines", []))):
            for feature, value in slopes.items():
                coefficient_rows.append([label, population, feature, _number(value)])
            for row in centres:
                centre_rows.append([label, population, row["baseline_group"], _number(row["response_centre"]),
                                    "; ".join(f'{key} = {_number(value)}' for key, value in row["sensor_centres"].items())])
    html += '<h4>Coefficients in original sensor units</h4>' + table(
        ["Model", "Fit population", "Predictor", f"Slope ({unit} per unit)"], coefficient_rows)
    html += '<details><summary>Group response and sensor centres</summary>' + table(
        ["Model", "Fit population", "Continuous segment / setting", f"Response centre ({unit})", "Sensor centres"], centre_rows) + '</details>'
    html += '<h4>Setting sensitivity</h4>' + table(
        ["Model", "Setting", "Hours", "Rank", "Condition", "Slopes", "Status"],
        [[labels.get(row["channel"], row["channel"]), row["regime"], row["hours"], row.get("predictor_rank", "Unavailable"),
          _number(row.get("condition_number")), "; ".join(f'{key}: {_number(value)}' for key, value in row.get("slopes", {}).items()) or "Unavailable",
          row["status"]] for row in sensitivity])
    if "population" in predictions:
        full = predictions.loc[predictions.population.eq("full_fit")]
        if not full.empty:
            import matplotlib
            matplotlib.use("Agg")
            from matplotlib import pyplot as plt
            for channel, data in full.groupby("channel", sort=False):
                fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
                use_utc = "receipt_utc" in data and np.isfinite(data.receipt_utc).all()
                labelled = False
                for _, group in data.groupby(["baseline_group", "run"], sort=False):
                    group = group.sort_values("hour")
                    for _, segment in group.groupby(group.hour.diff().ne(1).cumsum(), sort=False):
                        x = pd.to_datetime(segment.receipt_utc, unit="s", utc=True) if use_utc else segment.hour
                        axes[0].plot(x, segment.observed, "o-", color="#253f52", ms=2, lw=.7,
                                     label="Observed" if not labelled else None)
                        axes[0].plot(x, segment.fitted, "s-", color="#c16a30", ms=2, lw=.8,
                                     label="Full fit" if not labelled else None)
                        axes[1].plot(x, segment.residual, ".-", color="#126b87", ms=3, lw=.7)
                        labelled = True
                axes[0].set(ylabel=f"Hourly response ({unit})", title=labels.get(channel, channel))
                axes[1].set(ylabel=f"Observed − fitted ({unit})", xlabel="Source receipt UTC" if use_utc else "Local observed hour (independent origins)")
                axes[1].axhline(0, color="#74838c", lw=.7)
                axes[0].legend(frameon=False)
                for ax in axes:
                    ax.grid(axis="y", alpha=.2)
                    ax.spines[["top", "right"]].set_visible(False)
                image = relative / f"{prefix}_{channel}_full_hours.png"
                fig.savefig(out / image, dpi=125)
                plt.close(fig)
                html += (f'<figure><img loading="lazy" src="{image.as_posix()}" '
                         f'alt="Selected {escape(labels.get(channel, channel))} observed and fitted hourly response and residual timeline">'
                         '<figcaption>All supported selected hours: observed response, full-fit prediction and residual. '
                         'Full-fit curves use these same hours and are descriptive.</figcaption></figure>')
    return html + '</details>'


def _environment_selection(run, selected_parts, out, original_id_map, scope, response_kind, thermal=None):
    run, out = Path(run), Path(out)
    mapping = _selection(run, selected_parts, original_id_map)
    relative = _directory(out, scope)
    source = run / "swing_analysis/csv/pooled_environment_hourly.csv"
    clock = response_kind == "clock_ppm"
    prefix = "selected_clock_environment" if clock else "selected_environment"
    timing_reference = "capture-clock" if clock else _timing_reference(selected_parts)
    source_parts = []
    for part in selected_parts:
        field = "clock_frame" if clock else "frame"
        if field not in part or part[field] is None:
            source_parts = []
            break
        frame = part[field].copy()
        frame["local_epoch"] = frame.epoch
        frame["analysis_epoch"] = mapping[part["id"]] + ":e" + frame.epoch.astype(str)
        # The PPS response uses native frequency-valid capture intervals and never
        # a projection of the selectable optical period timing reference.
        source_parts.append(dict(part, id=mapping[part["id"]], frame=frame,
                                 package="pps" if clock else "swing", clock_frame=None))
    if source_parts:
        regimes = load_regimes(read_json(run / "operating-regimes.json"))
        options = (dict(include_thermal_lag=True, thermal_start_utc=thermal.clean_start_utc)
                   if thermal is not None else {})
        hourly, _, _ = build_hourly(source_parts, regimes, **options)
        hourly = hourly.loc[hourly.response_kind.eq(response_kind)].copy()
    else:
        if not clock and timing_reference != "exit":
            raise ValueError("Midpoint environmental fits require source intervals")
        if not source.is_file():
            return "<p>This selection has no saved matched environmental hours to fit.</p>"
        hourly = pd.read_csv(source)
        group = hourly.analysis_epoch.str.split(":").str[0]
        hourly = hourly.loc[group.isin(mapping.values()) & hourly.response_kind.eq(response_kind)].copy()
    hourly["timing_reference"] = timing_reference
    thermal_html = thermal.render(hourly, mapping, out, relative, scope, timing_reference) if thermal is not None else ""
    hourly = hourly.drop(columns=THERMAL_LAG_COLUMN, errors="ignore")
    hourly.to_csv(out / relative / f"{prefix}_hourly.csv", index=False)
    models, sensitivity, predictions = fit_models(hourly)
    if predictions.empty:
        predictions = pd.DataFrame(columns=list(dict.fromkeys([*hourly.columns, "observed", "fitted", "residual", "population"])))
    audit = dict(selected_recordings=list(mapping), native_groups=mapping, response_kind=response_kind,
                 timing_reference=timing_reference, source_hourly_sha256=None if source_parts else sha256(source),
                 source="selected native intervals" if source_parts else "selected archived matched hours",
                 split="earlier 70% / later 30% within native segment and setting", models=models, sensitivity=sensitivity)
    (out / relative / f"{prefix}_models.json").write_text(json.dumps(finite_json(audit), indent=2, allow_nan=False) + "\n")
    predictions.to_csv(out / relative / f"{prefix}_predictions.csv", index=False)
    preferred = next((model for model in models if model["channel"] == "temperature_density"
                      and model.get("validation_status") == "available"), None)
    unit = "ppm" if clock else "µs"
    html = ('<p>This asks whether the measured environment helps predict later '
            + ('capture-clock frequency changes in ppm. PPS validity and timing remain independent of the selected period timing basis. '
               if clock else 'rate changes. ')
            + 'The equation and validation are recalculated from only the selected recordings.</p>')
    if preferred is not None:
        change = 100 * (preferred["test_rmse"] / preferred["test_baseline_rmse"] - 1) if preferred["test_baseline_rmse"] else None
        if change is not None:
            html += (f'<p>Temperature and air density gave {abs(change):.0f}% '
                     f'{"higher" if change > 0 else "lower"} prediction error than a constant rate across '
                     f'{preferred["test_hours"]} later hourly observations.</p>')
        if not clock:
            image = relative / "selected_environment_later_hours.png"
            _equation_chart(preferred, predictions, out / image)
            html += (f'<figure><img loading="lazy" src="{image.as_posix()}" '
                     'alt="Environmental model refitted from selected recordings and checked against later hours">'
                     '<figcaption>The fitted equation uses earlier hours. Later measurements are held out while fitting. '
                     'The constant uses identical training groups and test weights.</figcaption></figure>')
    else:
        model = next((model for model in models if model["channel"] == "temperature_density"), None)
        hours = model.get("hours", 0) if model else 0
        reason = model.get("validation_status", "no matched temperature and air-density hours") if model else "no matched temperature and air-density hours"
        html += (f'<p>A supported temperature and air-density prediction check is unavailable for this selection '
                 f'({hours} supported hours; {escape(str(reason))}). It needs at least 24 training and 12 test hours, '
                 'with enough distinct hours and independent sensor variation within each group.</p>')
    labels = {"temperature_density": "Temperature and air density", "temperature_C": "Temperature",
              "humidity_pct": "Humidity", "pressure_hPa": "Pressure", "joint_sensors": "All sensors", "density_kg_m3": "Air density"}
    html += '<details><summary>Selected model support and prediction errors</summary>' + table(
        ["Model", "Earlier hours", "Later hours", f"Model error ({unit})", f"Constant error ({unit})", "Status"],
        [[labels.get(row["channel"], row["channel"]), row.get("train_hours", 0), row.get("test_hours", 0),
          _number(row.get("test_rmse")), _number(row.get("test_baseline_rmse")),
          row.get("validation_status", "Unavailable")] for row in models])
    if not clock:
        sessions = {mapping[part["id"]]: part.get("session", part["id"]) for part in selected_parts}
        transfers = held_out_sessions(hourly, sessions) if not hourly.empty else []
        if transfers:
            names = {part.get("session", part["id"]): part["id"].replace("part-", "Recording ") for part in selected_parts}
            html += '<h4>Predicting an entire later recording at the same setting</h4>' + table(
                ["Later recording", "Setting", "Earlier hours", "Later hours", "Model error (µs)", "Constant error (µs)"],
                [[names.get(row["session"], row["session"]), row["regime"], row["train_hours"], row["hours"],
                  _number(row["model"]), _number(row["baseline"])] for row in transfers])
    html += (f'<p><a href="{relative.as_posix()}/{prefix}_models.json">Equation, group centres and support (JSON)</a> · '
             f'<a href="{relative.as_posix()}/{prefix}_predictions.csv">Selected predictions (CSV)</a> · '
             f'<a href="{relative.as_posix()}/{prefix}_hourly.csv">Selected matched hours (CSV)</a></p></details>')
    html += thermal_html
    html += _model_details(models, sensitivity, predictions, out, relative, prefix, unit)
    html += '<p>Primary density uses the maintained moist-air calculation. A legacy-density comparison is unavailable in these rebuilt pooled hourly populations.</p>'
    return html


def environment_for_selection(run, selected_parts, out, original_id_map=None, *, scope="all", thermal=None):
    """Refit selected period/environment populations under the chosen timing basis."""
    return _environment_selection(run, selected_parts, out, original_id_map, scope, "swing_period_us", thermal)


def clock_environment_for_selection(run, selected_parts, out, original_id_map=None, *, scope="all"):
    """Refit native PPS/environment intervals, independently of period projection."""
    return _environment_selection(run, selected_parts, out, original_id_map, scope, "clock_ppm")


def _motion_regimes(parts, hourly, regimes):
    """Map hourly motion populations to proven, single-setting source witnesses.

    Motion hours are already averaged. A boundary hour cannot be repartitioned
    without its constituent cycles, so exclude it rather than inventing means.
    Padding source witnesses by 15 spots conservatively owns adjacent halves.
    """
    from pendulum_analysis.pooled_regression import assign_regimes, _crosses_boundary
    pieces = []
    for part in parts:
        selected = hourly.loc[hourly.report_id.eq(part["id"])].copy()
        if selected.empty:
            continue
        frame = part["frame"].copy()
        nominal = part.get("settings", {}).get("nominal_hz", 16_000_000.)
        frame["hour"] = np.floor(frame.elapsed_cycles / nominal / 3600).astype(np.int64)
        if "receipt_utc" not in frame:
            frame["receipt_utc"] = np.nan
        frame["regime"] = assign_regimes(frame, regimes)
        frame["analysis_epoch"] = part["id"] + ":e" + frame.epoch.astype(str)
        witnessed = []
        for identity, group in frame.groupby("analysis_epoch", sort=False):
            group = group.copy()
            if "source_row" in group:
                breaks = group.source_row.diff().ne(1)
                if "sequence_extended" in group:
                    breaks |= group.sequence_extended.diff().ne(1)
                group["source_run"] = breaks.cumsum().astype(str)
            else:
                # Without a native continuity witness, render isolated hours.
                group["source_run"] = "hour-" + group.hour.astype(str)
            receipts = group.receipt_utc.reset_index(drop=True)
            low = receipts.rolling(16, min_periods=1).min()
            high = receipts.iloc[::-1].rolling(16, min_periods=1).max().iloc[::-1]
            group["witness_min"] = low.to_numpy()
            group["witness_max"] = high.to_numpy()
            counts = receipts.notna().rolling(16, min_periods=1).sum()
            expected = pd.Series(np.ones(len(receipts))).rolling(16, min_periods=1).sum()
            reverse_counts = receipts.iloc[::-1].notna().rolling(16, min_periods=1).sum().iloc[::-1]
            reverse_expected = pd.Series(np.ones(len(receipts))).iloc[::-1].rolling(16, min_periods=1).sum().iloc[::-1]
            group["all_receipts"] = ((counts == expected) & (reverse_counts == reverse_expected)).to_numpy()
            summary = group.groupby("hour").agg(regime=("regime", "first"), regimes=("regime", "nunique"),
                        witness_min=("witness_min", "min"), witness_max=("witness_max", "max"), all_receipts=("all_receipts", "all"),
                        run=("source_run", "first"), source_runs=("source_run", "nunique")).reset_index()
            fragmented = summary.source_runs.gt(1)
            summary.loc[fragmented, "run"] = "fragmented-hour-" + summary.loc[fragmented, "hour"].astype(str)
            summary["boundary_crossing"] = _crosses_boundary(summary.witness_min.to_numpy(), summary.witness_max.to_numpy(), regimes)
            summary["setting_owned"] = (summary.regimes.eq(1) & ~summary.boundary_crossing
                                        & (summary.all_receipts | summary.regime.eq("unclassified")))
            summary["analysis_epoch"] = identity
            summary["receipt_utc"] = (summary.witness_min + summary.witness_max) / 2
            witnessed.append(summary)
        if witnessed:
            selected = selected.merge(pd.concat(witnessed), on=["analysis_epoch", "hour"], how="left", validate="many_to_one")
            selected["setting_owned"] = selected.setting_owned.fillna(False).astype(bool)
            selected["baseline_group"] = selected.analysis_epoch + " / " + selected.regime.fillna("unclassified")
            pieces.append(selected)
    return pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()


def _fit_matched_motion(hourly):
    """Use the maintained weighted within-group solver on exactly matched hours."""
    from pendulum_analysis.pooled_regression import _solve, _predict, _rmse
    from pendulum_analysis.environment_fit_quality import pooled_quality
    definitions = {"amplitude": ["amplitude_squared_rad2"],
                   "environment": ["temperature_C", "humidity_pct", "pressure_hPa"],
                   "environment_amplitude": ["temperature_C", "humidity_pct", "pressure_hPa", "amplitude_squared_rad2"]}
    support = hourly.groupby("baseline_group").hour.nunique()
    data = hourly.loc[hourly.baseline_group.isin(support.index[support.ge(4)])].copy()
    models, predictions, sensitivity = [], [], []
    n = len(data[["baseline_group", "hour"]].drop_duplicates())
    for name, features in definitions.items():
        row = dict(channel=name, features=features, hours=n, baseline_groups=data.baseline_group.nunique(),
                   samples=int(data.samples.sum()), slopes={}, status="insufficient hourly coverage",
                   train_hours=0, test_hours=0, validation_status="insufficient chronological holdout")
        if n >= 24:
            fit = _solve(data, features)
            row.update(status=fit["status"], predictor_rank=fit["rank"], condition_number=fit["condition"])
            if fit["status"] == "available":
                estimate, baseline = _predict(data, features, fit)
                row.update(slopes=dict(zip(features, fit["beta"].tolist())), fit_rmse=_rmse(data.response-estimate, data.samples),
                           baseline_rmse=_rmse(data.response-baseline, data.samples),
                           baselines=[dict(baseline_group=k, sensor_centres=dict(zip(features, x.tolist())), response_centre=y)
                                      for k, (x, y) in fit["centres"].items()])
                predictions.append(data.assign(channel=name, population="full_fit", observed=data.response,
                                               fitted=estimate, residual=data.response-estimate))
                training, testing = [], []
                for _, group in data.groupby("baseline_group", sort=False):
                    hours = sorted(group.hour.unique()); split = int(len(hours)*.7)
                    if split >= 4 and len(hours)-split >= 2:
                        training.append(group.loc[group.hour.isin(hours[:split])])
                        testing.append(group.loc[group.hour.isin(hours[split:])])
                if training:
                    train, test = pd.concat(training), pd.concat(testing)
                    row.update(train_hours=len(train[["baseline_group", "hour"]].drop_duplicates()),
                               test_hours=len(test[["baseline_group", "hour"]].drop_duplicates()))
                    if row["train_hours"] >= 24 and row["test_hours"] >= 12:
                        trained = _solve(train, features)
                        row["validation_status"] = trained["status"]
                        if trained["status"] == "available":
                            estimate, baseline = _predict(test, features, trained)
                            row.update(test_rmse=_rmse(test.response-estimate, test.samples),
                                       test_baseline_rmse=_rmse(test.response-baseline, test.samples),
                                       training_slopes=dict(zip(features, trained["beta"].tolist())),
                                       training_baselines=[dict(baseline_group=k, sensor_centres=dict(zip(features, x.tolist())), response_centre=y)
                                                           for k, (x, y) in trained["centres"].items()])
                            predictions.append(test.assign(channel=name, population="chronological_holdout", observed=test.response,
                                                           fitted=estimate, residual=test.response-estimate))
        models.append(pooled_quality(row))
        for regime, group in data.groupby("regime", sort=False):
            hours = len(group[["baseline_group", "hour"]].drop_duplicates())
            detail = dict(channel=name, regime=regime, hours=hours, slopes={}, status="insufficient hourly coverage")
            if hours >= 24:
                fit = _solve(group, features)
                detail.update(status=fit["status"], predictor_rank=fit["rank"], condition_number=fit["condition"])
                if fit["status"] == "available":
                    detail["slopes"] = dict(zip(features, fit["beta"].tolist()))
            sensitivity.append(detail)
    return models, sensitivity, pd.concat(predictions, ignore_index=True) if predictions else pd.DataFrame()


def _amplitude_without_shared_environment(hourly, out, relative, timing_reference):
    """Keep supported amplitude-only evidence when shared sensors are absent."""
    from pendulum_analysis.suite.motion_fits import fit_motion_hourly
    motion = hourly.loc[hourly.population.eq("motion") & hourly.eligible.eq(True) & hourly.setting_owned
                        & np.isfinite(hourly[["amplitude_squared_rad2", "period_error_us"]]).all(axis=1)].copy()
    html = ('<details><summary>Amplitude² and period · shared environmental comparison unavailable</summary>'
            '<p>No eligible selected hours have complete shared sensor and motion coverage inside a single declared setting. '
            'Amplitude-only evidence below uses the available motion population; an environment comparison requires matched hours.</p>')
    if motion.empty:
        return html + '<p>No eligible amplitude-only hours are available either.</p></details>'
    fits, checks, predictions = [], [], []
    for identity, group in motion.groupby("baseline_group", sort=False):
        native = group.assign(epoch=0)
        for column in ("temperature_C", "humidity_pct", "pressure_hPa"):
            if column not in native:
                native[column] = np.nan
        model, check, prediction = fit_motion_hourly(native, [0])
        fits.append(model.loc[model.model.eq("amplitude")].assign(baseline_group=identity, timing_reference=timing_reference))
        checks.append(check.loc[check.model.eq("amplitude")].assign(baseline_group=identity, timing_reference=timing_reference))
        predictions.append(prediction.loc[prediction.model.eq("amplitude")].assign(baseline_group=identity, timing_reference=timing_reference))
    fit, check, prediction = pd.concat(fits), pd.concat(checks), pd.concat(predictions)
    fit.to_csv(out / relative / "selected_amplitude_only_fits.csv", index=False)
    check.to_csv(out / relative / "selected_amplitude_only_validation.csv", index=False)
    prediction.to_csv(out / relative / "selected_amplitude_only_predictions.csv", index=False)
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(figsize=(9, 4.7), layout="constrained")
    for identity, group in motion.groupby("baseline_group", sort=False):
        ax.scatter(group.amplitude_squared_rad2, group.period_error_us, s=12, alpha=.7, label=identity)
    ax.set(xlabel="Mean amplitude² (rad²)", ylabel="Mean complete-cycle full-period deviation (µs)",
           title="Selected motion-only hourly amplitude² and period")
    ax.grid(alpha=.2)
    if motion.baseline_group.nunique() <= 10:
        ax.legend(frameon=False, fontsize=6)
    image = relative / "selected_amplitude_squared_period.png"
    fig.savefig(out / image, dpi=125)
    plt.close(fig)
    html += f'<figure><img loading="lazy" src="{image.as_posix()}" alt="Selected amplitude squared versus period, motion population only"></figure>'
    html += table(["Segment / setting", "Hours", "Amplitude² slope (µs/rad²)", "Full-fit error (µs)", "R²", "Status"],
                  [[row.baseline_group, row.hours, _number(row.slope_us_per_rad2), _number(row.residual_rmse_us),
                    _number(row.r_squared), row.status] for row in fit.itertuples()])
    html += table(["Segment / setting", "Earlier hours", "Later hours", "Model error (µs)", "Constant error (µs)", "Status"],
                  [[row.baseline_group, row.train_hours, row.test_hours, _number(row.model_rmse_us),
                    _number(row.constant_rmse_us), row.status] for row in check.itertuples()])
    return (html + f'<p><a href="{relative.as_posix()}/selected_amplitude_only_fits.csv">Amplitude-only fits (CSV)</a> · '
            f'<a href="{relative.as_posix()}/selected_amplitude_only_validation.csv">Amplitude-only later-hour checks (CSV)</a> · '
            f'<a href="{relative.as_posix()}/selected_amplitude_hourly.csv">Selected motion-hour support (CSV)</a></p></details>')


def amplitude_environment_for_selection(run, selected_parts, products, out, *, scope="all"):
    """Restore selected amplitude² associations and matched environmental checks."""
    from pendulum_analysis.suite.motion_fits import fit_motion_hourly
    out, run = Path(out), Path(run)
    relative = _directory(out, scope)
    hourly = products.get("motion_hourly", pd.DataFrame()).copy()
    if hourly.empty:
        return '<p>Amplitude/environment fits are unavailable: no selected complete-cycle motion hours.</p>'
    ids = {part["id"] for part in selected_parts}
    hourly = hourly.loc[hourly.report_id.isin(ids)].copy()
    regimes = load_regimes(read_json(run / "operating-regimes.json"))
    hourly = _motion_regimes(selected_parts, hourly, regimes)
    if hourly.empty:
        return '<p>Amplitude/environment fits are unavailable: no selected source-hour ownership.</p>'
    timing_reference = _timing_reference(selected_parts)
    hourly["timing_reference"] = timing_reference
    hourly.to_csv(out / relative / "selected_amplitude_hourly.csv", index=False)
    predictors = ["temperature_C", "humidity_pct", "pressure_hPa", "amplitude_squared_rad2"]
    shared = hourly.loc[hourly.population.eq("shared_environment") & hourly.eligible.eq(True)
                        & hourly.setting_owned & np.isfinite(hourly[[*predictors, "period_error_us"]]).all(axis=1)].copy()
    # Every compared model owns the very same cycle, hour and setting population.
    shared["samples"] = shared.cycles
    shared["response"] = shared.period_error_us
    if shared.empty:
        return _amplitude_without_shared_environment(hourly, out, relative, timing_reference)
    shared.to_csv(out / relative / "selected_amplitude_matched_hourly.csv", index=False)
    local_fits, local_checks, local_predictions = [], [], []
    for identity, group in shared.groupby("baseline_group", sort=False):
        native = group.copy()
        native["epoch"] = 0
        # Native amplitude-only normally has a broader population. Replace it
        # deliberately with the exact shared population for fair comparisons.
        native = pd.concat([native.assign(population="motion"), native.assign(population="shared_environment")], ignore_index=True)
        fits, checks, predictions = fit_motion_hourly(native, [0])
        for target, frame in ((local_fits, fits), (local_checks, checks), (local_predictions, predictions)):
            target.append(frame.assign(baseline_group=identity, timing_reference=timing_reference))
    pd.concat(local_fits).to_csv(out / relative / "selected_amplitude_local_fits.csv", index=False)
    pd.concat(local_checks).to_csv(out / relative / "selected_amplitude_local_validation.csv", index=False)
    pd.concat(local_predictions).to_csv(out / relative / "selected_amplitude_local_predictions.csv", index=False)
    models, sensitivity, predictions = _fit_matched_motion(shared)
    if predictions.empty:
        predictions = pd.DataFrame(columns=list(dict.fromkeys([*shared.columns, "channel", "observed", "fitted", "residual", "population"])))
    predictions.to_csv(out / relative / "selected_amplitude_predictions.csv", index=False)
    audit = dict(selected_recordings=sorted(ids), timing_reference=timing_reference,
                 population="Identical complete-cycle shared-environment hourly populations for all three models",
                 method="Native local motion fits; pooled sample-weighted slopes after segment × explicit setting centering",
                 boundary_hour_exclusion="Hours whose padded source receipt witnesses cross a setting boundary are excluded; no repartitioning of pre-averaged hours",
                 matched_hours=len(shared), excluded_setting_hour_rows=int((~hourly.setting_owned).sum()),
                 models=models, sensitivity=sensitivity)
    (out / relative / "selected_amplitude_models.json").write_text(json.dumps(finite_json(audit), indent=2, allow_nan=False)+"\n")
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(figsize=(9, 4.7), layout="constrained")
    for identity, group in shared.groupby("baseline_group", sort=False):
        ax.scatter(group.amplitude_squared_rad2, group.period_error_us, s=12, alpha=.7, label=identity)
    ax.set(xlabel="Mean amplitude² (rad²)", ylabel="Mean complete-cycle full-period deviation (µs)",
           title="Selected matched hourly amplitude² and period")
    ax.grid(alpha=.2)
    if shared.baseline_group.nunique() <= 10:
        ax.legend(frameon=False, fontsize=6)
    image = relative / "selected_amplitude_squared_period.png"
    fig.savefig(out / image, dpi=125)
    plt.close(fig)
    html = ('<details><summary>Amplitude², period and environment on matched hours</summary>'
            '<p>Amplitude-only, environment-only (temperature, humidity and pressure), and combined models use identical '
            'complete-cycle sensor/motion hours. Separate continuous-segment × setting centres remove recording and rating offsets. '
            'Setting-crossing hours are excluded. Each later-hour check fits its slopes and constant on earlier hours only; '
            'a descriptive association is not evidence of an amplitude cause or an automatic correction.</p>'
            f'<figure><img loading="lazy" src="{image.as_posix()}" alt="Amplitude squared versus full period on selected matched complete-cycle hours">'
            '<figcaption>Each point is a matched hourly mean; colours identify continuous segment and explicit setting.</figcaption></figure>')
    names = {"amplitude": "Amplitude² only", "environment": "Environment only", "environment_amplitude": "Environment and amplitude²"}
    html += table(["Model", "Matched hours", "Earlier hours", "Later hours", "Model error (µs)", "Constant error (µs)", "Later-hour status"],
                  [[names[row["channel"]], row["hours"], row["train_hours"], row["test_hours"],
                    _number(row.get("test_rmse")), _number(row.get("test_baseline_rmse")), row["validation_status"]] for row in models])
    html += _model_details(models, sensitivity, predictions, out, relative, "selected_amplitude", "µs")
    html += '<details><summary>Individual continuous segment and setting checks</summary>' + table(
        ["Segment / setting", "Model", "Earlier hours", "Later hours", "Model error (µs)", "Constant error (µs)", "Status"],
        [[row.baseline_group, names[row.model], row.train_hours, row.test_hours, _number(row.model_rmse_us),
          _number(row.constant_rmse_us), row.status] for row in pd.concat(local_checks).itertuples()]) + '</details>'
    html += '<details><summary>Individual full-fit coefficients and support</summary>' + table(
        ["Segment / setting", "Model", "Hours", "Rank", "Condition", "Full-fit error (µs)", "R²", "Slopes", "Status"],
        [[row["baseline_group"], names[row["model"]], row["hours"], row["predictor_rank"], _number(row["condition_number"]),
          _number(row["residual_rmse_us"]), _number(row["r_squared"]),
          "; ".join(f'{key.removesuffix("_slope")}: {_number(value)}' for key, value in row.items() if key.endswith("_slope")) or "Unavailable",
          row["status"]] for row in pd.concat(local_fits).to_dict("records")]) + '</details>'
    return (html + f'<p><a href="{relative.as_posix()}/selected_amplitude_models.json">Coefficients, centres and support (JSON)</a> · '
            f'<a href="{relative.as_posix()}/selected_amplitude_predictions.csv">Matched predictions (CSV)</a> · '
            f'<a href="{relative.as_posix()}/selected_amplitude_matched_hourly.csv">Matched hourly populations (CSV)</a> · '
            f'<a href="{relative.as_posix()}/selected_amplitude_local_fits.csv">Local fit coefficients (CSV)</a></p></details>')


def stability_for_selection(run, selected_parts, out, original_id_map=None, *, scope="all", products=None):
    """Pool selected native Allan/Hadamard squares without cross-source differences."""
    run, out = Path(run), Path(out)
    mapping = _selection(run, selected_parts, original_id_map)
    relative = _directory(out, scope)
    source = run / "swing_analysis/csv/shared_swing_stability_local.csv"
    timing_reference = _timing_reference(selected_parts)
    archive_sha = None
    if products is not None:
        local = products.get("stability_local", pd.DataFrame()).copy()
        if not local.empty:
            local = local.loc[local.report_id.isin(mapping)].copy()
            # DiagnosticStore keys use selected part IDs; detached stability
            # exports retain the historical native group identifiers.
            suffix = local.analysis_epoch.str.partition(":")[2]
            local["report_id"] = local.report_id.map(mapping)
            local["analysis_epoch"] = local.report_id + ":" + suffix
    elif all("frame" in p for p in selected_parts):
        tables = []
        for part in _recomputed_parts(selected_parts, mapping):
            cfg = _settings(part["settings"])
            for identity, frame in part["frame"].groupby("analysis_epoch", sort=False):
                try:
                    cycles = core.cycles(frame_events(frame, cfg))
                except ValueError:
                    continue
                table, _ = core.stability(cycles)
                if not table.empty:
                    tables.append(table.assign(analysis_epoch=identity, report_id=part["id"]))
        local = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
    else:
        if timing_reference != "exit":
            raise ValueError("Midpoint stability requires source intervals")
        if not source.is_file():
            return "<p>This selection has no saved complete-cycle stability evidence.</p>"
        archive_sha = sha256(source)
        local = pd.read_csv(source)
        local = local.loc[local.report_id.isin(mapping.values())].copy()
    local["timing_reference"] = timing_reference
    local.to_csv(out / relative / "selected_stability_local.csv", index=False)
    pooled = _pool_stability(local)
    pooled.to_csv(out / relative / "selected_stability_pooled.csv", index=False)
    (out / relative / "selected_stability_source.json").write_text(json.dumps(dict(
        selected_recordings=list(mapping), native_groups=mapping, timing_reference=timing_reference,
        source_sha256=archive_sha,
        method="Allan pair-count and Hadamard triple-count weighted means of squared within-segment deviations; no cross-recording differences"), indent=2) + "\n")
    if pooled.empty:
        return "<p>No selected recording has a complete-cycle stability estimate.</p>"
    single_segment = local.analysis_epoch.nunique() == 1
    if single_segment:
        good = (pooled.status.eq("available") & np.isfinite(pooled.tau_s)
                & pooled.tau_s.gt(0) & np.isfinite(pooled.adev_ppm)
                & pooled.adev_ppm.ge(0) & pooled.epochs.eq(1)
                & pooled.disjoint_allan_spans.ge(MIN_DISJOINT_SPANS))
        points = pooled.loc[good].sort_values("tau_s").reset_index(drop=True)
    else:
        points = supported_points(pooled)
    intro = ('<p>This shows how averaging changes short-term rate variation. Squared deviations are pooled by '
             'their measured Allan pair or Hadamard triple counts within the selected recordings. '
             'No difference crosses a recording, continuous-segment or gap boundary.</p>')
    # Hadamard uses the same native stability calculation, with its own support.
    # Count only segments that actually supplied finite, positive-weight triples.
    valid_h = np.isfinite(local.hdev_ppm) & local.hdev_ppm.ge(0) & local.hadamard_triples.gt(0)
    h_groups = local.loc[valid_h].groupby("averaging_cycles").analysis_epoch.nunique()
    h_spans = local.loc[valid_h].groupby("averaging_cycles").disjoint_hadamard_spans.sum()
    hadamard = pooled.copy()
    hadamard["epochs"] = hadamard.averaging_cycles.map(h_groups).fillna(0).astype(int)
    hadamard["disjoint_hadamard_spans"] = hadamard.averaging_cycles.map(h_spans).fillna(0).astype(int)
    good_h = (hadamard.status.eq("available") & np.isfinite(hadamard.tau_s) & hadamard.tau_s.gt(0)
              & np.isfinite(hadamard.hdev_ppm) & hadamard.hdev_ppm.ge(0)
              & hadamard.epochs.ge(1 if single_segment else 2)
              & hadamard.disjoint_hadamard_spans.ge(MIN_DISJOINT_SPANS))
    hadamard = hadamard.loc[good_h].sort_values("tau_s").reset_index(drop=True)
    hadamard.to_csv(out / relative / "selected_hadamard_stability_points.csv", index=False)
    h_html = ('<details><summary>Hadamard stability · sensitivity to linear frequency drift</summary>'
              '<p>Allan compares adjacent frequency averages. Hadamard compares three successive averages '
              'and intrinsically rejects a linear frequency drift; no drift trend is fitted or removed. '
              'Both describe variation rather than absolute clock rate.</p>')
    h_support = (f'{MIN_DISJOINT_SPANS} disjoint three-block spans within its continuous segment'
                 if single_segment else f'two contributing continuous segments and {MIN_DISJOINT_SPANS} disjoint three-block spans')
    if hadamard.empty:
        h_html += f'<p>No Hadamard averaging time has {h_support} in this selection.</p>'
    else:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        h_fig, h_ax = plt.subplots(figsize=(9.6, 4.1), layout="constrained")
        for mask, label, colour in ((hadamard.epochs.ge(3), "3+ segments", "#126b87"),
                                    (hadamard.epochs.eq(2), "2 segments", "#b16428"),
                                    (hadamard.epochs.eq(1), "1 segment", "#477baf")):
            rows = hadamard.loc[mask]
            if len(rows):
                h_ax.plot(rows.tau_s, rows.hdev_ppm, linestyle="none", marker="s", color=colour,
                          label=label, markersize=5)
        h_ax.set(xscale="log", xlabel="Averaging time within a continuous segment (s)",
                 ylabel="Hadamard frequency deviation (ppm)", ylim=(0, None))
        h_ax.grid(axis="y", alpha=.2)
        h_ax.spines[["top", "right"]].set_visible(False)
        h_ax.legend(frameon=False)
        h_image = relative / "selected_complete_cycle_hadamard_stability.png"
        h_fig.savefig(out / h_image, dpi=135)
        plt.close(h_fig)
        h_html += (f'<figure><img loading="lazy" src="{h_image.as_posix()}" '
                   'alt="Selected complete-cycle Hadamard frequency stability with independent support filtering">'
                   f'<figcaption>Only averaging times with at least {h_support} are shown. '
                   'Squared Hadamard deviations use actual triple counts; contributing segments can differ '
                   'from the Allan chart and at each averaging time.</figcaption></figure>')
    h_html += (f'<p><a href="{relative.as_posix()}/selected_hadamard_stability_points.csv">'
               'Supported Hadamard chart values (CSV)</a></p></details>')
    if points.empty:
        support = (f'{MIN_DISJOINT_SPANS} disjoint Allan spans within its continuous segment'
                   if single_segment else f'two contributing continuous segments and {MIN_DISJOINT_SPANS} disjoint Allan spans')
        return (intro + f'<p>No averaging time has {support} in this selection.</p>'
                f'<p><a href="{relative.as_posix()}/selected_stability_pooled.csv">Selected stability and support (CSV)</a></p>' + h_html)
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(figsize=(9.6, 4.1), layout="constrained")
    for mask, label, colour in ((points.epochs.ge(3), "3+ segments", "#126b87"),
                                (points.epochs.eq(2), "2 segments", "#b16428"),
                                (points.epochs.eq(1), "1 segment", "#477baf")):
        rows = points.loc[mask]
        if len(rows):
            ax.scatter(rows.tau_s, rows.adev_ppm, color=colour, label=label, s=35)
    ax.set(xscale="log", xlabel="Averaging time within a continuous segment (s)",
           ylabel="Allan frequency deviation (ppm)", ylim=(0, None))
    ax.grid(axis="y", alpha=.2)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False)
    image = relative / "selected_complete_cycle_stability.png"
    fig.savefig(out / image, dpi=135)
    plt.close(fig)
    support_note = ('<p>This selection contains one continuous segment. Its curve uses at least '
                    f'{MIN_DISJOINT_SPANS} disjoint Allan spans at each displayed averaging time.</p>'
                    if single_segment else '')
    return (intro + support_note + f'<figure><img loading="lazy" src="{image.as_posix()}" '
            'alt="Complete-cycle stability pooled only from selected recordings">'
            '<figcaption>Lower values mean less variation between adjacent averages. '
            'Contributing segments can differ at each averaging time.</figcaption></figure>'
            f'<p><a href="{relative.as_posix()}/selected_stability_pooled.csv">Selected stability and support (CSV)</a></p>' + h_html)
