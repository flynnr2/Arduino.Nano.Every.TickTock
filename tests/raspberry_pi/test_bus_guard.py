"""A deployment gate observes the helper without touching the shared bus."""
import importlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


@pytest.fixture
def station(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'))
    guard = importlib.import_module('bus_guard')
    for name, filename in [('UNIT_PATH', 'pendulum-i2c-recovery.service'),
                           ('INSTALLED', 'installed-manifest.json'), ('STATUS', 'status.json')]:
        monkeypatch.setattr(guard, name, tmp_path / filename)
    service = dict(LoadState='loaded', ActiveState='active', SubState='running', MainPID='125',
                   ExecMainStartTimestampMonotonic='2000000', WatchdogTimestampMonotonic='99999500000')
    state = SimpleNamespace(guard=guard, service=service, code=0, argv=None)

    def query(argv, **kwargs):
        assert argv[:3] == ['systemctl', 'show', guard.UNIT]
        assert 0 < kwargs['timeout'] <= 5
        state.argv = argv
        return subprocess.CompletedProcess(argv, state.code, '\n'.join(f'{k}={v}' for k, v in service.items()))

    monkeypatch.setattr(guard.subprocess, 'run', query)
    monkeypatch.setattr(guard, 'time', SimpleNamespace(monotonic=lambda: 100000.0))
    state.status = dict(state='idle', generation='a' * 32, attempts=0, blocked=False, updated_monotonic=3.0)
    guard.STATUS.write_text(json.dumps(state.status))
    return state


def test_idle_current_invocation_need_not_have_recent_file(station):
    before = station.guard.STATUS.stat()
    station.guard.check()
    assert station.guard.STATUS.stat().st_mtime_ns == before.st_mtime_ns
    assert 'WatchdogTimestampMonotonic' in station.argv[-1]


@pytest.mark.parametrize(('field', 'value'), [
    ('state', 'quiescing'), ('state', 'recovering'), ('state', 'verifying'), ('state', 'exhausted'),
    ('state', 'unavailable'), ('blocked', True), ('blocked', 0), ('pending_restore', True),
    ('pending_restore', None), ('error', 'rebind failed'), ('error', {}), ('attempts', 1), ('attempts', False),
    ('generation', ''), ('updated_monotonic', True), ('updated_monotonic', 1.9), ('updated_monotonic', 100001),
])
def test_unsafe_or_inconsistent_publication_blocks(station, field, value):
    station.status[field] = value
    station.guard.STATUS.write_text(json.dumps(station.status))
    with pytest.raises(ValueError, match='I²C recovery'):
        station.guard.check()


@pytest.mark.parametrize(('field', 'value'), [
    ('LoadState', 'masked'), ('LoadState', 'not-found'), ('ActiveState', 'inactive'), ('SubState', 'start'),
    ('MainPID', '0'), ('ExecMainStartTimestampMonotonic', 'n/a'), ('WatchdogTimestampMonotonic', '0'),
    ('WatchdogTimestampMonotonic', '99969000000'), ('WatchdogTimestampMonotonic', '100100000000'),
])
def test_healthy_status_cannot_override_failed_service_or_stale_watchdog(station, field, value):
    station.service[field] = value
    with pytest.raises(ValueError, match='I²C recovery'):
        station.guard.check()


@pytest.mark.parametrize('content', [None, b'[]', b'{}', b'{', b'\xff'])
def test_unreadable_or_malformed_status_blocks(station, content):
    station.guard.STATUS.unlink()
    if content is not None:
        station.guard.STATUS.write_bytes(content)
    with pytest.raises(ValueError, match='I²C recovery'):
        station.guard.check()


def test_status_fifo_is_rejected_without_blocking(station):
    station.guard.STATUS.unlink()
    os.mkfifo(station.guard.STATUS)
    with pytest.raises(ValueError, match='I²C recovery'):
        station.guard.check()


@pytest.mark.parametrize('code', [0, 4])
def test_missing_service_allowed_only_on_first_install(station, code):
    station.code = code
    station.service.clear()
    station.service['LoadState'] = 'not-found'
    station.guard.STATUS.unlink()
    station.guard.check()
    for path in [station.guard.UNIT_PATH, station.guard.INSTALLED, station.guard.INSTALLED.with_name('venv')]:
        path.symlink_to('missing')
        with pytest.raises(ValueError, match='must be running'):
            station.guard.check()
        path.unlink()


def test_failed_systemd_query_cannot_authorize_first_install(station):
    station.service.clear()
    station.code = 1
    station.guard.STATUS.unlink()
    with pytest.raises(ValueError, match='Cannot check'):
        station.guard.check()


def test_dedicated_recovery_only_blocks_its_own_guard(station):
    guard = station.guard
    directory = guard.STATUS.parent / 'motion'
    directory.mkdir()
    path = directory / 'status.json'
    path.write_text(json.dumps(dict(station.status, pending_restore=True)))
    guard.check()
    with pytest.raises(ValueError, match='Dedicated'):
        guard.check_motion()
    path.write_text(json.dumps(station.status))
    guard.check_motion()


def no_peripherals(station, monkeypatch):
    guard = station.guard
    dormant = dict(LoadState='loaded', ActiveState='inactive', UnitFileState='disabled')
    monkeypatch.setattr(guard, 'service_state', lambda unit=guard.UNIT:
                        station.service if unit == guard.UNIT else dormant)
    return dormant


@pytest.mark.parametrize('state', ['inactive', 'failed'])
def test_full_preflight_accepts_quiescent_receiver_only_install(station, monkeypatch, state):
    no_peripherals(station, monkeypatch)
    station.service.update(ActiveState=state, SubState='dead')
    station.guard.INSTALLED.touch()
    station.guard.STATUS.write_text(json.dumps(dict(station.status, state='exhausted', attempts=2, blocked=True)))

    station.guard.check_before_activation()
    with pytest.raises(ValueError, match='must be running'):
        station.guard.check()


def test_full_preflight_can_retire_a_legacy_helper_without_i2c_hardware(station, monkeypatch):
    no_peripherals(station, monkeypatch)
    station.status.update(state='unavailable', error='Expected BSC1 platform device is unavailable')
    station.guard.STATUS.write_text(json.dumps(station.status))

    station.guard.check_before_activation()
    with pytest.raises(ValueError, match='must be idle'):
        station.guard.check()


@pytest.mark.parametrize('bus', ['shared', 'dedicated'])
def test_full_preflight_rejects_pending_restoration_even_with_no_clients(station, monkeypatch, bus):
    no_peripherals(station, monkeypatch)
    station.service.update(ActiveState='inactive', SubState='dead')
    path = station.guard.STATUS if bus == 'shared' else station.guard.STATUS.parent / 'motion/status.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(dict(station.status, pending_restore=True)))

    with pytest.raises(ValueError, match='unfinished work'):
        station.guard.check_before_activation()


@pytest.mark.parametrize('properties', [{'ActiveState': 'active'}, {'UnitFileState': 'enabled'}])
def test_full_preflight_requires_recovery_if_clients_are_running_or_enabled(station, monkeypatch, properties):
    no_peripherals(station, monkeypatch).update(properties)
    station.service.update(ActiveState='inactive', SubState='dead')

    with pytest.raises(ValueError, match='must be running'):
        station.guard.check_before_activation()
