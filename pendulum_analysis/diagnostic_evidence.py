"""Read recorded Nano latency and Pi health evidence for acquisition diagnostics."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd


CHANNELS = {"T": "IR tick", "K": "IR tock", "P": "PPS trace"}
PREFIXES = {"T": "t1t", "K": "t1k", "P": "t2p"}
U16 = 1 << 16
U32 = 1 << 32
SPIKE_CYCLES = 160  # Firmware default in Config.h; compare with reported LTS counts.
SUMMARY_PERIOD_MS = 5000
TRACE_COVERAGE_GAP_SECONDS = SUMMARY_PERIOD_MS / 1000
HEALTH_PERIOD_SECONDS = 30
TRACE_COLUMNS = (
    "x", "l", "c", "n", "t", "e", "s", "m", "ts_ms", "receipt_epoch", "channel",
    "elapsed_min", "counter_consistent", "source", "cohort", "source_row", "mode",
)
POOLED_TRACE_COLUMNS = (*TRACE_COLUMNS, "nominal_hz", "identity_basis", "session", "segment")
SUMMARY_FIELDS = ("n", "l", "min", "max", "sp")
COUNTERS = (
    "lines", "malformed", "fragments", "before_ready", "duplicates", "swing_missing",
    "pps_missing", "restarts", "accepted_CSW", "accepted_CPS", "storage_lost_CSW",
    "storage_lost_CPS", "not_logged_disabled_CSW", "not_logged_disabled_CPS",
    "receiver_queue_drops",
)
TRANSPORT_COUNTERS = ("received_bytes", "dropped_events", "dropped_bytes")


@dataclass(frozen=True)
class _Wire:
    row: int
    text: str
    ts_ms: int | None
    epoch: float | None
    source: str | None = None
    conflicting_builds: tuple[_Wire, ...] = ()

    @property
    def key(self):
        return self.ts_ms, self.text


def _kind(path):
    name = path.name.casefold().removesuffix(".gz")
    if name in {"sts.csv", "raw.jsonl", "pi.csv"}:
        return name.split(".", 1)[0]
    if name == "health.jsonl" or name.endswith("-health.jsonl"):
        return "host"
    if name == "manifest.json" and path.suffix.casefold() != ".gz":
        return "manifest"
    return None


def _source_files(sources, notices):
    if isinstance(sources, (str, os.PathLike)):
        sources = [sources]
    candidates = set()
    for source in sources:
        root = Path(source).expanduser()
        if root.is_symlink():
            notices.append(f"Skipped symbolic-link diagnostics source {root}.")
            continue
        try:
            root = root.resolve()
        except (OSError, RuntimeError) as error:
            notices.append(f"Could not resolve diagnostics source {root}: {error}.")
            continue
        if root.is_file() and _kind(root):
            candidates.add(root)
        elif root.is_dir():
            for dirname, children, files in os.walk(root, followlinks=False):
                directory = Path(dirname)
                children[:] = [name for name in children if not (directory / name).is_symlink()]
                candidates.update(path for path in (directory / name for name in files)
                                  if _kind(path) and not path.is_symlink() and path.is_file())
        else:
            notices.append(f"No recognized diagnostics source at {root}.")
    evidence_dirs = {path.parent for path in candidates if _kind(path) in {"sts", "raw", "pi"}}
    return sorted(path for path in candidates if _kind(path) != "manifest" or path.parent in evidence_dirs)


def _uint(value, limit):
    if type(value) is int and 0 <= value < limit:
        return value
    if isinstance(value, str) and len(value) <= len(str(limit - 1)) and re.fullmatch(r"[0-9]+", value):
        number = int(value)
        if number < limit:
            return number
    raise ValueError("Invalid unsigned field")


def _nonnegative(value):
    try:
        return _uint(value, 1 << 63)
    except ValueError:
        return None


def _epoch(value):
    try:
        if type(value) is bool:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return None
            value = value.timestamp()
        elif isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                dt = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
                return _epoch(dt)
        if not isinstance(value, (float, int)) or not math.isfinite(value):
            return None
        datetime.fromtimestamp(value, timezone.utc)
        return float(value)
    except (ValueError, OSError, OverflowError):
        return None


def _utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def _in_window(epoch, start, end):
    if start is None and end is None:
        return True
    return epoch is not None and (start is None or start <= epoch) and (end is None or epoch < end)


def _object(value):
    return value if isinstance(value, dict) else {}


def _identifier(value):
    return value if type(value) in (str, int) and value != "" else None


def _json(text):
    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant {value}")

    def finite_float(value):
        number = float(value)
        return number if math.isfinite(number) else reject_constant(value)

    return json.loads(text, parse_constant=reject_constant, parse_float=finite_float)


def _read_source(path, manifest, notices):
    """Hash both the file as observed and the prefix used by the parser."""
    metadata = {"path": str(path), "kind": _kind(path), "session": _identifier(manifest.get("session")),
                "segment": _identifier(manifest.get("segment")), "status": "unavailable"}
    try:
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            blob = handle.read(info.st_size)
        metadata.update(bytes=len(blob), sha256=sha256(blob).hexdigest(), mtime_epoch=info.st_mtime)
        if len(blob) != info.st_size:
            raise ValueError("source was truncated while being read")
        compressed = path.suffix.casefold() == ".gz"
        limits = _object(manifest.get("committed_bytes"))
        logical_name = {"sts": "STS.CSV", "raw": "RAW.jsonl", "pi": "PI.CSV"}.get(metadata["kind"])
        limit = _nonnegative(limits.get(logical_name))
        if limit is not None and not compressed:
            metadata["complete_committed_prefix"] = limit <= len(blob)
            if limit > len(blob):
                # An exported prefix can be shorter than its segment's later manifest.
                notices.append(f"{path} is shorter than the manifest's committed length. "
                               "Evidence covers the supplied prefix.")
            blob = blob[:limit]
        metadata.update(selected_bytes=len(blob), selected_sha256=sha256(blob).hexdigest())
        if compressed:
            blob = gzip.decompress(blob)
            if limit is not None:
                metadata["complete_committed_prefix"] = limit <= len(blob)
                if limit > len(blob):
                    notices.append(f"{path} decodes to less than the manifest's committed length. "
                                   "Evidence covers the supplied prefix.")
                blob = blob[:limit]
        metadata.update(decoded_bytes=len(blob), decoded_sha256=sha256(blob).hexdigest(), status="read")
        return blob.decode("utf-8-sig"), metadata
    except (OSError, ValueError, EOFError) as error:
        metadata["status"] = "unavailable"
        notices.append(f"Could not read {path}: {error}.")
        return "", metadata


def _csv_rows(text):
    # Writers encode each status or health record on a single physical row, but
    # strict CSV also preserves any quoted multiline fields.
    return csv.DictReader(io.StringIO(text), strict=True)


def _csv_records(rows, issues, key):
    while True:
        try:
            yield next(rows)
        except csv.Error:
            issues[key] += 1
        except StopIteration:
            return


def _read_sts(text, issues):
    rows = _csv_rows(text)
    columns = set(rows.fieldnames or ())
    fields = {"status_code", "family", "payload"}
    if "raw" not in columns and not fields <= columns:
        raise ValueError("missing STS.CSV columns")
    result = []
    for row in _csv_records(rows, issues, "malformed_status_rows"):
        wire = row.get("raw")
        if not wire and fields <= columns and row.get("status_code") and row.get("family"):
            values = ["STS", row["status_code"], row["family"]]
            if row.get("payload"):
                values.append(row["payload"])
            wire = ",".join(values)
        if not wire or not wire.startswith("STS,") or None in row:
            issues["malformed_status_rows"] += 1
            continue
        ts_ms = _nonnegative(row.get("ts_ms"))
        if "ts_ms" in columns and ts_ms is None:
            issues["invalid_status_timestamps"] += 1
        line_number = _nonnegative(row.get("line_number")) or rows.line_num
        result.append(_Wire(line_number, wire.rstrip("\r\n"), ts_ms,
                            _epoch(row.get("epoch") or row.get("receipt_epoch") or row.get("utc"))))
    return result


def _read_raw(text, issues):
    result = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            payload = _json(line)
            if not isinstance(payload, dict) or type(payload.get("fragment", False)) is not bool:
                raise ValueError("Malformed RAW record")
            if payload.get("fragment", False):
                issues["raw_fragments"] += 1
                continue
            wire = payload.get("text", payload.get("raw"))
            if "raw_hex" in payload:
                wire = bytes.fromhex(payload["raw_hex"]).decode("ascii")
            if not isinstance(wire, str):
                raise ValueError("Malformed RAW record")
        except (ValueError, TypeError):
            issues["malformed_raw_rows"] += 1
            continue
        wire = wire.rstrip("\r\n")
        if wire.startswith("STS,"):
            result.append(_Wire(line_number, wire, _nonnegative(payload.get("ts_ms")),
                                _epoch(payload.get("epoch"))))
        elif wire.startswith("CFG,"):
            result.append(_Wire(line_number, "STS,PROGRESS_UPDATE,cfg," + wire[4:],
                                _nonnegative(payload.get("ts_ms")), _epoch(payload.get("epoch"))))
    return result


def _family(wire):
    parts = wire.text.split(",", 3)
    return parts[2] if len(parts) >= 3 and parts[1] == "PROGRESS_UPDATE" else None


def _pair_status(sts, raw, sts_metadata, raw_metadata):
    """Match identical receipt-ms and wire text, preserving STS's own order."""
    raw_matches = defaultdict(list)
    for row in raw:
        if row.ts_ms is not None:
            raw_matches[row.key].append(row.epoch)
    sts_counts = Counter(row.key for row in sts)
    cursor = Counter()
    result = []
    matches = 0
    for row in sts:
        matching = raw_matches.get(row.key, ())
        if matching and len(matching) == sts_counts[row.key]:
            epoch = matching[cursor[row.key]]
            cursor[row.key] += 1
            matches += _family(row) == "LT"
            if row.epoch is None:
                row = replace(row, epoch=epoch)
        result.append(row)
    sts_keys = [row.key for row in sts if _family(row) == "LT"]
    raw_keys = [row.key for row in raw if _family(row) == "LT"]
    metadata = {
        "sts_source": sts_metadata["path"], "raw_source": raw_metadata["path"],
        "lt_matches": matches, "sts_lt_records": len(sts_keys), "raw_lt_records": len(raw_keys),
        "ordered_timestamp_and_text_equal": sts_keys == raw_keys if sts_keys or raw_keys else None,
    }
    return result, metadata


