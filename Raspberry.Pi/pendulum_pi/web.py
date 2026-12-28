"""LAN dashboard; never opens serial, I²C or the acquisition log writer."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import gzip
from functools import wraps
import hmac
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
from urllib.parse import urlsplit
import uuid

from pendulum_analysis.air_density import density_values, MODEL, CO2_PPM

from flask import Flask, Response, abort, jsonify, request

from .common import atomic_json, read_json
from .commands import NANO_TUNABLES, validate_command
from .config import HOT_FIELDS, OPTICAL_GEOMETRY_FIELDS, load_settings, save_settings, update_settings
from .exports import (DOWNLOAD_CHUNK_BYTES, DownloadPacer, ExportError, catalogue,
                      coverage_metadata, describe_recorded_files, plan_export,
                      select_segments, timestamp, TIME_NOTE)
from .storage import storage_lock
from .history import SERIES as HISTORY_SERIES, query_history
from .optical_calibration import saved_geometry, save_geometry
from .results import saved_status
from .service_health import ServiceHealth
from .logbook import (LogbookError, connection_context, create_event, get_event,
                      list_events, revise_event)
from pendulum_analysis.operator_context import (
    STATION_REFERENCE_FILENAME, load_operator_context, load_station_reference,
)

HOT_SETTINGS = HOT_FIELDS
LOG_NAMES = frozenset({"PCSW.CSV", "PCPS.CSV", "STS.CSV", "PI.CSV", "RAW.jsonl", "ANALYSIS.jsonl", "SUMMARY.CSV", "manifest.json", "catalogue.json"})
LOG_NAMES |= frozenset(name + ".gz" for name in LOG_NAMES if name.endswith((".CSV", ".jsonl")))
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")


# The chart endpoint exposes the values and identity needed to render and inspect
# traces. Full captured provenance remains in the untouched history database and
# recordings; repeating sensor/UTC diagnostic dictionaries in every chart point
# needlessly dominates transfer and JSON encoding on small Pis.
_HISTORY_CHART_FIELDS = (
    'id', 'time', 'monotonic', 'elapsed_seconds', 'session', 'recording_session',
    'source', 'segment', 'boundary', 'continuity', 'gap_reason', 'config_revision',
    *HISTORY_SERIES, 'density_kg_m3', 'density_legacy_kg_m3', 'density_extrapolated',
)
_HISTORY_CHART_NESTED = {
    'quality': ('timebase', 'calibration_age_seconds', 'window_learning', 'motion_learning'),
    'settings': ('target_period_s', 'estimator_model'),
    # Old observations without per-trace continuity use these loss counters to
    # decide whether a narrowly identified diagnostic boundary can be joined.
    'capture': ('drop_ir', 'drop_swing'),
}


def _history_chart_point(point):
    result = {key: point[key] for key in _HISTORY_CHART_FIELDS if key in point}
    for key, fields in _HISTORY_CHART_NESTED.items():
        value = point.get(key)
        if isinstance(value, dict):
            result[key] = {field: value[field] for field in fields if field in value}
    return result


def _parts(value: str, *, file: bool = False) -> list[str]:
    parts = value.split("/") if value else []
    if len(parts) > 4 or any(not _COMPONENT.fullmatch(p) or p in {".", ".."} for p in parts):
        abort(404)
    if file and (not parts or parts[-1] not in LOG_NAMES):
        abort(404)
    return parts


def _open_directory(root: Path, parts: list[str]) -> int:
    """Walk descriptors, refusing symlinks even if renamed during a request."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _snapshot_file(root: Path, value: str, pacer: DownloadPacer):
    parts = _parts(value, file=True)
    directory = _open_directory(root, parts[:-1])
    try:
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    stream = os.fdopen(fd, "rb")
    try:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            abort(404)
        size = info.st_size
        if size and parts[-1].upper().endswith((".CSV", ".JSONL")):
            tail_start = max(0, size - 1024 * 1024)
            end = size
            while end > tail_start:
                offset = max(tail_start, end - DOWNLOAD_CHUNK_BYTES)
                stream.seek(offset)
                newline = pacer.read(stream, end - offset).rfind(b"\n")
                if newline >= 0:
                    size = offset + newline + 1
                    break
                end = offset
            else:
                abort(409, "No complete log line within the last MiB")
        stream.seek(0)
        return stream, size, parts[-1]
    except BaseException:
        stream.close()
        raise


