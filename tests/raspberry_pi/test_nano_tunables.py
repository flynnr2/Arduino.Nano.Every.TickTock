"""Synthetic readback traffic exercises the shared UART command coordinator."""
import json
from pathlib import Path
import re
import time

import pytest

from pendulum_pi.commands import AUTOMATIC_READ_INTERVAL_SECONDS, Commands, NANO_TUNABLES
from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings
from pendulum_pi.protocol import SCHEMAS, decode
from pendulum_pi.service import Acquisition
from pendulum_pi.transport import Input, Reader


@pytest.fixture
def clock(monkeypatch):
    value = [1000.]
    monkeypatch.setattr('pendulum_pi.commands.time.monotonic', lambda: value[0])
    return value


@pytest.fixture
def coordinator(tmp_path, clock):
    settings = Settings(data_dir=tmp_path / 'logs', runtime_dir=tmp_path / 'runtime', min_free_mb=0)
    reader = Reader(settings)
    reader.opened()
    reader.events.get_nowait()
    reader.ready.set()
    return Commands(settings.runtime_dir, reader), reader


def reply(commands, reader, value, *, action='get'):
    request = dict(commands.pending)
    assert reader.commands.get_nowait() == (request['id'], request['command'], reader.generation)
    sent = time.monotonic()
    commands.transport_event(Input('command_sent', mono=sent, generation=reader.generation,
                                   command_id=request['id']))
    key = request['command'].split()[1]
    raw = f'STS,OK,{action},{key},{value}\n'.encode()
    commands.observe(decode(raw), Input('line', raw, mono=sent + .001, generation=reader.generation))


def snapshot(commands, reader):
    return commands.tunables_snapshot(generation=reader.generation, connected=reader.connected, ready=True)


SETTINGS_REPORT = (b'STS,PROGRESS_UPDATE,settings,1,42,1,4,2,0,600,500,-123456,789,0,'
                   b'3,8,50,150,175,600,30,300,900,5,60000,2200,2200,2000,60000,120000\n')


def observe_status(commands, reader, raw=SETTINGS_REPORT):
    commands.observe(decode(raw), Input('line', raw, mono=time.monotonic(), generation=reader.generation))


@pytest.mark.parametrize('profile,mode,name', [(4, 2, 'ZED-F9T'), (6, 0, 'MAX-M8Q')])
def test_commissioning_report_waits_for_validation_without_queuing_commands(coordinator, profile, mode, name):
    commands, reader = coordinator
    observe_status(commands, reader, SETTINGS_REPORT.replace(b',1,4,2,0,', f',1,{profile},{mode},0,'.encode()))
    assert commands.tunables_snapshot(generation=1, connected=True, ready=False)['commissioning'] == {}
    state = snapshot(commands, reader)
    commissioning = state['commissioning']
    assert {key: item['value'] for key, item in commissioning.items()} == {
        'opticalBlockedHigh': 1, 'receiverProfile': profile, 'receiverTimingMode': mode,
        'externalPpsQualified': 0, 'surveyMinSeconds': 600, 'positionAccuracyCm': 500,
        'fixedXcm': -123456, 'fixedYcm': 789, 'fixedZcm': 0,
    }
    assert commissioning['receiverProfile']['display'] == name
    assert commissioning['fixedXcm'] == {'label': 'Fixed ECEF X', 'value': -123456, 'display': '-123456 cm'}
    assert state['values'] == {} and not state['fresh']
    assert commands.pending is None and reader.commands.empty()
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'
    reply(commands, reader, 6)
    assert snapshot(commands, reader)['commissioning'] == commissioning


@pytest.mark.parametrize('invalid', [
    SETTINGS_REPORT.replace(b'settings,1,', b'settings,2,'),
    SETTINGS_REPORT.replace(b',42,', b',4294967296,'),
    SETTINGS_REPORT.replace(b',-123456,', b',-700000001,'),
    SETTINGS_REPORT.replace(b',-123456,', b',-1.0,'),
    SETTINGS_REPORT.replace(b',1,4,2,0,', b',1,7,2,0,'),
    SETTINGS_REPORT.replace(b',120000', b''),
    SETTINGS_REPORT.replace(b',120000', b',0'),
])
def test_invalid_commissioning_report_does_not_publish_current_values(coordinator, invalid):
    commands, reader = coordinator
    observe_status(commands, reader)
    assert snapshot(commands, reader)['commissioning']
    observe_status(commands, reader, invalid)
    assert snapshot(commands, reader)['commissioning'] == {}


