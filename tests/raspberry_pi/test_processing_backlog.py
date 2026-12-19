"""Distinguish evidence of pending serial input from missing recordings."""
from dataclasses import replace

import pytest

from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings
from pendulum_pi.logbook import get_event, list_events, observe_runtime, utc
from pendulum_pi.results import capture_processing_status, saved_status
from pendulum_pi.transport import Reader


def transport(**changes):
    return dict(connected=True, generation=1, dropped_events=0, queued=17,
                last_enqueued_capture_candidate_monotonic=119) | changes


@pytest.mark.parametrize('changes,expected', [
    ({}, 'processing_backlog'),
    ({'connected': False}, 'no_recent_capture'),
    ({'queued': 0}, 'no_recent_capture'),
    ({'dropped_events': 1}, 'no_recent_capture'),
    ({'last_enqueued_capture_candidate_monotonic': None}, 'no_recent_capture'),
    ({'last_enqueued_capture_candidate_monotonic': 110}, 'no_recent_capture'),
    ({'last_enqueued_capture_candidate_monotonic': 121}, 'no_recent_capture'),
])
def test_fresh_enqueued_candidate_distinguishes_a_backlog(changes, expected):
    state = capture_processing_status(120, 100, 105, transport(**changes), True, 0)
    assert state['capture_state'] == expected
    assert state['capture_stale'] is True
    assert state['last_capture_age_seconds'] == 20


def test_backlog_requires_slow_input_processing_on_a_validated_connection():
    for accepted, processed, ready in ((100, 118.5, True), (100, 105, False), (None, 105, True)):
        assert capture_processing_status(
            120, accepted, processed, transport(), ready, 0)['capture_state'] == 'no_recent_capture'
    state = capture_processing_status(120, 118, 118.5, transport(), True, 0)
    assert state['capture_state'] == 'recent'
    assert state['capture_stale'] is False


def test_reader_tracks_only_enqueued_candidates_in_this_connection(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path/'logs', runtime_dir=tmp_path/'runtime')
    reader = Reader(replace(settings, queue_capacity=1))
    clock = [10]
    monkeypatch.setattr('pendulum_pi.transport.time.monotonic', lambda: clock[0])
    reader.opened()
    reader.events.get_nowait()
    reader.post('line', b'CSW,1,0,15600000,16000000,31600000,32000000,0,0,0\n')
    clock[0] = 11
    reader.post('line', b'CPS,1,16000000,2,0,9216,64,16000064,0\n')
    state = reader.snapshot()
    assert state['last_capture_candidate_monotonic'] == 11
    assert state['last_enqueued_capture_candidate_monotonic'] == 10
    assert state['dropped_events'] == 1
    reader.events.get_nowait()
    reader.opened()
    assert reader.snapshot()['last_enqueued_capture_candidate_monotonic'] is None
    reader.events.get_nowait()
    reader.post('line', b'CSW,broken', fragment=True)
    assert reader.snapshot()['last_enqueued_capture_candidate_monotonic'] is None


