"""Exercise a disconnected SSH client whose Pi helper is still cleaning up."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
TEST_SCRIPT = Path(__file__).resolve()
FULL = '/usr/local/sbin/pendulum-backup-stream'
COMPONENT = '/usr/local/sbin/pendulum-component-backup-stream'


def load(name):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def await_marker(directory, marker):
    deadline = time.monotonic() + 8
    while not (directory / marker).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f'Synthetic helper did not reach {marker}')
        time.sleep(.01)


def helper(directory, mode, orphan):
    snapshot = load('backup_snapshot')
    snapshot.SNAPSHOT_LOCK = directory / 'snapshot.lock'

    def snapshot_work():
        work = directory / 'snapshot-work.log'
        with work.open('a') as stream:
            stream.write(mode + '\n')
        with tempfile.TemporaryDirectory(prefix='synthetic-scratch-', dir=directory) as scratch:
            (Path(scratch) / 'snapshot').write_text('synthetic archive contents')
            if orphan:
                # Stall at scratch cleanup after the capture itself has completed.
                (directory / 'cleaning').touch()
                await_marker(directory, 'allow-cleanup')
            else:
                sys.stdout.buffer.write(b'verified replacement stream')

    try:
        if mode == FULL:
            snapshot.capture_stream = snapshot_work
            sys.argv = [mode]
            snapshot.main()
        else:
            component = load('component_backup')
            component._module = lambda *args: snapshot
            component.capture = lambda scopes: snapshot_work()
            # Model the installed component entry point on macOS and Linux as a
            # nonprivileged test process. The real flock still runs in each child.
            component.os = SimpleNamespace(geteuid=lambda: 0, umask=os.umask)
            component.sys = SimpleNamespace(platform='linux', stdin=sys.stdin)
            component.main(['stream'])
    finally:
        if orphan:
            (directory / 'cleaned').touch()


def fake_ssh(directory, earlier_mode, requested_mode, release_after_busy):
    attempt_log = directory / 'attempts.log'
    attempt = len(attempt_log.read_text().splitlines()) + 1 if attempt_log.exists() else 1
    with attempt_log.open('a') as stream:
        stream.write(f'{attempt}\n')
    command = [sys.executable, str(TEST_SCRIPT), 'helper', str(directory)]
    if attempt == 1:
        # The local SSH process loses transport without the server-side helper
        # necessarily exiting. Put the latter in a separate process/session.
        process = subprocess.Popen(command + [earlier_mode, 'orphan'], stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        with process.stdin as stream:
            stream.write(json.dumps({'scopes': ['configuration']}).encode())
        await_marker(directory, 'cleaning')
        sys.stdout.buffer.write(b'partial transport stream')
        return 255
    result = subprocess.run(command + [requested_mode, 'successor'], input=sys.stdin.buffer.read())
    if result.returncode == 75:
        with (directory / 'busy.log').open('a') as stream:
            stream.write(f'{attempt}\n')
        if release_after_busy:
            (directory / 'allow-cleanup').touch()
            await_marker(directory, 'cleaned')
    return result.returncode


@pytest.mark.parametrize('earlier_mode,requested_mode', [(FULL, COMPONENT), (COMPONENT, FULL)])
@pytest.mark.parametrize('release_after_busy', [False, True])
def test_retry_cannot_start_work_while_previous_helper_cleans_up(
        tmp_path, monkeypatch, earlier_mode, requested_mode, release_after_busy):
    client = load('backup_client')
    sleep_delays = []
    monkeypatch.setattr(client, 'time', SimpleNamespace(sleep=sleep_delays.append))

    def ssh_command(host, helper_path, **kwargs):
        assert helper_path == requested_mode
        return [sys.executable, str(TEST_SCRIPT), 'fake-ssh', str(tmp_path), earlier_mode,
                helper_path, str(release_after_busy)]

    monkeypatch.setattr(client, 'ssh_command', ssh_command)
    incoming = tmp_path / 'incoming.tar'
    logfile = tmp_path / 'capture.log'
    scopes = ['configuration'] if requested_mode == COMPONENT else []
    try:
        with logfile.open('w') as log:
            if release_after_busy:
                client.capture('synthetic-pi', scopes, incoming, log)
            else:
                with pytest.raises(subprocess.CalledProcessError) as caught:
                    client.capture('synthetic-pi', scopes, incoming, log)
                assert caught.value.returncode == client.SNAPSHOT_BUSY_EXIT
        assert (tmp_path / 'attempts.log').read_text().splitlines() == ['1', '2', '3']
        assert sleep_delays == [2, 60]
        assert 'SSH transport failed (255)' in logfile.read_text()
        assert 'Pi snapshot already in progress (75)' in logfile.read_text()
        assert not list(tmp_path.glob('*.partial'))
        work = (tmp_path / 'snapshot-work.log').read_text().splitlines()
        busy = (tmp_path / 'busy.log').read_text().splitlines()
        if release_after_busy:
            assert busy == ['2']
            assert work == [earlier_mode, requested_mode]
            assert incoming.read_bytes() == b'verified replacement stream'
            assert not list(tmp_path.glob('synthetic-scratch-*'))
        else:
            assert busy == ['2', '3']
            assert work == [earlier_mode]
            assert 'retry limit reached' in logfile.read_text()
            assert not incoming.exists()
            assert len(list(tmp_path.glob('synthetic-scratch-*'))) == 1
    finally:
        (tmp_path / 'allow-cleanup').touch()
        if (tmp_path / 'cleaning').exists():
            await_marker(tmp_path, 'cleaned')


def test_other_helper_failures_are_not_retried(tmp_path, monkeypatch):
    client = load('backup_client')
    monkeypatch.setattr(client, 'ssh_command',
                        lambda *args, **kwargs: [sys.executable, '-c', 'raise SystemExit(1)'])
    incoming = tmp_path / 'incoming.tar'
    logfile = tmp_path / 'capture.log'
    with logfile.open('w') as log, pytest.raises(subprocess.CalledProcessError) as caught:
        client.capture('synthetic-pi', [], incoming, log)
    assert caught.value.returncode == 1
    assert logfile.read_text().splitlines() == ['Capture attempt 1/3']
    assert not incoming.exists()
    assert not list(tmp_path.glob('*.partial'))


if __name__ == '__main__':
    role, root, *args = sys.argv[1:]
    if role == 'helper':
        helper(Path(root), args[0], args[1] == 'orphan')
    elif role == 'fake-ssh':
        raise SystemExit(fake_ssh(Path(root), args[0], args[1], args[2] == 'True'))
    else:
        raise SystemExit('Unknown synthetic role')
