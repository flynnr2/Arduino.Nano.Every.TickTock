"""Read-only disruption evidence from matched capture paths and Nano diagnostics."""

from bisect import bisect_left
from collections import Counter, defaultdict
from hashlib import sha256
import re

import numpy as np
import pandas as pd

from ..diagnostic_evidence import _epoch, _utc
from .core import (
    COUNTER_MODULUS, PPS_FIELDS, PPS_TIMING_FIELDS, SWING_FIELDS, _ir_edges, _measurement,
    _status_wire, _unwrap, _utc_labels,
)

UINT32 = COUNTER_MODULUS
PHYSICAL_CHECKS = {
    "PCPS": ("sequence_gap", "cadence_discontinuity", "drop_pps_change",
             "lock_or_holdover_transition", "capture_tick_disagreement", "utc_label_slip",
             "missing_or_invalid_utc_label", "unmatched_internal", "unmatched_endpoint"),
    "PCSW": ("sequence_gap", "row_discontinuity", "drop_ir_change", "drop_swing_change",
             "unmatched_internal", "unmatched_endpoint"),
}
MASK_REASONS = {
    "reference": (
        "Reference selector unstable", "Receiver UART unavailable", "Receiver not ready",
        "Navigation timestamp unseen", "Navigation validity failed", "Navigation progress unqualified",
        "Navigation update stale", "Selected external unqualified", "Time-pulse report unseen",
        "Time-pulse validity failed", "Time-pulse progress unqualified", "Time-pulse report stale",
        "Survey report unseen", "Survey qualification failed", "Survey report stale",
    ),
    "pps": (
        "PPS interrupt-edge freshness expired", "PPS processing freshness expired",
        "Filtered interval gap invalidated validation", "Recent hard-glitch limit reached",
        "Recovery reseed invalidated validation", "Invalid validator awaiting sufficient good samples",
        "Selected timing reference ineligible",
    ),
    "rx": (
        "Accepted RMC timestamp advanced by more than a second",
        "Rejected NMEA frame", "Rejected RMC fields, status, or time",
        "Duplicate RMC timestamp", "Backward RMC timestamp",
        "Incomplete NMEA frame replaced or timed out", "Bytes outside a frame excluding CR and LF",
    ),
}
KINDS = {"REF_EVT": "reference", "ref": "reference", "PPS_EVT": "pps", "PPS_DIAG": "pps"}
EVIDENCE_COLUMNS = (
    "kind", "family", "source", "wire_line", "status_line", "scope", "phase", "time_basis", "receipt_utc",
    "receipt_mono_ms", "preceding_pps_seq", "preceding_pps_utc", "following_pps_seq",
    "following_pps_utc", "decode_status", "version", "sequence", "nano_ms", "lost", "duplicate",
    "failure_hex", "failure_reasons", "failure_unknown_bits", "reference_hex", "reference_reasons",
    "reference_unknown_bits", "previous_hex", "previous_reasons", "previous_unknown_bits",
    "rx_status", "rx_hex", "rx_reasons", "rx_unknown_bits", "from_state", "to_state", "state",
    "bad_frames", "invalid_rmc_count", "rmc_status_ascii", "rmc_parse", "rmc_step_seconds",
    "bad_frames_increase", "invalid_rmc_count_increase",
    "missing_transition_sequences", "unresolved_produced_sequences", "lost_increase", "issue", "raw",
)


def _integer(raw, key, low=0, high=UINT32 - 1):
    value = raw.get(key, "")
    if not re.fullmatch(r"-?[0-9]{1,10}" if low < 0 else r"[0-9]{1,10}", value):
        raise ValueError(f"Invalid or missing {key}")
    result = int(value)
    if not low <= result <= high:
        raise ValueError(f"Out-of-range {key}")
    return result