def test_commissioning_report_clears_at_connection_and_nano_reset_boundaries(coordinator):
    commands, reader = coordinator
    observe_status(commands, reader)
    for marker in (b'STS,PROGRESS_UPDATE,rstfr,boot_seq=1\n',
                   b'STS,PROGRESS_UPDATE,Begin setup() ...\n'):
        observe_status(commands, reader, marker)
        assert snapshot(commands, reader)['commissioning'] == {}
        observe_status(commands, reader)
    reader.closed()
    assert snapshot(commands, reader)['commissioning'] == {}
    reader.opened()
    assert snapshot(commands, reader)['commissioning'] == {}
    commands.interrupted('new connection')
    observe_status(commands, reader)
    assert snapshot(commands, reader)['commissioning']
    commands.interrupted('invalid metadata')
    assert snapshot(commands, reader)['commissioning'] == {}


def test_retired_tunable_is_readable_but_not_mutable():
    from pendulum_pi.commands import validate_command

    meta = NANO_TUNABLES['ppsMetrologyGraceMs']
    assert meta['mutable'] is False and 'requires' not in meta
    assert validate_command('get ppsMetrologyGraceMs') == 'get ppsMetrologyGraceMs'
    with pytest.raises(ValueError, match='read-only'):
        validate_command('set ppsMetrologyGraceMs 120000')
    with pytest.raises(ValueError, match='read-only'):
        validate_command('set PPSMETROLOGYGRACEMS 120000')
    assert NANO_TUNABLES['ppsFastShift'].get('mutable', True) is True


def test_catalog_matches_firmware_registry_and_ranges():
    firmware_source = Path(__file__).resolve().parents[2] / 'Nano.Every/src'
    header = (firmware_source / 'PendulumCommands.h').read_text()
    registry = (firmware_source / 'TunableRegistry.cpp').read_text()
    config = (firmware_source / 'Config.h').read_text()
    names = dict(re.findall(r'char (PARAM_PPS_\w+)\[\] = "(\w+)"', header))
    limits = {name: int(value) for name, value in re.findall(
        r'\bconstexpr\s+\w+\s+(PPS_\w+_(?:MIN|MAX))\s*=\s*(\d+)[uUlL]*\s*;', config)}

    def limit(token):
        return int(token) if token.isdecimal() else limits[token]

    firmware = {names[param]: (limit(low), limit(high))
                for param, low, high in re.findall(
                    r'TUNABLE\(\s*(PARAM_PPS_\w+)\s*,\s*"[^"]*"\s*,\s*\w+\s*,'
                    r'\s*(\w+)\s*,\s*(\w+)\s*,\s*\w+\s*\)', registry)}
    retired = {names[key] for key in re.findall(r'TUNABLE\((PARAM_PPS_\w+),[^\n]*, Retired\)', registry)}
    assert retired == {key for key, meta in NANO_TUNABLES.items() if not meta.get('mutable', True)}
    assert len(firmware) == 16
    assert {key: (meta['min'], meta['max']) for key, meta in NANO_TUNABLES.items()} == firmware
    assert all(meta['min'] <= meta['default'] <= meta['max'] for meta in NANO_TUNABLES.values())


def test_automatic_reads_all_values_once_without_creating_user_results(coordinator, clock):
    commands, reader = coordinator
    for key, meta in NANO_TUNABLES.items():
        commands.poll(True, automatic_readback=True)
        assert commands.pending['command'] == 'get ' + key
        reply(commands, reader, meta['default'])
        clock[0] += AUTOMATIC_READ_INTERVAL_SECONDS
    for _ in range(3):
        clock[0] += 3600
        commands.poll(True, automatic_readback=True)
    state = snapshot(commands, reader)
    assert state['values'] == {key: meta['default'] for key, meta in NANO_TUNABLES.items()}
    assert state['state'] == 'ready' and state['fresh'] and state['complete']
    assert state['age_seconds'] >= 0 and not state['errors']
    assert reader.commands.empty() and commands.pending is None
    assert not list((commands.runtime / 'results').glob('*.json'))
    commands.interrupted('same connection metadata recovery')
    commands.poll(True, automatic_readback=True)
    assert reader.commands.empty()  # A recovery must not repeat the batch.
    reader.opened()
    reader.events.get_nowait()
    commands.interrupted('new connection')
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'