def _read_dashboard_context(path):
    """Read a small optional external verification/context record, never a device."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            raw = stream.read(65537)
        if len(raw) > 65536:
            return None
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


@contextmanager
def _read_storage(root):
    """Maintenance can be slow; fail promptly instead of occupying web workers."""
    try:
        with storage_lock(root, exclusive=False, blocking=False):
            yield
    except BlockingIOError:
        raise ExportError('Storage maintenance is running; try the download or catalogue again shortly', 503) from None


def create_app(config_path: str | Path) -> Flask:
    config_path = Path(config_path)
    app = Flask(__name__, static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 8192
    mutation_lock = threading.Lock()
    downloads = threading.BoundedSemaphore(2)
    download_pacer = DownloadPacer()
    history_queries = threading.BoundedSemaphore(2)
    service_health = ServiceHealth(config_path)

    def settings():
        return load_settings(config_path)

    def attach_station_reference(data):
        path = config_path.parent / STATION_REFERENCE_FILENAME
        data['reference_boundary'] = None
        try:
            path.lstat()
            value = _read_dashboard_context(path)
            if value is None:
                raise ValueError('Invalid or unreadable station reference')
            data['reference_boundary'] = load_station_reference(value)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            data['reference_boundary_error'] = 'Station reference is unavailable or invalid'

    @contextmanager
    def mutation():
        # Separate web processes must share settings and queue-bound checks.
        with mutation_lock:
            runtime = settings().runtime_dir
            runtime.mkdir(parents=True, exist_ok=True)
            with (runtime / 'web-mutation.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield

    def require_administrator():
        token = settings().api_token
        if not token:
            abort(403, "Administration is disabled; configure an API token on the Pi")
        supplied = request.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
            abort(401, "An administrator token is required")

    def check_origin_json():
        origin = request.headers.get("Origin")
        if origin:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                abort(403, "Invalid request origin")
            if parsed.scheme != request.scheme or parsed.netloc != request.host or parsed.path or parsed.query or parsed.fragment:
                abort(403, "Cross-origin changes are not allowed")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403, "Cross-site changes are not allowed")
        if not request.is_json:
            abort(415, "Send application/json")

    def protected(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            require_administrator()
            check_origin_json()
            return fn(*args, **kwargs)
        return wrapped

    def logbook_write(fn):
        """A LAN observation is not an administrator command or a login."""
        @wraps(fn)
        def wrapped(*args, **kwargs):
            origin = request.headers.get('Origin')
            if origin:
                try:
                    parsed = urlsplit(origin)
                except ValueError:
                    abort(403, 'Invalid logbook origin')
                if (parsed.scheme != request.scheme or parsed.netloc != request.host
                        or parsed.path or parsed.query or parsed.fragment):
                    abort(403, 'Cross-origin logbook changes are not allowed')
            if request.headers.get('Sec-Fetch-Site') == 'cross-site':
                abort(403, 'Cross-site logbook changes are not allowed')
            if not request.is_json:
                abort(415, 'Send application/json')
            return fn(*args, **kwargs)
        return wrapped

    def logbook_context():
        return connection_context(request.remote_addr, request.headers.get('User-Agent', ''),
                                  proxy_headers=bool(request.headers.get('Forwarded') or
                                                     request.headers.get('X-Forwarded-For')))

    def logbook_snapshot():
        current = saved_status(settings())
        # Preserve the values/definitions visible at the intervention, rather
        # than suggesting this instant is a daily rate comparison.
        display = current.get('display') if isinstance(current.get('display'), dict) else {}
        result = {key: current[key] for key in ('updated_utc', 'source', 'environment',
                                               'measurement_environment', 'time_health',
                                               'measurement_time_health', 'measurement_observed_utc',
                                               'connected', 'ready', 'capture_stale', 'capture_state',
                                               'last_capture_age_seconds', 'capture_processing_lag_seconds')
                          if key in current}
        result['measurement'] = {key: display[key] for key in
                                 ('available', 'stale', 'timebase', 'estimate_revision', 'window')
                                 if key in display}
        logging = current.get('logging') if isinstance(current.get('logging'), dict) else {}
        result['logging'] = {key: logging[key] for key in ('session', 'enabled', 'active', 'error') if key in logging}
        analysis = current.get('analysis') if isinstance(current.get('analysis'), dict) else {}
        result['analysis'] = {key: analysis[key] for key in ('service_stale', 'result_age_seconds',
                              'matches_capture_session', 'data_through_utc') if key in analysis}
        result['target_period_s'] = settings().target_period_s
        result['comparison'] = 'Instantaneous saved dashboard context; not a 24-hour average'
        return result

    @app.errorhandler(LogbookError)
    def logbook_error(error):
        return jsonify(error=str(error)), error.status

    @app.get('/api/logbook/context')
    def get_logbook_context():
        return jsonify(logbook_context())

    @app.get('/api/logbook')
    def get_logbook():
        if set(request.args) - {'start', 'end', 'limit'}:
            abort(400, 'Unsupported logbook query parameter')
        try:
            def query_time(name):
                value = request.args.get(name)
                if value is not None:
                    try:
                        return float(value)
                    except ValueError:
                        return value
                return None
            try:
                limit = int(request.args.get('limit', 500))
            except ValueError:
                abort(400, 'Invalid logbook limit')
            data = list_events(settings().data_dir, query_time('start'), query_time('end'), limit=limit)
            attach_station_reference(data)
            return jsonify(data)
        except (OSError, sqlite3.Error):
            abort(503, 'Logbook is temporarily unavailable; acquisition can continue')

    @app.get('/api/logbook/events/<ident>')
    def get_logbook_event(ident):
        if set(request.args) - {'revisions'} or request.args.get('revisions', '0') not in {'0', '1'}:
            abort(400, 'Use revisions=1 to include correction history')
        try:
            return jsonify(event=get_event(settings().data_dir, ident,
                                           revisions=request.args.get('revisions') == '1'))
        except (OSError, sqlite3.Error):
            abort(503, 'Logbook is temporarily unavailable; acquisition can continue')

    @app.post('/api/logbook/events')
    @logbook_write
    def post_logbook_event():
        try:
            event = create_event(settings().data_dir, request.get_json(),
                                 observed=logbook_context()['observed'], snapshot=logbook_snapshot())
            return jsonify(event=event), 201
        except (OSError, sqlite3.Error):
            abort(503, 'Logbook could not be saved; acquisition can continue')

    @app.patch('/api/logbook/events/<ident>')
    @logbook_write
    def patch_logbook_event(ident):
        try:
            event = revise_event(settings().data_dir, ident, request.get_json(),
                                 observed=logbook_context()['observed'])
            return jsonify(event=event)
        except (OSError, sqlite3.Error):
            abort(503, 'Logbook correction could not be saved; acquisition can continue')

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    @app.errorhandler(415)
    @app.errorhandler(429)
    @app.errorhandler(503)
    def error_response(error):
        return jsonify(error=error.description), error.code

    @app.errorhandler(ExportError)
    def export_error(error):
        return jsonify(error=str(error)), error.status

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/status")
    def status():
        current = settings()
        data = saved_status(current)
        data = dict(data)
        updated = data.get("updated_monotonic")
        age = time.monotonic() - updated if isinstance(updated, (int, float)) else None
        fresh = age is not None and math.isfinite(age) and 0 <= age <= 5
        storage = dict(read_json(current.runtime_dir / "storage.json", {}) or {})
        storage.setdefault("archive_configured", bool(current.archive_dir))
        try:
            storage_age = time.time() - timestamp(storage.get("updated_utc")).timestamp()
        except (ExportError, OverflowError, OSError):
            storage_age = None
        storage["snapshot_age_seconds"] = storage_age
        storage["stale"] = storage_age is None or not 0 <= storage_age <= max(15, 3 * current.storage_interval_seconds)
        data["storage"] = storage
        # This is recorded external verification, not an assertion by the dashboard.
        backup_path = config_path.parent / 'backup-status.json'
        backup = _read_dashboard_context(backup_path)
        data['backup'] = backup if isinstance(backup, dict) else {
            'state': 'unknown', 'message': 'No verified backup status available.'}
        environment = dict(data.get('environment') or {})
        qualified = fresh and not environment.get('stale') and all(
            environment.get(k, {}).get('fresh', environment.get('simulated', False))
            for k in ('sht4x', 'bmp280'))
        environment.update(density_values(*(environment.get(k) if qualified else None
                                            for k in ('temperature_C', 'humidity_pct', 'pressure_hPa'))))
        environment.update(density_model=MODEL, density_co2_ppm=CO2_PPM)
        data['environment'] = environment
        data["service_stale"] = not fresh
        data["snapshot_age_seconds"] = age if age is not None and math.isfinite(age) else None
        if not fresh and isinstance(data.get('time_health'), dict):
            data['time_health'] = dict(data['time_health'], fresh=False,
                                       status='unavailable', error='Acquisition status is stale')
        if not fresh and isinstance(data.get('gps_health'), dict):
            data['gps_health'] = dict(data['gps_health'], fresh=False,
                                      status='unavailable', fix_mode=None, fix_status=None,
                                      satellites_visible=None, satellites_used=None, hdop=None,
                                      error='Acquisition status is stale')
        if (not fresh or data.get('stopped') or not data.get('connected') or not data.get('ready')) and isinstance(data.get('nano_tunables'), dict):
            data['nano_tunables'] = dict(data['nano_tunables'], fresh=False, state='unavailable', commissioning={})
        logging = data.get("logging", {})
        recording_expected = logging.get("enabled", current.logging_enabled)
        data["healthy"] = bool(fresh and not data.get("stopped")
                               and data.get("connected") and data.get("ready")
                               and not data.get("capture_stale", True)
                               and data.get("capture_state") != "processing_backlog"
                               and not data.get("config_error") and not logging.get("error")
                               and (not recording_expected or logging.get("active")))
        return jsonify(data)

    @app.get('/api/health/services')
    def services():
        return jsonify(service_health.snapshot())

    @app.get('/api/history')
    def history():
        if set(request.args) - {'start', 'end', 'session', 'series', 'max_points'}:
            abort(400, 'Unsupported history query parameter')
        try:
            end = float(request.args.get('end', time.time()))
            start = float(request.args.get('start', end - 3600))
            budget = int(request.args.get('max_points', 1000))
        except (TypeError, ValueError, OverflowError):
            abort(400, 'Invalid history range or point budget')
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end
                and end - start <= 366 * 86400 and 32 <= budget <= 2000):
            abort(400, 'Use a finite range up to 366 days and a point budget from 32 to 2000')
        session = request.args.get('session') or None
        if session and not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', session):
            abort(400, 'Invalid history session')
        series = request.args.get('series')
        series = series.split(',') if series else None
        if series is not None and (len(series) > 9 or any(len(name) > 40 for name in series)):
            abort(400, 'Invalid history series')
        if not history_queries.acquire(blocking=False):
            abort(429, 'Two history queries are running; try again shortly')
        try:
            data = query_history(settings().data_dir, start, end,
                                 session=session, series=series, max_points=budget, chart=True)
            data['points'] = [_history_chart_point(point) for point in data['points']]
            data['representation'] = 'chart-v2'
            attach_station_reference(data)
            # Operator observations annotate plots; they never change capture continuity.
            context_path = config_path.parent / 'operator-context.json'
            context = None
            try:
                if context_path.exists():
                    value = _read_dashboard_context(context_path)
                    if value is None:
                        raise ValueError('Invalid or oversized operator context')
                    context = load_operator_context(value)
            except (OSError, ValueError, TypeError):
                data['operator_context_error'] = 'Operator context is unavailable or invalid'
            if context:
                context['events'] = [event for event in context['events']
                                     if start <= timestamp(event['receipt_utc']).timestamp() <= end]
                data['operator_context'] = context
            response = jsonify(data)
            response.vary.add('Accept-Encoding')
            if request.accept_encodings['gzip'] > 0 and len(response.data) >= 1024:
                # Low compression effort keeps Pi work small while avoiding
                # repeated long chart transfers over slower LAN connections.
                response.set_data(gzip.compress(response.data, compresslevel=1, mtime=0))
                response.headers['Content-Encoding'] = 'gzip'
            return response
        except ValueError as error:
            abort(400, str(error))
        except (OSError, sqlite3.Error):
            abort(503, 'History is temporarily unavailable; acquisition can continue')
        finally:
            history_queries.release()

    @app.get("/api/config")
    def get_config():
        current = settings()
        data = asdict(current)
        data.pop("api_token", None)
        try:
            data.update(saved_geometry(current))
        except (OSError, ValueError, sqlite3.Error):
            abort(503, 'Optical calibration history is unavailable')
        data = {k: str(v) if isinstance(v, Path) else v for k, v in data.items()}
        return jsonify(settings=data, editable=sorted(HOT_SETTINGS),
                       nano_parameters=NANO_TUNABLES,
                       administration_enabled=bool(current.api_token))

    @app.post("/api/config")
    @protected
    def set_config():
        changes = request.get_json()
        if not isinstance(changes, dict) or not changes or set(changes) - HOT_SETTINGS:
            abort(400, "Only the documented live settings can be changed")
        geometry = set(changes).intersection(OPTICAL_GEOMETRY_FIELDS)
        if geometry and geometry != changes.keys():
            abort(400, "Save optical geometry separately from other live settings")
        with mutation():
            try:
                current = settings()
                if geometry:
                    save_geometry(current, changes)
                else:
                    updated = update_settings(current, changes, hot_only=True)
                    save_settings(config_path, updated)
            except (TypeError, ValueError) as error:
                abort(400, str(error))
            except (OSError, sqlite3.Error):
                abort(503, 'Settings could not be saved')
        if geometry:
            return jsonify(saved=True, applies="after the current durable Nano receipt")
        return jsonify(saved=True, applies="within one second")

    @app.post("/api/commands")
    def command():
        body = request.get_json()
        text = body.get("command") if isinstance(body, dict) and set(body) == {"command"} else None
        try:
            text = validate_command(text)
        except ValueError as error:
            abort(400, str(error))
        # Reading one documented tunable is available with monitoring. All
        # other commands retain administrator authentication and origin checks.
        parts = text.split()
        if not (parts[0] == 'get' and parts[1] in NANO_TUNABLES):
            require_administrator()
        check_origin_json()
        with mutation():
            runtime = settings().runtime_dir
            queue = runtime / "commands"
            results = runtime / "results"
            queue.mkdir(parents=True, exist_ok=True)
            results.mkdir(parents=True, exist_ok=True)
            # Queued requests plus recently sent requests count towards the bound.
            pending = set()
            with os.scandir(queue) as entries:
                for count, entry in enumerate(entries):
                    if count >= 512:
                        abort(503, "Command storage needs acquisition-service maintenance")
                    if entry.name.endswith(".json"):
                        pending.add(entry.name)
                    if len(pending) >= 32:
                        abort(429, "Nano command queue is full")
            with os.scandir(results) as entries:
                for count, entry in enumerate(entries):
                    if count >= 512:
                        abort(503, "Command storage needs acquisition-service maintenance")
                    if entry.name.endswith(".json"):
                        result = read_json(Path(entry.path), {}) or {}
                        if result.get("state") in {"queued", "sent"} and 0 <= time.monotonic() - result.get("updated_monotonic", 0) <= 30:
                            pending.add(entry.name)
                    if len(pending) >= 32:
                        abort(429, "Nano command queue is full")
            ident = uuid.uuid4().hex
            now = time.monotonic()
            atomic_json(results / f"{ident}.json", {"id": ident, "state": "queued", "command": text, "updated_monotonic": now})
            atomic_json(queue / f"{ident}.json", {"id": ident, "command": text, "created_monotonic": now})
        return jsonify(id=ident, state="queued"), 202

    @app.get("/api/commands/<ident>")
    def command_result(ident):
        if not re.fullmatch(r"[a-f0-9]{32}", ident):
            abort(404)
        result = read_json(settings().runtime_dir / "results" / f"{ident}.json", None)
        if result is None:
            abort(404)
        if result.get("state") in {"queued", "sent"} and time.monotonic() - result.get("updated_monotonic", 0) > 30:
            result = dict(result, state="timeout", response="No acquisition acknowledgement within 30 seconds; inspect Nano state before retrying")
        return jsonify(result)

    @app.get("/api/catalogue")
    def get_catalogue():
        current = settings()
        with _read_storage(current.data_dir):
            data = catalogue(current.data_dir)
        segments = data["segments"]
        start, end = request.args.get("start"), request.args.get("end")
        if start or end:
            segments = select_segments(data, start, end)
        try:
            offset, limit = int(request.args.get("cursor", "0")), int(request.args.get("limit", "50"))
        except ValueError:
            abort(400, "Invalid pagination")
        if not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            abort(400, "Invalid pagination")
        segments = sorted(segments, key=lambda s: (s.get("started_utc", ""), s.get("path", "")), reverse=True)
        page = [{k: segment.get(k) for k in ("id", "path", "session", "segment", "started_utc", "last_record_utc", "closed_utc", "files", "archive")}
                for segment in segments[offset:offset + limit]]
        for result, source in zip(page, segments[offset:offset + limit]):
            result.update(coverage_metadata(source))
        return jsonify(segments=page, total=len(segments), updated_utc=data.get("updated_utc"),
                       time_semantics=TIME_NOTE,
                       next_cursor=offset + limit if offset + limit < len(segments) else None)

    def export_plan(current):
        return plan_export(current.data_dir, catalogue(current.data_dir),
                           request.args.get("start"), request.args.get("end"),
                           request.args.get("kind", "measurements"), current.export_max_mb * 1024**2)

    @app.get("/api/export/estimate")
    def estimate_export():
        current = settings()
        with _read_storage(current.data_dir):
            plan = export_plan(current)
        return jsonify(plan.description)

    @app.get("/api/export")
    def export():
        current = settings()
        if not downloads.acquire(blocking=False):
            abort(429, "Two downloads are already running; try again shortly")
        lock = _read_storage(current.data_dir)
        entered = False
        try:
            lock.__enter__()
            entered = True
            plan = export_plan(current)
        except BaseException:
            if entered:
                lock.__exit__(None, None, None)
            downloads.release()
            raise
        closed = False
        def close():
            nonlocal closed
            if not closed:
                closed = True
                lock.__exit__(None, None, None)
                downloads.release()
        def chunks():
            try:
                yield from plan.chunks(download_pacer)
            finally:
                close()
        response = Response(chunks(), mimetype="application/gzip")
        response.headers["Content-Disposition"] = 'attachment; filename="pendulum-' + plan.description["kind"] + '.tar.gz"'
        response.headers["X-Export-Maximum-Bytes"] = str(plan.description["maximum_download_bytes"])
        response.call_on_close(close)
        return response

    @app.get("/api/files")
    def files():
        path = request.args.get("path", "")
        parts = _parts(path)
        try:
            offset = int(request.args.get("cursor", "0"))
            limit = int(request.args.get("limit", "50"))
        except ValueError:
            abort(400, "Invalid pagination")
        if not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            abort(400, "Invalid pagination")
        entries_out = []
        next_cursor = None
        try:
            fd = _open_directory(settings().data_dir, parts)
            try:
                with os.scandir(fd) as entries:
                    for index, entry in enumerate(entries):
                        if index < offset:
                            continue
                        if len(entries_out) >= limit or index - offset >= 1000:
                            next_cursor = index
                            break
                        if entry.is_symlink() or not _COMPONENT.fullmatch(entry.name):
                            continue
                        directory = entry.is_dir(follow_symlinks=False)
                        if (directory and len(parts) < 3) or (entry.is_file(follow_symlinks=False) and entry.name in LOG_NAMES):
                            info = entry.stat(follow_symlinks=False)
                            entries_out.append({"name": entry.name, "path": "/".join(parts + [entry.name]), "directory": directory, "bytes": None if directory else info.st_size, "modified": info.st_mtime})
            finally:
                os.close(fd)
        except FileNotFoundError:
            if not parts:
                return jsonify(path=path, entries=[], next_cursor=None)
            abort(404)
        except OSError:
            abort(404)
        entries_out = describe_recorded_files(settings().data_dir, entries_out)
        return jsonify(path=path, entries=entries_out, next_cursor=next_cursor)

    @app.get("/api/download/<path:value>")
    def download(value):
        root = settings().data_dir
        if not downloads.acquire(blocking=False):
            abort(429, "Two downloads are already running; try again shortly")
        lock = _read_storage(root)
        entered = False
        try:
            lock.__enter__()
            entered = True
            stream, length, filename = _snapshot_file(root, value, download_pacer)
        except BaseException as error:
            if entered:
                lock.__exit__(None, None, None)
            downloads.release()
            if isinstance(error, OSError):
                abort(404)
            raise
        closed = False
        def close():
            nonlocal closed
            if not closed:
                closed = True
                stream.close()
                lock.__exit__(None, None, None)
                downloads.release()
        def chunks():
            remaining = length
            try:
                while remaining:
                    chunk = download_pacer.read(stream, min(DOWNLOAD_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                close()
        response = Response(chunks(), mimetype="application/octet-stream")
        response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        response.content_length = length
        response.call_on_close(close)
        return response

    return app


def run_web(settings, config_path: str | Path):
    from waitress import serve
    serve(create_app(config_path), host=settings.web_host, port=settings.web_port,
          threads=6, connection_limit=24, backlog=24, channel_timeout=30,
          max_request_body_size=8192, max_request_header_size=16384,
          outbuf_overflow=65536, outbuf_high_watermark=131072,
          channel_request_lookahead=1, expose_tracebacks=False)