def _mask(raw, key, name, family):
    width = 4 if family == "reference" else 2
    token = raw.get(key, "")
    if not re.fullmatch(rf"[0-9A-Fa-f]{{{width}}}", token):
        raise ValueError(f"Invalid or missing {key} mask")
    value = int(token, 16)
    reasons = MASK_REASONS[family]
    unknown = value & ~((1 << len(reasons)) - 1)
    return {
        f"{name}_hex": f"{value:0{width}X}",
        f"{name}_reasons": "; ".join(reason for i, reason in enumerate(reasons) if value & (1 << i)),
        f"{name}_unknown_bits": f"{unknown:0{width}X}" if unknown else None,
    }


def _decode(line, kind):
    family = KINDS[kind]
    result = dict(kind=kind, family=family, raw=line, duplicate=False,
                  rx_status="unavailable" if family == "reference" else "not_applicable")
    raw = {}
    try:
        for token in line.split(",")[3:]:
            name, sep, value = token.partition("=")
            if not sep or not name or name in raw:
                raise ValueError("Expected distinct key=value fields")
            raw[name] = value
        if kind == "ref" and "v" not in raw and "ref_fail" not in raw:
            return dict(result, decode_status="legacy")
        result["version"] = _integer(raw, "v")
        if result["version"] != 1:
            return dict(result, decode_status="unsupported_version")
        values = {name: _integer(raw, name) for name in ("seq", "lost", "ms")}
        masks = _mask(raw, "ref_fail" if kind == "ref" else "fail", "failure", family)
        if kind.endswith("_EVT"):
            masks.update(_mask(raw, "prev", "previous", family))
        if family == "reference":
            for name in ("cfg", "err"):
                _integer(raw, name, high=255)
            result["bad_frames"] = _integer(raw, "bad")
            result["invalid_rmc_count"] = _integer(raw, "rmc_invalid")
            if kind == "REF_EVT":
                _integer(raw, "src", high=255)
                _integer(raw, "nav_age", low=-1)
                step = _integer(raw, "step", low=1 - UINT32)
                result["rmc_step_seconds"] = step if _integer(raw, "step_known", high=1) else None
                result["rmc_status_ascii"] = _integer(raw, "rmc", high=255)
                result["rmc_parse"] = _integer(raw, "parse", high=255)
        else:
            masks.update(_mask(raw, "ref", "reference", "reference"))
            for name, low, high in (("isr_age", 0, UINT32 - 1), ("proc_age", -1, UINT32 - 1),
                                    ("dt", 0, UINT32 - 1), ("cls", 0, 255),
                                    ("streak", 0, 65535), ("hg", 0, 255)):
                _integer(raw, name, low, high)
            for name in ("from", "to") if kind == "PPS_EVT" else ("state",):
                result[name if name == "state" else name + "_state"] = _integer(raw, name, high=3)
    except ValueError as error:
        return dict(result, decode_status="malformed", issue=str(error))

    result.update(masks, decode_status="decoded", sequence=values["seq"], lost=values["lost"],
                  nano_ms=values["ms"])
    if kind.endswith("_EVT"):
        # A retry uses the same snapshot but may carry a newer queue loss count.
        result["_snapshot"] = tuple(sorted((key, value.lower() if key in {"prev", "fail", "ref", "rx"}
                                           else value) for key, value in raw.items() if key != "lost"))
    if family == "reference" and "rx" in raw:
        try:
            result.update(_mask(raw, "rx", "rx", "rx"))
            result["rx_status"] = ("unknown_bits" if result["rx_unknown_bits"]
                                   else "observed" if result["rx_hex"] != "00" else "zero")
        except ValueError as error:
            result.update(rx_status="malformed", issue=str(error))
    return result


def _verified_bytes(core, name):
    inventory = core["summary"]["inputs"].get(name)
    if not inventory or not inventory["complete_bytes"]:
        return None
    try:
        with (core["source"] / name).open("rb") as stream:
            blob = stream.read(inventory["complete_bytes"])
    except OSError:
        return None
    return blob if sha256(blob).hexdigest() == inventory["complete_sha256"] else None


