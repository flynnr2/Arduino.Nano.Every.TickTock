"""Serve on-demand recording selections on this computer."""
import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit
import urllib.request
import webbrowser

import numpy as np

from .inputs import load_run, sha256
from .selection import SelectionContext
from .time_windows import clip_parts, resolve_window


PATCH_FIELDS = [
    "tick_residual_us", "tock_residual_us", "tick_threshold_us", "tock_threshold_us",
    "full_residual_us", "full_screen_residual_us", "full_threshold_us",
    "screening_available", "full_screening_available", "in_reference",
    "after_reference", "follow_through_us",
    *[f"edge{edge}_tcb0" for edge in range(5)],
    "valid", "raw_valid", "period_error_us", "full_period_ms", "full_raw_ms", "elapsed_s",
    "acquisition_pair_valid", "acquisition_tick_half_ms", "acquisition_tock_half_ms", "acquisition_full_ms",
    *[side + suffix for side in ("tick", "tock") for suffix in ("_half_error_us", "_half_raw_ms", "_speed_mm_s", "_amplitude_deg")],
    *[timing + "_" + component + suffix for timing in ("midpoint", "exit")
      for component in ("full", "tick_half", "tock_half") for suffix in ("_ms", "_raw_ms")],
]
BOOLEAN_FIELDS = {"valid", "raw_valid", "acquisition_pair_valid", "screening_available", "full_screening_available", "in_reference", "after_reference"}


def read_assignment(path):
    return json.loads(Path(path).read_text().partition("=")[2].removesuffix(";\n"))


def rebase_html(value, prefix):
    return re.sub(r'\b(href|src)="(?![/#]|[a-z]+:)([^"]+)"',
                  lambda m: m[1] + '="' + prefix + m[2] + '"', value)


def calculation_revision():
    package = Path(__file__).resolve().parents[1]
    return {p.relative_to(package).as_posix(): sha256(p)
            for p in sorted(package.rglob("*"))
            if p.is_file() and p.suffix in {".py", ".yaml", ".js", ".html", ".css", ".svg"}
            and not p.name.startswith("test_") and "tests" not in p.relative_to(package).parts}


def checked_output(run, out):
    """Only the dedicated presentation directory may be written inside a run."""
    run, out = Path(run).resolve(), Path(out).resolve()
    if run.is_relative_to(out) or (out.is_relative_to(run)
            and not out.is_relative_to(run / "analysis_report" / ".calculator")):
        raise ValueError("Calculator output must be RUN/analysis_report/.calculator or outside the source run")
    return out


def sources_current(run, fingerprint):
    for name, expected in fingerprint["context"].items():
        if sha256(run / name) != expected:
            return False
    for ident, checked in fingerprint["source"].items():
        files = {
            "intervals": run / "swing_analysis" / ident / "csv/swing_intervals.csv.gz",
            "receipt": run / "parts" / ident / "swing_input/PCSW_provenance.csv",
            "acquisition_intervals": run / "swing_analysis" / ident / "csv/swing_source_intervals.csv.gz",
        }
        for name, path in files.items():
            if name in checked and sha256(path) != checked[name]["sha256"]:
                return False
    return True


