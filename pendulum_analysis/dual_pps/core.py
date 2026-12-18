"""Analyze one recording of the same GNSS pulse on two Nano capture paths."""

from collections import Counter, defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
import math
from numbers import Integral
import os
from pathlib import Path
import struct

import numpy as np
import pandas as pd

from ..diagnostic_evidence import SPIKE_CYCLES, _Wire, _build, _fields, _summary, _trace
from ..measurement_csv import normalize_capture_frame
from ..pps.witness import WITNESS_FIELDS, capture_witness_status


COUNTER_MODULUS = 1 << 32
DEFAULT_NOMINAL_HZ = 16_000_000
DEFAULT_GATES = (1, 10, 60, 100, 300, 600, 1000, 3600)
DEFAULT_TAUS = (1, 2, 4, 8, 10, 16, 32, 60, 64, 100, 128, 256, 300, 512, 1000, 1024, 2000, 3600)
REQUIRED_FILES = ("PCPS.CSV", "PCSW.CSV")
OPTIONAL_FILES = ("STS.CSV", "CFG.CSV", "HDR.CSV", "manifest.json", "snapshot.json", "wire_raw.log")
EDGE_COLUMNS = tuple(f"edge{i}_tcb0" for i in range(5))
PPS_FIELDS = {"seq": 32, "edge_tcb0": 32, "gps_status": 32, "holdover_age_ms": 32,
              "cap16": 16, "latency16": 16, "now32": 32, "drop_pps": 32}
PPS_TIMING_FIELDS = {field: bits for field, bits in PPS_FIELDS.items() if field not in WITNESS_FIELDS}
SWING_FIELDS = {name: 32 for name in ("seq", *EDGE_COLUMNS, "drop_ir", "drop_swing")}
PAIR_COLUMNS = ("pps_index", "pps_seq", "ir_seq", "ir_edge_index", "pps_tick", "ir_tick", "ir_fall_tick",
                "next_ir_tick", "high_ticks", "low_ticks", "delta_ticks")
GATE_COLUMNS = ("gate_seconds", "run", "start_seq", "end_seq", "elapsed_midpoint_seconds",
                "direct_counts", "ir_counts", "direct_error_hz", "ir_error_hz", "ir_minus_direct_hz")
ALLAN_COLUMNS = ("tau_seconds", "overlapping_allan_deviation_hz", "fractional_allan_deviation",
                 "equivalent_cycles_over_tau", "overlapping_pairs", "disjoint_two_tau_windows",
                 "adequate_support")
TRACE_RECEIPT_TOLERANCE_MS = 3000
BUFFER_CAPACITIES = dict(ir=31, pps=7, period=7, trace=15, pps_event=3, ref_event=3,
                         cmd=63, format=384, ubx_rx=384, ubx_tx=64, pmtk_rx=127)
UART_CAPACITIES = dict(sw=65535, hw=65535, fe=65535, pe=65535, rx_peak=63, tx_peak=63)