def _wire_records(core):
    """Match CPS by recorded sequence and tick, and STS by exact wire line."""
    pps = core["pps"]
    accepted = {(int(seq), int(tick)): index for index, (seq, tick) in enumerate(
        zip(pps.seq, pps.edge_tcb0))}
    blob = _verified_bytes(core, "wire_raw.log")
    anchors, records, boots = defaultdict(list), [], []
    if blob:
        for number, line in enumerate(blob.split(b"\n"), 1):
            if line.startswith(b"CPS,"):
                values = line.strip(b"\r").split(b",")
                fields = PPS_FIELDS if len(values) == len(PPS_FIELDS) + 1 else PPS_TIMING_FIELDS
                if (len(values) == len(fields) + 1
                        and all(value.isdigit() and len(value) <= 10 and int(value) < 2 ** bits
                                for value, bits in zip(values[1:], fields.values()))
                        and int(values[3]) < 4):
                    index = accepted.get((int(values[1]), int(values[2])))
                    if index is not None:
                        anchors[index].append(number)
            elif line.startswith(b"STS,PROGRESS_UPDATE,"):
                raw = line.decode("utf-8", errors="replace").rstrip("\r")
                kind = raw.split(",", 3)[2]
                if kind in KINDS:
                    records.append(dict(_decode(raw, kind), source="wire_raw.log", wire_line=number))
                elif kind == "Begin setup() ...":
                    boots.append(number)
    positions = sorted((lines[0], index) for index, lines in anchors.items() if len(lines) == 1)
    if any(a[1] >= b[1] for a, b in zip(positions, positions[1:])):
        positions = []
    matched = {(row["wire_line"], row["raw"]): row for row in records}
    for index, status in enumerate(core["status"].to_dict("records"), 2):
        kind, raw = _status_wire(status)
        raw = raw.rstrip("\r\n")
        if kind not in KINDS or not raw.startswith("STS,PROGRESS_UPDATE,"):
            continue
        number = status.get("line_number", "")
        line = int(number) if str(number).isdigit() else None
        row = matched.get((line, raw))
        if row is None:
            row = dict(_decode(raw, kind), source="STS.CSV")
            records.append(row)
        received = next((status[k] for k in ("receipt_utc", "utc", "epoch", "receipt_epoch", "received_epoch")
                         if status.get(k)), None)
        mono = status.get("receipt_mono_ms") or status.get("ts_ms")
        row.update(status_line=line or index, receipt_utc=_utc(_epoch(received)), receipt_mono_ms=mono)
    boot = boots[0] if len(boots) == 1 and positions and boots[0] < positions[0][0] else None
    return records, positions, bool(blob), boot


def _place(records, positions, pps, utc, first_qualified, cutoff, boot):
    lines = [line for line, _ in positions]
    by_index = {index: line for line, index in positions}
    startup_line = by_index.get(first_qualified)
    cutoff_line = by_index.get(cutoff)
    new_line = by_index.get(cutoff + 1) if cutoff >= 0 else None
    for row in records:
        line = row.get("wire_line")
        row["scope"] = ("full" if cutoff < 0 else "unknown" if line is None or cutoff_line is None
                        else "new" if line > cutoff_line else "baseline")
        row["phase"] = ("unknown" if line is None or startup_line is None
                        else "post_startup" if line >= startup_line
                        else "startup" if boot is not None and line >= boot else "before_first_qualified")
        row["time_basis"] = "host_receipt_utc" if row.get("receipt_utc") else "unavailable"
        if line is None:
            continue
        position = bisect_left(lines, line)
        for label, offset in (("preceding", position - 1), ("following", position)):
            if 0 <= offset < len(positions):
                index = positions[offset][1]
                row[label + "_pps_seq"] = int(pps.seq.iat[index])
                row[label + "_pps_utc"] = utc.iat[index].isoformat() if pd.notna(utc.iat[index]) else None
        if not row.get("receipt_utc") and (row.get("preceding_pps_utc") or row.get("following_pps_utc")):
            row["time_basis"] = "adjacent_pps_labels_at_wire_receipt"
    return startup_line, cutoff_line, new_line