def _paired_raw_markers(sts, raw, comparison):
    """Recover markers in exact matching trace streams without replacing STS captures."""
    if not comparison["ordered_timestamp_and_text_equal"]:
        return sts
    families = {"build_id", "Begin setup() ...", "rstfr", "setup_entry_none", "cfg", "build"}
    # Each slot is the source order between two LT anchors. A marker in RAW can
    # be inserted there when the receiver timestamps also locate its position.
    def slots(rows):
        index = 0
        for row in rows:
            yield index, row
            if _family(row) == "LT":
                index += 1

    if any(row.ts_ms is None for row in sts if _family(row) == "LT"):
        return sts
    for stream in (sts, raw):
        times = [row.ts_ms for row in stream if row.ts_ms is not None]
        if any(left > right for left, right in zip(times, times[1:])):
            return sts
    existing = defaultdict(list)
    for slot, row in slots(sts):
        family = _family(row)
        if family in families:
            existing[slot, family, row.ts_ms].append(row)
    markers = defaultdict(list)
    conflicts = defaultdict(list)
    for slot, row in slots(raw):
        family = _family(row)
        if row.ts_ms is None or family not in families:
            continue
        key = slot, family, row.ts_ms
        witness = replace(row, source=comparison["raw_source"])
        if key not in existing:
            markers[slot].append(witness)
        elif family == "build_id":
            try:
                raw_identity = _build(witness, include_options=True)
                sts_identities = [_build(status, include_options=True) for status in existing[key]]
            except ValueError:
                continue
            if raw_identity not in sts_identities:
                conflicts[key].append(witness)
    if not markers and not conflicts:
        return sts
    result = []
    for slot, row in slots(sts):
        family = _family(row)
        if pending := markers.get(slot):
            if family == "LT":
                result.extend(markers.pop(slot))
            elif row.ts_ms is not None:
                count = sum(marker.ts_ms <= row.ts_ms for marker in pending)
                result.extend(pending[:count])
                del pending[:count]
        if witnesses := conflicts.get((slot, family, row.ts_ms)):
            row = replace(row, conflicting_builds=tuple(witnesses))
        result.append(row)
    result.extend(markers.get(comparison["sts_lt_records"], ()))
    return result


def _fields(wire):
    fields = {}
    for part in wire.text.split(",")[3:]:
        key, sep, value = part.partition("=")
        if not sep or not key or not value or key in fields:
            raise ValueError("Malformed or repeated field")
        fields[key] = value
    return fields


def _build(wire, *, include_options=False):
    values = _fields(wire)
    flags = values.get("flags", "")
    if not values.get("git") or values.get("dirty") not in {"0", "1", "unknown"} or not re.fullmatch(r"[0-9a-fA-F]{1,4}", flags):
        raise ValueError("Malformed build identity")
    bits = int(flags, 16)
    mode = {0: "disabled", 8: "spike_only", 24: "every_event"}.get(bits & 24, "unknown")
    build = {"git": values["git"], "dirty": values["dirty"], "flags": flags, "mode": mode}
    if include_options:
        excluded = {"git", "dirty", "flags"}
        build.update(flags=f"{bits:04x}", options=tuple(sorted((key, value) for key, value in values.items()
                                                              if key not in excluded)))
    return build


def _trace(wire):
    values = _fields(wire)
    sizes = {"m": U32, "s": U32, "t": U16, "x": U32, "l": U16, "c": U16, "n": U16}
    parts = {name: _uint(values.get(name), size) for name, size in sizes.items()}
    edge = values.get("e")
    if edge not in CHANNELS or parts["t"] != (2 if edge == "P" else 1):
        raise ValueError("Invalid capture timer or edge code")
    return dict(parts, e=edge, channel=CHANNELS[edge],
                counter_consistent=(parts["c"] + parts["l"]) % U16 == parts["n"])


def _summary(wire):
    values = _fields(wire)
    parts = {name: _uint(values.get(name), U32) for name in ("m", "d")}
    for prefix in PREFIXES.values():
        for field in SUMMARY_FIELDS:
            key = f"{prefix}_{field}"
            parts[key] = _uint(values.get(key), U32 if field in {"n", "sp"} else U16)
        count, last, low, high, spikes = (parts[f"{prefix}_{key}"] for key in SUMMARY_FIELDS)
        if spikes > count or (count and not low <= last <= high) or (not count and (last or low or high)):
            raise ValueError("Inconsistent firmware summary fields")
    return parts


def _wire_metadata(wire, source):
    return dict(source=wire.source or source, source_row=wire.row, ts_ms=wire.ts_ms, receipt_epoch=wire.epoch)


def _rollback(previous, current):
    return previous is not None and current is not None and ((current - previous) % U32) >= U32 // 2


