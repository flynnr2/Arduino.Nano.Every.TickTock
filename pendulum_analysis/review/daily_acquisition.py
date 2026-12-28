"""Windowed acquisition diagnostics from sealed independent nightly PPS results."""
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from .daily_acquisition_views import render_window
from .inputs import read_json, sha256, verified


def _epoch(value):
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("Expected a timezone-aware selection boundary")
    return stamp.timestamp()


def _utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _bool(values):
    result = values.astype(str).str.lower().map({"true": True, "false": False, "1": True, "0": False})
    if result.isna().any():
        raise ValueError("Invalid saved PPS eligibility flag")
    return result


def _panel(run, panel, record, start, end, *, extra_columns=()):
    pid = panel["id"]
    base = run / "pps_analysis" / pid
    seal = read_json(verified(base / "report-reuse.json", {"sha256": record["seal_sha256"]}))
    request = seal["request"]
    if request["package"] != "pps" or any(request["identity"][key] != panel[key]
            for key in ("session", "counts", "segments", "coverage")):
        raise ValueError(f"{pid}: native report identity disagrees with audit")
    coverage = panel["coverage"].get("CPS", {})
    first, last = (coverage.get(key) for key in ("first_receipt_utc", "last_receipt_utc"))
    if first and last and (_epoch(last) < start or _epoch(first) >= end):
        return None
    native = "csv/intervals.csv.gz"
    receipt = "PCPS_provenance.csv"
    intervals = verified(base / native, seal["outputs"][native])
    receipts = verified(run / "parts" / pid / "window" / receipt, request["inputs"][receipt])
    columns = {"source_row", "seq", "frequency_valid", "frequency_offset_cycles", "row_valid",
               "reconstruction_consistent", "latency16", "gps_status", "edge_tcb0", "cap16",
               "boundary", "phase_run", "segment", "epoch", "elapsed_cycles",
               "capture_witness_status"}
    columns.update(extra_columns)
    selected = []
    count = 0
    previous = None
    with pd.read_csv(intervals, usecols=lambda c: c in columns, chunksize=65536) as rows, pd.read_csv(
            receipts, usecols=["source_row", "seq", "source_session", "selection_epoch", "utc_basis"],
            chunksize=65536) as witnesses:
        for frame, witness in zip(rows, witnesses, strict=True):
            ids = frame.source_row
            if (not frame[["source_row", "seq"]].equals(witness[["source_row", "seq"]])
                    or ids.isna().any() or frame.seq.isna().any() or not ids.is_monotonic_increasing
                    or ids.duplicated().any() or (previous is not None and ids.iloc[0] <= previous)
                    or not witness.source_session.eq(panel["session"]).all()
                    or not np.isfinite(witness.selection_epoch).all()):
                raise ValueError(f"{pid}: PPS receipt identity mismatch")
            previous = ids.iloc[-1]
            count += len(ids)
            frame = frame.join(witness[["selection_epoch", "utc_basis"]])
            selected.append(frame.loc[frame.selection_epoch.between(start, end, inclusive="left")].copy())
    if count != panel["counts"]["CPS"]:
        raise ValueError(f"{pid}: PPS count disagrees with audit")
    f = pd.concat(selected, ignore_index=True)
    if f.empty:
        return None
    valid = _bool(f.frequency_valid)
    f["frequency_valid"] = valid
    offset = f.loc[valid, "frequency_offset_cycles"]
    if not np.isfinite(offset).all():
        raise ValueError(f"{pid}: invalid eligible frequency offset")
    state = f.get("gps_status", pd.Series(dtype=float)).dropna()
    latency = pd.Series(dtype=float)
    mask = "reconstruction_consistent" if "reconstruction_consistent" in f else "row_valid"
    if mask in f and "latency16" in f:
        f["latency_valid"] = _bool(f[mask])
        latency = f.loc[f.latency_valid, "latency16"].dropna()
    config = request.get("settings", {}).get("config", {})
    nominal_hz = config.get("nominal_hz")
    return f, dict(panel=pid, session=panel["session"], captures=len(f), eligible=int(valid.sum()),
                first_receipt_utc=_utc(f.selection_epoch.min()), last_receipt_utc=_utc(f.selection_epoch.max()),
                receipt_basis=f.utc_basis.fillna("unspecified").value_counts().to_dict(),
                mean_offset_cycles=float(offset.mean()) if len(offset) else None,
                gps_status_observed=len(state), gps_locked=int(state.eq(2).sum()),
                latency_observed=len(latency), max_latency_cycles=int(latency.max()) if len(latency) else None,
                nominal_hz=nominal_hz,
                seal_sha256=record["seal_sha256"], intervals_sha256=seal["outputs"][native]["sha256"],
                receipt_sha256=request["inputs"][receipt]["sha256"])


def build_acquisition_daily(run, out, *, start_epoch=None, end_epoch=None, build_identity="assume"):
    """Write report.html and acquisition-daily.json. Bounds are half-open receipt UTC."""
    run, out = Path(run), Path(out)
    audit = read_json(run / "selection-audit.json")
    limit = _epoch(audit["requested_end_utc_exclusive"])
    if start_epoch is None and end_epoch is None:
        midnight = datetime.fromtimestamp(limit, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        start_epoch, end_epoch = (midnight - timedelta(days=1)).timestamp(), midnight.timestamp()
    audit_start = _epoch(audit["requested_start_utc"])
    if (start_epoch is None or end_epoch is None or not math.isfinite(start_epoch)
            or not math.isfinite(end_epoch) or start_epoch >= end_epoch
            or end_epoch <= audit_start or start_epoch >= limit):
        raise ValueError("Requested window must overlap the audited selection")
    panels = audit["pps_panels"] if "pps_panels" in audit else audit["panels"]
    ids = [p["id"] for p in panels]
    records = [r for r in read_json(run / "analysis-reuse.json")["reports"] if r["package"] == "pps"]
    if (any(Path(pid).name != pid or pid in ("", ".", "..") for pid in ids)
            or len(ids) != len(set(ids)) or sorted(ids) != sorted(r["panel"] for r in records)):
        raise ValueError("PPS inventory disagrees with audit")
    seals = {r["panel"]: r for r in records}
    selected = [_panel(run, p, seals[p["id"]], start_epoch, end_epoch) for p in panels]
    frames = [item[0] for item in selected if item is not None]
    rows = [item[1] for item in selected if item is not None]
    result = dict(schema="pendulum-acquisition-window.v1", complete=True,
                  start_utc=_utc(start_epoch), end_utc_exclusive=_utc(end_epoch),
                  audited_start_utc=_utc(audit_start), audited_end_utc_exclusive=_utc(limit),
                  selection_sha256=sha256(run / "selection-audit.json"),
                  reuse_sha256=sha256(run / "analysis-reuse.json"),
                  captures=sum(r["captures"] for r in rows), panels=rows,
                  trace_build_identity_policy=build_identity)
    out.mkdir(parents=True, exist_ok=True)
    render_window(run, out, result, frames, build_identity=build_identity)
    (out / "acquisition-daily.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result
