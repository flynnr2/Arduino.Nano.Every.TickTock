"""Read completed analysis products and bind each period to its audited receipt."""
import hashlib
import json
from pathlib import Path

import pandas as pd
from pendulum_analysis.profile import load_profile
from pendulum_analysis.suite.timing import select_timing_reference
from .alignment import check_alignment


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified(path, record):
    if not record or sha256(path) != record.get("sha256"):
        raise ValueError(f"Source fingerprint mismatch: {path.name}")
    return path


def timing_parts(parts, reference="midpoint"):
    """Select timing without revisiting frozen mechanical phase assignments."""
    if reference not in {"midpoint", "exit"}:
        raise ValueError("Timing reference must be midpoint or exit.")
    result = []
    for part in parts:
        source = part.get("source_frame", part["frame"])
        frame = select_timing_reference(part["frame"], source, reference,
                                        float(part["settings"].get("nominal_hz", 16_000_000.)))
        acquisition = select_timing_reference(source, source, reference,
                                              float(part["settings"].get("nominal_hz", 16_000_000.)))
        for column in ("calibrated_valid", "full_pps_s", "tick_half_pps_s", "tock_half_pps_s"):
            frame["source_" + column] = acquisition[column].to_numpy()
        result.append(dict(part, frame=frame, settings=dict(part["settings"], timing_reference=reference)))
    return result


def load_panel(run, panel, check, shared_settings):
    """Read one native panel and verify its interval and receipt evidence."""
    pid = panel["id"]
    folder = run / "swing_analysis" / pid
    summary = read_json(folder / "summary.json")
    if not summary.get("complete") or summary["panel_context"]["session"] != panel["session"]:
        raise ValueError(f"{pid}: incomplete result or receiver identity mismatch")
    f = pd.read_csv(verified(folder / "csv/swing_intervals.csv.gz", check["intervals"]))
    for key, expected in shared_settings.items():
        if summary["settings"].get(key, "exit" if key == "timing_reference" else None) != expected:
            raise ValueError(f"{pid}: inconsistent pooled setting {key}")
    prov = verified(run / "parts" / pid / "swing_input/PCSW_provenance.csv", check["receipt"])
    receipt = pd.read_csv(prov, usecols=["source_row", "seq", "selection_epoch", "utc_basis", "source_session", "source_segment", "measurement_source_row"])
    if len(f) != panel["counts"]["CSW"] or len(receipt) != len(f) or not receipt.source_session.eq(panel["session"]).all():
        raise ValueError(f"{pid}: archive coverage disagrees with the selection")
    f = f.rename(columns={"receipt_utc": "recorded_receipt_utc", "utc_basis": "capture_utc_basis"})
    f = f.merge(receipt, on=["source_row", "seq"], how="left", validate="one_to_one", indicator=True)
    if not f["_merge"].eq("both").all():
        raise ValueError(f"{pid}: missing matching receipt")
    f = f.drop(columns=["_merge"]).rename(columns={"selection_epoch":"receipt_utc"})
    alignment = None
    source = f.copy()
    if summary["settings"]["profile"] == "synchronome":
        source_file = folder / "csv/swing_source_intervals.csv.gz"
        if "acquisition_intervals" in check:
            verified(source_file, check["acquisition_intervals"])
        source = pd.read_csv(source_file).rename(columns={"utc_basis": "capture_utc_basis"})
        if "acquisition_intervals" not in check:
            check["acquisition_intervals"] = {"sha256": sha256(source_file)}
        # Old archives are audited in their original exit form before projection.
        # New archives are checked through an explicit exit projection.
        audit_frame, audit_source = f, source
        if summary["settings"].get("timing_reference", "exit") != "exit":
            audit_frame = select_timing_reference(f, source, "exit", summary["settings"]["nominal_hz"])
            audit_source = select_timing_reference(source, source, "exit", summary["settings"]["nominal_hz"])
        alignment = check_alignment(audit_frame, audit_source, load_profile("synchronome"),
                                    summary["swings"]["impulse_alignment"]["epochs"], pid)
    return dict(id=pid, session=panel["session"], folder=folder, frame=f,
                      settings=summary["settings"], summary=summary, checked=check, alignment=alignment,
                      source_frame=source)


def load_run(run, timing_reference="midpoint"):
    audit = read_json(run / "selection-audit.json")
    pooled = read_json(run / "swing_analysis/summary.json")
    if not pooled.get("complete"):
        raise ValueError("The saved pooled period analysis has not completed.")
    inventory = pooled["provenance"]["independent_reports"]
    reports = pooled["reports"]
    if len(inventory) != len(reports):
        raise ValueError("The source inventory does not match the pooled report.")
    checks = {item["path"]: files for item, files in zip(reports, inventory, strict=True)}
    parts = []
    seen = set()
    for panel in audit["panels"]:
        pid = panel["id"]
        if pid in seen or Path(pid).name != pid:
            raise ValueError("Duplicate or invalid dataset identifier.")
        seen.add(pid)
        parts.append(load_panel(run, panel, checks[pid], pooled["shared_settings"]))
    if set(checks) != seen or sum(len(p["frame"]) for p in parts) != audit["counts"]["CSW"]:
        raise ValueError("Source datasets disagree with the audited selection.")
    return audit, pooled, timing_parts(parts, timing_reference)


def label_exports(out, timing_reference):
    """Keep detached numeric exports explicit about their selected reference."""
    for path in Path(out).rglob("*.csv*"):
        relative = path.relative_to(out).as_posix()
        if relative.startswith("assets/quality/") and not relative.startswith("assets/quality/excluded-swings/"):
            continue  # Original acquisition evidence retains its original bytes and convention.
        if not (path.name.endswith(".csv") or path.name.endswith(".csv.gz")):
            continue
        try:
            frame = pd.read_csv(path)
        except pd.errors.EmptyDataError:
            continue
        if "timing_reference" not in frame:
            frame["timing_reference"] = timing_reference
            frame.to_csv(path, index=False)