@pytest.mark.parametrize('changes,expected', [
    ({}, 'processing_backlog'),
    ({'generation': 2}, 'no_recent_capture'),
    ({'dropped_events': 1}, 'no_recent_capture'),
])
def test_recent_receiver_status_can_explain_stale_acquisition(changes, expected, tmp_path):
    settings = Settings(data_dir=tmp_path/'logs', runtime_dir=tmp_path)
    capture = dict(updated_monotonic=106, acquisition_started_monotonic=90, boot_id='synthetic-boot',
                   ready=True, connected=True, capture_stale=False, last_capture_age_seconds=6,
                   last_accepted_capture_monotonic=100, last_processed_input_monotonic=105,
                   handled_receiver_queue_drops=0,
                   transport=transport(last_enqueued_capture_candidate_monotonic=105))
    receiver = dict(updated_monotonic=119, acquisition_started_monotonic=90, boot_id='synthetic-boot',
                    transport=transport(**changes))
    atomic_json(tmp_path/'status.json', capture)
    atomic_json(tmp_path/'receiver.json', receiver)
    combined = saved_status(settings, now=120)
    assert combined['capture_state'] == expected
    assert combined['updated_monotonic'] == 106
    assert combined['last_capture_age_seconds'] == 6
    receiver['acquisition_started_monotonic'] = 100
    atomic_json(tmp_path/'receiver.json', receiver)
    assert 'capture_state' not in saved_status(settings, now=120)

    newer_capture = capture | {'updated_monotonic': 120, 'capture_state': 'processing_backlog',
                               'capture_stale': True, 'last_capture_age_seconds': 20}
    atomic_json(tmp_path/'status.json', newer_capture)
    older_receiver = receiver | {'acquisition_started_monotonic': 90,
                                 'transport': transport(dropped_events=1)}
    atomic_json(tmp_path/'receiver.json', older_receiver)
    assert saved_status(settings, now=120)['capture_state'] == 'processing_backlog'

    atomic_json(tmp_path/'status.json', capture | {'transport': transport(dropped_events=1)})
    assert saved_status(settings, now=120)['capture_state'] == 'no_recent_capture'