def stats(values):
    """Summarize finite observations using sample standard deviation."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    return dict(n=int(x.size), mean=float(x.mean()) if x.size else None,
                sd=(float(x.std(ddof=1)) if x.size > 1 else 0.0) if x.size else None,
                median=float(np.median(x)) if x.size else None,
                rms=float(np.sqrt(np.mean(x ** 2))) if x.size else None,
                minimum=float(x.min()) if x.size else None,
                maximum=float(x.max()) if x.size else None)


def _capture_dir(source):
    root = Path(source).expanduser()
    for candidate in (root, root / "snapshot", root / "source" / "snapshot"):
        if all((candidate / name).is_file() for name in REQUIRED_FILES):
            return candidate.resolve()
    raise ValueError("Supply a recording directory or a package containing a snapshot with PCPS.CSV and PCSW.CSV.")


def _read_bytes(path, limit=None):
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        raw = handle.read(size)
    if len(raw) != size:
        raise ValueError(f"{path.name} was truncated during the read. Freeze the recording and retry.")
    selected = raw if limit is None else raw[:limit]
    prefix = selected[:selected.rfind(b"\n") + 1] if path.suffix.lower() in {".csv", ".log"} else selected
    tail = len(selected) - len(prefix)
    return prefix, dict(bytes=size, sha256=sha256(raw).hexdigest(),
                        complete_bytes=len(prefix), complete_sha256=sha256(prefix).hexdigest(),
                        trailing_partial_bytes=tail, trailing_partial_rows=int(tail > 0),
                        manifest_committed_bytes=limit, bytes_after_committed=len(raw) - len(selected),
                        shorter_than_manifest=limit is not None and size < limit)


def _json_object(raw, name):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must contain a JSON object.")
    return value


def _load_inputs(source):
    blobs, inventory = {}, {}
    manifest_path = source / "manifest.json"
    if manifest_path.is_file():
        blobs["manifest.json"], inventory["manifest.json"] = _read_bytes(manifest_path)
    manifest = _json_object(blobs["manifest.json"], "manifest.json") if blobs else {}
    limits = manifest.get("committed_bytes") or {}
    if not isinstance(limits, dict):
        raise ValueError("manifest.json committed_bytes must be an object.")
    for name in (*REQUIRED_FILES, *OPTIONAL_FILES):
        path = source / name
        if not path.is_file() or name in blobs:
            continue
        limit = limits.get(name)
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError(f"Invalid committed byte count for {name} in manifest.json.")
        blobs[name], inventory[name] = _read_bytes(path, limit)
    return blobs, inventory, manifest


def _csv_frame(raw, name):
    try:
        reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        names = next(reader, [])
        if not names or "" in names or len(set(names)) != len(names):
            raise ValueError(f"{name} lacks a complete, unique CSV header.")
        rows = []
        for row in reader:
            if len(row) != len(names):
                raise ValueError(f"{name} line {reader.line_num} has the wrong number of fields.")
            rows.append(row)
        return pd.DataFrame(rows, columns=names)
    except (csv.Error, UnicodeDecodeError) as error:
        raise ValueError(f"{name} has malformed CSV data in its complete prefix: {error}") from error


def _measurement(raw, name, fields):
    frame = normalize_capture_frame(_csv_frame(raw, name))
    missing = set(fields) - set(frame.columns)
    if missing:
        raise ValueError(f"{name} is missing required fields: {', '.join(sorted(missing))}.")
    if frame.empty:
        raise ValueError(f"{name} contains no complete measurements.")
    for field, bits in fields.items():
        values = pd.to_numeric(frame[field], errors="coerce")
        valid = values.ge(0) & values.lt(2 ** bits) & values.mod(1).eq(0)
        if not valid.all():
            line = int(np.flatnonzero(~valid.to_numpy())[0]) + 2
            raise ValueError(f"{name} line {line} has an invalid unsigned {bits}-bit {field}.")
        frame[field] = values.astype(np.int64)
    if "receipt_mono_ms" in frame:
        frame["receipt_mono_ms"] = pd.to_numeric(frame["receipt_mono_ms"], errors="coerce")
    return frame


def _pps_measurement(raw):
    frame = _measurement(raw, "PCPS.CSV", PPS_TIMING_FIELDS)
    witness = capture_witness_status(frame)
    invalid = witness.eq("invalid_fields")
    if invalid.any():
        line = int(np.flatnonzero(invalid.to_numpy())[0]) + 2
        raise ValueError(f"PCPS.CSV line {line} has an invalid or partial capture witness.")
    fields = frame.reindex(columns=WITNESS_FIELDS).apply(pd.to_numeric, errors="coerce")
    return frame.assign(**fields, capture_witness_status=witness)


def _nominal_frequency(override, manifest, blobs):
    timing = manifest.get("capture_timing") or {}
    if not isinstance(timing, dict) or timing.get("counter_bits", 32) != 32:
        raise ValueError("Dual-PPS analysis requires a 32-bit capture counter.")
    config = _csv_frame(blobs["CFG.CSV"], "CFG.CSV") if blobs.get("CFG.CSV") else pd.DataFrame()
    config_values = set()
    if "key" in config and "value" in config:
        config_values = {float(value) for value in config.loc[config.key.eq("nhz"), "value"]}
    if len(config_values) > 1:
        raise ValueError("CFG.CSV records a change in nominal clock. Supply a single clock configuration.")
    recorded = timing.get("nominal_hz")
    if recorded is not None and config_values and float(recorded) not in config_values:
        raise ValueError("Manifest nominal clock disagrees with CFG.CSV. Supply a consistent recording.")
    value = override if override is not None else recorded
    basis = "override" if override is not None else "manifest" if recorded is not None else "default"
    if value is None and config_values:
        value, basis = config_values.pop(), "CFG.CSV"
    hz = float(DEFAULT_NOMINAL_HZ if value is None else value)
    if not math.isfinite(hz) or not 0 < hz < COUNTER_MODULUS / 2:
        raise ValueError("nominal_hz must be finite, positive and below 2^31.")
    return hz, basis


def _seconds_values(values, name):
    if any(isinstance(item, bool) or not isinstance(item, Integral) or item <= 0 for item in values):
        raise ValueError(f"{name} must contain positive integer seconds.")
    return tuple(sorted(set(int(item) for item in values)))


def _receipt(frame):
    return frame.get("receipt_mono_ms", pd.Series(np.nan, index=frame.index)).to_numpy(dtype=float)


def _receipt_clock_steps(frame):
    if "receipt_utc" not in frame or "receipt_mono_ms" not in frame:
        return []
    disparity = frame.receipt_utc.diff() - frame.receipt_mono_ms.diff() / 1000
    selected = disparity.abs().gt(.005)
    return [dict(pps_seq=int(seq), wall_minus_monotonic_seconds=float(seconds))
            for seq, seconds in zip(frame.loc[selected, "seq"], disparity.loc[selected])]


def _discontinuity(name, index, detail):
    return ValueError(f"{name} row {index + 1}: {detail}. Supply a reset-bounded recording with a verifiable shared counter epoch.")


def _utc_labels(pps):
    labels = pps.get("pps_utc", pd.Series("", index=pps.index)).fillna("").astype(str)
    sources = pps.get("pps_utc_source", pd.Series("", index=pps.index)).fillna("").astype(str)
    # Counting PPS from a previous label cannot witness the elapsed PPS cadence.
    labels = labels.mask(sources.str.strip().eq("pps_count"), "")
    # Parse ISO values independently to preserve mixed fractional precision/offsets on all supported pandas versions.
    canonical = labels.str.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
    utc = pd.to_datetime(labels.where(canonical), utc=True, errors="coerce")
    unparsed = canonical & utc.isna()
    if unparsed.any():
        utc.loc[unparsed] = labels.loc[unparsed].map(lambda value: pd.to_datetime(value, utc=True, errors="coerce"))
    return labels, utc


def _unwrap(frame, edge, hz, period, name, utc=None):
    seq = frame.seq.to_numpy()
    raw = frame[edge].to_numpy()
    steps = np.diff(seq) % COUNTER_MODULUS
    delta = np.diff(raw) % COUNTER_MODULUS
    receipt = np.diff(_receipt(frame)) / 1000
    utc_steps = utc.diff().dt.total_seconds().to_numpy()[1:] if utc is not None else np.full(steps.size, np.nan)
    unwrapped = [int(raw[0])]
    for index, (step, modulo, received, labelled) in enumerate(zip(steps, delta, receipt, utc_steps), 1):
        if step == 0 or step >= COUNTER_MODULUS / 2:
            raise _discontinuity(name, index, "duplicate or backward sequence suggests a reset")
        if np.isfinite(received) and received < 0:
            raise _discontinuity(name, index, "receiver monotonic time moved backwards")
        expected = step * period * hz
        expected_tolerance = max(hz * period * 0.10, expected * 0.02)
        cycles = int(modulo) + round((expected - modulo) / COUNTER_MODULUS) * COUNTER_MODULUS
        sequence_agrees = cycles > 0 and expected_tolerance < COUNTER_MODULUS / 2 and abs(cycles - expected) <= expected_tolerance
        # A receiver pause can coexist with ordinary counter cadence. Treat only a
        # disagreement large enough to conceal a whole wrap as epoch ambiguity.
        witnesses = [(received, max(3., received * .02)), (labelled, max(.10, labelled * .02))]
        relevant_witnesses = [(seconds, tolerance) for seconds, tolerance in witnesses
                              if np.isfinite(seconds) and seconds > 0 and tolerance * hz < COUNTER_MODULUS / 2]
        conflicting = any(abs(seconds * hz - cycles) >= COUNTER_MODULUS / 2 for seconds, _ in relevant_witnesses)
        if sequence_agrees and conflicting:
            raise _discontinuity(name, index, "sequence cadence and recorded time disagree by a possible counter wrap")
        if not sequence_agrees:
            candidates = {int(modulo) + round((seconds * hz - modulo) / COUNTER_MODULUS) * COUNTER_MODULUS
                          for seconds, tolerance in relevant_witnesses
                          if abs((seconds * hz - modulo + COUNTER_MODULUS / 2) % COUNTER_MODULUS
                                 - COUNTER_MODULUS / 2) <= tolerance * hz}
            if len(candidates) != 1 or min(candidates) <= 0 or (
                int(modulo) >= COUNTER_MODULUS / 2 and not any(
                    abs(seconds * hz - min(candidates)) <= .10 * hz for seconds, _ in relevant_witnesses
                )
            ):
                raise _discontinuity(name, index, "counter progression is ambiguous across a gap or reset")
            cycles = candidates.pop()
        unwrapped.append(unwrapped[-1] + cycles)
    return np.asarray(unwrapped, dtype=np.int64), steps


def _drops(frame, fields, name):
    result = {}
    for key in fields:
        values = frame[key].to_numpy()
        steps = np.diff(values) % COUNTER_MODULUS
        if np.any(steps >= COUNTER_MODULUS / 2):
            line = int(np.flatnonzero(steps >= COUNTER_MODULUS / 2)[0]) + 1
            raise _discontinuity(name, line, f"{key} moved backwards")
        result[key] = dict(first=int(values[0]), last=int(values[-1]), change=int(steps.sum()),
                           transitions=int(np.count_nonzero(steps)))
    return result


def _ir_edges(swing, rising, hz, starts, seq_steps):
    raw = swing[list(EDGE_COLUMNS)].to_numpy()
    steps = np.diff(raw, axis=1) % COUNTER_MODULUS
    if np.any((steps <= 0) | (steps > 1.10 * hz)):
        row = int(np.flatnonzero(np.any((steps <= 0) | (steps > 1.10 * hz), axis=1))[0])
        raise _discontinuity("PCSW.CSV", row, "the five optical edges are out of order or span an ambiguous gap")
    ticks = starts[:, None] + np.column_stack((np.zeros(len(starts), dtype=np.int64), np.cumsum(steps, axis=1)))
    between_rows = ticks[1:, 0] - ticks[:-1, 4]
    if np.any(between_rows < 0):
        row = int(np.flatnonzero(between_rows < 0)[0]) + 1
        raise _discontinuity("PCSW.CSV", row, "optical rows overlap beyond their shared edge")
    contiguous = np.r_[False, (seq_steps == 1) & (between_rows == 0)
                       & swing.drop_ir.diff().eq(0).to_numpy()[1:]
                       & swing.drop_swing.diff().eq(0).to_numpy()[1:]]
    receipt = _receipt(swing)
    rises = []
    for row, row_ticks in enumerate(ticks):
        for index in rising:
            tick = int(row_ticks[index])
            fall = int(row_ticks[index + 1]) if index < 4 else None
            if rises and tick == rises[-1]["tick"]:
                # The duplicate edge4/edge0 has a tighter receipt witness on
                # edge4 and a known next fall only if the rows are continuous.
                if contiguous[row]:
                    rises[-1]["fall"] = fall
                continue
            previous_connected = index >= 2 or contiguous[row]
            rises.append(dict(tick=tick, fall=fall, next_tick=None, seq=int(swing.seq.iat[row]),
                              index=index, receipt=receipt[row], connected=previous_connected,
                              row_index=row))
    for left, right in zip(rises, rises[1:]):
        # A shared edge can take its fall from the next row. An unshared row
        # boundary may still appear close in time following a capture loss.
        if (left["row_index"] == right["row_index"] or
                (right["connected"] and contiguous[right["row_index"]])) and (
                left["fall"] is not None and left["fall"] < right["tick"] and
                abs(right["tick"] - left["tick"] - hz) <= .05 * hz):
            left["next_tick"] = right["tick"]
    return rises, contiguous


def _align(pps, rises, hz):
    direct = pps["_tick"].to_numpy()
    direct_receipt = _receipt(pps)
    ir = np.asarray([row["tick"] for row in rises], dtype=np.int64)
    ir_receipt = np.asarray([row["receipt"] for row in rises])
    tolerance = max(1, math.floor(hz / 1000))
    lower = -((int(ir[-1]) - int(direct[0]) + tolerance) // COUNTER_MODULUS)
    upper = (int(direct[-1]) - int(ir[0]) + tolerance) // COUNTER_MODULUS
    candidates = []
    for turns in range(lower, upper + 1):
        shift = turns * COUNTER_MODULUS
        projected = ir + shift
        loc = np.searchsorted(direct, projected)
        right = loc.clip(0, len(direct) - 1)
        left = (loc - 1).clip(0, len(direct) - 1)
        right_delta = np.abs(direct[right] - projected)
        left_delta = np.abs(direct[left] - projected)
        nearest = np.where(left_delta < right_delta, left, right)
        receipt_error = ir_receipt - direct_receipt[nearest]
        timed = np.isfinite(receipt_error)
        receipt_agrees = ~timed | ((receipt_error >= -TRACE_RECEIPT_TOLERANCE_MS) &
                                  (receipt_error <= TRACE_RECEIPT_TOLERANCE_MS + 2000))
        matches = (np.minimum(left_delta, right_delta) <= tolerance) & receipt_agrees
        if np.any(matches):
            ties = (left != right) & (left_delta == right_delta) & matches
            if np.any(ties):
                raise ValueError("A rising IR edge has two possible direct PPS partners. Verify polarity and provide a reset-bounded recording.")
            candidates.append((shift, np.flatnonzero(matches), nearest[matches]))
        if len(candidates) > 1:
            raise ValueError("Multiple whole-wrap alignments can pair rising edges. Supply a shorter reset-bounded capture or shared receipt monotonic timestamps.")
    if not candidates:
        raise ValueError("No unambiguous matched rise within 1 ms. Verify the shared PPS wiring, optical polarity, nominal frequency, and recording overlap.")
    shift, ir_indices, direct_indices = candidates[0]
    if np.any(np.diff(direct_indices) <= 0):
        raise ValueError("Multiple IR rises pair to the same direct PPS. Check optical polarity and capture continuity.")
    if len(ir_indices) == 1 and max(len(direct), len(ir)) > 2:
        raise ValueError("Only one coincident rise is available to establish alignment. Supply a longer overlapping reset-bounded capture.")
    records = []
    for i, j in zip(ir_indices, direct_indices):
        edge = rises[i]
        fall, next_tick = edge["fall"], edge["next_tick"]
        records.append((j, pps.seq.iat[j], edge["seq"], edge["index"], direct[j], edge["tick"] + shift,
                        fall + shift if fall is not None else None,
                        next_tick + shift if next_tick is not None else None,
                        fall - edge["tick"] if fall is not None else None,
                        next_tick - fall if next_tick is not None else None,
                        edge["tick"] + shift - direct[j]))
    pairs = pd.DataFrame(records, columns=PAIR_COLUMNS)
    coverage = {"match_tolerance_ticks": tolerance, "ir_alignment_shift_ticks": shift}
    for label, values, chosen, peer in (("pps", direct, direct_indices, ir + shift),
                                        ("ir", ir + shift, ir_indices, direct)):
        unmatched = np.ones(len(values), dtype=bool)
        unmatched[chosen] = False
        outside = (values < peer[0] - tolerance) | (values > peer[-1] + tolerance)
        coverage[f"unmatched_{label}_endpoint"] = int((unmatched & outside).sum())
        coverage[f"unmatched_{label}_internal"] = int((unmatched & ~outside).sum())
    return pairs, coverage


def _pps_intervals(pps, seq_steps, labels, utc, hz, warmup):
    tick = pps["_tick"].to_numpy()
    elapsed = pps["_elapsed_s"].to_numpy()
    intervals = np.diff(tick)
    locked = pps.gps_status.eq(2).to_numpy() & pps.holdover_age_ms.eq(0).to_numpy()
    witness_ok = pps.capture_witness_status.isin(["consistent", "unavailable"]).to_numpy()
    captures_agree = witness_ok[1:] & witness_ok[:-1]
    drop_change = pps.drop_pps.diff().ne(0).to_numpy()[1:]
    cadence = np.abs(intervals - hz) <= .05 * hz
    labelled = bool(labels.ne("").any())
    utc_agrees = utc.diff().dt.total_seconds().eq(1).to_numpy()[1:] if labelled else np.ones(len(intervals), bool)
    utc_known = utc.notna().to_numpy()
    utc_conflict = utc_known[1:] & utc_known[:-1] & ~utc_agrees
    width_reference_valid = (seq_steps == 1) & cadence & ~drop_change & captures_agree & ~utc_conflict
    exclusions = np.select(
        [seq_steps != 1, ~cadence, drop_change, ~(locked[1:] & locked[:-1]),
         ~captures_agree, ~utc_agrees, elapsed[:-1] < warmup],
        ["sequence_gap", "cadence", "drop_change", "unlock_or_holdover", "capture_fields", "utc_labels", "warmup"],
        default="")
    result = pd.DataFrame(dict(pps_index=np.arange(len(intervals)), start_seq=pps.seq.to_numpy()[:-1],
        end_seq=pps.seq.to_numpy()[1:], interval_ticks=intervals, interval_error_hz=intervals - hz,
        elapsed_midpoint_seconds=(elapsed[:-1] + elapsed[1:]) / 2,
        sequence_step=seq_steps, qualified=exclusions == "", exclusion=exclusions,
        width_reference_valid=width_reference_valid))
    if "pps_utc" in pps:
        result["end_pps_utc"] = pps.pps_utc.to_numpy()[1:]
    return result, ("locked GNSS with consecutive PPS UTC labels" if labelled else "locked GNSS cadence")


def _pulse_widths(pps, pairs, intervals, hz):
    width = pairs[["pps_index", "pps_seq", "high_ticks", "low_ticks"]].copy()
    width["elapsed_seconds"] = pps.loc[pairs.pps_index, "_elapsed_s"].to_numpy()
    if "pps_utc" in pairs:
        width["pps_utc"] = pairs.pps_utc
    width["high_ns"] = width.high_ticks * (1e9 / hz)
    width["low_ns"] = width.low_ticks * (1e9 / hz)
    following = pairs.pps_index.shift(-1).eq(pairs.pps_index + 1) & pairs.ir_tick.shift(-1).eq(pairs.next_ir_tick)
    local = intervals.interval_ticks.where(intervals.width_reference_valid).reindex(pairs.pps_index).to_numpy()
    complete = following & np.isfinite(local)
    width["duty_percent"] = (width.high_ticks * 100 / (width.high_ticks + width.low_ticks)).where(complete)
    width["high_calibrated_ns"] = (width.high_ticks * 1e9 / local).where(complete)
    width["low_calibrated_ns"] = (width.low_ticks * 1e9 / local).where(complete)
    return width


def _runs(mask):
    changes = np.diff(np.r_[False, mask, False].astype(np.int8))
    return list(zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)))


def _clock(pps, pairs, intervals, hz, gates, taus, basis):
    direct = pps["_tick"].to_numpy()
    elapsed = pps["_elapsed_s"].to_numpy()
    seq = pps.seq.to_numpy()
    runs = _runs(intervals.qualified.to_numpy())
    total_seconds = sum(int(end - start) for start, end in runs)
    total_cycles = sum(int(direct[end] - direct[start]) for start, end in runs)
    error = (total_cycles - hz * total_seconds) / total_seconds if total_seconds else None
    ir = np.zeros(len(direct), dtype=np.int64)
    ir[pairs.pps_index] = pairs.ir_tick
    ir_qualified = np.zeros(len(direct) - 1, dtype=int)
    has_next = pairs.next_ir_tick.notna() & pairs.next_ir_tick.eq(pairs.ir_tick.shift(-1))
    has_next &= pairs.pps_index.add(1).eq(pairs.pps_index.shift(-1))
    ir_qualified[pairs.loc[has_next, "pps_index"]] = 1
    ir_cumulative = np.r_[0, np.cumsum(ir_qualified)]
    gate_records, gate_stats = [], []
    for gate in gates:
        direct_counts, ir_counts, differences = [], [], []
        for run, (start, end) in enumerate(runs):
            for left in range(start, end - gate + 1, gate):
                right = left + gate
                d_count = int(direct[right] - direct[left])
                d_error = (d_count - hz * gate) / gate
                direct_counts.append(d_count)
                i_count = i_error = difference = None
                if ir_cumulative[right] - ir_cumulative[left] == gate:
                    i_count = int(ir[right] - ir[left])
                    i_error = (i_count - hz * gate) / gate
                    difference = (i_count - d_count) / gate
                    ir_counts.append(i_count)
                    differences.append(difference)
                gate_records.append((gate, run, int(seq[left]), int(seq[right]), (elapsed[left] + elapsed[right]) / 2,
                                     d_count, i_count, d_error, i_error, difference))
        direct_errors = (np.asarray(direct_counts) - hz * gate) / gate
        ir_errors = (np.asarray(ir_counts) - hz * gate) / gate
        direct_stats, ir_stats = stats(direct_errors), stats(ir_errors)
        gate_stats.append(dict(gate_seconds=gate, complete_disjoint_gates=len(direct_counts),
                               complete_ir_gates=len(ir_counts), retained_seconds=len(direct_counts) * gate,
                               unused_tail_seconds=total_seconds - len(direct_counts) * gate,
                               direct_counts=stats(direct_counts), ir_counts=stats(ir_counts),
                               direct_error_hz=direct_stats, ir_error_hz=ir_stats,
                               direct_mean_error_hz=direct_stats["mean"], direct_sd_hz=direct_stats["sd"],
                               ir_mean_error_hz=ir_stats["mean"], ir_sd_hz=ir_stats["sd"],
                               maximum_absolute_channel_difference_hz=max(map(abs, differences), default=None)))
    allan_records = []
    for tau in taus:
        sum_squares = 0.0
        terms = support = 0
        for start, end in runs:
            support += (end - start) // (2 * tau)
            if end - start >= 2 * tau:
                run = direct[start:end + 1]
                second_diff = (run[2*tau:] - run[tau:-tau]) - (run[tau:-tau] - run[:-2*tau])
                terms += len(second_diff)
                sum_squares += float(np.square(second_diff.astype(float)).sum())
        if terms:
            adev = math.sqrt(sum_squares / (2 * terms)) / tau
            allan_records.append(dict(zip(ALLAN_COLUMNS, (tau, adev, adev / hz, adev * tau,
                                                           terms, int(support), bool(support >= 20)))))
    ir_valid = intervals.qualified.to_numpy() & ir_qualified.astype(bool)
    ir_seconds = int(ir_valid.sum())
    ir_cycles = int(np.diff(ir)[ir_valid].sum())
    clock = dict(frequency_hz=hz + error if error is not None else None, error_hz=error,
                 error_cycles_per_gnss_second=error, error_ppm=error / hz * 1e6 if error is not None else None,
                 frequency_basis=basis, qualified_seconds=total_seconds, qualified_runs=len(runs),
                 longest_qualified_run_seconds=max((int(end - start) for start, end in runs), default=0),
                 qualified_cycles=total_cycles, ir_qualified_seconds=ir_seconds, ir_qualified_cycles=ir_cycles,
                 ir_frequency_hz=ir_cycles / ir_seconds if ir_seconds else None,
                 single_second_counts=stats(intervals.loc[intervals.qualified, "interval_ticks"]),
                 gates=gate_stats, allan=allan_records)
    gate_table = pd.DataFrame(gate_records, columns=GATE_COLUMNS)
    gate_table["ir_counts"] = pd.array(gate_table["ir_counts"], dtype="Int64")
    return clock, gate_table, pd.DataFrame(allan_records, columns=ALLAN_COLUMNS)


def _buffer(wire):
    fields = wire.split(",")
    if len(fields) != 8 or fields[:4] != ["STS", "PROGRESS_UPDATE", "BUF", "1"]:
        raise ValueError("Invalid BUF version or field count.")
    uptime = int(fields[4])
    if not 0 <= uptime < COUNTER_MODULUS:
        raise ValueError("Invalid BUF uptime.")
    result = {"uptime_ms": uptime}
    layouts = (("uart1_", "<4H2B", UART_CAPACITIES), ("uart3_", "<4H2B", UART_CAPACITIES),
               ("", "<7B2H2B", BUFFER_CAPACITIES))
    for token, (prefix, layout, capacities) in zip(fields[5:], layouts):
        if len(token) != 2 * struct.calcsize(layout):
            raise ValueError("Invalid BUF hexadecimal block.")
        values = dict(zip(capacities, struct.unpack(layout, bytes.fromhex(token))))
        if any(values[key] > limit for key, limit in capacities.items()):
            raise ValueError("BUF high-water mark exceeds its buffer capacity.")
        result.update({f"{prefix}{key}": value for key, value in values.items()})
    return result


def _status_wire(row):
    raw = row.get("raw") or ""
    if not raw:
        raw = ",".join(str(row.get(key, "")) for key in ("status_code", "family", "payload"))
        raw = "STS," + raw.rstrip(",")
    parts = raw.split(",", 3)
    return (parts[2], raw) if len(parts) >= 3 and parts[0] == "STS" else ("", raw)


def _status_evidence(status, manifest, rising):
    traces, summaries, buffers, canaries = [], [], [], []
    issues = Counter()
    boot_sequences, build_ids, blocked_levels, reference_sources, heap_moved = (set() for _ in range(5))
    last_uptime = {}
    timing = manifest.get("capture_timing") or {}
    reference = timing.get("last_reference_report") or {}
    evidence = []
    build = timing.get("firmware_build")
    if isinstance(build, str) and build.startswith("build_id,"):
        evidence.append({"raw": "STS,PROGRESS_UPDATE," + build})
    if isinstance(reference, dict) and str(reference.get("status", "")).startswith("ref,"):
        evidence.append({"raw": "STS,PROGRESS_UPDATE," + reference["status"]})
    evidence.extend(status.to_dict("records"))
    for index, row in enumerate(evidence, 1):
        family, raw = _status_wire(row)
        try:
            receipt = row.get("ts_ms") or row.get("receipt_mono_ms")
            receipt = int(receipt) if receipt else None
            wire = _Wire(index, raw, receipt, None)
            if family == "LT":
                trace = _trace(wire)
                if trace["counter_consistent"]:
                    traces.append(dict(trace, receipt_mono_ms=receipt))
                else:
                    issues["invalid_LT"] += 1
            elif family == "LTS":
                values = _summary(wire)
                summaries.append(dict(values, receipt_mono_ms=receipt))
                uptime = values["m"]
            elif family == "BUF":
                values = _buffer(raw)
                buffers.append(dict(values, receipt_mono_ms=receipt))
                uptime = values["uptime_ms"]
            elif family == "stack_canary":
                values = _fields(wire)
                canaries.append(int(values["untouched_min_bytes"]))
                if values.get("heap_moved") in {"0", "1"}:
                    heap_moved.add(int(values["heap_moved"]))
            elif family == "rstfr":
                boot_sequences.add(int(_fields(wire)["boot_seq"]))
            elif family == "build_id":
                build = _build(wire)
                build_ids.add((build["git"], build["flags"], build["mode"]))
            elif family == "ref":
                values = _fields(wire)
                if values.get("blocked") in {"HIGH", "LOW"}:
                    blocked_levels.add(values["blocked"])
                if values.get("src"):
                    reference_sources.add(values["src"])
        except (KeyError, ValueError, struct.error):
            if family:
                issues[f"invalid_{family}"] += 1
            continue
        if family in {"LTS", "BUF"}:
            if family in last_uptime and (uptime - last_uptime[family]) % COUNTER_MODULUS >= COUNTER_MODULUS / 2:
                raise ValueError(f"STS.CSV {family} uptime moved backwards. Supply a reset-bounded recording.")
            last_uptime[family] = uptime
    if len(boot_sequences) > 1 or len(build_ids) > 1:
        raise ValueError("Status records span multiple Nano boot sequences or builds. Supply one reset-bounded capture.")
    if len(blocked_levels) > 1 or (blocked_levels and blocked_levels != ({"HIGH"} if rising == (1, 3) else {"LOW"})):
        raise ValueError("Recorded optical polarity disagrees with the selected rising edge indices. Verify polarity and capture boundaries.")
    trace_mode = next(iter(build_ids))[2] if build_ids else "unknown"
    return traces, summaries, buffers, trace_mode, dict(
        status_rows=len(status), malformed_status_records=dict(issues),
        optical_blocked_level=next(iter(blocked_levels), None), reference_sources=sorted(reference_sources),
        stack_canary=dict(reports=len(canaries), minimum_untouched_bytes=min(canaries, default=None),
                          heap_moved_values=sorted(heap_moved)))


def _latency(pps, pairs, traces, summaries, hz, trace_mode, warmup, after_index):
    trace_edge = "K" if pairs.ir_edge_index.isin((1, 3)).all() else "T"
    by_tick = defaultdict(list)
    pps_traces = defaultdict(list)
    for trace in traces:
        if trace["e"] == trace_edge:
            by_tick[trace["x"]].append(trace)
        elif trace["e"] == "P":
            pps_traces[trace["s"], trace["x"]].append(trace["l"])
    us_per_cycle = 1e6 / hz
    receipt = _receipt(pps)
    joined = {}
    ambiguous = set()
    used = {}
    for row in pairs.itertuples():
        received = receipt[row.pps_index]
        candidates = []
        for trace in by_tick[row.ir_tick % COUNTER_MODULUS]:
            observed = trace["receipt_mono_ms"]
            if observed is None:
                observed = trace["m"]
            if np.isfinite(received) and abs(received - observed) < TRACE_RECEIPT_TOLERANCE_MS:
                candidates.append(trace)
        if len(candidates) > 1:
            ambiguous.add(row.pps_index)
        elif candidates:
            trace = candidates[0]
            key = id(trace)
            if key in used:
                previous = used[key]
                ambiguous.update((previous, row.pps_index))
                joined.pop(previous, None)
            else:
                joined[row.pps_index] = trace
                used[key] = row.pps_index
    fields = ["seq", "_elapsed_s", "edge_tcb0", "latency16", "gps_status", "capture_witness_status"]
    if "pps_utc" in pps:
        fields.append("pps_utc")
    latency = pps.loc[after_index + 1:, fields].copy()
    latency = latency.rename(columns={"seq": "pps_seq", "_elapsed_s": "elapsed_seconds"})
    latency["latency16"] = latency.latency16.where(latency.capture_witness_status.eq("consistent"))
    latency["pps_latency_us"] = latency.latency16 * us_per_cycle
    trace_values = [pps_traces.get((seq, tick), []) for seq, tick in zip(latency.pps_seq, latency.edge_tcb0)]
    latency["pps_trace_latency_us"] = [values[0] * us_per_cycle if len(values) == 1 else np.nan
                                       for values in trace_values]
    latency["ir_latency_us"] = pd.Series({key: trace["l"] * us_per_cycle for key, trace in joined.items()}, dtype=float)
    latency["ir_firmware_uptime_ms"] = pd.Series({key: trace["m"] for key, trace in joined.items()}, dtype=float)
    latency["delta_ticks"] = pairs.set_index("pps_index").delta_ticks
    pps_observed = latency.pps_latency_us.fillna(latency.pps_trace_latency_us)
    latency["pps_above_default_threshold"] = pps_observed.ge(SPIKE_CYCLES * us_per_cycle).where(pps_observed.notna())
    latency["ir_trace_matched"] = latency.ir_latency_us.notna()
    paired_services = pps_observed.notna() & latency.ir_trace_matched
    both_slow = pps_observed.ge(SPIKE_CYCLES * us_per_cycle) & latency.ir_latency_us.ge(SPIKE_CYCLES * us_per_cycle)

    # Each LTS record reports the interval ending at its uptime. A full
    # post-cut interval needs a previous end witness past the cutoff guard.
    cutoff = receipt[after_index] if after_index >= 0 else None
    steady_start = np.flatnonzero(pps["_elapsed_s"].to_numpy() >= warmup)
    steady_cut = receipt[steady_start[0]] if len(steady_start) else np.nan
    chosen, steady = [], []
    for previous, current in zip([None, *summaries], summaries):
        previous_end = None if previous is None else previous["receipt_mono_ms"]
        if previous is not None and previous_end is None:
            previous_end = previous["m"]
        if after_index < 0 or (previous_end is not None and previous_end > cutoff + TRACE_RECEIPT_TOLERANCE_MS):
            chosen.append(current)
            if previous_end is not None and previous_end > steady_cut + TRACE_RECEIPT_TOLERANCE_MS:
                steady.append(current)

    def channel_stats(rows, prefix):
        populated = [row for row in rows if row[f"{prefix}_n"] > 0]
        low = min((row[f"{prefix}_min"] for row in populated), default=None)
        high = max((row[f"{prefix}_max"] for row in populated), default=None)
        return dict(events=sum(row[f"{prefix}_n"] for row in rows),
                    slow_events=sum(row[f"{prefix}_sp"] for row in rows),
                    minimum_us=low * us_per_cycle if low is not None else None,
                    maximum_us=high * us_per_cycle if high is not None else None)

    info = dict(trace_mode=trace_mode, trace_threshold_cycles_default=SPIKE_CYCLES,
                pps_service_us=stats(latency.pps_latency_us),
                pps_trace_service_us=stats(latency.pps_trace_latency_us),
                pps_locked_service_us=stats(latency.loc[latency.gps_status.eq(2), "pps_latency_us"]),
                ir_rising_trace_service_us=stats(latency.ir_latency_us),
                ir_rising_steady_trace_service_us=stats(latency.loc[latency.elapsed_seconds.ge(warmup), "ir_latency_us"]),
                joined_ir_rows=int(latency.ir_trace_matched.sum()), ambiguous_ir_rows=len(ambiguous),
                rising_trace_records=sum(len(rows) for rows in by_tick.values()),
                paired_service_records=int(paired_services.sum()),
                both_services_above_default_threshold=int(both_slow.sum()) if paired_services.any() else None,
                interval_summaries={key: channel_stats(chosen, key) for key in ("t1t", "t1k", "t2p")},
                steady_interval_summaries={key: channel_stats(steady, key) for key in ("t1t", "t1k", "t2p")},
                interval_summary_records=len(chosen), steady_interval_summary_records=len(steady),
                trace_drop_values=sorted({row["d"] for row in chosen}),
                trace_join_tolerance_ms=TRACE_RECEIPT_TOLERANCE_MS)
    return info, latency.reset_index(drop=True), pd.DataFrame(chosen)


def _buffer_health(buffers):
    def peaks(prefix, capacities):
        return {key: max((row[prefix + key] for row in buffers), default=None) for key in capacities}
    return dict(reports=len(buffers), peaks=peaks("", BUFFER_CAPACITIES), capacities=BUFFER_CAPACITIES,
                uart1=peaks("uart1_", UART_CAPACITIES), uart3=peaks("uart3_", UART_CAPACITIES))


def analyze_capture(source, *, nominal_hz=None, rising_indices=(1, 3), warmup_seconds=90,
                    gates=DEFAULT_GATES, taus=DEFAULT_TAUS, after_seq=None):
    """Read and analyze a single local dual-PPS recording or packaged snapshot.

    The optional sequence cutoff must occur uniquely in the source. Frequencies
    use its pulse only as the left endpoint of the first new interval.
    The top-level measurement and pair frames remain full for downstream replay.
    """
    source = _capture_dir(source)
    rising = tuple(rising_indices)
    if rising not in {(1, 3), (0, 2, 4)}:
        raise ValueError("rising_indices must be (1, 3) or (0, 2, 4) for the five-edge optical rows.")
    warmup = float(warmup_seconds)
    if not math.isfinite(warmup) or warmup < 0:
        raise ValueError("warmup_seconds must be finite and nonnegative.")
    gates, taus = _seconds_values(tuple(gates), "gates"), _seconds_values(tuple(taus), "taus")
    blobs, inventory, manifest = _load_inputs(source)
    hz, hz_basis = _nominal_frequency(nominal_hz, manifest, blobs)
    pps = _pps_measurement(blobs["PCPS.CSV"])
    swing = _measurement(blobs["PCSW.CSV"], "PCSW.CSV", SWING_FIELDS)
    status = _csv_frame(blobs["STS.CSV"], "STS.CSV") if blobs.get("STS.CSV") else pd.DataFrame()
    traces, lts, buffers, trace_mode, health = _status_evidence(status, manifest, rising)
    drops = {**_drops(pps, ("drop_pps",), "PCPS.CSV"),
             **_drops(swing, ("drop_ir", "drop_swing"), "PCSW.CSV")}
    labels, utc = _utc_labels(pps)
    bad_witness = pps.capture_witness_status.eq("inconsistent")
    labels, utc = labels.mask(bad_witness, ""), utc.mask(bad_witness)
    if "pps_utc" in pps:
        pps["pps_utc"] = labels
    pps["_tick"], pps_steps = _unwrap(pps, "edge_tcb0", hz, 1, "PCPS.CSV", utc)
    pps["_elapsed_s"] = np.r_[0, np.cumsum(pps_steps)]
    swing_start, swing_steps = _unwrap(swing, "edge0_tcb0", hz, 2, "PCSW.CSV")
    ir, boundaries = _ir_edges(swing, rising, hz, swing_start, swing_steps)
    all_pairs, coverage = _align(pps, ir, hz)
    all_pairs["elapsed_seconds"] = pps.loc[all_pairs.pps_index, "_elapsed_s"].to_numpy()
    all_pairs["gps_status"] = pps.loc[all_pairs.pps_index, "gps_status"].to_numpy()
    if "pps_utc" in pps:
        all_pairs["pps_utc"] = pps.loc[all_pairs.pps_index, "pps_utc"].to_numpy()
    pairs = all_pairs
    intervals, basis = _pps_intervals(pps, pps_steps, labels, utc, hz, warmup)
    after_index = -1
    if after_seq is not None:
        found = np.flatnonzero(pps.seq.eq(after_seq).to_numpy())
        if len(found) != 1 or found[0] == len(pps) - 1:
            raise ValueError("after_seq must uniquely identify a retained PPS with newer PPS rows in the source.")
        after_index = int(found[0])
        pairs = pairs.loc[pairs.pps_index.gt(after_index)].reset_index(drop=True)
        if pairs.empty:
            raise ValueError("No matched rising edges remain after the selected baseline sequence.")
        intervals.loc[intervals.pps_index.lt(after_index), ["qualified", "exclusion"]] = False, "before_selection"
    selected = pps.iloc[after_index + 1:]
    widths = _pulse_widths(pps, pairs, intervals, hz)
    clock, gate_table, allan_table = _clock(pps, all_pairs, intervals, hz, gates, taus, basis)
    latency, latency_table, lts_table = _latency(pps, pairs, traces, lts, hz, trace_mode, warmup, after_index)
    coverage.update(pps_rows=len(selected), pcsw_rows=len(swing), paired_rises=len(pairs), ir_rises=len(ir),
                    source_pps_rows=len(pps), first_seq=int(selected.seq.iloc[0]), last_seq=int(selected.seq.iloc[-1]),
                    first_pps_utc=labels.iloc[after_index + 1] or None, last_pps_utc=labels.iloc[-1] or None,
                    elapsed_seconds=int(selected["_elapsed_s"].iloc[-1] - selected["_elapsed_s"].iloc[0]),
                    counter_elapsed_seconds=float((selected["_tick"].iloc[-1] - selected["_tick"].iloc[0]) / hz),
                    pps_counter_wraps=int(selected["_tick"].iloc[-1] // COUNTER_MODULUS
                                          - selected["_tick"].iloc[0] // COUNTER_MODULUS),
                    after_seq=after_seq, qualified_frequency_seconds=clock["qualified_seconds"])
    displayed_intervals = intervals if after_index < 0 else intervals.iloc[after_index:].reset_index(drop=True)
    health.update(drops=drops, latency=latency, buffers=_buffer_health(buffers),
                  lock_state_counts={str(key): int(count) for key, count in selected.gps_status.value_counts().items()},
                  qualified_intervals=int(displayed_intervals.qualified.sum()),
                  excluded_interval_reasons=dict(Counter(displayed_intervals.loc[~displayed_intervals.qualified, "exclusion"])),
                  host_receipt_clock_steps=_receipt_clock_steps(selected),
                  pps_sequence_gap_events=int(np.count_nonzero(pps_steps > 1)),
                  pcsw_sequence_gap_events=int(np.count_nonzero(swing_steps > 1)),
                  pcsw_discontinuities=int(np.count_nonzero(~boundaries[1:])))
    summary = dict(nominal_hz=hz, nominal_hz_basis=hz_basis, rising_indices=list(rising),
                   warmup_seconds=warmup, coverage=coverage,
                   path_difference_ticks=stats(pairs.delta_ticks),
                   path_difference_ns=stats(pairs.delta_ticks * (1e9 / hz)),
                   path_difference_tick_histogram={str(k): int(v) for k, v in sorted(Counter(pairs.delta_ticks).items())},
                   pulse_widths={key: stats(widths[key]) for key in
                                 ("high_ticks", "low_ticks", "high_ns", "low_ns", "high_calibrated_ns",
                                  "low_calibrated_ns", "duty_percent")},
                   clock=clock, health=health, inputs=inventory)
    tables = dict(pairs=pairs, pulse_widths=widths, pps_intervals=displayed_intervals,
                  gnss_gates=gate_table, allan=allan_table, latency=latency_table,
                  latency_intervals=lts_table, buffers=pd.DataFrame(buffers))
    return dict(summary=summary, tables=tables, pps=pps, pairs=all_pairs, status=status, source=source)
