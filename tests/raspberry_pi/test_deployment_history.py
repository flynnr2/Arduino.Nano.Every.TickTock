"""Offline tests of the installer's on-demand Health ledger."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from pendulum_pi.service_health import _recent_deployments


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/deployment_history.py'
spec = importlib.util.spec_from_file_location('deployment_history', SCRIPT)
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)
REVISION = 'a' * 40


def test_simultaneous_entries_roundtrip_through_health(tmp_path):
    def write(i):
        return history.record(tmp_path, f'{i:040x}', 'thingspeak', ('thingspeak',), 'activated')

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(write, range(8)))
    events = _recent_deployments(tmp_path)
    assert {event['revision'] for event in events} == {f'{i:040x}' for i in range(8)}
    assert all(event['targets'] == ['thingspeak'] and not event['full'] for event in events)
    info = (tmp_path / history.FILENAME).stat()
    assert info.st_uid == os.geteuid()
    assert stat.S_IMODE(info.st_mode) == 0o644


def test_cli_event_and_retention(tmp_path, monkeypatch):
    subprocess.run([sys.executable, SCRIPT, '--root', tmp_path, '--revision', REVISION, '--route',
                    'full', '--target', 'storage', '--result', 'rolled_back'], check=True)
    event, = _recent_deployments(tmp_path)
    assert event['full'] and event['result'] == 'rolled_back'
    monkeypatch.setattr(history, 'MAX_EVENTS', 3)
    for i in range(4):
        assert history.record(tmp_path, f'{i:040x}', 'storage', ['storage'], 'activated')
    path = tmp_path / history.FILENAME
    assert [e['revision'] for e in json.loads(path.read_bytes())['events']] == [f'{i:040x}' for i in (1, 2, 3)]


@pytest.mark.parametrize('problem', ['symlink', 'fifo', 'oversize', 'unexpected', 'private', 'permissions'])
def test_untrusted_or_malformed_history_only_warns(tmp_path, capsys, problem):
    path = tmp_path / history.FILENAME
    if problem == 'symlink':
        path.symlink_to(tmp_path / 'absent')
    elif problem == 'fifo':
        os.mkfifo(path)
    elif problem == 'oversize':
        path.write_bytes(b'x' * (history.MAX_BYTES + 1))
    elif problem == 'unexpected':
        path.write_text('{"schema":2,"events":[]}')
    elif problem == 'permissions':
        path.write_text('{"schema":1,"events":[]}')
        path.chmod(0o666)
    targets = ['/private/detail'] if problem == 'private' else ['storage']
    assert not history.record(tmp_path, REVISION, 'storage', targets, 'activated')
    assert capsys.readouterr().err == 'Warning: deployment history could not be updated.\n'
    assert _recent_deployments(tmp_path) == []


def test_failure_before_atomic_replace_preserves_old_ledger(tmp_path, monkeypatch):
    path = tmp_path / history.FILENAME
    assert history.record(tmp_path, REVISION, 'full', [], 'activated')
    before = path.read_bytes()

    def fail(*args):
        raise OSError('no space')

    monkeypatch.setattr(history.os, 'replace', fail)
    assert not history.record(tmp_path, REVISION, 'analyze', ['analyze'], 'failed')
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