def test_automatic_reads_wait_five_seconds_between_actual_sends(coordinator, clock):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    # Queue-to-wire latency also counts: spacing starts at actual transmission.
    clock[0] += 2
    reply(commands, reader, 3)
    for delta in (0, 1, 3.999):
        clock[0] = 1002 + delta
        commands.poll(True, automatic_readback=True)
        assert commands.pending is None and reader.commands.empty()
    clock[0] = 1007
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsSlowShift'


def test_receive_backlog_suppresses_automatic_reads_but_not_manual_commands(coordinator):
    commands, reader = coordinator
    reader.events.put(Input('line', b'CPS,1,16000000,2,0,9216,64,16000064,0\n'))
    commands.poll(True, automatic_readback=True)
    assert commands.pending is None and reader.commands.empty()
    ident = 'c' * 32
    atomic_json(commands.runtime / 'commands' / (ident + '.json'), {
        'id': ident, 'command': 'get ppsSlowShift', 'created_monotonic': time.monotonic()})
    commands.poll(True, automatic_readback=True)
    assert commands.pending['id'] == ident
    reply(commands, reader, 8)
    reader.events.get_nowait()
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'


def test_user_commands_take_priority_and_set_ack_updates_readback(coordinator):
    commands, reader = coordinator
    ident = 'a' * 32
    atomic_json(commands.runtime / 'commands' / (ident + '.json'), {
        'id': ident, 'command': 'set ppsFastShift 6', 'created_monotonic': time.monotonic()})
    commands.poll(True, automatic_readback=True)
    assert commands.pending['id'] == ident
    reply(commands, reader, 6, action='set')
    assert snapshot(commands, reader)['values'] == {'ppsFastShift': 6}
    assert json.loads((commands.runtime / 'results' / (ident + '.json')).read_text())['state'] == 'ok'
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsSlowShift'


def test_readback_requires_matching_sent_ack_and_valid_value(coordinator):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    request = commands.pending
    good = decode(b'STS,OK,get,ppsFastShift,6\n')
    commands.observe(good, Input('line', mono=time.monotonic(), generation=1))
    assert not commands.tunable_values
    sent = time.monotonic()
    commands.transport_event(Input('command_sent', mono=sent, generation=1, command_id=request['id']))
    for record, mono, generation in (
        (good, sent - 1, 1), (good, sent + 1, 2),
        (decode(b'STS,OK,get,ppsSlowShift,8\n'), sent + 1, 1),
        (decode(b'STS,PROGRESS_UPDATE,ppsFastShift,3\n'), sent + 1, 1),
        (decode(b'STS,OK,get,ppsFastShift,999\n'), sent + 1, 1),
        (decode(b'STS,OK,get,ppsFastShift,NaN\n'), sent + 1, 1),
    ):
        commands.observe(record, Input('line', mono=mono, generation=generation))
        assert not commands.tunable_values and commands.pending
    commands.observe(good, Input('line', mono=sent + 1, generation=1))
    assert commands.tunable_values == {'ppsFastShift': 6}
    assert commands.pending is None
    # Delayed diagnostic or unsolicited replies cannot overwrite a confirmed value.
    commands.observe(decode(b'STS,OK,get,ppsFastShift,3\n'), Input('line', mono=sent + 2, generation=1))
    assert commands.tunable_values == {'ppsFastShift': 6}


def test_readback_timeout_is_reported_once_without_reconnect_or_capture_gate(coordinator, monkeypatch):
    commands, reader = coordinator
    clock = [100.]
    monkeypatch.setattr('pendulum_pi.commands.time.monotonic', lambda: clock[0])
    commands.poll(True, automatic_readback=True)
    reader.commands.get_nowait()
    clock[0] = 111.
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'emit meta' and commands.pending['fence']
    state = snapshot(commands, reader)
    assert 'ppsFastShift' in state['errors'] and not state['complete']
    assert state['fence'] == 'queued'
    assert state['automatic_stopped'] and state['error']
    assert not reader.reconnect.is_set() and reader.ready.is_set() and not commands.blocked
    assert 'ppsFastShift' in commands.readback_attempted