class ReviewCalculator:
    def __init__(self, run, base, out):
        self.run, self.base, self.out = map(lambda p: Path(p).resolve(), (run, base, out))
        checked_output(self.run, self.out)
        if self.run.is_relative_to(self.out) or self.out == self.base:
            raise ValueError("The live review needs its own output folder.")
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "cache").mkdir(exist_ok=True)
        loaded = load_run(self.run)
        manifest = json.loads((self.base / "build.json").read_text())
        if manifest["source"] != self.run.name:
            raise ValueError("The shared individual period export belongs to another source run.")
        if manifest["source_hashes"] != {p["id"]: p["checked"]["intervals"]["sha256"] for p in loaded[2]}:
            raise ValueError("The shared period export is from another revision of the source data.")
        acquisition_hashes = {p["id"]: p["checked"]["acquisition_intervals"]["sha256"]
                              for p in loaded[2] if "acquisition_intervals" in p["checked"]}
        if manifest["acquisition_hashes"] != acquisition_hashes:
            raise ValueError("The shared acquisition halves are from another source revision.")
        self.context = SelectionContext(self.run, self.base, loaded=loaded)
        self.reference_label = self.context.reference_label
        self.revision = calculation_revision()
        source_files = [
            self.run / "selection-audit.json", self.run / "swing_analysis/summary.json", self.run / "operator-context.json",
            self.run / "operating-regimes.json",
            self.run / "swing_analysis/csv/pooled_environment_hourly.csv",
            self.run / "swing_analysis/csv/shared_swing_stability_local.csv",
        ]
        source_files += [self.run / 'pps_analysis/summary.json']
        for part in loaded[2]:
            folder = self.run / 'pps_analysis' / part['id']
            source_files += [folder / 'summary.json', folder / 'csv/intervals.csv.gz',
                             folder / 'csv/clock_intervals.csv.gz',
                             self.run / 'parts' / part['id'] / 'window/PCPS_provenance.csv']
        self.fingerprint = {
            "source": {p["id"]: p["checked"] for p in loaded[2]},
            "context": {str(p.relative_to(self.run)): sha256(p) for p in source_files if p.is_file()},
            "code": self.revision,
            "source_patch_schema": 3,
        }
        self.jobs = {}
        self.lock = threading.RLock()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recording-calculator")
        self.patches = OrderedDict()
        self.chunk_sources = {}
        for part in self.context.shared_chunks.values():
            for chunk in part["chunks"]:
                self.chunk_sources[chunk["id"]] = (part["id"], self.base / "observation_chunks" / (chunk["id"] + ".js"))
        self.initial_key = None

    def key_for(self, ids, compare, timing_reference="midpoint", *, window=None):
        known = [p["id"] for p in self.context.parts]
        if not isinstance(ids, list) or not ids or any(not isinstance(x, str) for x in ids):
            raise ValueError("Choose at least one recording.")
        if len(set(ids)) != len(ids) or set(ids).difference(known):
            raise ValueError("The selection contains an unknown or repeated recording.")
        if not isinstance(compare, bool):
            raise ValueError("Historical comparison must be on or off.")
        if timing_reference not in {"midpoint", "exit"}:
            raise ValueError("Timing reference must be midpoint or exit.")
        ordered = [x for x in known if x in ids]
        value = dict(fingerprint=self.fingerprint, recordings=ordered, compare_reference=compare, timing_reference=timing_reference,
                     reference_policy="selected-recordings-in-operator-window")
        if window:
            value["time_window"] = window.as_dict()
        key = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        return key, ordered

    def submit(self, ids, compare=False, timing_reference="midpoint", *, window=None):
        key, ids = self.key_for(ids, compare, timing_reference, window=window)
        with self.lock:
            existing = self.jobs.get(key)
            if existing and existing["status"] != "error":
                return {**existing, "cached": existing["status"] == "ready"}
            path = self.out / "cache" / key
            if (path / "payload.json").is_file() and (path / "result.json").is_file():
                saved = json.loads((path / "result.json").read_text())
                job = self.job(key, ids, compare, "ready", cached=True, timing_reference=timing_reference)
                if saved.get("reuse", {}).get("kind") == "verified_static_base" and (
                        saved.get("key") != key or saved.get("fingerprint") != self.fingerprint
                        or self.base_payload(ids, compare, timing_reference) is None):
                    # Only this calculator-owned seed is discarded. A damaged
                    # base must go through normal calculation and row patches.
                    shutil.rmtree(path)
                else:
                    job["elapsed_seconds"] = saved["elapsed_seconds"]
                    if "reuse" in saved:
                        job["reuse"] = saved["reuse"]
                    self.jobs[key] = job
                    return dict(job)
            reused = None if window else self.seed_base(key, ids, compare, timing_reference)
            if reused is not None:
                self.jobs[key] = reused
                return dict(reused)
            job = self.job(key, ids, compare, "running", timing_reference=timing_reference)
            self.jobs[key] = job
            options = {"window": window} if window else {}
            self.worker.submit(self.calculate, key, ids, compare, timing_reference, **options)
            return dict(job)

    def base_payload(self, ids, compare, timing_reference):
        """Read an exact default view only after checking its complete evidence."""
        known = [part["id"] for part in self.context.parts]
        if ids != known or compare is not False:
            return None
        try:
            from .__main__ import report_fingerprint
            manifest_path = self.base / "build.json"
            manifest_bytes = manifest_path.read_bytes()
            manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
            manifest = json.loads(manifest_bytes)
            if (manifest.get("schema") != "pendulum-pooled-report.v1" or manifest.get("complete") is not True
                    or manifest.get("source") != self.run.name or manifest.get("datasets") != known
                    or manifest.get("timing_reference") != timing_reference
                    or calculation_revision() != self.fingerprint.get("code")
                    or not sources_current(self.run, self.fingerprint)
                    or manifest.get("fingerprint") != report_fingerprint(self.run, timing_reference, None)):
                return None
            inventory = manifest.get("output_hashes")
            required = {"report.html", "assets/scopes.js", "assets/observations.js", "assets/phase_history.js"}
            if not isinstance(inventory, dict) or not required.issubset(inventory):
                return None
            for name, digest in inventory.items():
                if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
                    return None
                path = self.base / name
                if not path.resolve().is_relative_to(self.base) or not path.is_file() or sha256(path) != digest:
                    return None
            payload = read_assignment(self.base / "assets/scopes.js")
            observations = read_assignment(self.base / "assets/observations.js")
            history = read_assignment(self.base / "assets/phase_history.js")
            selection = payload["selection"]
            if (payload.get("timing_reference") != timing_reference or selection.get("timing_reference") != timing_reference
                    or selection.get("recordings") != known or selection.get("compare_reference") is not False
                    or set(payload["scopes"]) != {"all", *known}
                    or [part["id"] for part in observations["parts"]] != known
                    or observations["reference"].get("enabled") is not False
                    or [part["id"] for part in history["parts"]] != known):
                return None
            def base_url(url):
                if not isinstance(url, str):
                    raise ValueError("Missing saved chunk URL")
                relative = url.removeprefix("/base/")
                parsed = urlsplit(relative)
                if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                        or relative.startswith("/") or ".." in Path(relative).parts or relative not in inventory):
                    raise ValueError("Unverified saved chunk URL")
                return "/base/" + relative
            for scope in payload["scopes"].values():
                for name, value in scope.items():
                    if isinstance(value, str):
                        scope[name] = rebase_html(value, "/base/")
            for part in observations["parts"]:
                for chunk in part["chunks"]:
                    chunk["url"] = base_url(chunk["url"])
            for chunk in observations.get("event_chunks", []):
                chunk["url"] = base_url(chunk["url"])
            observations["phase_history"] = history
            payload["observations"] = observations
            payload["live"] = {"apiPrefix": "/api"}
            payload["initial_scope"] = "all"
            if "dailyHistoryChart" in payload:
                payload["dailyHistoryChart"] = base_url(payload["dailyHistoryChart"])
            for preset, entry in payload.get("timeRanges", {}).items():
                if entry["url"]:
                    relative = f"ranges/{preset}/payload.js"
                    if entry["url"] != relative or relative not in inventory:
                        return None
                    entry["url"] = f"/api/ranges/{preset}.js"
            if sha256(manifest_path) != manifest_digest:
                return None
            json.dumps(payload, allow_nan=False)  # Malformed optional saved JSON falls back too.
            provenance = dict(kind="verified_static_base", source_run=self.run.name,
                              base_report=str(self.base), base_manifest_sha256=manifest_digest,
                              timing_reference=timing_reference,
                              policy="Exact all-recording default population; unchanged complete implementation, source fingerprint and output hashes; original base chunks")
            return payload, provenance
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # A saved report is an optional optimization, never an authority to
            # relax the ordinary selection calculation or source-window checks.
            return None

    def seed_base(self, key, ids, compare, timing_reference):
        destination = self.out / "cache" / key
        if destination.exists():
            return None
        verified = self.base_payload(ids, compare, timing_reference)
        if verified is None:
            return None
        payload, provenance = verified
        payload["selection"].update(key=key, recordings=ids, compare_reference=compare, timing_reference=timing_reference)
        with tempfile.TemporaryDirectory(prefix=".base-reuse-", dir=self.out) as temporary:
            stage = Path(temporary) / "result"
            stage.mkdir()
            (stage / "payload.json").write_text(json.dumps(payload, allow_nan=False, separators=(",", ":")))
            (stage / "report.html").write_text(self.page(key))
            result = dict(key=key, recordings=ids, compare_reference=compare, timing_reference=timing_reference,
                          elapsed_seconds=0., generated_utc=datetime.now(timezone.utc).isoformat(),
                          fingerprint=self.fingerprint, reuse=provenance)
            (stage / "result.json").write_text(json.dumps(result, indent=2) + "\n")
            os.replace(stage, destination)
        return {**self.job(key, ids, compare, "ready", cached=True, timing_reference=timing_reference), "reuse": provenance}

    @staticmethod
    def job(key, ids, compare, status, cached=False, timing_reference="midpoint"):
        return dict(timing_reference=timing_reference, key=key, recordings=ids, compare_reference=compare, status=status,
                    url=f"/api/jobs/{key}", payload_url=f"/cache/{key}/payload.json",
                    report_url=f"/cache/{key}/report.html", cached=cached, elapsed_seconds=0.)

    def save_patches(self, frame, stage):
        directory = stage / "rows"
        directory.mkdir()
        for part, rows in frame.groupby("part_id", sort=False):
            rows = rows.sort_values("source_row")
            np.savez_compressed(directory / (part + ".npz"),
                                source_rows=rows.source_row.to_numpy(dtype=np.int64),
                                values=rows[PATCH_FIELDS].to_numpy(dtype=float),
                                groups=rows.group.to_numpy(dtype=str) if "group" in rows else np.full(len(rows), ""))

    def calculate(self, key, ids, compare, timing_reference="midpoint", *, window=None):
        started = time.monotonic()
        try:
            print(f"Calculating recordings {', '.join(ids)}; historical comparison {'on' if compare else 'off'}", flush=True)
            with tempfile.TemporaryDirectory(prefix=".calculating-", dir=self.out) as temporary:
                stage = Path(temporary) / "result"
                stage.mkdir()
                options = ({"window": window} if window else
                           {"row_sink": lambda rows: self.save_patches(rows, stage)})
                payload = self.context.build(ids, stage, compare_reference=compare,
                                             timing_reference=timing_reference, **options)
                self.prepare_payload(payload, key, ids, compare, timing_reference, window=window)
                (stage / "payload.json").write_text(json.dumps(payload, allow_nan=False, separators=(",", ":")))
                page = self.page(key)
                (stage / "report.html").write_text(page)
                elapsed = time.monotonic() - started
                result = dict(key=key, recordings=ids, compare_reference=compare, timing_reference=timing_reference, elapsed_seconds=elapsed,
                              generated_utc=datetime.now(timezone.utc).isoformat(),
                              fingerprint=self.fingerprint)
                (stage / "result.json").write_text(json.dumps(result, indent=2) + "\n")
                destination = self.out / "cache" / key
                if destination.exists():
                    raise ValueError("An incomplete cache directory already exists.")
                os.replace(stage, destination)
            with self.lock:
                self.jobs[key] = {**self.job(key, ids, compare, "ready", timing_reference=timing_reference), "elapsed_seconds": elapsed}
            print(f"Selection ready in {elapsed:.1f} seconds ({key})", flush=True)
        except Exception as error:
            with self.lock:
                self.jobs[key] = {**self.job(key, ids, compare, "error", timing_reference=timing_reference), "message": str(error)}
            import traceback
            traceback.print_exc()

    def prepare_payload(self, payload, key, ids, compare, timing_reference="midpoint", *, window=None):
        prefix = f"/cache/{key}/"
        payload.setdefault("selection", {}).update(key=key, recordings=ids, compare_reference=compare, timing_reference=timing_reference)
        payload["live"] = {"apiPrefix": "/api"}
        payload["initial_scope"] = "all"
        if window:
            from .__main__ import rebase_window
            rebase_window(payload, prefix)
            return
        for scope in payload["scopes"].values():
            for name, value in scope.items():
                if isinstance(value, str):
                    scope[name] = rebase_html(value, prefix)
        for part in payload["observations"]["parts"]:
            for chunk in part["chunks"]:
                original = chunk["id"]
                chunk["url"] = f"/api/chunks/{key}/{original}.js"
                chunk["id"] = key + "-" + original
        for chunk in payload["observations"].get("event_chunks", []):
            if not chunk["url"].startswith("/"):
                chunk["url"] = prefix + chunk["url"]

    def page(self, key):
        template = Path(__file__).with_name("report.html").read_text()
        template = template.replace('href="assets/', 'href="/assets/').replace('src="assets/', 'src="/assets/')
        template = template.replace('<script src="/assets/scopes.js"></script><script src="/assets/observations.js"></script><script src="/assets/phase_history.js"></script>',
                                    f'<script src="/api/payload/{key}.js"></script>')
        template = template.replace("</head>", '<link rel="stylesheet" href="/assets/selection.css"></head>')
        return template.replace("</body>", '<script src="/assets/selection.js"></script></body>')

    def chunk(self, key, ident):
        job = self.jobs.get(key)
        if job is None:
            result = self.out / "cache" / key / "result.json"
            if result.is_file():
                saved = json.loads(result.read_text())
                source_matches = all(saved["fingerprint"].get(field) == self.fingerprint.get(field)
                                     for field in ("source", "context", "source_patch_schema"))
                if saved.get("key") == key and source_matches:
                    job = self.job(key, saved["recordings"], saved["compare_reference"], "ready", cached=True, timing_reference=saved.get("timing_reference", "exit"))
                    if "reuse" in saved:
                        job["reuse"] = saved["reuse"]
                    with self.lock:
                        self.jobs[key] = job
        if not job or job["status"] != "ready" or ident not in self.chunk_sources:
            raise ValueError("That selected source window is unavailable.")
        if job.get("reuse", {}).get("kind") == "verified_static_base":
            raise ValueError("Saved base source windows use their verified /base/ chunks.")
        part, path = self.chunk_sources[ident]
        if part not in job["recordings"]:
            raise ValueError("That recording is outside the active selection.")
        with self.lock:
            cache_id = (key, part)
            if cache_id not in self.patches:
                with np.load(self.out / "cache" / key / "rows" / (part + ".npz")) as data:
                    self.patches[cache_id] = (data["source_rows"].copy(), data["values"].copy(), data["groups"].copy())
                while len(self.patches) > 4:
                    self.patches.popitem(last=False)
            self.patches.move_to_end(cache_id)
            source_rows, patches, groups = self.patches[cache_id]
        source = json.loads(path.read_text().partition("]=")[2].removesuffix(";\n"))
        columns = source["columns"]
        for name in PATCH_FIELDS:
            if name not in columns:
                columns.append(name)
                for row in source["rows"]:
                    row.append(None)
        positions = [columns.index(name) for name in PATCH_FIELDS]
        if "timing_reference" not in columns:
            columns.append("timing_reference")
            for row in source["rows"]:
                row.append(job.get("timing_reference", "exit"))
        else:
            for row in source["rows"]:
                row[columns.index("timing_reference")] = job.get("timing_reference", "exit")
        source_column = columns.index("source_row")
        requested_rows = np.array([row[source_column] for row in source["rows"]], dtype=np.int64)
        indices = np.searchsorted(source_rows, requested_rows)
        if np.any(indices >= len(source_rows)) or not np.array_equal(source_rows[indices], requested_rows):
            raise ValueError("Selected source identities do not match the archived chunk.")
        if "group" not in columns:
            columns.append("group")
            for row in source["rows"]:
                row.append(None)
        for row, updates, group in zip(source["rows"], patches[indices], groups[indices]):
            row[columns.index("group")] = str(group)
            for name, column, value in zip(PATCH_FIELDS, positions, updates):
                row[column] = (bool(value) if name in BOOLEAN_FIELDS else float(value)) if np.isfinite(value) else None
        return ('window.POOLED_CHUNKS=window.POOLED_CHUNKS||{};window.POOLED_CHUNKS['
                + json.dumps(key + "-" + ident) + "]="
                + json.dumps(source, allow_nan=False, separators=(",", ":")) + ";\n")


class ReviewHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, calculator, **kwargs):
        self.calculator = calculator
        super().__init__(*args, directory=str(calculator.out), **kwargs)

    def log_message(self, *_):
        pass

    def send_data(self, value, content_type="application/json", status=200):
        if isinstance(value, bytes):
            body = value
        elif isinstance(value, str):
            body = value.encode()
        else:
            body = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/select":
            self.send_error(404)
            return
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + self.headers.get("Host", ""):
            self.send_data({"message": "Open this calculator on its local address."}, status=403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError("The selection request is empty or too large.")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError("Choose the recordings to calculate.")
            calculator = self.calculator
            ids = request.get("recordings")
            compare = request.get("compare_reference", False)
            timing = request.get("timing_reference", "midpoint")
            options = {}
            if "start_date" in request or "end_date" in request:
                start, end = request.get("start_date"), request.get("end_date")
                if not all(isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                           for day in (start, end)):
                    raise ValueError("Enter a start and an inclusive end date in GMT.")
                window = resolve_window(calculator.context.audit, "custom", start=start, end=end)
                approved_ids = calculator.context.validate_selection(ids)
                if not clip_parts([calculator.context.by_id[pid] for pid in approved_ids], window):
                    raise ValueError("No pendulum observations fall within that time range.")
                options["window"] = window
            job = calculator.submit(ids, compare, timing, **options)
            self.send_data(job, status=200 if job["status"] == "ready" else 202)
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self.send_data({"message": str(error)}, status=400)

    def do_GET(self):
        route = unquote(urlsplit(self.path).path)
        calculator = self.calculator
        if route == "/api/health":
            self.send_data({"source": calculator.run.name, "out": str(calculator.out),
                            "fingerprint": calculator.fingerprint,
                            "timing_reference": calculator.jobs[calculator.initial_key].get("timing_reference", "midpoint")})
        elif route == "/api/catalog":
            initial = calculator.jobs[calculator.initial_key]
            self.send_data(dict(recordings=[dict(p, colour=calculator.context.colours[p["id"]])
                                           for p in calculator.context.available_recordings],
                                selected=initial["recordings"], compare_reference=initial["compare_reference"],
                                reference_label=calculator.reference_label,
                                reference_available=getattr(calculator.context, "reference_available", True),
                                timing_reference=initial.get("timing_reference", "midpoint")))
        elif route.startswith("/api/jobs/"):
            job = calculator.jobs.get(route.removeprefix("/api/jobs/"))
            self.send_data(job if job else {"message": "Calculation not found."}, status=200 if job else 404)
        elif re.fullmatch(r"/api/ranges/(24h|48h|7d|30d|since-rating)\.js", route):
            from .__main__ import rebase_window
            preset = Path(route).stem
            path = calculator.base / "ranges" / preset / "payload.js"
            if not path.is_file():
                self.send_error(404)
                return
            declaration, assignment = path.read_text().split("\n", 1)
            left, _, content = assignment.partition("=")
            payload = json.loads(content.removesuffix(";\n"))
            rebase_window(payload, "/base/")
            self.send_data(declaration + "\n" + left + "=" + json.dumps(payload, allow_nan=False) + ";\n",
                           "application/javascript")
        elif re.fullmatch(r"/api/payload/[a-f0-9]{24}\.js", route):
            key = route.rsplit("/", 1)[-1][:-3]
            path = calculator.out / "cache" / key / "payload.json"
            if path.is_file():
                self.send_data("window.REVIEW=" + path.read_text() + ";\n", "application/javascript")
            else:
                self.send_error(404)
        elif re.fullmatch(r"/api/chunks/[a-f0-9]{24}/part-\d{4}-\d{5}\.js", route):
            _, _, _, key, filename = route.split("/")
            try:
                self.send_data(calculator.chunk(key, filename[:-3]), "application/javascript")
            except (ValueError, OSError) as error:
                self.send_data({"message": str(error)}, status=404)
        elif route in {"/", "/report.html"}:
            self.send_data(calculator.page(calculator.initial_key), "text/html")
        elif route.startswith("/assets/") or route.startswith("/base/") or route.startswith("/cache/"):
            if route.startswith("/assets/"):
                parent, name = Path(__file__).parent, route.removeprefix("/assets/")
                allowed = {"style.css", "explorer.css", "report.js", "explorer.js", "variation.js", "selection.js", "selection.css"}
                if name not in allowed:
                    self.send_error(404)
                    return
            elif route.startswith("/base/"):
                parent, name = calculator.base, route.removeprefix("/base/")
            else:
                parent, name = calculator.out / "cache", route.removeprefix("/cache/")
            path = (parent / name).resolve()
            if not path.is_relative_to(parent.resolve()) or not path.is_file() or path.suffix == ".npz":
                self.send_error(404)
                return
            self.send_data(path.read_bytes().decode() if path.suffix in {".json", ".js", ".html", ".css"} else path.read_bytes(),
                           mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        else:
            self.send_error(404)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--base", type=Path, help="Completed static report; built automatically when omitted")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timing-reference", choices=("midpoint", "exit"), default="midpoint")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    args.run, args.out = args.run.resolve(), args.out.resolve()
    try:
        checked_output(args.run, args.out)
    except ValueError as error:
        parser.error(str(error))
    if args.run.is_relative_to(args.out) or (args.base and args.base.resolve() == args.out):
        parser.error("The live review needs its own output folder.")
    if args.base is None:
        from .__main__ import build_report
        args.base = (args.run / "analysis_report" if args.out.is_relative_to(args.run)
                     else args.out / ".source")
        if args.base == args.out:
            parser.error("Choose a separate live output folder, such as analysis_report/.calculator.")
        build_report(args.run, args.base, timing_reference=args.timing_reference)
    else:
        args.base = args.base.resolve()
    runtime = args.out / "runtime.json"
    if runtime.is_file():
        try:
            url = json.loads(runtime.read_text())["url"]
            with urllib.request.urlopen(url + "api/health", timeout=1) as response:
                health = json.load(response)
            if (health["out"] == str(args.out.resolve()) and health["source"] == args.run.resolve().name
                    and health["fingerprint"]["code"] == calculation_revision()
                    and sources_current(args.run.resolve(), health["fingerprint"])
                    and health.get("timing_reference", "midpoint") == args.timing_reference
                    and health["fingerprint"].get("source_patch_schema") == 3):
                print(url, flush=True)
                if args.open_browser:
                    webbrowser.open(url)
                return
        except (OSError, ValueError, KeyError):
            pass
    print("Loading and validating the captured recordings", flush=True)
    calculator = ReviewCalculator(args.run, args.base, args.out)
    ids = [p["id"] for p in calculator.context.parts]
    job = calculator.submit(ids, False, args.timing_reference)
    calculator.initial_key = job["key"]
    while calculator.jobs[job["key"]]["status"] == "running":
        time.sleep(.2)
    if calculator.jobs[job["key"]]["status"] == "error":
        raise RuntimeError(calculator.jobs[job["key"]]["message"])
    server = ThreadingHTTPServer(("127.0.0.1", args.port), partial(ReviewHandler, calculator=calculator))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    runtime.write_text(json.dumps(dict(url=url, pid=os.getpid(), source=calculator.run.name), indent=2) + "\n")
    (args.out / "report.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Synchronome review</title>'
        f'<meta http-equiv="refresh" content="0;url={url}">'
        f'<p><a href="{url}">Open the recording calculator</a></p>'
        '<p>Start “Open review.command” if the local calculator is stopped.</p>')
    from .entry import write_command_launcher
    write_command_launcher(args.out / "Open review.command", "pendulum_analysis.review.server", [
        "--run", str(calculator.run), "--base", str(calculator.base), "--out", str(calculator.out),
        "--timing-reference", args.timing_reference, "--open-browser"])
    print("Review ready " + url, flush=True)
    if args.open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        calculator.worker.shutdown(wait=True)


if __name__ == "__main__":
    main()
