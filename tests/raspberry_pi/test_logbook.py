"""Durability, provenance, and HTTP boundaries of the operator logbook."""
from datetime import datetime, timezone
import json
import sqlite3
import time

import pytest

from pendulum_pi.config import Settings, save_settings
from pendulum_pi.logbook import (LogbookError, attribution, connection_context, create_event,
                                get_event, list_events, observe_runtime, revise_event, utc)
from pendulum_pi.web import create_app


def note(**changes):
    return dict(type='note', notes='Synthetic inspection observation',
                occurred_at='2026-11-10T10:00:00Z', **changes)


@pytest.fixture
def client(tmp_path):
    config = tmp_path / 'config.json'
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'runtime', api_token='synthetic-admin-token-long-enough')
    save_settings(config, settings)
    app = create_app(config)
    app.testing = True
    return app.test_client(), settings


def test_persistent_event_and_audit_correction(tmp_path):
    event = create_event(tmp_path, note(), observed={'ip': '192.0.2.12'})
    assert event['revision'] == 1
    corrected = revise_event(tmp_path, event['id'], {
        'revision': 1, 'notes': 'Synthetic corrected observation', 'correction_reason': 'Correct transcription',
        'editor': {'station': 'Test station B'}}, observed={'ip': '192.0.2.13'})
    assert corrected['revision'] == 2
    saved = get_event(tmp_path, event['id'], revisions=True)
    assert len(saved['revisions']) == 2
    assert saved['revisions'][0]['notes'] == event['notes']
    assert saved['observed'] == event['observed']
    assert saved['correction']['observed']['ip'] == '192.0.2.13'
    with pytest.raises(LogbookError, match='changed'):
        revise_event(tmp_path, event['id'], {'revision': 1, 'notes': 'Other', 'correction_reason': 'Conflict'})
    with pytest.raises(LogbookError, match='attribution'):
        revise_event(tmp_path, event['id'], {'revision': 2, 'attribution': {'station': 'New'},
                                            'correction_reason': 'Change author'})


@pytest.mark.parametrize('patch', [
    {'type': 'unsupported'}, {'notes': ''}, {'occurred_at': '2026-11-10T10:00:00'},
    {'occurred_at': float('nan')}, {'occurred_at': True}, {'occurred_at': 10**1000},
    {'end_at': '2026-11-10T09:00:00Z'}, {'details': []}, {'details': {'x': float('inf')}},
    {'details': {'reason': []}}, {'details': {'x': [[[[[[[1]]]]]]]}},
    {'source': 'automatic'}, {'observed': {'ip': 'forged'}}, {'notes': 'x' * 4001},
    {'related_ids': ['nonexistent']}, {'attribution': {'location': {'latitude': 91, 'longitude': 0}}},
    {'attribution': {'location': {'latitude': float('nan'), 'longitude': 0}}},
    {'client_id': 'bad key'}, {'time_certainty': 'bounded'},
    {'type': 'time-set'},
    {'details': {'comparison': {'before_start': '2026-11-10T10:00:00Z'}}},
    {'details': {'comparison': {'before_start': '2026-11-10T10:00:00Z', 'before_end': '2026-11-10T09:00:00Z'}}},
    {'attribution': {'location': {'latitude': 51, 'longitude': 0, 'source': 'detected', 'accuracy': 10**1000}}},
    {'time_certainty': 'bounded', 'details': {'time_bounds': {'lower': '2026-11-10T11:00:00Z', 'upper': '2026-11-10T12:00:00Z'}}},
    {'attribution': {'location': {'latitude': True, 'longitude': 0}}},
])
def test_invalid_events_are_not_saved(tmp_path, patch):
    data = note()
    data.update(patch)
    with pytest.raises(LogbookError):
        create_event(tmp_path, data)