@pytest.mark.parametrize('action', ['get', 'set'])
@pytest.mark.parametrize('timed_out_kind', ['automatic', 'manual'])
def test_timeout_fence_drains_late_responses_before_manual_commands(coordinator, action, timed_out_kind):
    commands, reader = coordinator
    if timed_out_kind == 'manual':
        atomic_json(commands.runtime / 'commands' / ('f' * 32 + '.json'), {
            'id': 'f' * 32, 'command': 'get ppsFastShift', 'created_monotonic': time.monotonic()})
    commands.poll(True, automatic_readback=True)
    reader.commands.get_nowait()
    commands.pending['started'] -= 11
    ident = 'a' * 32
    atomic_json(commands.runtime / 'commands' / (ident + '.json'), {
        'id': ident, 'command': f'{action} ppsFastShift' + (' 6' if action == 'set' else ''),
        'created_monotonic': time.monotonic()})
    commands.poll(True, automatic_readback=True)
    fence = commands.pending
    assert reader.ready.is_set() and not reader.reconnect.is_set()
    if timed_out_kind == 'manual':
        timed_out = json.loads((commands.runtime / 'results' / ('f' * 32 + '.json')).read_text())
        assert timed_out['state'] == 'timeout'
    assert reader.commands.get_nowait() == (fence['id'], 'emit meta', 1)
    good = decode(b'STS,OK,emit,meta\n')
    commands.observe(good, Input('line', mono=time.monotonic(), generation=1))
    assert commands.pending is fence  # Cannot accept a reply before transmission.
    sent = time.monotonic()
    commands.transport_event(Input('command_sent', mono=sent, generation=1, command_id=fence['id']))
    for raw in (b'STS,INVALID_PARAM,unknown parameter\n', b'STS,INTERNAL_ERROR,old read\n',
                b'STS,OK,get,ppsFastShift,3\n', b'STS,OK,emit,meta,extra\n'):
        commands.observe(decode(raw), Input('line', mono=sent + .001, generation=1))
        commands.poll(True, automatic_readback=True)
        assert commands.pending is fence and reader.commands.empty()
        assert not commands.tunable_values
        assert not (commands.runtime / 'results' / (ident + '.json')).exists()
    commands.observe(good, Input('line', mono=sent - 1, generation=1))
    commands.observe(good, Input('line', mono=sent + .001, generation=2))
    assert commands.pending is fence
    commands.observe(good, Input('line', mono=sent + .001, generation=1))
    assert commands.pending is None and snapshot(commands, reader)['fence'] == 'ok'
    commands.poll(True, automatic_readback=True)
    assert commands.pending['id'] == ident
    reply(commands, reader, 6, action=action)
    assert json.loads((commands.runtime / 'results' / (ident + '.json')).read_text())['state'] == 'ok'
    assert snapshot(commands, reader)['values'] == {'ppsFastShift': 6}
    commands.poll(True, automatic_readback=True)
    assert commands.pending is None and reader.commands.empty()
    assert snapshot(commands, reader)['state'] == 'partial'
    assert snapshot(commands, reader)['automatic_stopped']


def test_fence_timeout_blocks_commands_for_generation_without_interrupting_capture(coordinator):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    reader.commands.get_nowait()
    commands.pending['started'] -= 11
    commands.poll(True, automatic_readback=True)
    fence = commands.pending
    reader.commands.get_nowait()
    commands.transport_event(Input('command_sent', mono=time.monotonic(), generation=1, command_id=fence['id']))
    commands.pending['started'] -= 11
    commands.poll(True, automatic_readback=True)
    state = snapshot(commands, reader)
    assert state['state'] == 'blocked' and state['fence'] == 'timeout'
    assert 'Commands paused' in state['error']
    assert commands.pending is None and commands.blocked
    assert not reader.reconnect.is_set() and reader.ready.is_set()
    ident = 'b' * 32
    atomic_json(commands.runtime / 'commands' / (ident + '.json'), {
        'id': ident, 'command': 'set ppsFastShift 6', 'created_monotonic': time.monotonic()})
    commands.poll(True, automatic_readback=True)
    result = json.loads((commands.runtime / 'results' / (ident + '.json')).read_text())
    assert result['state'] == 'error' and 'not sent' in result['response']
    assert reader.commands.empty()
    # Recovery within the same transport generation cannot remove this fence.
    commands.interrupted('invalid metadata')
    commands.poll(True, automatic_readback=True)
    assert snapshot(commands, reader)['state'] == 'blocked' and reader.commands.empty()
    reader.opened()
    reader.events.get_nowait()
    commands.interrupted('serial reconnected')
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'
    assert snapshot(commands, reader)['state'] == 'reading'


def test_fence_transport_error_blocks_generation(coordinator):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    reader.commands.get_nowait()
    commands.pending['started'] -= 11
    commands.poll(True, automatic_readback=True)
    fence = commands.pending
    reader.commands.get_nowait()
    commands.transport_event(Input('command_error', mono=time.monotonic(), generation=1,
                                   command_id=fence['id'], detail='short write'))
    assert commands.pending is None
    assert snapshot(commands, reader)['state'] == 'blocked'
    assert snapshot(commands, reader)['fence'] == 'error'
    assert reader.ready.is_set() and not reader.reconnect.is_set()