@pytest.mark.parametrize('existing_gap', [False, True])
def test_logbook_uses_matched_receiver_backlog_during_a_stale_main_status(tmp_path, monkeypatch, existing_gap):
    settings = Settings(data_dir=tmp_path/'logs', runtime_dir=tmp_path/'runtime')
    clock = [100]
    start = 1767225600
    monkeypatch.setattr('pendulum_pi.logbook.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('pendulum_pi.logbook.time.time', lambda: start + clock[0])
    old_snapshot = dict(updated_monotonic=100, uptime_seconds=100,
                        updated_utc=start, boot_id='previous-synthetic-boot', capture_stale=False)
    assert observe_runtime(settings.data_dir, old_snapshot) == []
    if existing_gap:
        clock[0] = 101
        gap, = observe_runtime(settings.data_dir, old_snapshot | dict(
            updated_monotonic=101, uptime_seconds=101, updated_utc=start + 1, capture_stale=True))

    # The acquisition is wedged and indicates a different boot and uptime.
    # Those details cannot establish the current restart or recording state.
    capture = dict(updated_monotonic=106, acquisition_started_monotonic=90, boot_id='synthetic-boot',
                   uptime_seconds=16, updated_utc=start + 6, capture_stale=False,
                   logging={'enabled': True, 'active': False}, ready=True,
                   last_accepted_capture_monotonic=105, last_processed_input_monotonic=105,
                   handled_receiver_queue_drops=0,
                   transport=transport(last_enqueued_capture_candidate_monotonic=105))
    receiver = dict(updated_monotonic=119, acquisition_started_monotonic=90,
                    boot_id='synthetic-boot', transport=transport())
    atomic_json(settings.runtime_dir/'status.json', capture)
    clock[0] = 120

    # Fresh transport from the wrong connection and matching transport older
    # than the freshness bound cannot qualify the independent observation.
    atomic_json(settings.runtime_dir/'receiver.json', receiver | {'transport': transport(generation=2)})
    assert observe_runtime(settings.data_dir, saved_status(settings)) == []
    atomic_json(settings.runtime_dir/'receiver.json', receiver | {
        'updated_monotonic': 114, 'transport': transport(last_enqueued_capture_candidate_monotonic=114)})
    expired = saved_status(settings, now=118)
    assert expired['receiver_backlog_observed_monotonic'] == 114
    assert observe_runtime(settings.data_dir, expired) == []
    atomic_json(settings.runtime_dir/'receiver.json', receiver)
    earlier = saved_status(settings)
    assert earlier['receiver_backlog_observed_monotonic'] == 119
    event, = observe_runtime(settings.data_dir, saved_status(settings))
    assert event['type'] == 'processing-lag'
    assert event['details']['receiver_observed_monotonic'] == 119
    assert event['occurred_at'] == utc(start + 120)
    assert observe_runtime(settings.data_dir, saved_status(settings)) == []
    if existing_gap:
        assert get_event(settings.data_dir, gap['id'])['end_at'] is None

    # Once a fresh main status arrives it can establish the restart, while a
    # continuing backlog keeps the existing gap open and marker deduplicated.
    new_capture = capture | dict(updated_monotonic=126, uptime_seconds=36,
                                 updated_utc=start + 126, capture_stale=True,
                                 capture_state='processing_backlog',
                                 logging={'enabled': True, 'active': True})
    clock[0] = 126
    atomic_json(settings.runtime_dir/'status.json', new_capture)
    assert [item['type'] for item in observe_runtime(settings.data_dir, saved_status(settings))] == [
        'service-restart']
    if existing_gap:
        assert get_event(settings.data_dir, gap['id'])['end_at'] is None

    clock[0] = 127
    atomic_json(settings.runtime_dir/'status.json', new_capture | dict(
        updated_monotonic=127, updated_utc=start + 127, uptime_seconds=37,
        capture_stale=False, capture_state='recent'))
    recovered = observe_runtime(settings.data_dir, saved_status(settings))
    if existing_gap:
        assert recovered[0]['id'] == gap['id']
        assert recovered[0]['end_at']
    else:
        assert recovered == []


def test_logbook_tracks_lag_separately_and_keeps_reported_losses_visible(tmp_path, monkeypatch):
    clock = [100]
    monkeypatch.setattr('pendulum_pi.logbook.time.monotonic', lambda: clock[0])

    def snapshot(offset, **changes):
        clock[0] += 1
        return dict(updated_monotonic=clock[0], uptime_seconds=clock[0] - 90,
                    updated_utc=1767225600 + offset, boot_id='synthetic-boot',
                    capture_stale=False, capture_state='recent',
                    logging={'enabled': True, 'active': True},
                    transport=transport()) | changes

    lag = dict(capture_stale=True, capture_state='processing_backlog',
               capture_processing_lag_seconds=14, last_enqueued_capture_age_seconds=.1)
    assert observe_runtime(tmp_path, snapshot(0)) == []
    observed = observe_runtime(tmp_path, snapshot(1, **lag))
    assert [entry['type'] for entry in observed] == ['processing-lag']
    assert observe_runtime(tmp_path, snapshot(2, **lag)) == []
    loss = snapshot(3, **lag, transport=transport(dropped_events=1))
    gap, = observe_runtime(tmp_path, loss)
    assert gap['type'] == 'recording-gap'
    assert gap['details']['loss_increments'] == {'receiver_queue_drops': 1}
    assert observe_runtime(tmp_path, loss) == []
    assert observe_runtime(tmp_path, snapshot(4, **lag, transport=transport(dropped_events=1))) == []
    recovered, = observe_runtime(tmp_path, snapshot(5, transport=transport(dropped_events=1)))
    assert recovered['id'] == gap['id']
    assert recovered['end_at']
    assert {entry['type'] for entry in list_events(tmp_path, 1767225599, 1767225606)['events']} == {'processing-lag', 'recording-gap'}


@pytest.mark.parametrize('fault', [
    {'stopped': True},
    {'logging': {'enabled': True, 'active': False}},
    {'logging': {'enabled': True, 'active': True, 'error': 'synthetic recorder fault'}},
    {'capture_state': 'no_recent_capture'},
])
def test_logbook_keeps_interruptions_visible_with_backlog(tmp_path, monkeypatch, fault):
    clock = [100]
    monkeypatch.setattr('pendulum_pi.logbook.time.monotonic', lambda: clock[0])
    setup = dict(updated_monotonic=100, uptime_seconds=10, updated_utc=1767225600,
                 boot_id='synthetic-boot', capture_stale=False)
    assert observe_runtime(tmp_path, setup) == []
    clock[0] = 101
    interrupted = setup | dict(updated_monotonic=101, updated_utc=1767225601,
                               uptime_seconds=11, capture_stale=True,
                               capture_state='processing_backlog') | fault
    gap, = observe_runtime(tmp_path, interrupted)
    assert gap['type'] == 'recording-gap'
