#!/usr/bin/env python3
"""Capture Nano Every serial bytes and analysis-ready CSVs. See tools/README.md."""
from __future__ import annotations

import argparse
from collections import deque
import csv
from datetime import datetime, timedelta, timezone
import json
from contextlib import ExitStack
from pathlib import Path
import re
import sys
import time
import uuid

PROTOCOL_VERSION = "3"
CANONICAL_SWING_SCHEMA_ID = "canonical_swing_v2"
CANONICAL_PPS_SCHEMA_ID = "canonical_pps_v1"
CSW_FIELDS = "seq,edge0_tcb0,edge1_tcb0,edge2_tcb0,edge3_tcb0,edge4_tcb0,drop_ir,drop_pps,drop_swing".split(",")
CPS_FIELDS = "seq,edge_tcb0,gps_status,holdover_age_ms,cap16,latency16,now32,drop_pps".split(",")
CPS_V2_FIELDS = "seq,edge_tcb0,gps_status,holdover_age_ms,drop_pps".split(",")
PPS_SCHEMAS = {CANONICAL_PPS_SCHEMA_ID: CPS_FIELDS, "canonical_pps_v2": CPS_V2_FIELDS}
# Recording headers match the Pi; wire schemas above describe Nano fields only.
MEASUREMENT_SCHEMA = "pendulum-measurement-csv.v1"
RECEIPT_FIELDS = ["receipt_utc", "receipt_mono_ms"]
ENV_FIELDS = ["temperature_C", "humidity_pct", "pressure_hPa"]
PCSW_FIELDS = RECEIPT_FIELDS + ["seq", *(f"edge{i}_tick" for i in range(5)),
                                 "drop_ir", "drop_swing"] + ENV_FIELDS
PCPS_FIELDS = RECEIPT_FIELDS + ["seq", "edge_tick", "pps_state_before", *CPS_FIELDS[3:]] + ENV_FIELDS + ["pps_utc", "pps_utc_source"]
PPS_UTC_QUEUE_SIZE = 16
PPS_UTC_WAIT_S = 2.0
PPS_UTC_EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
SCHEMAS = {"CSW": (CANONICAL_SWING_SCHEMA_ID, CSW_FIELDS),
           "CPS": (CANONICAL_PPS_SCHEMA_ID, CPS_FIELDS)}
REQUIRED_CFG = {"pv": PROTOCOL_VERSION, "cst": "CSW", "css": CANONICAL_SWING_SCHEMA_ID,
                "cpt": "CPS", "cps": CANONICAL_PPS_SCHEMA_ID}
HEADERS = {"PCSW.CSV": PCSW_FIELDS, "PCPS.CSV": PCPS_FIELDS,
           "STS.CSV": ["line_number", "status_code", "family", "payload", "raw"],
           "CFG.CSV": ["line_number", "key", "value"],
           "HDR.CSV": ["line_number", "tag", "schema_id", "fields", "raw"]}
OUTPUT_NAMES = (*HEADERS, "wire_raw.log", "manifest.json")
MAX_LINE_BYTES = 4096


class CaptureError(ValueError):
    """A recording cannot safely continue."""


class Malformed(ValueError):
    """A line must be retained as raw input but excluded from structured output."""


def check_destination(out_dir):
    out_dir = Path(out_dir)
    existing = [name for name in OUTPUT_NAMES if (out_dir / name).exists() or (out_dir / name).is_symlink()]
    if existing:
        raise CaptureError("Output files already exist; choose another directory: " + ", ".join(existing))