def _nano_cohorts(rows, metadata, manifest, nano, issues, *, pool_traces=False):
    source = metadata["path"]
    cfg = _object(_object(manifest.get("contract")).get("cfg"))
    manifest_hz = _nonnegative(cfg.get("nhz"))
    if pool_traces and not manifest_hz:
        manifest_hz = _nonnegative(_object(manifest.get("capture_timing")).get("nominal_hz")) or None
    cohorts = []

    def new(reason, setup=False):
        cohort = dict(id=f"{source}#{len(cohorts) + 1}", source=source, reason=reason, setup=setup,
                      session=metadata["session"], segment=metadata["segment"], identity=None,
                      nominal_hz=manifest_hz, boot_seq=None, records=[], last_m=None, last_ts_ms=None,
                      identity_basis=None, identity_evidence=None, pps_schema=None)
        cohorts.append(cohort)
        return cohort

    cohort = new("source_start")
    for wire in rows:
        family = _family(wire)
        position = _wire_metadata(wire, source)
        if family == "Begin setup() ...":
            # rstfr can precede the setup marker on the same boot.
            observed_boot = cohort["boot_seq"] if not cohort["records"] else None
            cohort = new("nano_setup", setup=True)
            cohort["boot_seq"] = observed_boot
            nano["reset_markers"].append(dict(position, kind="nano_setup"))
        elif family in {"rstfr", "setup_entry_none"}:
            try:
                reset_fields = _fields(wire)
                boot_seq = _uint(reset_fields.get("boot_seq"), U16)
            except ValueError:
                issues["invalid_reset_markers"] += 1
                continue
            if cohort["boot_seq"] is not None and boot_seq != cohort["boot_seq"]:
                cohort = new("nano_boot_sequence", setup=True)
            cohort["boot_seq"] = boot_seq
            nano["reset_markers"].append(dict(position, kind=family, boot_seq=boot_seq, values=reset_fields))
        elif family == "build_id":
            try:
                identity = _build(wire, include_options=pool_traces)
            except ValueError:
                if cohort["records"]:
                    cohort = new("invalid_build_identity")
                cohort["identity"] = None
                cohort["identity_basis"] = "invalid_build_marker"
                issues["invalid_build_identities"] += 1
                continue
            if wire.conflicting_builds:
                if cohort["records"]:
                    cohort = new("build_identity_conflict")
                cohort["identity"] = None
                cohort["identity_basis"] = "conflicting_build_markers"
                cohort["identity_evidence"] = position
                conflicts = cohort.setdefault("conflicting_builds", [])
                for marker in (wire, *wire.conflicting_builds):
                    evidence = _wire_metadata(marker, source)
                    reported = _build(marker, include_options=True)
                    conflicts.append(dict(identity=reported, evidence=evidence))
                    nano["identities"].append(dict(evidence, cohort=cohort["id"], **reported))
                issues["conflicting_build_markers"] += 1
                continue
            previous = cohort["identity"]
            if previous != identity and cohort["records"]:
                cohort = new("build_identity_change")
            cohort["identity"] = identity
            cohort["identity_basis"] = f"{'raw' if wire.source else metadata['kind']}_build_id"
            cohort["identity_evidence"] = position
            nano["identities"].append(dict(position, cohort=cohort["id"], **identity))
        elif family in {"cfg", "build"}:
            try:
                values = _fields(wire)
                schema = values.get("cps")
                if pool_traces and schema:
                    previous_schema = cohort["pps_schema"]
                    if previous_schema not in (None, schema) and cohort["records"]:
                        cohort = new("pps_schema_change")
                    cohort["pps_schema"] = schema
                hz = _uint(values.get("nhz") or values.get("main_clock_hz"), U32)
            except ValueError:
                continue
            if hz:
                if cohort["nominal_hz"] not in (None, hz) and cohort["records"]:
                    metadata_keys = ("identity", "identity_basis", "identity_evidence", "pps_schema")
                    prior = {key: cohort[key] for key in metadata_keys}
                    cohort = new("nominal_clock_change")
                    cohort.update(prior)
                cohort["nominal_hz"] = hz
        elif family in {"LT", "LTS"}:
            try:
                values = _trace(wire) if family == "LT" else _summary(wire)
            except ValueError:
                issues["invalid_field_records"] += 1
                issues[f"invalid_{family.lower()}_records"] += 1
                cohort["records"].append(dict(position, family=family, valid=False))
                continue
            causes = ("nano_uptime_rollback" if _rollback(cohort["last_m"], values["m"]) else
                      "receiver_monotonic_rollback" if wire.ts_ms is not None
                      and cohort["last_ts_ms"] is not None and wire.ts_ms < cohort["last_ts_ms"] else None)
            if causes:
                cohort = new(causes)
                nano["reset_markers"].append(dict(position, kind=causes))
            cohort["records"].append(dict(position, family=family, valid=True, **values))
            cohort["last_m"] = values["m"]
            if wire.ts_ms is not None:
                cohort["last_ts_ms"] = wire.ts_ms
    return [cohort for cohort in cohorts if cohort["records"] or cohort["identity"] is not None
            or (pool_traces and (cohort is not cohorts[0] or cohort["identity_basis"] is not None))]


