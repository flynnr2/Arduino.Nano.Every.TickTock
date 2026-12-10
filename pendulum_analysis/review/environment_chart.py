"""Display the frozen pooled temperature/density later-hour prediction check.

No regression is refitted here. Saved training coefficients and centres must
reproduce both the archived predictions and their native weighted errors.
"""
from datetime import timezone
from html import escape
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


FEATURES = ("temperature_C", "density_kg_m3")


def checked_holdout(folder):
    """Return the saved preferred model and its verified later-hour population."""
    folder = Path(folder)
    summary_path = folder / "csv/pooled_environment_summary.json"
    predictions_path = folder / "csv/pooled_environment_predictions.csv"
    if not summary_path.is_file() or not predictions_path.is_file():
        return None
    models = json.loads(summary_path.read_text())["models"]
    model = next((m for m in models if m.get("response_kind") == "swing_period_us"
                  and m.get("channel") == "temperature_density"), None)
    if not model or model.get("validation_status") != "available":
        return None
    p = pd.read_csv(predictions_path)
    p = p.loc[p.response_kind.eq("swing_period_us") & p.channel.eq("temperature_density")
              & p.population.eq("chronological_holdout")].copy()
    centres = {b["baseline_group"]: b for b in model["training_baselines"]}
    if p.empty or not set(p.baseline_group).issubset(centres):
        raise ValueError("Saved environmental holdout has missing group centres")
    for field in ("response", "observed", "fitted", "samples", *FEATURES, "receipt_utc"):
        if not np.isfinite(p[field].to_numpy(float)).all():
            raise ValueError("Saved environmental holdout contains nonfinite observations")
    if not p.samples.gt(0).all():
        raise ValueError("Saved environmental holdout has nonpositive weights")
    p["constant"] = p.baseline_group.map({g: b["response_centre"] for g, b in centres.items()})
    p["estimate"] = p.constant.copy()
    for feature in FEATURES:
        centre = p.baseline_group.map({g: b["sensor_centres"][feature] for g, b in centres.items()})
        p["estimate"] += (p[feature] - centre) * model["training_slopes"][feature]
    if not np.allclose(p.estimate, p.fitted, rtol=1e-10, atol=1e-9):
        raise ValueError("Frozen environmental equation disagrees with saved predictions")
    if not np.allclose(p.observed, p.response, rtol=1e-10, atol=1e-9):
        raise ValueError("Saved environmental response disagrees with observed values")
    for column, key in (("estimate", "test_rmse"), ("constant", "test_baseline_rmse")):
        rmse = np.sqrt(np.average((p.observed-p[column])**2, weights=p.samples))
        if not np.isclose(rmse, model[key], rtol=1e-9, atol=1e-9):
            raise ValueError("Frozen environmental errors disagree with native validation")
    hours = len(p[["baseline_group", "hour"]].drop_duplicates())
    if hours != model["test_hours"]:
        raise ValueError("Frozen environmental holdout population disagrees with native validation")
    p["centred_observed"] = p.observed - p.constant
    p["centred_estimate"] = p.estimate - p.constant
    return model, p


def environment_chart(run, out, scope="all"):
    """Write one pooled PNG under out; return its standalone HTML fragment.

    Session views return empty: the pooled fit is not a session-native model.
    Missing native validation products produce an explicit availability message.
    A disagreement in frozen evidence fails the build instead of drawing a fit.
    """
    if scope != "all":
        return ""
    result = checked_holdout(Path(run) / "swing_analysis")
    if result is None:
        return "<p>A saved temperature and air-density later-hour check is unavailable.</p>"
    model, p = result
    slopes = model["training_slopes"]
    groups = p.baseline_group.nunique()
    fig, ax = plt.subplots(figsize=(11, 5.8))
    fig.subplots_adjust(left=.09, right=.98, bottom=.16, top=.64)
    fig.suptitle("Temperature and air density · later-hour predictions", x=.09, ha="left", y=.98, fontsize=15)
    equation = (f"Predicted ΔP − cᵍ = {slopes[FEATURES[0]]:+.6f} (T − Tᵍ) "
                f"{slopes[FEATURES[1]]:+.6f} (ρ − ρᵍ)  [µs]")
    fig.text(.09,.895,equation,fontsize=11)
    fig.text(.09,.85,"ΔP: full-period deviation from target (µs); T: °C; ρ: CIPM-2007 air density (kg/m³).",fontsize=9)
    fig.text(.09,.807,"cᵍ, Tᵍ, ρᵍ: sample-weighted training means within each continuous segment and rating setting; constant = cᵍ.",fontsize=9)
    fig.text(.09,.755,f"Frozen fit: {int(model['train_hours'])} earlier hours across {groups} groups → {int(model['test_hours'])} later hours; no refit.",fontsize=9)
    fig.text(.09,.71,f"Later-hour weighted RMSE: model {model['test_rmse']:.3f} µs · matched constant {model['test_baseline_rmse']:.3f} µs",fontsize=10)
    labelled = False
    for _, line in p.groupby(["baseline_group", "run"], sort=False):
        line = line.sort_values("hour")
        # Never bridge receiver/regime, run or missing-hour boundaries.
        for _, seg in line.groupby(line.hour.diff().ne(1).cumsum()):
            times = pd.to_datetime(seg.receipt_utc, unit="s", utc=True)
            ax.plot(times, seg.centred_observed, color="#253f52", marker="o", ms=3, lw=1,
                    label="Observed later hours" if not labelled else None)
            ax.plot(times, seg.centred_estimate, color="#c16a30", marker="s", ms=3, lw=1.5,
                    label="Frozen model prediction" if not labelled else None)
            labelled = True
    ax.axhline(0, color="#74838c", ls="--", lw=1, label="Matched training constant")
    ax.set_ylabel("Full-period deviation from\ngroup training constant (µs)")
    ax.set_xlabel("Host receipt time (GMT) · held-out hours only")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=.18)
    ax.legend(loc="best", fontsize=8, frameon=False)
    locator = mdates.AutoDateLocator(minticks=4, maxticks=8)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator,tz=timezone.utc))
    fig.text(.09,.035,"Retrospective split: earlier 70% / later 30% within each group; not a calendar forecast into an new recording or setting.",fontsize=8)
    image = Path("assets/charts/all/environment_later_hours.png")
    (Path(out) / image.parent).mkdir(parents=True, exist_ok=True)
    fig.savefig(Path(out) / image, dpi=145)
    plt.close(fig)
    url = escape(image.as_posix(), quote=True)
    rows = []
    for centre in model["training_baselines"]:
        x = centre["sensor_centres"]
        rows.append("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in (
            centre["baseline_group"], f"{centre['response_centre']:.9f}",
            f"{x[FEATURES[0]]:.9f}", f"{x[FEATURES[1]]:.12f}")) + "</tr>")
    return (f'<figure><a href="{url}"><img src="{url}" alt="Frozen temperature and air-density predictions versus observed later-hour full periods, relative to matched training constants"></a>'
            '<figcaption>The equation and curves use the saved earlier-hour fit. The constant uses the same training groups and test weights. '
            'Curves stop at group, run and missing-hour boundaries. The all-hours descriptive refit is not plotted.</figcaption></figure>'
            '<details><summary>Frozen equation group centres</summary><div class="scroll-table"><table><thead><tr>'
            '<th>Segment × setting group</th><th>cᵍ (µs)</th><th>Tᵍ (°C)</th><th>ρᵍ (kg/m³)</th>'
            '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div></details>')
