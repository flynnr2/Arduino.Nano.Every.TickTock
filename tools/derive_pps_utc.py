#!/usr/bin/env python3
"""Write a separate PCPS CSV with the Nano's delayed PPS-count UTC labels."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
import json
from os import fstat
from pathlib import Path


UINT32 = 2**32
UTC_EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
ESTIMATE_V1 = [b"STS", b"PROGRESS_UPDATE", b"PPS_UTC_EST", b"1"]
BOOT = b"STS,PROGRESS_UPDATE,Begin setup() ..."
BOOT_SEQUENCE = b"STS,PROGRESS_UPDATE,rstfr,boot_seq="
UTC_FIELDS = ("pps_utc", "pps_utc_source")


def _complete_lines(path, limits):
    with path.open("rb") as stream:
        size = fstat(stream.fileno()).st_size
        remaining = limits.get(path.name, size)
        if type(remaining) is not int or not 0 <= remaining <= size:
            raise ValueError(f"Invalid committed byte count for {path.name}")
        while remaining:
            line = stream.readline(remaining)
            if not line.endswith(b"\n"):
                break
            remaining -= len(line)
            yield line


def _wire_lines(source, limits):
    bench = source / "wire_raw.log"
    if bench.is_file():
        yield from _complete_lines(bench, limits)
        return
    for line in _complete_lines(source / "RAW.jsonl", limits):
        row = json.loads(line)
        if row.get("fragment") is False:
            yield bytes.fromhex(row["raw_hex"])


def _uints(values):
    if all(value.isdigit() and len(value) <= 10 for value in values):
        numbers = tuple(map(int, values))
        if all(number < UINT32 for number in numbers):
            return numbers
    return None


def _estimates(lines):
    capture_epochs = {}
    estimates = {}
    epoch = 0
    boot_sequence = None
    last_seq = None
    for line in lines:
        wire = line.rstrip(b"\r\n")
        if wire == BOOT:
            epoch += 1
            last_seq = None
        elif wire.startswith(BOOT_SEQUENCE):
            # Startup metadata can be replayed during the same boot.
            sequence = _uints((wire[len(BOOT_SEQUENCE):].split(b",", 1)[0],))
            if sequence is not None:
                if boot_sequence is not None and sequence != boot_sequence:
                    epoch += 1
                    last_seq = None
                boot_sequence = sequence
        fields = wire.split(b",")
        if fields[0] == b"CPS" and len(fields) in (6, 9):
            capture = _uints(fields[1:])
            if (capture is None or capture[2] > 3 or
                    (len(capture) == 8 and max(capture[4:6]) >= 2**16)):
                continue
            seq, tick = capture[:2]
            if last_seq is not None and (seq - last_seq) % UINT32 >= UINT32 // 2:
                epoch += 1
            last_seq = seq
            key = (seq, tick)
            capture_epochs[key] = None if key in capture_epochs else epoch
        if fields[:4] == ESTIMATE_V1 and len(fields) == 7:
            label = _uints(fields[4:])
            if label is None:
                continue
            seq, tick, second = label
            key = (seq, tick)
            if second < 3155760000 and capture_epochs.get(key) == epoch:
                estimates[key] = second if estimates.get(key, second) == second else None
    return {key: (UTC_EPOCH + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")
            for key, second in estimates.items() if second is not None and capture_epochs[key] is not None}


def derive(source, output):
    """Copy retained PCPS fields to a new file and fill unambiguous empty UTC cells."""
    source, output = Path(source), Path(output)
    manifest = source / "manifest.json"
    limits = json.loads(manifest.read_bytes()).get("committed_bytes", {}) if manifest.is_file() else {}
    if not isinstance(limits, dict):
        raise ValueError("Invalid committed byte counts in manifest.json")
    estimates = _estimates(_wire_lines(source, limits))
    lines = _complete_lines(source / "PCPS.CSV", limits)
    reader = csv.reader((line.decode("utf-8-sig") for line in lines), strict=True)
    header = next(reader, [])
    tick_columns = {"edge_tick", "edge_tcb0"}.intersection(header)
    if len(header) != len(set(header)) or "seq" not in header or len(tick_columns) != 1:
        raise ValueError("PCPS.CSV requires distinct fields including seq and a capture tick")
    seq_field, tick_field = header.index("seq"), header.index(tick_columns.pop())
    rows = list(reader)
    if any(len(row) != len(header) for row in rows):
        raise ValueError("PCPS.CSV contains a row with the wrong field count")
    added = [field for field in UTC_FIELDS if field not in header]
    header.extend(added)
    utc_field, source_field = (header.index(field) for field in UTC_FIELDS)
    ids = [_uints((row[seq_field].encode("ascii"), row[tick_field].encode("ascii"))) for row in rows]
    key_counts = Counter(ids)
    count = 0
    for key, row in zip(ids, rows):
        row.extend([""] * len(added))
        if key in estimates and key_counts[key] == 1 and not (row[utc_field] or row[source_field]):
            row[utc_field], row[source_field] = estimates[key], "pps_count"
            count += 1
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, help="Finished Nano bench capture or Pi segment directory")
    parser.add_argument("--out", required=True, type=Path, help="New derived PCPS CSV path")
    args = parser.parse_args()
    try:
        count = derive(args.recording, args.out)
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"{error}\n")
    print(f"Added {count} PPS-count UTC labels to {args.out}")


if __name__ == "__main__":
    main()