def _delivery(records):
    # The core validates a single capture epoch. Do not bridge an ordering
    # conflict, or use a periodic watermark as a received event.
    for family in ("reference", "pps"):
        rows = [row for row in records if row["family"] == family and row["decode_status"] == "decoded"]
        # With a wire recording, status-only rows cannot be ordered relative to it.
        ordered = [row for row in rows if "wire_line" in row] or rows
        seen = set()
        last_event = None
        last_lost = None
        first_periodic = None
        latest_periodic = None
        for row in ordered:
            seq, lost = row["sequence"], row["lost"]
            if last_lost is not None:
                if lost > last_lost:
                    row["lost_increase"] = lost - last_lost
                elif lost < last_lost:
                    row["issue"] = _issue(row, "Saturating queue loss counter went backwards")
            last_lost = lost if last_lost is None else max(lost, last_lost)
            if not row["kind"].endswith("_EVT"):
                if first_periodic is None:
                    first_periodic = seq
                if latest_periodic is not None and (seq - latest_periodic["sequence"]) % UINT32 >= UINT32 // 2:
                    row["issue"] = _issue(row, "Periodic event sequence went backwards")
                    continue
                latest_periodic = row
                continue
            snapshot = row["_snapshot"]
            if snapshot in seen:
                row["duplicate"] = True
                continue
            seen.add(snapshot)
            prior = last_event if last_event is not None else first_periodic
            if prior is not None:
                step = (seq - prior) % UINT32
                if 1 < step < UINT32 // 2:
                    row["missing_transition_sequences"] = step - 1
                elif last_event is not None and not 0 < step < UINT32 // 2:
                    row["issue"] = _issue(row, "Conflicting or backward transition sequence")
                    continue
            last_event = seq
        if latest_periodic is not None:
            seq = latest_periodic["sequence"]
            prior = last_event if last_event is not None else first_periodic
            # A single periodic sequence does not establish where its events occurred.
            if prior is not None and 0 < (seq - prior) % UINT32 < UINT32 // 2:
                latest_periodic["unresolved_produced_sequences"] = (seq - prior) % UINT32
        if ordered is not rows:
            for row in rows:
                if "wire_line" not in row and row.get("_snapshot") in seen:
                    row["duplicate"] = True


def _issue(row, text):
    return "; ".join(filter(None, (row.get("issue"), text)))