@pytest.mark.parametrize('failure', ['ack_error', 'transport_error'])
def test_first_failed_automatic_read_stops_batch_but_manual_reads_work(coordinator, clock, failure):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    request = commands.pending
    reader.commands.get_nowait()
    commands.transport_event(Input('command_sent', mono=clock[0], generation=1, command_id=request['id']))
    if failure == 'ack_error':
        commands.observe(decode(b'STS,INVALID_PARAM,unknown parameter\n'),
                         Input('line', mono=clock[0], generation=1))
    else:
        commands.transport_event(Input('command_error', mono=clock[0], generation=1,
                                       command_id=request['id'], detail='write failed'))
    assert commands.pending is None and snapshot(commands, reader)['automatic_stopped']
    assert snapshot(commands, reader)['state'] == 'partial' and snapshot(commands, reader)['error']
    clock[0] += 100
    commands.poll(True, automatic_readback=True)
    assert reader.commands.empty()
    ident = 'd' * 32
    atomic_json(commands.runtime / 'commands' / (ident + '.json'), {
        'id': ident, 'command': 'get ppsFastShift', 'created_monotonic': clock[0]})
    commands.poll(True, automatic_readback=True)
    reply(commands, reader, 6)
    assert snapshot(commands, reader)['values'] == {'ppsFastShift': 6}
    assert snapshot(commands, reader)['automatic_stopped']
    commands.interrupted('metadata recovery')
    commands.poll(True, automatic_readback=True)
    assert reader.commands.empty() and snapshot(commands, reader)['automatic_stopped']
    assert reader.ready.is_set() and not reader.reconnect.is_set()
    reader.opened()
    reader.events.get_nowait()
    commands.interrupted('new connection')
    commands.poll(True, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'
    assert not snapshot(commands, reader)['automatic_stopped']


def test_readback_clears_on_disconnect_and_hides_reconnect_backlog(coordinator):
    commands, reader = coordinator
    commands.poll(True, automatic_readback=True)
    reply(commands, reader, 6)
    reader.opened()
    reader.events.get_nowait()
    assert snapshot(commands, reader)['values'] == {}
    assert not snapshot(commands, reader)['fresh']
    commands.interrupted('serial reconnected')
    assert commands.tunable_values == {} and commands.readback_attempted == set()
    commands.poll(True, generation=1, automatic_readback=True)
    assert reader.commands.empty()
    commands.poll(True, generation=2, automatic_readback=True)
    assert commands.pending['command'] == 'get ppsFastShift'
    reader.closed()
    assert snapshot(commands, reader)['state'] == 'disconnected'
    assert snapshot(commands, reader)['values'] == {}


@pytest.mark.parametrize('source', ['replay', 'demo'])
def test_no_automatic_commands_for_non_serial_sources(coordinator, source):
    commands, reader = coordinator
    reader.source = source
    observe_status(commands, reader)
    commands.poll(True, automatic_readback=True)
    assert reader.commands.empty()
    assert snapshot(commands, reader)['state'] == 'unavailable'
    assert snapshot(commands, reader)['commissioning'] == {}


@pytest.mark.parametrize('timed_out_kind', ['automatic', 'manual'])
def test_acquisition_publishes_readback_without_changing_capture_contract(tmp_path, clock, timed_out_kind):
    settings = Settings(data_dir=tmp_path / 'logs', runtime_dir=tmp_path / 'runtime', min_free_mb=0)
    app = Acquisition(settings)
    app.reader.opened()
    app.reader.events.get_nowait()
    try:
        cfg = b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=synthetic-test\n'
        metadata = [cfg] + [(','.join(['SCH', tag, ident, *names]) + '\n').encode()
                            for tag, (ident, names) in SCHEMAS.items()]
        app.process(Input('line', SETTINGS_REPORT, mono=clock[0], generation=1))
        assert not app.snapshot()['nano_tunables']['commissioning']
        for raw in metadata:
            app.process(Input('line', raw, mono=time.monotonic(), generation=1))
        assert app.snapshot()['nano_tunables']['commissioning']['fixedXcm']['value'] == -123456
        app.process(Input('line', b'CSW,1,0,15600000,16000000,31600000,32000000,0,0,0\n',
                          mono=clock[0], generation=1))
        app.process(Input('line', b'CPS,1,16000000,2,0,9216,64,16000064,0\n',
                          mono=clock[0], generation=1))
        app.periodic(force=True)
        assert app.snapshot()['nano_tunables']['pending'] == 'ppsFastShift'
        request = app.commands.pending
        app.reader.commands.get_nowait()
        sent = time.monotonic()
        app.process(Input('command_sent', mono=sent, generation=1, command_id=request['id']))
        app.process(Input('line', b'STS,OK,get,ppsFastShift,6\n', mono=sent + .001, generation=1))
        assert app.snapshot()['nano_tunables']['values'] == {'ppsFastShift': 6}
        assert app.snapshot()['ready'] and app.counters['accepted_CSW'] == 1
        assert app.counters['malformed'] == 0
        clock[0] += 5
        app.process(Input('line', b'CSW,2,32000000,47600000,48000000,63600000,64000000,0,0,0\n',
                          mono=clock[0], generation=1))
        app.process(Input('line', b'CPS,2,32000000,2,0,18432,64,32000064,0\n',
                          mono=clock[0], generation=1))
        if timed_out_kind == 'manual':
            atomic_json(settings.runtime_dir / 'commands' / ('f' * 32 + '.json'), {
                'id': 'f' * 32, 'command': 'get ppsSlowShift', 'created_monotonic': clock[0]})
        app.periodic(force=True)
        app.reader.commands.get_nowait()
        app.process(Input('command_sent', mono=clock[0], generation=1,
                          command_id=app.commands.pending['id']))
        app.commands.pending['started'] -= 11
        app.periodic(force=True)
        assert app.commands.pending['fence']
        app.reader.commands.get_nowait()
        app.commands.pending['started'] -= 11
        app.periodic(force=True)
        assert app.snapshot()['nano_tunables']['state'] == 'blocked'
        app.process(Input('line', b'CSW,3,64000000,79600000,80000000,95600000,96000000,0,0,0\n',
                          mono=clock[0], generation=1))
        app.process(Input('line', b'CPS,3,48000000,2,0,27648,64,48000064,0\n',
                          mono=clock[0], generation=1))
        assert app.snapshot()['ready'] and app.reader.ready.is_set()
        assert app.counters['accepted_CSW'] == 3 and app.counters['accepted_CPS'] == 3
        assert app.counters['malformed'] == 0
        assert not app.reader.reconnect.is_set()
        app.process(Input('disconnected', generation=1))
        assert app.snapshot()['nano_tunables']['values'] == {}
    finally:
        app.recorder.close()


def test_service_waits_for_fresh_swing_and_pps_before_optional_reads(tmp_path, clock):
    settings = Settings(data_dir=tmp_path / 'logs', runtime_dir=tmp_path / 'runtime', min_free_mb=0)
    app = Acquisition(settings)
    app.reader.opened()
    app.reader.events.get_nowait()
    try:
        cfg = b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=synthetic-test\n'
        for raw in [cfg] + [(','.join(['SCH', tag, ident, *names]) + '\n').encode()
                             for tag, (ident, names) in SCHEMAS.items()]:
            app.process(Input('line', raw, mono=clock[0], generation=1))
        for swing_age, pps_age in ((None, None), (0, None), (None, 0), (5, 0), (0, 3), (0, -1)):
            app.last_swing_received_monotonic = None if swing_age is None else clock[0] - swing_age
            app.last_pps_received_monotonic = None if pps_age is None else clock[0] - pps_age
            app.periodic(force=True)
            assert app.commands.pending is None and app.reader.commands.empty()
        # Manual monitoring stays available while primary captures are missing.
        ident = 'e' * 32
        atomic_json(settings.runtime_dir / 'commands' / (ident + '.json'), {
            'id': ident, 'command': 'get ppsFastShift', 'created_monotonic': clock[0]})
        app.periodic(force=True)
        assert app.commands.pending['id'] == ident
        reply(app.commands, app.reader, 3)
        app.process(Input('line', b'CSW,1,0,15600000,16000000,31600000,32000000,0,0,0\n',
                          mono=clock[0], generation=1))
        app.process(Input('line', b'CPS,1,16000000,2,0,9216,64,16000064,0\n',
                          mono=clock[0], generation=1))
        app.periodic(force=True)
        assert app.commands.pending['command'] == 'get ppsSlowShift'
        reply(app.commands, app.reader, 8)
        clock[0] += 5
        app.periodic(force=True)
        assert app.commands.pending is None and app.reader.commands.empty()
    finally:
        app.recorder.close()