class Capture:
    def __init__(self, out_dir: Path, clock=time.monotonic):
        self.out_dir = Path(out_dir)
        self.cfg = None
        self.origin = time.monotonic()
        self.session = uuid.uuid4().hex
        self.firmware_build = None
        self.settings_report = None
        self.reference_status = None
        self.configured = False
        self.schemas = {}
        self.counts = {tag: 0 for tag in ("CSW", "CPS", "STS", "CFG", "SCH")}
        self.malformed = self.before_ready = self.lines = 0
        self.pending = bytearray()
        self.discarding = False
        self.stack = ExitStack()
        self.files = []
        self.writers = {}
        self.clock = clock
        self.pps_utc_rows = deque()
        self.last_pps_seq = None

    @property
    def ready(self):
        return self.configured and self.schemas.keys() == SCHEMAS.keys()

    @property
    def pps_schema(self):
        return (self.cfg or {}).get("cps") or self.schemas.get("CPS")

    def __enter__(self):
        check_destination(self.out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        try:
            # Exclusive creation also protects against another process starting a capture.
            self.raw = self.stack.enter_context((self.out_dir / "wire_raw.log").open("xb"))
            self.files.append(self.raw)
            for name, header in HEADERS.items():
                fp = self.stack.enter_context((self.out_dir / name).open("x", newline="", encoding="utf-8"))
                self.files.append(fp)
                self.writers[name] = csv.writer(fp, lineterminator="\n")
                self.writers[name].writerow(header)
            self.manifest = self.stack.enter_context((self.out_dir / "manifest.json").open("x", encoding="utf-8"))
            self._manifest()
            self.flush()
        except BaseException:
            self.stack.close()
            raise
        return self

    def __exit__(self, *_):
        try:
            self.finish()
            self._manifest()
        finally:
            self.stack.close()

    def _manifest(self):
        self.manifest.seek(0)
        json.dump({
            "measurement_schema": MEASUREMENT_SCHEMA,
            "session": self.session,
            "columns": HEADERS,
            "capture_timing": {
                "counter_bits": 32,
                "nominal_hz": int(self.cfg["nhz"]) if self.cfg else None,
                "pps_schema": self.cfg["cps"] if self.cfg else None,
                "firmware_build": self.firmware_build,
                "last_settings_report": self.settings_report,
                "last_reference_report": self.reference_status,
            },
        }, self.manifest, indent=2)
        self.manifest.truncate()
        self.manifest.flush()

    def flush(self):
        self._flush_pps_utc(self.clock())
        for fp in self.files:
            fp.flush()

    def finish(self):
        if self.pending and not self.discarding:
            self.lines += 1
            self.malformed += 1
        self.pending.clear()
        self._flush_pps_utc(float('inf'))
        self.flush()

    def feed(self, data: bytes):
        received = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        receipt = [received, int(1000 * (time.monotonic() - self.origin))]
        # Retain the exact bytes, including invalid UTF-8 and partial/rejected lines.
        self.raw.write(data)
        self.raw.flush()
        self.pending.extend(data)
        while b"\n" in self.pending:
            line, _, tail = self.pending.partition(b"\n")
            self.pending = bytearray(tail)
            if self.discarding:
                self.discarding = False
                continue
            self.lines += 1
            if len(line) > MAX_LINE_BYTES:
                self.malformed += 1
                self._reset_metadata()
                continue
            try:
                self._line(bytes(line).removesuffix(b"\r"), receipt)
            except Malformed:
                self.malformed += 1
        if len(self.pending) > MAX_LINE_BYTES:
            if not self.discarding:
                self.lines += 1
                self.malformed += 1
                self._reset_metadata()
            self.pending.clear()
            self.discarding = True
        self.flush()

    def _flush_pps_utc(self, now):
        while self.pps_utc_rows:
            arrived, _, _, _, utc = self.pps_utc_rows[0]
            if utc is None and now - arrived < PPS_UTC_WAIT_S:
                break
            self._write_pending_pps()

    def _write_pending_pps(self):
        _, _, _, row, utc = self.pps_utc_rows.popleft()
        self.writers["PCPS.CSV"].writerow(row + ([utc, "nmea_rmc"] if utc else ["", ""]))

    def _pps_utc(self, values):
        if len(values) != 6 or values[2] != "1" or any(
            not re.fullmatch(r"[0-9]{1,10}", value) for value in values[3:]
        ):
            raise Malformed("Invalid PPS_UTC v1 record")
        seq, tick, second = map(int, values[3:])
        if seq >= 2**32 or tick >= 2**32 or second >= 3155760000:
            raise Malformed("PPS_UTC value outside v1 range")
        if not self.ready or self.cfg.get("pps_utc") != "rmc_v1":
            return
        now = self.clock()
        self._flush_pps_utc(now)
        matches = [i for i, (_, row_seq, row_tick, _, _) in enumerate(self.pps_utc_rows)
                   if (row_seq, row_tick) == (seq, tick)]
        if len(matches) == 1:
            i = matches[0]
            arrived, _, _, row, previous = self.pps_utc_rows[i]
            utc = (PPS_UTC_EPOCH + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.pps_utc_rows[i] = (arrived, seq, tick, row, utc if previous in (None, utc) else "")
        self._flush_pps_utc(now)

    def _reset_metadata(self):
        self._flush_pps_utc(float('inf'))
        self.last_pps_seq = None
        self.configured = False
        self.schemas.clear()

    def _line(self, data, receipt):
        tag_hint = data.split(b",", 1)[0]
        try:
            raw = data.decode("utf-8")
            if not raw:
                return
            cols = next(csv.reader([raw], strict=True))
            tag, values = cols[0], cols[1:]
            if tag == "CFG":
                self._cfg(values)
            elif tag == "SCH":
                self._schema(values, raw)
            elif tag in SCHEMAS:
                self._sample(tag, values, receipt)
                return
            elif tag == "STS":
                if not values or values[0] not in {"OK", "UNKNOWN_COMMAND", "INVALID_PARAM", "INVALID_VALUE", "INTERNAL_ERROR", "PROGRESS_UPDATE"}:
                    raise Malformed("Invalid status")
                if values[:2] == ["PROGRESS_UPDATE", "build_id"]:
                    self.firmware_build = ",".join(values[1:])
                    self._manifest()
                if values[:2] == ["PROGRESS_UPDATE", "settings"]:
                    self.settings_report = {"receipt_mono_ms": receipt[1], "status": ",".join(values[1:])}
                    self._manifest()
                if values[:2] == ["PROGRESS_UPDATE", "ref"]:
                    self.reference_status = {"receipt_mono_ms": receipt[1], "status": ",".join(values[1:])}
                    self._manifest()
                self.writers["STS.CSV"].writerow([self.lines, values[0], values[1] if len(values) > 1 else "", ",".join(values[2:]), raw])
                if values[:2] == ["PROGRESS_UPDATE", "PPS_UTC"]:
                    self._pps_utc(values)
            else:
                raise Malformed("Unknown record tag")
            self.counts[tag] += 1
        except (UnicodeError, csv.Error, StopIteration, IndexError, Malformed) as exc:
            if tag_hint in (b"CFG", b"SCH"):
                self._reset_metadata()
            raise Malformed(str(exc)) from exc

    def _cfg(self, values):
        cfg = {}
        for token in values:
            key, sep, value = token.partition("=")
            if not sep or not key or key in cfg or not value:
                raise Malformed("Malformed CFG token")
            cfg[key] = value
        if not (REQUIRED_CFG.keys() | {"nhz", "fw"}) <= cfg.keys():
            raise Malformed("Incomplete CFG")
        if not re.fullmatch(r"[0-9]+", cfg["nhz"]) or not 0 < int(cfg["nhz"]) < 2**32:
            raise Malformed("Invalid nominal frequency")
        if (cfg["cps"] not in PPS_SCHEMAS or
                any(cfg[k] != v for k, v in REQUIRED_CFG.items() if k != "cps")):
            raise CaptureError(f"Unsupported CFG contract at line {self.lines}")
        if self.cfg is not None and any(cfg.get(k) != self.cfg.get(k) for k in (
                *REQUIRED_CFG, "nhz", "fw", "pps_utc", "pps_utc_min_ms", "pps_utc_max_ms")):
            raise CaptureError(f"CFG contract changed at line {self.lines}; start a new recording")
        if self.pps_schema and self.pps_schema != cfg["cps"]:
            raise CaptureError(f"CFG and SCH disagree on PPS schema at line {self.lines}")
        self.cfg = cfg
        self._manifest()
        self.configured = True
        for key, value in cfg.items():
            self.writers["CFG.CSV"].writerow([self.lines, key, value])

    def _schema(self, values, raw):
        if len(values) < 3:
            raise Malformed("Incomplete SCH")
        tag, schema_id, fields = values[0], values[1], values[2:]
        if tag == "CPS":
            if fields != PPS_SCHEMAS.get(schema_id) or (self.pps_schema and self.pps_schema != schema_id):
                raise CaptureError(f"Unsupported or changed SCH contract at line {self.lines}")
        elif (schema_id, fields) != SCHEMAS.get(tag):
            raise CaptureError(f"Unsupported or changed SCH contract at line {self.lines}")
        self.schemas[tag] = schema_id
        self.writers["HDR.CSV"].writerow([self.lines, tag, schema_id, ",".join(fields), raw])

    def _sample(self, tag, values, receipt):
        fields = SCHEMAS[tag][1]
        if tag == "CPS":
            if self.pps_schema:
                fields = PPS_SCHEMAS[self.pps_schema]
            else:
                fields = next((schema for schema in PPS_SCHEMAS.values() if len(schema) == len(values)), ())
        if not fields or len(values) != len(fields):
            raise Malformed("Incorrect field count")
        for field, value in zip(fields, values):
            limit = 4 if field == "gps_status" else 2**16 if field in {"cap16", "latency16"} else 2**32
            if not re.fullmatch(r"[0-9]+", value) or len(value) > 10 or int(value) >= limit:
                raise Malformed("Invalid unsigned field")
        if not self.ready:
            self.before_ready += 1
            return
        # Unavailable receiver measurements are empty cells, never invented zeros.
        if tag == "CPS":
            wire = dict(zip(fields, values))
            measured = [wire.get(field, "") for field in CPS_FIELDS]
        else:
            measured = [value for field, value in zip(fields, values) if field != "drop_pps"]
        row = receipt + measured + [""] * len(ENV_FIELDS)
        if tag == "CPS" and self.cfg.get("pps_utc") == "rmc_v1":
            seq = int(values[0])
            if self.last_pps_seq is not None and (seq - self.last_pps_seq) % 2**32 >= 2**31:
                self._flush_pps_utc(float('inf'))
            self.last_pps_seq = seq
            now = self.clock()
            self._flush_pps_utc(now)
            if len(self.pps_utc_rows) >= PPS_UTC_QUEUE_SIZE:
                self._write_pending_pps()
            self.pps_utc_rows.append((now, seq, int(values[1]), row, None))
        elif tag == "CPS":
            self.writers["PCPS.CSV"].writerow(row + ["", ""])
        else:
            self.writers["PCSW.CSV"].writerow(row)
        self.counts[tag] += 1


def port_listing(ports):
    return "\n".join(f"  {p.device}: {p.description or 'Unknown device'} ({getattr(p, 'hwid', '')})" for p in ports) or "  No serial ports found."


def select_port(ports, requested=None):
    if requested:
        return requested
    candidates = []
    for port in ports:
        description = " ".join(str(getattr(port, field, "") or "") for field in ("description", "product"))
        if re.search(r"nano[\s_-]+every\b", description, re.IGNORECASE):
            candidates.append(port.device)
    if len(candidates) == 1:
        return candidates[0]
    raise CaptureError("Could not identify exactly one Nano Every. Specify --port from:\n" + port_listing(ports))


def run_capture(ser, capture, passive=False, clock=time.monotonic, report=print):
    deadline_start = clock()
    requests = 0
    announced = False
    while True:
        now = clock()
        if not capture.ready:
            if announced:
                report("Metadata invalidated; waiting for a valid capture contract.")
                announced = False
                deadline_start, requests = now, 0
            if not passive:
                if now - deadline_start >= 10:
                    raise CaptureError("No valid CFG and CSW/CPS schemas within 10 seconds; check port, baud and firmware. Raw input was retained.")
                if requests < 3 and now - deadline_start >= requests * 3:
                    command = b"emit meta\n"
                    if ser.write(command) != len(command):
                        raise CaptureError("Incomplete metadata request write")
                    requests += 1
        elif not announced:
            report("Capture ready; writing CSW/CPS records. Ctrl+C to stop.")
            announced = True
        data = ser.read(4096)
        if data:
            capture.feed(data)
        else:
            capture.flush()


def positive_int(value):
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def open_serial(serial_module, port, baud):
    """Request inactive control lines before opening; the OS may still glitch them.

    Keep the returned handle open across recording sessions to preserve the
    hardware connection. In particular, this cannot promise a reset-free fresh
    open through the Nano Every USB bridge on macOS.
    """
    ser = serial_module.Serial(port=None, baudrate=baud, timeout=0.2, write_timeout=1,
                               xonxoff=False, rtscts=False, dsrdtr=False)
    ser.dtr = False
    ser.rts = False
    ser.port = port
    try:
        ser.open()
    except BaseException:
        ser.close()
        raise
    return ser


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Output directory (required for capture; target files must not exist)")
    parser.add_argument("--port", help="Serial device; otherwise identify one Nano Every from port descriptions")
    parser.add_argument("--baud", type=positive_int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--passive", action="store_true", help="Send no commands; wait indefinitely for metadata")
    parser.add_argument("--list-ports", action="store_true", help="List serial devices and exit")
    args = parser.parse_args(argv)
    if not args.list_ports and args.out is None:
        parser.error("--out is required for capture")
    capture = None
    try:
        import serial
        from serial.tools import list_ports
        ports = list(list_ports.comports())
        if args.list_ports:
            print(port_listing(ports))
            return 0
        port = select_port(ports, args.port)
        check_destination(args.out)
        print(f"Opening {port} at {args.baud} baud; output: {args.out.resolve()}", flush=True)
        with open_serial(serial, port, args.baud) as ser:
            with Capture(args.out) as capture:
                print("Waiting for metadata (passive)." if args.passive else "Requesting metadata (emit meta).", flush=True)
                run_capture(ser, capture, args.passive, report=lambda text: print(text, flush=True))
    except ImportError:
        print("Install the serial dependency: python -m pip install pyserial", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCapture stopped.")
    except (OSError, CaptureError, serial.SerialException) as exc:
        print(f"Capture failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if capture is not None:
            print(f"Captured: {capture.counts['CSW']} period records, {capture.counts['CPS']} PPS; "
                  f"{capture.malformed} malformed, {capture.before_ready} before metadata; {capture.lines} received lines.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
