"""Combine independent capture health with the latest saved analysis result."""
from __future__ import annotations

from copy import deepcopy
import math
import json
import time


def read_mapping(path, default=None):
    try:
        with path.open('rb') as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return default
        value = json.loads(raw)
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def elapsed(now, at):
    if type(at) not in (int, float):
        return None
    try:
        value = now - at
        return value if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


CAPTURE_FRESH_SECONDS = 10
MIN_PROCESSING_BACKLOG_SECONDS = 1
RECEIVER_STATUS_FRESH_SECONDS = 5


def capture_processing_status(now, accepted, processed, transport, ready, known_drops):
    """Classify stale measurements using independent, unprocessed receiver evidence."""
    capture_age = elapsed(now, accepted)
    candidate = transport.get('last_enqueued_capture_candidate_monotonic')
    candidate_age = elapsed(now, candidate)
    processing_lag = elapsed(candidate, processed) if candidate_age is not None else None
    stale = capture_age is None or capture_age >= CAPTURE_FRESH_SECONDS
    queued = transport.get('queued')
    backlog = (stale and capture_age is not None and ready and transport.get('connected') is True
               and candidate_age is not None and candidate_age < CAPTURE_FRESH_SECONDS
               and processing_lag is not None and processing_lag >= MIN_PROCESSING_BACKLOG_SECONDS
               and type(queued) is int and queued > 0
               and type(known_drops) is int and transport.get('dropped_events') == known_drops)
    return {
        'capture_state': ('processing_backlog' if backlog else
                          'no_recent_capture' if stale else 'recent'),
        'capture_stale': stale,
        'last_capture_age_seconds': capture_age,
        'last_enqueued_capture_age_seconds': candidate_age,
        'capture_processing_lag_seconds': processing_lag,
    }


def saved_status(settings, *, now=None):
    capture = read_mapping(settings.runtime_dir / 'status.json', {}) or {}
    capture = dict(capture)
    receiver = read_mapping(settings.runtime_dir / 'receiver.json', {}) or {}
    saved = read_mapping(settings.runtime_dir / 'analysis.json', {}) or {}
    point = saved.get('result') or {}
    point = point if isinstance(point, dict) else {}
    if point and (point.get('boot_id') != capture.get('boot_id') or
                  point.get('logging', {}).get('session') != capture.get('logging', {}).get('session')):
        # Capture may rotate and analysis catch up between the two reads. Retry
        # capture once; persistent mismatches still mask the old measurements.
        capture = dict(read_mapping(settings.runtime_dir / 'status.json', {}) or {})
    capture.pop('receiver_backlog_observed_monotonic', None)
    thingspeak = read_mapping(settings.runtime_dir / 'thingspeak' / 'status.json', {}) or {}
    # Producers can publish during these reads. Sample time afterwards so a
    # fresh publication cannot appear to be in the future; honour fixed cutoffs.
    now = time.monotonic() if now is None else now
    receiver_age = elapsed(now, receiver.get('updated_monotonic'))
    capture_status_age = elapsed(now, capture.get('updated_monotonic'))
    if (receiver.get('boot_id') == capture.get('boot_id') and receiver_age is not None
            and receiver_age <= RECEIVER_STATUS_FRESH_SECONDS):
        capture['receiver'] = receiver
        start = capture.get('acquisition_started_monotonic')
        status_transport = capture.get('transport')
        current_transport = receiver.get('transport')
        if (capture_status_age is not None and receiver_age <= capture_status_age
                and type(start) in (int, float) and receiver.get('acquisition_started_monotonic') == start
                and not capture.get('stopped') and isinstance(status_transport, dict)
                and isinstance(current_transport, dict)):
            # Keep the last validated measurement age and service heartbeat
            # independent of what the reader is currently able to receive.
            ready = (capture.get('ready') is True
                     and current_transport.get('generation') == status_transport.get('generation'))
            state = capture_processing_status(
                now, capture.get('last_accepted_capture_monotonic'),
                capture.get('last_processed_input_monotonic'), current_transport, ready,
                capture.get('handled_receiver_queue_drops'))
            capture.update({key: state[key] for key in (
                'capture_state', 'last_enqueued_capture_age_seconds', 'capture_processing_lag_seconds')})
            if state['capture_state'] == 'processing_backlog':
                capture['receiver_backlog_observed_monotonic'] = receiver['updated_monotonic']
    matching = (point.get('boot_id') == capture.get('boot_id') and
                point.get('logging', {}).get('session') == capture.get('logging', {}).get('session'))
    age = elapsed(now, point.get('updated_monotonic')) if point else None
    valid_age = age is not None and math.isfinite(age) and age >= 0
    health = saved.get('health')
    analysis = dict(health) if isinstance(health, dict) else {}
    heartbeat_age = elapsed(now, saved.get('published_monotonic'))
    analysis.update(result_age_seconds=age if valid_age else None,
                    service_stale=heartbeat_age is None or heartbeat_age > 10,
                    matches_capture_session=bool(matching and point),
                    data_through_utc=point.get('updated_utc'))
    display = deepcopy(point.get('display') or {}) if matching else {}
    if not matching or not valid_age or age >= 10 or analysis['service_stale']:
        display.update(stale=True)
        if isinstance(display.get('forecast'), dict):
            display['forecast'].update(stale=True, next=None)
    capture['thingspeak'] = thingspeak
    capture.update(display=display, analysis=analysis,
                   history=point.get('history', {}), mean_checkpoint=point.get('mean_checkpoint', {}),
                   measurement_environment=point.get('environment', {}),
                   measurement_observed_utc=point.get('updated_utc'),
                   measurement_observed_monotonic=point.get('updated_monotonic'),
                   measurement_time_health=point.get('time_health', {}))
    return capture