def test_rating_and_deferred_service_validation(tmp_path):
    with pytest.raises(LogbookError):
        create_event(tmp_path, {'type': 'rating', 'details': {'method': 'Rating nut'}})
    with pytest.raises(LogbookError):
        create_event(tmp_path, {'type': 'coa', 'details': {'reason': 'Inspection', 'checklist': {'suspension': 'Deferred'}}})
    event = create_event(tmp_path, {'type': 'coa', 'details': {'reason': 'Inspection',
                         'checklist': {'suspension': 'Deferred'}, 'deferred': 'Inspect at next dismantling'}})
    assert event['details']['checklist']['suspension'] == 'Deferred'


def test_manual_location_never_inherits_detected_accuracy():
    attr = attribution({'location': {'latitude': 51., 'longitude': -1., 'source': 'manual',
                                    'accuracy': 1, 'captured_at': '2026-01-01T00:00:00Z'}})
    assert attr['location']['source'] == 'manual'
    assert 'accuracy' not in attr['location']
    assert 'captured_at' not in attr['location']
    assert attr['location']['entered_at']
    cleared = attribution({'location': None, 'provenance': {'location': {'latitude': 51}, 'ip': 'manual'}})
    assert cleared['provenance'] == {'ip': 'manual'}


def test_idempotency_and_automatic_source_preserved(tmp_path):
    first = create_event(tmp_path, note(client_id='synthetic-client-retry'))
    again = create_event(tmp_path, note(client_id='synthetic-client-retry'))
    assert first['id'] == again['id']
    with pytest.raises(LogbookError, match='another entry'):
        create_event(tmp_path, dict(note(client_id='synthetic-client-retry'), notes='Different note'))
    auto = create_event(tmp_path, {'type': 'vibration', 'notes': 'Synthetic detector'},
                        source='automatic', source_key='synthetic-sensor:1')
    assert create_event(tmp_path, {'type': 'vibration'}, source='automatic',
                        source_key='synthetic-sensor:1')['id'] == auto['id']
    with pytest.raises(LogbookError, match='facts'):
        revise_event(tmp_path, auto['id'], {'revision': 1, 'occurred_at': '2026-01-01T00:00:00Z',
                                           'correction_reason': 'Replace detection'})


def test_overlap_intervals_backdating_and_global_unknown_state(tmp_path):
    empty = list_events(tmp_path, '2026-11-10T09:00:00Z', '2026-11-10T12:00:00Z')
    assert empty['state']['case']['value'] == 'unknown'
    opened = create_event(tmp_path, {'type': 'case-open', 'occurred_at': '2026-11-10T08:00:00Z'})
    create_event(tmp_path, {'type': 'case-close', 'occurred_at': '2026-11-10T11:00:00Z'})
    result = list_events(tmp_path, '2026-11-10T09:00:00Z', '2026-11-10T12:00:00Z')
    assert result['state']['case']['value'] == 'closed'
    assert result['intervals'][0]['event_id'] == opened['id']
    assert result['intervals'][0]['start'].startswith('2026-11-10T08:00')
    assert result['state']['clock']['value'] == 'unknown'


def test_http_context_observed_peer_and_logbook_only_no_login(client):
    web, settings = client
    context = web.get('/api/logbook/context', headers={'User-Agent': 'Synthetic browser',
                                                     'X-Forwarded-For': '192.0.2.254'}).json
    assert context['observed']['ip'] == '127.0.0.1'
    assert context['observed']['proxy_headers_present']
    response = web.post('/api/logbook/events', json=dict(note(), attribution={'ip': '192.0.2.20',
                        'browser': 'Manually described', 'station': 'Synthetic station'}),
                        headers={'Origin': 'http://localhost', 'User-Agent': 'Actual test UA'})
    assert response.status_code == 201, response.json
    event = response.json['event']
    assert event['observed']['ip'] == '127.0.0.1'
    assert event['attribution']['ip'] == '192.0.2.20'
    assert event['observed']['browser'] == 'Actual test UA'
    assert web.get('/api/logbook?start=2026-11-10T00:00:00Z&end=2026-11-11T00:00:00Z').json['events'][0]['id'] == event['id']
    assert web.get('/api/logbook/events/' + event['id'] + '?revisions=1').json['event']['revisions']
    assert web.post('/api/config', json={'logging_enabled': False}).status_code == 401
    assert (settings.data_dir / 'logbook.sqlite3').exists()
    assert not (settings.runtime_dir / 'logbook.sqlite3').exists()