def _statistics(rows, hz):
    result = []
    for channel in CHANNELS.values():
        subset = rows.loc[rows.channel.eq(channel)]
        if subset.empty:
            continue
        latency, cap = subset.l.to_numpy(), subset.c.to_numpy()
        phases = np.unique(cap)
        quantiles = np.quantile(latency, [.01, .05, .25, .5, .75, .95, .99, .999])
        values = {f"p{suffix}_cycles": float(value) for suffix, value in
                  zip(("01", "05", "25", "50", "75", "95", "99", "999"), quantiles)}
        median_us = float(quantiles[3]) * 1e6 / hz if hz else None
        if "nominal_hz" in subset and subset.nominal_hz.notna().all():
            median_us = float(np.median(latency * 1e6 / subset.nominal_hz.to_numpy(dtype=float)))
        result.append(dict(channel=channel, records=len(subset), **values,
            median_cycles=float(quantiles[3]), median_us=median_us,
            mean_cycles=float(latency.mean()), std_cycles=float(latency.std()),
            min_cycles=int(latency.min()), max_cycles=int(latency.max()), unique_cap16=len(phases),
            occupied_phase_bins=len(set(cap // 256)),
            largest_unvisited_phase_gap=int(np.diff(np.r_[phases, phases[0] + U16]).max()) - 1,
            firmware_spikes_ge160=int((latency >= SPIKE_CYCLES).sum()),
            historical_events_gt485=int((latency > 485).sum())))
    return result


def _continuity(rows, mode):
    result = []
    for timer, stream in ((1, "IR interleaved tick/tock"), (2, "PPS trace")):
        sequence = rows.loc[rows.t.eq(timer), "s"].to_numpy(dtype=np.int64)
        if not len(sequence):
            continue
        steps = np.diff(sequence) % U32
        forward = (steps > 1) & (steps < U32 // 2)
        result.append(dict(stream=stream, records=len(sequence), first_index=int(sequence[0]),
            last_index=int(sequence[-1]), forward_gap_events=int(forward.sum()),
            inferred_missing=int((steps[forward] - 1).sum()) if mode == "every_event" else None,
            duplicates=int((steps == 0).sum()), backwards_or_resets=int((steps >= U32 // 2).sum()),
            wraps=int(((sequence[1:] < sequence[:-1]) & (steps < U32 // 2)).sum())))
    return result


def _reconcile(cohort, start, end):
    result = dict(status="unavailable", records=[], windows=[], fully_reconciled_summaries=0, mismatched_summaries=0,
                  partial_start_summaries=0, partial_windows=0, unsummarized_tail_records=None,
                  trace_drop_min=None, trace_drop_max=None, trace_drop_increase=None)
    if cohort is None:
        return result
    buckets = defaultdict(list)
    baseline = None
    partial_start = True
    incomplete = False
    tail_count = 0
    drops, increase = [], []
    result["unsummarized_tail_records"] = 0
    for row in cohort["records"]:
        kept = _in_window(row["receipt_epoch"], start, end)
        if not row["valid"]:
            incomplete = True
            continue
        if row["family"] == "LT":
            if kept:
                buckets[row["e"]].append(row["l"])
                tail_count += 1
            else:
                incomplete = True
            continue
        previous = baseline
        baseline = row
        if not kept:
            incomplete = False
            buckets.clear()
            partial_start = True
            continue
        result["records"].append(row)
        drops.append(row["d"])
        delta = (row["d"] - previous["d"]) % U32 if previous else None
        if delta is not None and not partial_start and delta < U32 // 2:
            increase.append(delta)
        length = (row["m"] - previous["m"]) % U32 if previous else row["m"]
        started_with_setup = previous is None and cohort["setup"] and length == SUMMARY_PERIOD_MS
        reasons = []
        if partial_start and not started_with_setup:
            reasons.append("partial_start")
            result["partial_start_summaries"] += 1
        if incomplete:
            reasons.append("invalid_or_out_of_window_rows")
        if previous and not SUMMARY_PERIOD_MS <= length < 2 * SUMMARY_PERIOD_MS:
            reasons.append("unexpected_summary_interval")
        if delta is not None and delta >= U32 // 2:
            reasons.append("drop_counter_reset_or_reorder")
        if delta is not None and 0 < delta < U32 // 2:
            reasons.append("reported_trace_drops")
        if previous is None and row["d"]:
            reasons.append("nonzero_initial_drop_counter")
        matches = {}
        for edge, prefix in PREFIXES.items():
            values = buckets[edge]
            expected = (len(values), values[-1] if values else 0, min(values, default=0),
                        max(values, default=0), sum(value >= SPIKE_CYCLES for value in values))
            reported = tuple(row[f"{prefix}_{field}"] for field in SUMMARY_FIELDS)
            matches[CHANNELS[edge]] = expected == reported
        if reasons:
            status = "partial"
            result["partial_windows"] += 1
        elif all(matches.values()):
            status = "reconciled"
            result["fully_reconciled_summaries"] += 1
        else:
            status = "mismatch"
            result["mismatched_summaries"] += 1
        result["windows"].append(dict(source_row=row["source_row"], end_m=row["m"],
            status=status, reasons=reasons, matches=matches, observed_trace_records=tail_count,
            observed_channel_counts={edge: len(buckets[edge]) for edge in PREFIXES},
            drop_counter_change=delta))
        buckets.clear()
        incomplete = partial_start = False
        tail_count = 0
    result["unsummarized_tail_records"] = tail_count
    if drops:
        result.update(status="available", trace_drop_min=min(drops), trace_drop_max=max(drops),
                      trace_drop_increase=sum(increase) if increase else None)
    return result


def _read_pi(text, metadata, pi, issues, start, end):
    rows = _csv_rows(text)
    if not {"ts_ms", "epoch", "category", "key", "value", "msg"} <= set(rows.fieldnames or ()):
        raise ValueError("missing PI.CSV columns")
    for row in _csv_records(rows, issues, "malformed_pi_rows"):
        if None in row or None in row.values():
            issues["malformed_pi_rows"] += 1
            continue
        epoch = _epoch(row["epoch"])
        if epoch is None:
            issues["unknown_pi_timestamps"] += 1
        if not _in_window(epoch, start, end):
            continue
        position = dict(source=metadata["path"], source_row=rows.line_num,
                        ts_ms=_nonnegative(row["ts_ms"]), receipt_epoch=epoch, receipt_utc=_utc(epoch))
        if (row["category"], row["key"]) != ("health", "snapshot"):
            pi["events"].append(dict(position, **{key: row[key] for key in ("category", "key", "value", "msg")}))
            continue
        try:
            snapshot = _json(row["msg"])
            if not isinstance(snapshot, dict) or not any(
                isinstance(snapshot.get(key), dict) for key in ("logging", "transport", "counters")
            ):
                raise ValueError("Malformed snapshot")
        except ValueError:
            issues["malformed_pi_rows"] += 1
            continue
        logs = _object(snapshot.get("logging"))
        pi["snapshots"].append(dict(position, session=_identifier(logs.get("session")) or metadata["session"],
            segment=_identifier(logs.get("segment", metadata["segment"])), boot_id=_identifier(snapshot.get("boot_id")),
            transport=_object(snapshot.get("transport")), logging=logs,
            counters=_object(snapshot.get("counters")), time_health=_object(snapshot.get("time_health")),
            gps_health=_object(snapshot.get("gps_health")), config_error=snapshot.get("config_error")))


def _host_fields(row):
    event, result = row["event"], _object(row.get("result"))
    if event == "condition_probe":
        readings = ("temperature", "firmware_temperature", "clocks", "cpufreq", "throttled",
                    "voltages", "capabilities", "cpu", "mmcblk0", "wlan0")
        return {key: result[key] for key in readings if key in result}
    if event in {"health", "recorder_started"}:
        return {key: row[key] for key in ("load", "memory", "vm", "pressure", "persistence")
                if key in row}
    if event == "service_probe":
        keys = ("Id", "MainPID", "Result", "NRestarts", "InvocationID", "ActiveState", "SubState")
        services = result.get("services")
        return {"services": [{key: service.get(key) for key in keys} for service in services
                             if isinstance(service, dict)] if isinstance(services, list) else []}
    if event == "acquisition_probe":
        return {key: result[key] for key in ("healthy", "reasons", "startup_grace")
                if key in result}
    if event == "optional_probe":
        return {key: result[key] for key in ("temperature_C", "root_free_bytes", "throttled", "watchdog_bootstatus")
                if key in result}
    if event in {"clock_step", "clock_discontinuity"}:
        return {key: value for key, value in row.items()
                if key in ("adjustment_seconds", "delta_seconds", "before", "after", "reason")}
    return {}


def _read_host(text, metadata, pi, issues, start, end):
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = _json(line)
            if not isinstance(row, dict) or not isinstance(row.get("event"), str) or not row["event"]:
                raise ValueError("Malformed host record")
        except ValueError:
            issues["malformed_host_rows"] += 1
            continue
        epoch = _epoch(row.get("epoch", row.get("utc")))
        if epoch is None:
            issues["unknown_host_timestamps"] += 1
        if not _in_window(epoch, start, end):
            continue
        monotonic = row.get("monotonic")
        if type(monotonic) not in (int, float) or _epoch(monotonic) is None or monotonic < 0:
            monotonic = None
        pi["host_records"].append(dict(source=metadata["path"], source_row=line_number,
            event=row["event"], record_id=_identifier(row.get("record_id")), boot_id=_identifier(row.get("boot_id")),
            monotonic=monotonic, receipt_epoch=epoch, receipt_utc=_utc(epoch), **_host_fields(row)))


def _counter_values(row):
    counters = {key: row["counters"].get(key) for key in COUNTERS}
    counters.update({key: row["transport"].get(key) for key in TRANSPORT_COUNTERS})
    counters["unrecorded"] = row["logging"].get("unrecorded")
    return {key: value for key, value in counters.items() if type(value) is int and value >= 0}


def _clock_steps(rows, monotonic, basis, max_error=1.0):
    steps = []
    previous = None
    for row in rows:
        if row["receipt_epoch"] is None or monotonic(row) is None:
            continue
        if previous is not None:
            elapsed = monotonic(row) - monotonic(previous)
            wall_change = row["receipt_epoch"] - previous["receipt_epoch"]
            adjustment = wall_change - elapsed
            if elapsed >= 0 and abs(adjustment) > max_error:
                steps.append(dict(source=row["source"], basis=basis,
                    boot_id=row.get("boot_id"), session=row.get("session"), before_utc=_utc(previous["receipt_epoch"]),
                    after_utc=_utc(row["receipt_epoch"]), adjustment_seconds=adjustment,
                    monotonic_elapsed_seconds=elapsed))
        previous = row
    return steps


def _pi_epochs(rows):
    """Summarize observed changes across successive samples within each counter epoch."""
    epochs, steps = [], []
    groups = defaultdict(list)
    for row in rows:
        groups[(row["boot_id"], row["session"] or row["source"])].append(row)
    for (boot, _), group in groups.items():
        if len({row["source"] for row in group}) > 1:
            group.sort(key=lambda row: (row["ts_ms"] is None, row["ts_ms"] or 0,
                                        row["source"], row["source_row"]))
        chunks = []
        prior = {}
        prior_ms = None
        for row in group:
            values = _counter_values(row)
            declines = sorted(key for key, value in values.items() if key in prior and value < prior[key])
            row_ms = row["ts_ms"]
            if prior_ms is not None and row_ms is not None and row_ms < prior_ms:
                declines.append("receiver_monotonic")
            prior_ms = row_ms
            if not chunks or declines:
                chunks.append(([], declines))
                prior = {}
            chunks[-1][0].append(row)
            prior.update(values)
        for index, (chunk, declines) in enumerate(chunks, 1):
            counters = defaultdict(list)
            times = [row["ts_ms"] for row in chunk if row["ts_ms"] is not None]
            intervals = [(b - a) / 1000 for a, b in zip(times, times[1:])]
            for row in chunk:
                for key, value in _counter_values(row).items():
                    counters[key].append(value)
            epochs.append(dict(boot_id=boot, session=chunk[0]["session"], epoch=index,
                sources=sorted({row["source"] for row in chunk}), snapshots=len(chunk),
                first_receipt_utc=chunk[0]["receipt_utc"], last_receipt_utc=chunk[-1]["receipt_utc"],
                snapshot_period_seconds=HEALTH_PERIOD_SECONDS, reset_or_rollback_counters=declines,
                long_snapshot_intervals=sum(seconds > 1.5 * HEALTH_PERIOD_SECONDS for seconds in intervals),
                max_snapshot_interval_seconds=max(intervals, default=None),
                counters={key: {"first": value[0], "last": value[-1], "samples": len(value),
                                "increase": value[-1] - value[0] if len(value) > 1 else None}
                          for key, value in counters.items()}))
            steps.extend(_clock_steps(chunk, lambda row: row["ts_ms"] / 1000
                                      if row["ts_ms"] is not None else None, "pi_snapshot"))
    return epochs, steps


def _finish_pi(pi):
    snapshots = {}
    for row in pi["snapshots"]:
        key = (row["boot_id"], row["session"] or row["source"], row["segment"],
               row["ts_ms"], row["receipt_epoch"])
        if row["ts_ms"] is None or row["receipt_epoch"] is None:
            key += (row["source"], row["source_row"])
        snapshots.setdefault(key, row)
    pi["snapshots"] = list(snapshots.values())
    pi["snapshot_count"] = len(pi["snapshots"])
    pi["status"] = "available" if pi["snapshot_count"] else "unavailable"
    pi["counter_epochs"], pi["clock_steps"] = _pi_epochs(pi["snapshots"])
    hosts = {}
    for row in pi["host_records"]:
        key = (row["boot_id"], row["record_id"]) if row["record_id"] else (row["source"], row["source_row"])
        hosts.setdefault(key, row)
    pi["host_records"] = list(hosts.values())
    pi["host_event_counts"] = dict(Counter(row["event"] for row in pi["host_records"]))
    boots = defaultdict(list)
    for row in pi["host_records"]:
        if row["event"] == "health":
            boots[row["boot_id"] or row["source"]].append(row)
    for values in boots.values():
        values = [row for row in values if row["monotonic"] is not None]
        values.sort(key=lambda row: row["monotonic"])
        pi["clock_steps"].extend(_clock_steps(values, lambda row: row["monotonic"], "host_health"))


def _load_group(paths, nano, pi, issues, start, end, notices, sources, *, pool_traces):
    manifest = {}
    manifests = [path for path in paths if _kind(path) == "manifest"]
    if manifests:
        text, metadata = _read_source(manifests[0], {}, notices)
        try:
            manifest = _object(_json(text))
        except ValueError:
            notices.append(f"Could not read recording metadata {manifests[0]}.")
            metadata["status"] = "unavailable"
        sources.append(metadata)

    inputs = {}
    for path in paths:
        kind = _kind(path)
        if kind == "manifest":
            continue
        text, metadata = _read_source(path, manifest, notices)
        sources.append(metadata)
        if metadata["status"] != "read":
            continue
        try:
            if kind in {"sts", "raw"}:
                if kind in inputs:
                    metadata["status"] = "alternate_copy"
                    notices.append(f"Using {inputs[kind][1]['path']} for this recording. "
                                   f"A second {kind.upper()} copy is available at {path}.")
                    continue
                reader = _read_sts if kind == "sts" else _read_raw
                inputs[kind] = reader(text, issues), metadata
            elif kind == "pi":
                _read_pi(text, metadata, pi, issues, start, end)
            else:
                _read_host(text, metadata, pi, issues, start, end)
        except (ValueError, csv.Error) as error:
            metadata["status"] = "parse_error"
            notices.append(f"Could not parse {path}: {error}.")

    if "sts" in inputs:
        original, metadata = inputs["sts"]
        if "raw" in inputs:
            raw, raw_metadata = inputs["raw"]
            original, comparison = _pair_status(original, raw, metadata, raw_metadata)
            nano["raw_sts_pairs"].append(comparison)
            if comparison["ordered_timestamp_and_text_equal"] is False:
                notices.append(f"LT records differ between {metadata['path']} and {raw_metadata['path']}. "
                               "The STS rows define the retained trace population.")
            if pool_traces:
                original = _paired_raw_markers(original, raw, comparison)
    elif "raw" in inputs:
        original, metadata = inputs["raw"]
    else:
        return []

    cohorts = _nano_cohorts(original, metadata, manifest, nano, issues, pool_traces=pool_traces)
    for cohort in cohorts:
        cohort["manifest_end_epoch"] = _epoch(manifest.get("last_record_utc"))
        cohort["mtime_epoch"] = metadata["mtime_epoch"]
    if pool_traces and cohorts:
        recording = dict(manifest=manifest, metadata=metadata)
        for cohort in cohorts:
            cohort["recording"] = recording
        if manifests and metadata.get("complete_committed_prefix") is not False:
            _manifest_evidence(cohorts, manifest, str(manifests[0]), notices, issues)
    return cohorts


def _manifest_evidence(cohorts, manifest, source, notices, issues):
    timing = _object(manifest.get("capture_timing"))
    cfg = _object(_object(manifest.get("contract")).get("cfg"))
    build = timing.get("firmware_build")
    stable = len(cohorts) == 1 and cohorts[0]["reason"] in {"source_start", "nano_setup", "nano_boot_sequence"}
    last = cohorts[-1]
    if stable and last["pps_schema"] is None:
        last["pps_schema"] = cfg.get("cps") or timing.get("pps_schema")
    if build is None:
        return
    try:
        if not isinstance(build, str) or not build.startswith("build_id,"):
            raise ValueError("Invalid firmware build in manifest")
        identity = _build(_Wire(0, "STS,PROGRESS_UPDATE," + build, None, None), include_options=True)
    except ValueError:
        issues["invalid_build_identities"] += 1
        return
    if last["identity"] is not None and identity != last["identity"]:
        notices.append(f"Recorded build markers disagree with the manifest at {source}. "
                       "The trace's own build markers determine its identity.")
        last["manifest_build_conflict"] = dict(identity=identity, evidence=dict(source=source))
    if stable and last["identity"] is None and last["identity_basis"] is None:
        # This is a closing snapshot, so it cannot identify a trace before a
        # reset or build transition within the source.
        last.update(identity=identity, identity_basis="recording_manifest",
                    identity_evidence=dict(source=source, receipt_epoch=last["manifest_end_epoch"]))


def _forward_counter(previous, current):
    if previous is None or current is None:
        return False
    return 0 < (current - previous) % U32 < U32 // 2


def _journal_continuity(left, right):
    fields = ("identity", "boot", "generation", "origin")
    if not all(left.get(key) is not None and left[key] == right.get(key) for key in fields):
        return False
    first, last = _nonnegative(left.get("id")), _nonnegative(right.get("id"))
    if first is None or last is None or first >= last:
        return False
    left_seq, right_seq = _object(left.get("previous_seq")), _object(right.get("previous_seq"))
    if not all(_forward_counter(_nonnegative(left_seq.get(key)), _nonnegative(right_seq.get(key)))
               for key in ("CPS", "CSW")):
        return False
    left_counts, right_counts = _object(left.get("counters")), _object(right.get("counters"))
    return all(_nonnegative(left_counts.get(key)) is not None and left_counts[key] == right_counts.get(key)
               for key in ("restarts", "receiver_queue_drops", "swing_missing", "pps_missing"))


def _timer_boundary_indices(rows, direction):
    indices = {}
    for row in rows if direction == "first" else reversed(rows):
        if row["valid"] and row["family"] == "LT" and row["counter_consistent"]:
            indices.setdefault(row["t"], row["s"])
            if len(indices) == 2:
                break
    return indices


def _boundary_evidence(left, right):
    """Verify the receiver-session seam before carrying firmware metadata."""
    if right["reason"] != "source_start" or right["identity_basis"] is not None:
        return None
    before, after = left["recording"], right["recording"]
    if before["metadata"].get("complete_committed_prefix") is False:
        return None
    a, b = before["manifest"], after["manifest"]
    cursor_a, cursor_b = _object(a.get("nano_cursor")), _object(b.get("nano_cursor"))
    journal = bool(cursor_a or cursor_b)
    if journal and not _journal_continuity(cursor_a, cursor_b):
        return None
    if not journal and a.get("closed_reason") != "rotation":
        return None
    if left["nominal_hz"] and right["nominal_hz"] and left["nominal_hz"] != right["nominal_hz"]:
        return None
    if left["pps_schema"] and right["pps_schema"] and left["pps_schema"] != right["pps_schema"]:
        return None
    tail = next((row for row in reversed(left["records"]) if row["valid"]), None)
    head = next((row for row in right["records"] if row["valid"]), None)
    if tail is None or head is None or tail["ts_ms"] is None or head["ts_ms"] is None:
        return None
    seconds = (head["ts_ms"] - tail["ts_ms"]) / 1000
    nano_seconds = (head["m"] - tail["m"]) % U32 / 1000
    if seconds < 0 or abs(seconds - nano_seconds) > 2:
        return None
    if not journal:
        if tail["receipt_epoch"] is None or head["receipt_epoch"] is None:
            return None
        wall_seconds = head["receipt_epoch"] - tail["receipt_epoch"]
        if wall_seconds < 0 or abs(seconds - wall_seconds) > 1:
            return None
        left_seq = _timer_boundary_indices(left["records"], "last")
        right_seq = _timer_boundary_indices(right["records"], "first")
        common = left_seq.keys() & right_seq.keys()
        if not common or seconds > TRACE_COVERAGE_GAP_SECONDS or any(
            (right_seq[timer] - left_seq[timer]) % U32 != 1 for timer in common
        ):
            return None
    return "journal_cursor" if journal else "rotation_and_trace_sequence"


def _carry_identities(cohorts):
    segments = defaultdict(dict)
    for cohort in cohorts:
        segment = _nonnegative(cohort["segment"])
        if cohort["session"] is not None and segment is not None:
            recordings = segments[cohort["session"]].setdefault(segment, defaultdict(list))
            recordings[cohort["source"]].append(cohort)
    for session in segments.values():
        previous = None
        for segment, recordings in sorted(session.items()):
            # Two distinct exports claiming the same segment give us no
            # unique recording boundary from which to propagate identity.
            if len(recordings) != 1:
                previous = None
                continue
            current = next(iter(recordings.values()))
            if previous is not None and previous[0] == segment - 1:
                left, right = previous[1][-1], current[0]
                proof = _boundary_evidence(left, right) if left["identity"] is not None else None
                if proof:
                    evidence = _object(left["identity_evidence"])
                    right.update(identity=left["identity"], identity_basis="verified_recording_boundary",
                                 nominal_hz=right["nominal_hz"] or left["nominal_hz"],
                                 identity_evidence=dict(source=left["source"], cohort=left["id"], proof=proof,
                                                        originating_evidence=evidence.get("originating_evidence",
                                                                                         evidence)))
            previous = segment, current


def _trace_rows(cohort, start, end):
    mode = cohort.get("mode", _object(cohort["identity"]).get("mode", "unknown"))
    origin = None
    for row in cohort["records"]:
        if row["family"] != "LT" or not row["valid"] or not _in_window(row["receipt_epoch"], start, end):
            continue
        receipt_ms = row["ts_ms"]
        if origin is None:
            origin = receipt_ms
        yield {**{name: row[name] for name in ("x", "l", "c", "n", "t", "e", "s", "m", "ts_ms",
                                               "receipt_epoch", "channel", "counter_consistent", "source",
                                               "source_row")},
               "elapsed_min": (receipt_ms - origin) / 60000 if receipt_ms is not None else None,
               "mode": mode, "cohort": cohort["id"]}


def _selection_key(item):
    cohort, coverage, _ = item
    date = coverage["last_receipt_epoch"]
    if date is None:
        date = cohort["manifest_end_epoch"]
    return (date is not None, date if date is not None else cohort["mtime_epoch"], cohort["id"])


def _latest(candidates):
    by_source = {}
    for cohort, info, rows in candidates:
        # Source row order identifies the later cohort even if the wall clock
        # moved backwards. Only compare timestamps between source files.
        by_source[cohort["source"]] = (cohort, info, rows)
    return max(by_source.values(), key=_selection_key, default=None)


def _candidate_cohorts(cohorts, start, end, nano, coverage):
    for cohort in cohorts:
        rows = list(_trace_rows(cohort, start, end))
        mode = _object(cohort["identity"]).get("mode", "unknown")
        receipt_rows = [row for row in rows if row["receipt_epoch"] is not None]
        times = [row["ts_ms"] for row in rows if row["ts_ms"] is not None]
        summaries = [row for row in cohort["records"] if row["family"] == "LTS" and row["valid"]
                     and _in_window(row["receipt_epoch"], start, end)]
        info = {key: cohort[key] for key in ("id", "source", "reason", "session", "segment", "identity",
                                             "nominal_hz", "boot_seq")}
        info.update(mode=mode, records=len(rows), channels=dict(Counter(row["channel"] for row in rows)),
                    summaries=len(summaries),
                    trace_drop_min=min((row["d"] for row in summaries), default=None),
                    trace_drop_max=max((row["d"] for row in summaries), default=None),
                    summary_reported_captures={CHANNELS[edge]: sum(row[f"{prefix}_n"] for row in summaries)
                                               for edge, prefix in PREFIXES.items()} if summaries else {},
                    invalid_field_records=sum(not row["valid"] for row in cohort["records"]),
                    first_ts_ms=times[0] if times else None, last_ts_ms=times[-1] if times else None,
                    first_receipt_epoch=receipt_rows[0]["receipt_epoch"] if receipt_rows else None,
                    last_receipt_epoch=receipt_rows[-1]["receipt_epoch"] if receipt_rows else None,
                    last_source_row=rows[-1]["source_row"] if rows else None,
                    timestamped_records=len(receipt_rows))
        nano["cohorts"].append(info)
        if start is not None or end is not None:
            coverage["excluded_unknown_utc"] += sum(
                row["family"] == "LT" and row["valid"] and row["receipt_epoch"] is None
                for row in cohort["records"])
        yield cohort, info, rows


def _select_cohort(cohorts, start, end, nano, coverage, notices):
    all_rows, candidates = [], []
    for cohort, info, rows in _candidate_cohorts(cohorts, start, end, nano, coverage):
        all_rows.extend(rows)
        if info["mode"] == "every_event" and rows:
            candidates.append((cohort, info, rows))
    # Prefer a comparison with all three channels. A partial all-events cohort
    # can still describe its observed channels when no comparison exists.
    full = [item for item in candidates if len(item[1]["channels"]) == len(CHANNELS)]
    selected = _latest(full or candidates)
    if selected is None:
        notices.append("No trace cohort with an every-event build identity is available in the selection.")
        return None, pd.DataFrame(columns=TRACE_COLUMNS), pd.DataFrame(all_rows, columns=TRACE_COLUMNS)
    cohort, info, rows = selected
    last_epoch, first_epoch = info["last_receipt_epoch"], info["first_receipt_epoch"]
    first_ms, last_ms = info["first_ts_ms"], info["last_ts_ms"]
    span = (last_ms - first_ms) / 60000 if sum(row["ts_ms"] is not None for row in rows) > 1 else None
    coverage.update(status="available" if full else "partial", selected_cohort=cohort["id"],
        trace_records=len(rows), coverage_monotonic_minutes=span, nominal_hz=info["nominal_hz"],
        first_ts_ms=first_ms, last_ts_ms=last_ms, first_receipt_utc=_utc(first_epoch),
        last_receipt_utc=_utc(last_epoch), channels=info["channels"],
        receipt_utc_records=info["timestamped_records"],
        timestamp_basis="receiver_monotonic" if first_ms is not None else "source_order",
        selection_basis=("recorded_receipt_utc" if last_epoch is not None else
                         "manifest_end_utc" if cohort["manifest_end_epoch"] is not None else "file_modified_time"))
    if not full:
        notices.append("The selected every-event cohort has incomplete channel coverage.")
    if _latest(candidates) != selected:
        notices.append("A later every-event cohort has incomplete channel coverage. "
                       "The comparison uses the latest cohort with all three channels.")
    if first_epoch is None:
        notices.append("Host-receipt UTC is unavailable for the selected trace cohort.")
    elif info["timestamped_records"] < len(rows):
        notices.append("Host-receipt UTC covers only some records in the selected trace cohort.")
    if coverage["selection_basis"] == "file_modified_time" and len(candidates) > 1:
        notices.append("The source files lack receipt times for ranking every-event cohorts. "
                       "File modification time and source record order determined the selection.")
    elif any(not _selection_key(candidate)[0] for candidate in candidates) and len(candidates) > 1:
        notices.append("The chronological position of undated source files is uncertain. "
                       "The selection used dated receipt or manifest evidence.")
    clock_steps = _clock_steps(rows, lambda row: row["ts_ms"] / 1000
                               if row["ts_ms"] is not None else None, "nano_status_receipt")
    coverage["receipt_clock_steps"] = clock_steps
    if clock_steps:
        notices.append("Recorded host-receipt UTC stepped within the selected Nano cohort. "
                       "Elapsed coverage uses receiver monotonic time.")
    return cohort, pd.DataFrame(rows, columns=TRACE_COLUMNS), pd.DataFrame(all_rows, columns=TRACE_COLUMNS)


def _identity_key(identity):
    return tuple(sorted(identity.items()))


def _mode_witness(cohort, reconciliation):
    schema = cohort["pps_schema"]
    # Nano firmware emits the extended CPS fields only in every-event mode.
    if schema == "canonical_pps_v1":
        return "extended_pps_schema"
    if schema == "canonical_pps_v2":
        return "reduced_pps_schema"
    every_event, spike_only = False, False
    for row, window in zip(reconciliation["records"], reconciliation["windows"], strict=True):
        captures = sum(row[f"{prefix}_n"] for prefix in PREFIXES.values())
        spikes = sum(row[f"{prefix}_sp"] for prefix in PREFIXES.values())
        if window["status"] == "reconciled" and captures > spikes:
            every_event = True
        if window["status"] == "mismatch" and captures > spikes > 0 and all(
            window["observed_channel_counts"][edge] == row[f"{prefix}_sp"] for edge, prefix in PREFIXES.items()
        ):
            spike_only = True
    if spike_only:
        return "conflicting_summary_counts" if every_event else "spike_count_matches"
    return "reconciled_every_event_summary" if every_event else None


def _pool_identity(cohort, rows, reconciliation, builds, policy):
    identity = cohort["identity"]
    basis = cohort["identity_basis"] or "unknown"
    mode = _object(identity).get("mode", "unknown")
    if identity is not None or basis in {"invalid_build_marker", "conflicting_build_markers"}:
        return mode, identity, basis, cohort["identity_evidence"], None
    witness = _mode_witness(cohort, reconciliation)
    if policy == "verified" or witness in {"reduced_pps_schema", "spike_count_matches", "conflicting_summary_counts"}:
        return mode, None, basis, None, witness
    every = witness in {"extended_pps_schema", "reconciled_every_event_summary"}
    # Without local mode evidence, a recorded spike-only/disabled build could
    # also describe an unidentified cohort. An all-spike sample is insufficient.
    compatible = {key: build for key, build in builds.items() if not every or build["mode"] == "every_event"}
    if len(compatible) == 1:
        observed = next(iter(compatible.values()))
        ordinary = any(row["counter_consistent"] and row["l"] < SPIKE_CYCLES for row in rows)
        if observed["mode"] == "every_event" and observed["identity"]["git"] != "unknown" and (every or ordinary):
            basis = "user_asserted_same_build" if policy == "assert" else "assumed_same_build"
            return "every_event", observed["identity"], basis, observed["evidence"], witness
    if every:
        return "every_event", None, "observed_every_event_mode", None, witness
    return mode, None, basis, None, witness


def _receipt_intervals(rows):
    """Measure observed stretches between nearby receipts within one cohort."""
    spans = []
    mono_seconds = 0
    first = previous = None
    for row in rows:
        epoch, ms = row["receipt_epoch"], row["ts_ms"]
        if epoch is None:
            continue
        if previous is not None:
            wall_seconds = epoch - previous[0]
            elapsed = (ms - previous[1]) / 1000 if ms is not None and previous[1] is not None else None
            if (not 0 <= wall_seconds <= TRACE_COVERAGE_GAP_SECONDS or
                    (elapsed is not None and (elapsed < 0 or abs(wall_seconds - elapsed) > 1))):
                spans.append((first, previous[0]))
                first = None
            elif elapsed is not None:
                mono_seconds += elapsed
        if first is None:
            first = epoch
        previous = epoch, ms
    if previous is not None:
        spans.append((first, previous[0]))
    return spans, mono_seconds


def _union_intervals(intervals):
    union = []
    for first, last in sorted(intervals):
        if union and first <= union[-1][1]:
            union[-1] = union[-1][0], max(union[-1][1], last)
        else:
            union.append((first, last))
    return union


def _receipt_gaps(intervals, start, end):
    previous = start
    for first, last in intervals:
        if previous is not None and previous < first:
            yield dict(start_utc=_utc(previous), end_utc_exclusive=_utc(first), duration_seconds=first - previous)
        previous = last
    if previous is not None and end is not None and previous < end:
        yield dict(start_utc=_utc(previous), end_utc_exclusive=_utc(end), duration_seconds=end - previous)


def _pool_summaries(segments):
    result = _reconcile(None, None, None)
    for cohort, reconciliation in segments:
        for key in ("records", "windows"):
            result[key].extend(dict(row, cohort=cohort["id"], source=cohort["source"])
                               for row in reconciliation[key])
        for key in ("fully_reconciled_summaries", "mismatched_summaries",
                    "partial_start_summaries", "partial_windows", "unsummarized_tail_records",
                    "trace_drop_increase"):
            if reconciliation[key] is not None:
                result[key] = (result[key] or 0) + reconciliation[key]
        for key, select in (("trace_drop_min", min), ("trace_drop_max", max)):
            if reconciliation[key] is not None:
                result[key] = (reconciliation[key] if result[key] is None else
                               select(result[key], reconciliation[key]))
    if result["records"]:
        result["status"] = "available"
    return result


def _select_pooled(cohorts, start, end, nano, coverage, notices, policy):
    _carry_identities(cohorts)
    items = list(_candidate_cohorts(cohorts, start, end, nano, coverage))
    observed = {}
    for marker in nano["identities"]:
        if marker["receipt_epoch"] is not None and _in_window(marker["receipt_epoch"], start, end):
            identity = {key: marker[key] for key in ("git", "dirty", "flags", "mode", "options")}
            evidence = {key: marker[key] for key in ("source", "source_row", "ts_ms", "receipt_epoch")}
            observed[_identity_key(identity)] = dict(identity=identity, mode=identity["mode"], evidence=evidence)
    for cohort, info, rows in items:
        marker = _object(cohort["identity_evidence"]).get("receipt_epoch")
        if rows or info["summaries"] or (marker is not None and _in_window(marker, start, end)):
            identity = cohort["identity"]
            if identity is not None:
                observed[_identity_key(identity)] = dict(identity=identity, mode=identity["mode"],
                                                        evidence=cohort["identity_evidence"])
            conflict = cohort.get("manifest_build_conflict")
            conflicts = list(cohort.get("conflicting_builds", []))
            if conflict is not None:
                conflicts.append(conflict)
            for conflict in conflicts:
                identity = conflict["identity"]
                observed.setdefault(_identity_key(identity), dict(**conflict, mode=identity["mode"]))

    if policy == "assert" and len(observed) > 1:
        raise ValueError("The same-build assertion conflicts with multiple recorded firmware identities in the requested window")

    all_rows, selected, segments, intervals, summaries = [], [], [], [], []
    clocks, bases = [], Counter()
    builds = {key: dict(identity=row["identity"], evidence=row["evidence"], records=0, selected_trace_records=0,
                        cohorts=[], identity_bases=[]) for key, row in observed.items()}
    monotonic_seconds, nominal_hz = 0, set()
    for cohort, info, rows in items:
        if not rows and not info["summaries"]:
            continue
        reconciliation = _reconcile(cohort, start, end)
        mode, identity, basis, provenance, witness = _pool_identity(cohort, rows, reconciliation, observed, policy)
        hz = info["nominal_hz"]
        for row in rows:
            row.update(mode=mode, nominal_hz=hz, identity_basis=basis, session=info["session"], segment=info["segment"])
        all_rows.extend(rows)
        included = len(rows) if mode == "every_event" else 0
        bases[basis] += len(rows)
        spans, mono_seconds = _receipt_intervals(rows)
        span_union = _union_intervals(spans)
        info.update(mode=mode, identity=identity, identity_basis=basis, identity_evidence=provenance,
                    mode_evidence=witness, selected_trace_records=included,
                    observed_receipt_minutes=sum(hi - lo for lo, hi in span_union) / 60 if spans else None,
                    first_receipt_utc=_utc(span_union[0][0]) if spans else None,
                    last_receipt_utc=_utc(span_union[-1][1]) if spans else None)
        if "conflicting_builds" in cohort:
            info["conflicting_builds"] = cohort["conflicting_builds"]
        segments.append(info)
        if identity is not None:
            build = builds[_identity_key(identity)]
            build["records"] += len(rows)
            build["selected_trace_records"] += included
            build["cohorts"].append(cohort["id"])
            if basis not in build["identity_bases"]:
                build["identity_bases"].append(basis)
        if mode == "every_event":
            summaries.append((cohort, reconciliation))
        if included:
            selected.extend(rows)
            intervals.extend(spans)
            nominal_hz.add(hz)
            monotonic_seconds += mono_seconds
            clocks.extend(_clock_steps(rows, lambda row: row["ts_ms"] / 1000 if row["ts_ms"] is not None
                                       else None, "nano_status_receipt"))

    contributing = [segment["id"] for segment in segments if segment["selected_trace_records"]]
    assumed = bases["assumed_same_build"] + bases["user_asserted_same_build"]
    channels = dict(Counter(row["channel"] for row in selected))
    observed_intervals = _union_intervals(intervals)
    receipt_utc_records = sum(segment["timestamped_records"] for segment in segments
                              if segment["selected_trace_records"])
    coverage.update(pooled=True, build_identity_policy=policy, contributing_cohorts=contributing,
                    candidate_trace_records=len(all_rows), assumed_trace_records=assumed,
                    excluded_trace_records=len(all_rows) - len(selected), segments=segments,
                    trace_records=len(selected), channels=channels, builds=list(builds.values()),
                    identity_basis_counts=dict(bases), distinct_recorded_identities=len(observed),
                    coverage_gap_threshold_seconds=TRACE_COVERAGE_GAP_SECONDS,
                    observed_receipt_minutes=sum(hi - lo for lo, hi in observed_intervals) / 60,
                    receipt_gaps=list(_receipt_gaps(observed_intervals, start, end)) if start is not None else [],
                    first_receipt_utc=_utc(observed_intervals[0][0]) if observed_intervals else None,
                    last_receipt_utc=_utc(observed_intervals[-1][1]) if observed_intervals else None,
                    receipt_utc_records=receipt_utc_records, receipt_clock_steps=clocks)
    if selected:
        coverage.update(status="available" if len(channels) == len(CHANNELS) else "partial",
                        coverage_monotonic_minutes=monotonic_seconds / 60
                        if any(row["ts_ms"] is not None for row in selected) else None,
                        nominal_hz=next(iter(nominal_hz)) if len(nominal_hz) == 1 else None,
                        timestamp_basis="receipt_utc" if receipt_utc_records else "source_order",
                        selection_basis="pooled_receipt_window")
    else:
        notices.append("Every-event traces are unavailable in the selected receipt window.")
    if assumed:
        qualifier = "user-asserted" if policy == "assert" else "assumed"
        notices.append(f"Build identity for {assumed:,} eligible trace records uses a {qualifier} common firmware build.")
    if len(observed) > 1:
        notices.append(f"The selected receipt window contains {len(observed)} distinct recorded firmware identities.")
    return (pd.DataFrame(selected, columns=POOLED_TRACE_COLUMNS),
            pd.DataFrame(all_rows, columns=POOLED_TRACE_COLUMNS), _pool_summaries(summaries))


def load_evidence(sources=(), *, start_utc=None, end_utc=None, pool_traces=False, build_identity="assume"):
    """Load local diagnostic inputs, applying optional half-open receipt-UTC bounds.

    The selected all-event cohort is recording-local. Spike-only and unknown
    samples are retained in all_traces and cohort metadata, outside statistics.
    Pooled selection keeps eligible every-event traces from all original
    cohorts. Identity can be recorded, verified across a recording boundary,
    or inferred under the requested build-identity policy.
    """
    start, end = _epoch(start_utc), _epoch(end_utc)
    if (start_utc is not None and start is None) or (end_utc is not None and end is None):
        raise ValueError("Diagnostic UTC bounds require timezone-aware timestamps")
    if start is not None and end is not None and start >= end:
        raise ValueError("Diagnostic end UTC must be later than start UTC")
    if build_identity not in {"assume", "verified", "assert"}:
        raise ValueError("Build identity policy must be assume, verified or assert")

    sources_metadata, notices, cohorts = [], [], []
    issues = Counter()
    nano = dict(identities=[], cohorts=[], raw_sts_pairs=[], reset_markers=[])
    pi = dict(snapshots=[], events=[], host_records=[])
    coverage = dict(status="unavailable", selected_cohort=None, trace_records=0, coverage_monotonic_minutes=None,
                    timestamp_basis=None, selection_basis=None, first_ts_ms=None, last_ts_ms=None,
                    first_receipt_utc=None, last_receipt_utc=None, nominal_hz=None, channels={},
                    request_start_utc=_utc(start), request_end_utc=_utc(end), excluded_unknown_utc=0, receipt_utc_records=0,
                    receipt_clock_steps=[])
    groups = defaultdict(list)
    for path in _source_files(sources, notices):
        groups[path.parent].append(path)
    for paths in groups.values():
        cohorts.extend(_load_group(paths, nano, pi, issues, start, end, notices, sources_metadata,
                                   pool_traces=pool_traces))
    if pool_traces:
        traces, all_traces, summaries = _select_pooled(cohorts, start, end, nano, coverage, notices, build_identity)
        continuity = [dict(row, cohort=cohort) for cohort, group in traces.groupby("cohort", sort=False)
                      for row in _continuity(group, "every_event")]
    else:
        selected, traces, all_traces = _select_cohort(cohorts, start, end, nano, coverage, notices)
        summaries = _reconcile(selected, start, end)
        continuity = _continuity(traces, "every_event")
    _finish_pi(pi)
    candidate_counts = Counter(all_traces["source"])
    selected_counts = Counter(traces["source"])
    snapshots_by_source = Counter(row["source"] for row in pi["snapshots"])
    host_by_source = Counter(row["source"] for row in pi["host_records"])
    for metadata in sources_metadata:
        path = metadata["path"]
        metadata.update(candidate_trace_records=candidate_counts[path], selected_trace_records=selected_counts[path],
                        health_snapshots=snapshots_by_source[path], host_records=host_by_source[path])
    if pi["status"] == "unavailable":
        notices.append("Recorded Pi health snapshots are unavailable in the selection.")
    if not pi["host_records"]:
        notices.append("Recorded host-condition evidence is unavailable in the selection.")
    if coverage["excluded_unknown_utc"]:
        notices.append(f"Excluded {coverage['excluded_unknown_utc']:,} valid trace rows with unknown receipt UTC "
                       "from the requested UTC window.")
    if issues["invalid_field_records"]:
        notices.append(f"Excluded {issues['invalid_field_records']:,} malformed or out-of-range LT/LTS records.")
    for key in ("malformed_status_rows", "malformed_raw_rows", "invalid_build_identities", "conflicting_build_markers",
                "malformed_pi_rows", "malformed_host_rows"):
        if issues[key]:
            notices.append(f"Observed {issues[key]:,} {key.replace('_', ' ')}.")
    nano.update(issues)
    for key in ("invalid_field_records", "malformed_status_rows", "raw_fragments"):
        nano.setdefault(key, 0)
    nano["inconsistent_counter_records"] = (
        int((~traces["counter_consistent"]).sum()) if not traces.empty else None)
    if nano["inconsistent_counter_records"]:
        notices.append("Some selected LT records have inconsistent serialized cap16, CNT and latency16 fields.")
    statistics = _statistics(traces, coverage["nominal_hz"])
    return dict(traces=traces, all_traces=all_traces, summaries=summaries, statistics=statistics,
                continuity=continuity, nano=nano, pi=pi, sources=sources_metadata,
                coverage=coverage, notices=notices)