def _receiver_counters(records):
    rows = [row for row in records if row["family"] == "reference"
            and row["decode_status"] == "decoded" and not row["duplicate"]]
    rows = [row for row in rows if "wire_line" in row] or rows
    # Event snapshots can be emitted late. Order observations by Nano time,
    # using the closest uint32 epoch at each step.
    clock, previous_ms, evaluated = 0, 0, []
    for row in rows:
        ms = row["nano_ms"]
        clock += (ms - previous_ms + UINT32 // 2) % UINT32 - UINT32 // 2
        evaluated.append((clock, row))
        previous_ms = ms
    evaluated.sort(key=lambda observation: observation[0])
    for (_, previous), (_, row) in zip(evaluated, evaluated[1:]):
        for field in ("bad_frames", "invalid_rmc_count"):
            delta = (row[field] - previous[field]) % UINT32
            if 0 < delta < UINT32 // 2:
                row[field + "_increase"] = delta
            elif delta >= UINT32 // 2:
                row["issue"] = _issue(row, f"{field} counter reset or moved backwards")


def _physical(core, utc, first_qualified, cutoff, boot):
    pps, pairs, summary = core["pps"], core["pairs"], core["summary"]
    tick, seq = pps["_tick"].to_numpy(), pps.seq.to_numpy()
    hz = summary["nominal_hz"]
    tolerance = summary["coverage"]["match_tolerance_ticks"]
    step = np.diff(seq) % UINT32
    rows = []
    first_lock_tick = tick[first_qualified] if first_qualified is not None else None

    def add(kind, path, positions, values=None, *, ticks=tick, sequences=seq, previous=None):
        for k, index in enumerate(positions):
            counter = int(ticks[index])
            new = cutoff >= 0 and counter > tick[cutoff] + (tolerance if path == "PCSW" else 0)
            startup = first_lock_tick is not None and (counter < first_lock_tick or (
                counter == first_lock_tick and kind == "lock_or_holdover_transition"))
            rows.append(dict(kind=kind, path=path, seq=int(sequences[index]), tick=counter,
                             scope=("full" if cutoff < 0 else "new" if new else "baseline"),
                             phase=("unknown" if first_lock_tick is None else "post_startup" if not startup
                                    else "startup" if boot is not None else "before_first_qualified"),
                             pps_utc=utc.iat[index].isoformat() if path == "PCPS" and pd.notna(utc.iat[index]) else None,
                             value=values[k].item() if values is not None else None,
                             previous_value=previous[k].item() if previous is not None else None))

    gaps = np.flatnonzero(step > 1)
    add("sequence_gap", "PCPS", gaps + 1, step[gaps] - 1)
    cadence = np.flatnonzero(np.abs(np.diff(tick) - step * hz) > .05 * hz)
    add("cadence_discontinuity", "PCPS", cadence + 1, np.diff(tick)[cadence] / hz)
    drops = np.diff(pps.drop_pps.to_numpy()) % UINT32
    changed = np.flatnonzero(drops)
    add("drop_pps_change", "PCPS", changed + 1, drops[changed])
    state = pps.gps_status.to_numpy()
    holdover = pps.holdover_age_ms.to_numpy() != 0
    changed = np.flatnonzero((state[1:] != state[:-1]) | (holdover[1:] != holdover[:-1])) + 1
    add("lock_or_holdover_transition", "PCPS", changed, state[changed], previous=state[changed - 1])
    capture_disagrees = pps.capture_witness_status.eq("inconsistent").to_numpy()
    add("capture_tick_disagreement", "PCPS", np.flatnonzero(capture_disagrees))
    if first_qualified is not None and utc.notna().any():
        slip_check = np.flatnonzero(utc.notna().to_numpy() & (np.arange(len(pps)) >= first_qualified))
        labelled = utc.iloc[slip_check]
        expected = np.diff(pps["_elapsed_s"].to_numpy()[slip_check])
        label_error = labelled.diff().dt.total_seconds().to_numpy()[1:] - expected
        slips = np.flatnonzero(label_error != 0)
        add("utc_label_slip", "PCPS", slip_check[slips + 1], label_error[slips])
        add("missing_or_invalid_utc_label", "PCPS",
            np.flatnonzero(utc.isna().to_numpy() & (np.arange(len(pps)) >= first_qualified)))

    # Replay the same optical path geometry against the verified PCSW prefix.
    # This locates individual discontinuities and unmatched rises in the selected window.
    blob = _verified_bytes(core, "PCSW.CSV")
    if blob:
        swing = _measurement(blob, "PCSW.CSV", SWING_FIELDS)
        start, swing_step = _unwrap(swing, "edge0_tcb0", hz, 2, "PCSW.CSV")
        rises, connected = _ir_edges(swing, summary["rising_indices"], hz, start, swing_step)
        shift = summary["coverage"]["ir_alignment_shift_ticks"]
        end = start + shift + (swing.edge4_tcb0 - swing.edge0_tcb0).mod(UINT32).to_numpy()
        swing_seq = swing.seq.to_numpy()
        optical = dict(ticks=end, sequences=swing_seq)
        gaps = np.flatnonzero(swing_step > 1)
        add("sequence_gap", "PCSW", gaps + 1, swing_step[gaps] - 1, **optical)
        add("row_discontinuity", "PCSW", np.flatnonzero(~connected[1:]) + 1, **optical)
        for field in ("drop_ir", "drop_swing"):
            changes = np.diff(swing[field].to_numpy()) % UINT32
            changed = np.flatnonzero(changes)
            add(field + "_change", "PCSW", changed + 1, changes[changed], **optical)
        rise_ticks = np.fromiter((row["tick"] + shift for row in rises), dtype=np.int64)
        rise_seq = np.fromiter((row["seq"] for row in rises), dtype=np.int64)
        missing_pps = ~np.isin(tick, pairs.pps_tick)
        missing_ir = ~np.isin(rise_ticks, pairs.ir_tick)
        for path, times, peer, missing, sequences in (
            ("PCPS", tick, rise_ticks, missing_pps, seq),
            ("PCSW", rise_ticks, tick, missing_ir, rise_seq),
        ):
            internal = (times >= peer[0] - tolerance) & (times <= peer[-1] + tolerance)
            for key, mask in (("internal", internal), ("endpoint", ~internal)):
                add("unmatched_" + key, path, np.flatnonzero(missing & mask), ticks=times, sequences=sequences)
    return rows, bool(blob)


def _population(records, physical, *, unknown_placement, optical_verified, labels, qualified, witness_records):
    counts = Counter(row["decode_status"] for row in records)
    rx_counts = Counter(row["rx_status"] for row in records if row["family"] == "reference")
    rx_by_phase = defaultdict(int)
    for row in records:
        if row.get("rx_hex"):
            rx_by_phase[row["phase"]] |= int(row["rx_hex"], 16)
    rx_mask = 0
    for value in rx_by_phase.values():
        rx_mask |= value
    unknown_mask = sum(any(row.get(key + "_unknown_bits") for key in ("failure", "previous", "reference", "rx"))
                       for row in records)
    states = Counter(row["phase"] for row in records if not row["duplicate"] and any(
        int(row.get(name) or "0", 16) for name in ("failure_hex", "reference_hex")))
    transitions = Counter(row["family"] for row in records if row["kind"].endswith("_EVT")
                          and row["decode_status"] == "decoded" and not row["duplicate"])
    families = Counter(row["family"] for row in records if row["decode_status"] == "decoded")
    missing = sum(row.get("missing_transition_sequences", 0) for row in records)
    unresolved = sum(row.get("unresolved_produced_sequences", 0) for row in records)
    lost = sum(row.get("lost_increase", 0) for row in records)
    decode_issue = (unknown_mask or any(row["decode_status"] != "decoded" or row.get("issue")
                                        for row in records))
    delivery_issue = missing or unresolved or any(row.get("lost") for row in records)
    coverage = ("unavailable" if not (rx_counts["zero"] + rx_counts["observed"] + rx_counts["unknown_bits"])
                else "partial" if unknown_placement or decode_issue or delivery_issue or rx_counts["unavailable"]
                else "available")
    finding_counts = Counter(f"{row['path'].lower()}_{row['kind']}" for row in physical)
    # One five-edge sensor packet can leave a small asynchronous endpoint.
    # Larger unmatched tails cannot be dismissed as the routine final packet.
    endpoint_coverage_limited = any(finding_counts[f"{path}_unmatched_endpoint"] > 2
                                    for path in ("pcps", "pcsw"))
    physical_post = Counter(f"{row['path'].lower()}_{row['kind']}" for row in physical
                            if row["phase"] == "post_startup")
    receiver_increase = {field + "_increase": sum(row.get(field + "_increase", 0) for row in records)
                         for field in ("bad_frames", "invalid_rmc_count")}
    receiver_post = any(row["phase"] == "post_startup" and (
        row.get("bad_frames_increase") or row.get("invalid_rmc_count_increase")) for row in records)
    post_findings = (any(count for key, count in physical_post.items() if not key.endswith("unmatched_endpoint"))
                     or states["post_startup"] or rx_by_phase.get("post_startup", 0) & 0x7F or receiver_post)
    limited = (not qualified or not labels or not optical_verified or len(families) < 2
               or coverage != "available" or endpoint_coverage_limited
               or any(row["phase"] == "unknown" for row in records)
               or any(row["phase"] == "before_first_qualified" for row in records))
    check_counts = {
        f"{path.lower()}_{kind}": (None if kind == "capture_tick_disagreement" and not witness_records else
            finding_counts[f"{path.lower()}_{kind}"] if optical_verified or (
                path == "PCPS" and not kind.startswith("unmatched")) else None)
        for path, kinds in PHYSICAL_CHECKS.items() for kind in kinds
    }
    return dict(
        status="post_startup_findings" if post_findings else "coverage_limited" if limited else "no_post_startup_findings",
        physical=dict(counts=check_counts, post_startup_counts=dict(physical_post), optical_verified=optical_verified,
                      capture_witness_records=witness_records,
                      utc_label_coverage="available" if labels else "unavailable",
                      endpoint_coverage_limited=endpoint_coverage_limited),
        diagnostics=dict(records=len(records), decode_status_counts=dict(counts), rx_status_counts=dict(rx_counts),
                         decoded_family_counts={family: families[family] for family in ("reference", "pps")},
                         rx_coverage=coverage, unknown_mask_records=unknown_mask,
                         unknown_placement_records=unknown_placement,
                         duplicate_transitions=sum(row["duplicate"] for row in records)),
        findings=dict(
            unique_transitions=dict(transitions), nonzero_failure_records_by_phase=dict(states),
            rx_union_hex=f"{rx_mask:02X}" if coverage != "unavailable" else None,
            rx_union_hex_by_phase={phase: f"{mask:02X}" for phase, mask in rx_by_phase.items()},
            rx_reasons=[reason for bit, reason in enumerate(MASK_REASONS["rx"]) if rx_mask & (1 << bit)],
            **receiver_increase,
            queue_loss_counter_max={family: max((row["lost"] for row in records
                                                 if row["family"] == family and "lost" in row), default=None)
                                    for family in ("reference", "pps")},
            queue_loss_increase=lost, missing_transition_sequences=missing,
            unresolved_produced_sequences=unresolved,
        ),
    )


def analyze_disruptions(core, *, after_seq=None):
    """Summarize retained observational evidence without changing metric admission."""
    pps = core["pps"]
    cutoff = -1
    if after_seq is not None:
        selected = np.flatnonzero(pps.seq.eq(after_seq).to_numpy())
        if len(selected) != 1 or selected[0] == len(pps) - 1:
            raise ValueError("after_seq must identify a retained PPS with newer PPS rows")
        cutoff = int(selected[0])
    _, utc = _utc_labels(pps)
    qualified = np.flatnonzero(pps.gps_status.eq(2) & pps.holdover_age_ms.eq(0) &
                               pps.capture_witness_status.ne("inconsistent"))
    first_qualified = int(qualified[0]) if qualified.size else None
    records, positions, wire_verified, boot = _wire_records(core)
    startup_line, cutoff_line, new_line = _place(records, positions, pps, utc, first_qualified, cutoff, boot)
    _delivery(records)
    _receiver_counters(records)
    physical, optical_verified = _physical(core, utc, first_qualified, cutoff, boot)

    def population(selected_records, selected_physical, after, unknown=0):
        return _population(selected_records, selected_physical, unknown_placement=unknown,
                           optical_verified=optical_verified, labels=bool(utc.iloc[after + 1:].notna().any()),
                           qualified=first_qualified is not None,
                           witness_records=int(pps.capture_witness_status.iloc[after + 1:].ne("unavailable").sum()))

    unknown = sum(row["scope"] == "unknown" for row in records)
    full = population(records, physical, -1)
    new = (population([row for row in records if row["scope"] == "new"],
                      [row for row in physical if row["scope"] == "new"], cutoff, unknown) if cutoff >= 0 else None)
    warnings = []
    if full['physical']['endpoint_coverage_limited']:
        warnings.append('More than two unmatched endpoint pulses on a path: review unequal file coverage or a stopped input; no physical cause is inferred.')
    if full["diagnostics"]["rx_coverage"] == "unavailable":
        warnings.append("Receiver input rx telemetry unavailable in the analyzed recording.")
    elif full["diagnostics"]["rx_coverage"] == "partial":
        warnings.append("Receiver input rx coverage is partial.")
    for family, count in full["diagnostics"]["decoded_family_counts"].items():
        if not count:
            warnings.append(f"No decoded {family} diagnostic telemetry is available.")
    if (full["diagnostics"]["unknown_mask_records"]
            or any(row["decode_status"] != "decoded" or row["rx_status"] == "malformed" for row in records)):
        warnings.append("Unknown bits or undecoded diagnostic records limit coverage.")
    if not wire_verified or len(positions) != len(pps):
        warnings.append("The verified wire prefix does not locate every retained direct PPS row.")
    if startup_line is None:
        warnings.append("Diagnostic startup placement lacks a wire-mapped first disciplined direct PPS.")
    if cutoff >= 0 and (cutoff_line is None or unknown):
        warnings.append("Some diagnostic evidence cannot be placed relative to the baseline.")
    if not optical_verified:
        warnings.append("The PCSW prefix could not be reverified for optical disruption placement.")
    if any(row.get("issue") or row.get("lost") or row.get("missing_transition_sequences")
           or row.get("unresolved_produced_sequences") for row in records):
        warnings.append("Check the diagnostic evidence for decoding, ordering or event delivery issues.")

    evidence = pd.DataFrame(records, columns=EVIDENCE_COLUMNS)
    issues = [row for row in records if row["decode_status"] != "decoded" or row.get("issue")
              or any(row.get(key) for key in ("lost", "missing_transition_sequences", "unresolved_produced_sequences",
                                              "bad_frames_increase", "invalid_rmc_count_increase"))
              or any(row.get(name + "_hex") not in (None, "00", "0000")
                     for name in ("failure", "reference", "previous", "rx"))]
    masks = []
    for row in records:
        for name in ("failure", "reference", "previous", "rx"):
            if row.get(name + "_hex") is not None:
                masks.append((row["family"], row["kind"], row["scope"], row["phase"], name,
                              row[name + "_hex"], row[name + "_reasons"], row[name + "_unknown_bits"] or ""))
    mask_columns = ["family", "kind", "scope", "phase", "mask", "hex", "reasons", "unknown_bits"]
    mask_table = pd.DataFrame([(*key, value) for key, value in sorted(Counter(masks).items())],
                              columns=mask_columns + ["records"])
    return dict(summary=dict(full=full, new=new, after_seq=after_seq,
                             time_basis=("Receipt UTC when recorded. Adjacent GNSS-labeled CPS rows otherwise "
                                         "describe wire order, including statuses beyond the final retained CPS."),
                             first_qualified_pps_seq=int(pps.seq.iat[first_qualified]) if first_qualified is not None else None,
                             first_qualified_wire_line=startup_line, first_new_wire_line=new_line,
                             cutoff_wire_line=cutoff_line, boot_wire_line=boot,
                             wire_pps_anchors=len(positions), warnings=warnings),
                tables=dict(evidence=evidence, issues=pd.DataFrame(issues, columns=EVIDENCE_COLUMNS),
                            masks=mask_table, physical=pd.DataFrame(physical, columns=(
                                "kind", "path", "seq", "tick", "scope", "phase", "pps_utc",
                                "value", "previous_value"))))