def test_http_write_guard_and_bounds(client):
    web, _ = client
    assert web.post('/api/logbook/events', json=note(), headers={'Origin': 'https://elsewhere.example'}).status_code == 403
    assert web.post('/api/logbook/events', json=note(), headers={'Origin': 'http://[bad'}).status_code == 403
    assert web.post('/api/logbook/events', json=note(), headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert web.post('/api/logbook/events', data='not-json').status_code == 415
    assert web.post('/api/logbook/events', json={'type': 'note', 'notes': 'x' * 9000}).status_code == 413
    for query in ('start=nan', 'start=0&end=999999999', 'limit=0', 'limit=1001', 'limit=no', 'other=1'):
        assert web.get('/api/logbook?' + query).status_code == 400


def test_station_reference_is_optional_context_for_both_dashboard_apis(client):
    web, settings = client
    urls = ('/api/logbook', '/api/history?start=1&end=2')
    for url in urls:
        response = web.get(url)
        assert response.status_code == 200 and response.json['reference_boundary'] is None
        assert 'reference_boundary_error' not in response.json

    path = settings.data_dir.parent / 'station-reference.json'
    context = dict(schema='pendulum-station-reference.v1', occurred_at='2001-02-03T13:00:00+01:00',
                   notes='Synthetic start after inspection')
    path.write_text(json.dumps(context))
    for url in urls:
        reference = web.get(url).json['reference_boundary']
        assert reference['occurred_at'] == '2001-02-03T12:00:00.000000Z'
        assert reference['notes'] == context['notes'] and reference['source'] == 'operator-declared'
    assert web.get(urls[0]).json['events'] == []

    context['occurred_at'] = '2001-02-03T12:00:00'
    path.write_text(json.dumps(context))
    for url in urls:
        response = web.get(url)
        assert response.status_code == 200 and response.json['reference_boundary'] is None
        assert 'reference_boundary_error' in response.json


def test_runtime_observer_uses_restart_evidence_not_recording_rotation(tmp_path):
    def status(uptime, **changes):
        return dict(updated_monotonic=time.monotonic(), uptime_seconds=uptime,
                    updated_utc=utc(), boot_id='synthetic-boot', capture_stale=False,
                    logging={'session': 'recording-1'}, **changes)
    assert observe_runtime(tmp_path, status(100)) == []
    rotation = status(101)
    rotation['logging']['session'] = 'recording-2'
    assert observe_runtime(tmp_path, rotation) == []
    restarted = observe_runtime(tmp_path, status(1))
    assert [e['type'] for e in restarted] == ['service-restart']
    stale = status(2)
    stale['capture_stale'] = True
    gap = observe_runtime(tmp_path, stale)
    assert gap[0]['type'] == 'recording-gap'
    assert observe_runtime(tmp_path, stale) == []
    restart_in_gap = status(0)
    restart_in_gap['capture_stale'] = True
    restarted_again = observe_runtime(tmp_path, restart_in_gap)
    assert [e['type'] for e in restarted_again] == ['service-restart']
    assert len([e for e in list_events(tmp_path)['events'] if e['type'] == 'recording-gap']) == 1
    recovery = observe_runtime(tmp_path, status(1))
    assert recovery[0]['end_at']
    assert recovery[0]['id'] == gap[0]['id']
    saved = get_event(tmp_path, recovery[0]['id'], revisions=True)
    assert len(saved['revisions']) == 2
    assert list_events(tmp_path)['state']['clock']['value'] == 'unknown'
    ignored = status(4)
    ignored['updated_monotonic'] -= 100
    assert observe_runtime(tmp_path, ignored) == []


def test_bounded_time_found_stopped_and_repeated_opening(tmp_path):
    bounds = {'lower': '2026-11-10T09:00:00Z', 'upper': '2026-11-10T10:00:00Z'}
    event = create_event(tmp_path, {'type': 'stoppage', 'occurred_at': '2026-11-10T10:00:00Z',
                       'time_certainty': 'bounded', 'details': {'time_bounds': bounds,
                       'observation': 'Found stopped · stopping time unknown'}})
    create_event(tmp_path, {'type': 'stoppage', 'occurred_at': '2026-11-10T10:10:00Z'})
    create_event(tmp_path, {'type': 'restart', 'occurred_at': '2026-11-10T10:30:00Z'})
    result = list_events(tmp_path, '2026-11-10T09:00:00Z', '2026-11-10T11:00:00Z')
    interval = result['intervals'][0]
    assert interval['start'] == event['occurred_at']
    assert interval['onset_unknown'] is True
    assert interval['time_bounds']['lower'] == utc(bounds['lower'])


def test_connection_label_and_saved_measurement_snapshot(client, monkeypatch):
    ua = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36'
    context = connection_context('192.0.2.2', ua)
    assert context['defaults']['station'] == 'Chrome on macOS · 192.0.2.2'
    assert context['defaults']['browser'] == ua
    monkeypatch.setattr('pendulum_pi.web.saved_status', lambda settings: {
        'source': 'serial', 'capture_stale': False, 'connected': True,
        'logging': {'session': 'synthetic-session', 'active': True},
        'display': {'available': True, 'timebase': 'PPS', 'window': {'period_us': 1000000}},
        'measurement_observed_utc': '2026-11-10T10:00:00Z',
        'measurement_environment': {'temperature_c': 20},
        'analysis': {'service_stale': False, 'matches_capture_session': True}})
    web, _ = client
    saved = web.post('/api/logbook/events', json=note()).json['event']['snapshot']
    assert saved['logging']['session'] == 'synthetic-session'
    assert saved['measurement']['window']['period_us'] == 1000000
    assert saved['measurement_environment']['temperature_c'] == 20
    assert saved['analysis']['matches_capture_session'] is True


def test_ongoing_service_remains_an_interval_across_query_boundary(tmp_path):
    event = create_event(tmp_path, {'type': 'coa', 'occurred_at': '2026-11-01T12:00:00Z',
                         'details': {'reason': 'Synthetic ongoing service', 'outcome': 'In progress'}})
    # An outcome alone does not fabricate an end timestamp for a finished job.
    create_event(tmp_path, {'type': 'coa', 'occurred_at': '2026-11-01T12:00:00Z',
                 'details': {'reason': 'Synthetic finished service', 'outcome': 'Resolved after testing'}})
    result = list_events(tmp_path, '2026-11-02T00:00:00Z', '2026-11-03T00:00:00Z')
    assert [record['id'] for record in result['events']] == [event['id']]
    assert result['intervals'] == [{'event_id': event['id'], 'type': 'coa',
             'start': event['occurred_at'], 'end': None, 'open': True,
             'title': event['title'], 'time_certainty': 'exact'}]
    revise_event(tmp_path, event['id'], {'revision': 1, 'correction_reason': 'Service completed',
                 'end_at': '2026-11-02T12:00:00Z',
                 'details': {'reason': 'Synthetic service', 'outcome': 'Resolved after testing'}})
    finished = list_events(tmp_path, '2026-11-02T00:00:00Z', '2026-11-03T00:00:00Z')
    assert finished['intervals'][0]['open'] is False
    assert finished['intervals'][0]['end'] == utc('2026-11-02T12:00:00Z')


def test_global_followups_are_bounded_and_resolved_by_audited_correction(tmp_path):
    entries = [create_event(tmp_path, {'type': 'coa', 'occurred_at': '2026-11-01T12:00:00Z',
                'details': {'reason': 'Synthetic service', 'outcome': 'In progress',
                            'checklist': {'oil': 'Deferred'}, 'deferred': 'Awaiting inspection'}})
               for _ in range(21)]
    latest = create_event(tmp_path, note())
    result = list_events(tmp_path, '2026-11-02T00:00:00Z', '2026-11-03T00:00:00Z', limit=2)
    assert result['latest_entry']['id'] == latest['id']
    assert result['followups']['open_services_total'] == 21
    assert result['followups']['deferred_total'] == 21
    assert len(result['followups']['deferred']) == 20
    assert result['followups']['truncated'] is True
    revise_event(tmp_path, entries[0]['id'], {'revision': 1, 'correction_reason': 'Completed work',
                 'details': {'reason': 'Synthetic service', 'outcome': 'Resolved after testing',
                             'checklist': {'oil': 'Done'}}})
    followups = list_events(tmp_path)['followups']
    assert followups['open_services_total'] == followups['deferred_total'] == 20
    # A pre-lookup development database is backfilled once without losing events.
    with sqlite3.connect(tmp_path / 'logbook.sqlite3') as db:
        db.execute('DROP TABLE logbook_service_state')
        db.execute('PRAGMA user_version=0')
    assert list_events(tmp_path)['followups']['deferred_total'] == 20


def test_runtime_lock_wait_is_short(tmp_path):
    snapshot = dict(updated_monotonic=time.monotonic(), uptime_seconds=100,
                    updated_utc=utc(), boot_id='synthetic-boot', capture_stale=False)
    observe_runtime(tmp_path, snapshot)
    with sqlite3.connect(tmp_path / 'logbook.sqlite3') as db:
        db.execute('BEGIN IMMEDIATE')
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match='locked'):
            observe_runtime(tmp_path, snapshot)
        assert time.monotonic() - started < .7


