"""Complete calibrated full-period histories, summarized on the receipt UTC clock.

Input parts must come from ``inputs.load_run`` (verified archive and mechanical
alignment), not the explorer's sampled overview. No observations are imputed.
"""
import numpy as np
import pandas as pd


WEEK_SECONDS = 604800
MONDAY_ORIGIN = 345600
SUMMARY_COLUMNS = ["epoch", "run", "phase", "bin_utc", "count", "reference_count",
           "median_us", "median_observed_us", "median_source_row", "median_seq", "median_utc",
           "min_us", "min_source_row", "min_seq", "min_utc",
           "max_us", "max_source_row", "max_seq", "max_utc", "q25_us", "q75_us"]
COLUMNS = SUMMARY_COLUMNS + ["values_us"]


def _number(frame, name):
    return pd.to_numeric(frame[name], errors="coerce") if name in frame else pd.Series(np.nan, index=frame.index)


def _flag(frame, name):
    return frame[name].eq(True).fillna(False) if name in frame else pd.Series(False, index=frame.index)


def _summaries(ordered, seconds, origin=0, *, samples=False):
    ordered = ordered.assign(bin_utc=np.floor((ordered.utc-origin)/seconds)*seconds+origin)
    keys = ["epoch", "run", "phase", "bin_utc"]
    groups = ordered.groupby(keys, sort=True, observed=True)
    rank = groups.cumcount()
    size = groups.error.transform("size")
    table = groups.agg(count=("error", "size"), reference_count=("reference", "sum"),
                       median_us=("error", "median"))
    quartiles = groups.error.quantile([.25, .75]).unstack()
    table = table.join(quartiles.rename(columns={.25: "q25_us", .75: "q75_us"}))
    if samples:
        table["values_us"] = groups.error.agg(list)
    for label, selected in (("median", rank.eq((size-1)//2)), ("min", rank.eq(0)), ("max", rank.eq(size-1))):
        reps = ordered.loc[selected].set_index(keys)[["error", "source_row", "seq", "utc"]]
        value = "median_observed_us" if label == "median" else f"{label}_us"
        reps.columns = [value, f"{label}_source_row", f"{label}_seq", f"{label}_utc"]
        table = table.join(reps)
    table = table.reset_index()[COLUMNS if samples else SUMMARY_COLUMNS]
    integers = ["epoch", "run", "phase", "count", "reference_count"]
    integers += [f"{kind}_{field}" for kind in ("median", "min", "max") for field in ("source_row", "seq")]
    table[integers] = table[integers].astype("int64")
    return [list(row) for row in table.itertuples(index=False, name=None)]


def _part_history(part, reference, seconds, max_gap_seconds):
    f = part["frame"].reset_index(drop=True)
    cfg = part["settings"]
    nominal = float(cfg["swing_period_s"])
    if not np.isfinite(nominal) or nominal <= 0:
        raise ValueError("Nominal full period must be finite and positive")
    phase, period = _number(f, "phase15"), _number(f, "full_pps_s")
    utc, source, seq, epoch = (_number(f, c) for c in
                               ("receipt_utc", "source_row", "sequence_extended", "epoch"))
    phase_ok = phase.between(0, 14) & phase.eq(np.floor(phase))
    identity_ok = np.isfinite(source) & source.eq(np.floor(source)) & np.isfinite(seq) & seq.eq(np.floor(seq))
    epoch_ok = np.isfinite(epoch) & epoch.eq(np.floor(epoch))
    aligned = _flag(f, "impulse_aligned") & (cfg.get("profile") == "synchronome")
    eligible = (_flag(f, "calibrated_valid") & aligned & phase_ok & identity_ok & epoch_ok
                & np.isfinite(utc) & np.isfinite(period) & period.gt(0))
    # Keep archive order. Filtering first would connect across invalid records.
    gap_limit = max_gap_seconds if max_gap_seconds is not None else max(10., 5 * nominal)
    breaks = (~eligible | ~eligible.shift(fill_value=False) | epoch.ne(epoch.shift())
              | source.diff().ne(1) | seq.diff().ne(1) | utc.diff().lt(0)
              | utc.diff().gt(gap_limit))
    for name in ("calibration_counter_segment", "source_segment", "utc_basis"):
        if name in f:
            breaks |= f[name].ne(f[name].shift())
    for name in ("boundary", "optical_clearance_suspect"):
        if name in f:
            breaks |= _flag(f, name)
    run = breaks.cumsum()
    # Reference ownership agrees with the full observation audit: both constituent
    # halves, as well as the full record, must lie in [start, end).
    times = pd.Series(utc.to_numpy(), index=source).groupby(level=0).first()
    in_reference = utc.ge(reference[0]) & utc.lt(reference[1])
    for side in ("tick", "tock"):
        owner = _number(f, side + "_source_row") if side + "_source_row" in f else source
        receipt = owner.map(times)
        in_reference &= receipt.ge(reference[0]) & receipt.lt(reference[1])
    used = pd.DataFrame(dict(epoch=epoch, run=run, phase=phase,
                             error=(period - nominal) * 1e6, source_row=source,
                             seq=seq, utc=utc, reference=in_reference)).loc[eligible].copy()
    result = dict(id=str(part["id"]), session=str(part.get("session", part["id"])),
                  source_rows=len(f), eligible_rows=int(eligible.sum()), excluded_rows=int((~eligible).sum()),
                  utc_span=[float(utc[np.isfinite(utc)].min()), float(utc[np.isfinite(utc)].max())]
                  if np.isfinite(utc).any() else None,
                  nominal_period_s=nominal, max_receipt_gap_seconds=float(gap_limit),
                  exclusion_counts=dict(calibration=int((~_flag(f, "calibrated_valid")).sum()),
                      unaligned=int((~aligned).sum()), phase=int((~phase_ok).sum()),
                      identity=int((~identity_ok | ~epoch_ok).sum()),
                      receipt=int((~np.isfinite(utc)).sum()),
                      period=int((~np.isfinite(period) | period.le(0)).sum())),
                  reference_rows=int((eligible & in_reference).sum()), points=[], weekly_points=[], runs=[])
    if used.empty:
        return result
    # Stable archive order makes representative choices deterministic on ties.
    ordered = used.sort_values("error", kind="stable")
    result["points"] = _summaries(ordered, seconds, samples=True)
    result["weekly_points"] = _summaries(ordered, WEEK_SECONDS, MONDAY_ORIGIN)
    for (ep, rid), rows in used.groupby(["epoch", "run"], sort=False):
        result["runs"].append(dict(epoch=int(ep), run=int(rid), rows=len(rows),
                                   start_utc=float(rows.utc.iloc[0]), end_utc=float(rows.utc.iloc[-1]),
                                   start_source_row=int(rows.source_row.iloc[0]),
                                   end_source_row=int(rows.source_row.iloc[-1])))
    return result


def build_phase_history(parts, reference, *, bin_seconds=300, max_gap_seconds=None):
    """Return JSON-safe columnar histories for all rows of each verified receiver.

    Every point represents a phase/bucket/continuity-run group. The median is the
    usual 50th percentile (middle-pair average for even counts). Its representative
    is the lower middle observed row, nearest to that median; median_observed_us
    preserves its actual value. Min/max also retain their genuine source IDs.
    The full bin values support percentile scaling for arbitrary chart selections.
    Clients must join only equal part/epoch/run/phase in adjacent UTC buckets.
    """
    if not np.isfinite(bin_seconds) or bin_seconds <= 0:
        raise ValueError("Clock bucket width must be finite and positive")
    if len(reference) != 2 or not np.isfinite(reference).all() or reference[1] <= reference[0]:
        raise ValueError("Reference must be a finite increasing UTC interval")
    if max_gap_seconds is not None and (not np.isfinite(max_gap_seconds) or max_gap_seconds <= 0):
        raise ValueError("Receipt gap limit must be finite and positive")
    ids = [str(p["id"]) for p in parts]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate phase-history part ID")
    return dict(schema="pooled-phase-history.v1", bin_seconds=float(bin_seconds), columns=COLUMNS,
                weekly=dict(bin_seconds=WEEK_SECONDS, origin=MONDAY_ORIGIN, columns=SUMMARY_COLUMNS),
                metric="Calibrated full period minus nominal full period (µs)",
                utc_basis="Full-record source receipt UTC seconds since Unix epoch; not optical-edge UTC",
                eligibility="calibrated_valid; finite positive full_pps_s; Synchronome accepted impulse alignment; integer phase15 0..14; finite receipt, integer source row/extended sequence/epoch",
                aggregation="Every eligible source row, independent of the sampled overview; fixed UTC bins split by receiver, epoch, continuity run and mechanical phase; no imputation",
                median="Usual 50th percentile; average of middle two values for even count. Source reference selects the nearest supporting observation, lower middle on equal distance; median_observed_us is its actual measured value. Equal values retain archive order",
                continuity="Do not join across part, epoch, run, or nonadjacent clock bins. Runs split before filtering at invalid/ineligible rows, source/sequence gaps, backward receipt time, long receipt gaps, boundary/optical-clearance flags, calibration segment, source segment or UTC-basis changes.",
                reference=dict(start_utc=float(reference[0]), end_utc=float(reference[1]),
                               interval="[start, end)", basis="Full record and both constituent half receipt records"),
                exclusion_counts_overlap=True,
                parts=[_part_history(p, reference, float(bin_seconds), max_gap_seconds) for p in parts])