def test_runtime_backwards_utc_recovery_does_not_leave_false_open_gap(tmp_path):
    def status(uptime, at, gap=False):
        return dict(updated_monotonic=time.monotonic(), uptime_seconds=uptime,
                    updated_utc=at, boot_id='synthetic-boot', capture_stale=gap)
    observe_runtime(tmp_path, status(100, '2026-11-10T12:00:00Z'))
    gap = observe_runtime(tmp_path, status(101, '2026-11-10T12:01:00Z', True))[0]
    recovery = observe_runtime(tmp_path, status(102, '2026-11-10T11:01:00Z'))[0]
    assert recovery['id'] == gap['id']
    assert recovery['end_at'] is None
    assert recovery['details']['recovery']['time_certainty'] == 'unknown-duration'
    assert observe_runtime(tmp_path, status(103, '2026-11-10T12:02:00Z')) == []
    assert list_events(tmp_path, '2026-11-10T12:00:00Z', '2026-11-10T13:00:00Z')['intervals'] == []
    assert len(get_event(tmp_path, gap['id'], revisions=True)['revisions']) == 2


def test_intervention_snapshot_links_known_operator_context_at_occurrence(tmp_path):
    opened = create_event(tmp_path, {'type': 'case-open', 'occurred_at': '2026-11-10T09:00:00Z'})
    # A later close must not change a backdated adjustment's observed context.
    create_event(tmp_path, {'type': 'case-close', 'occurred_at': '2026-11-10T11:00:00Z'})
    service = create_event(tmp_path, {'type': 'coa', 'occurred_at': '2026-11-10T09:30:00Z',
                           'details': {'reason': 'Synthetic inspection', 'outcome': 'In progress'}})
    adjustment = create_event(tmp_path, {'type': 'rating', 'occurred_at': '2026-11-10T10:00:00Z',
                              'details': {'method': 'Rating nut', 'change': 'Synthetic quarter turn'}})
    context = adjustment['snapshot']['operator_context']
    assert context['case']['state'] == 'open'
    assert context['case']['event_id'] == opened['id']
    assert context['clock']['state'] == 'unknown'
    assert context['service_event_ids'] == [service['id']]
    assert adjustment['related_ids'] == []
