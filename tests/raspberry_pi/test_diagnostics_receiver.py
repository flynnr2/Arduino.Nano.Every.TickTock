"""Synthetic receiver evidence and local subprocesses; never connect to a device."""
import importlib.util
import json
from pathlib import Path
import plistlib
import stat
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / 'Raspberry.Pi/deploy'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


receiver = load('diagnostics_receiver_test', 'diagnostics_receiver.py')
installer = load('diagnostics_installer_test', 'install-diagnostics-receiver.py')


def event(identity='one', boot='boot-a', stream='health', **data):
    return dict(stream=stream, source_id=identity, boot_id=boot, monotonic_ns=123456,
                data=dict(event='health_sample', **data))


def records(store, directory='streams'):
    return [json.loads(line) for path in sorted((store.output / directory).glob('*.jsonl'))
            for line in path.read_text().splitlines()]


@pytest.fixture
def store(tmp_path):
    result = receiver.EvidenceStore(tmp_path / 'evidence')
    yield result
    result.close()


def test_receipt_preserves_source_boot_monotonic_and_clock_jumps(store, monkeypatch):
    monkeypatch.setattr(receiver, 'utc_now', lambda: '2026-11-13T10:00:00Z')
    assert store.receive(event('a'))
    monkeypatch.setattr(receiver, 'utc_now', lambda: '2020-01-01T00:00:00Z')
    assert store.receive(event('b', monotonic_source='unchanged'))
    received = [r for r in records(store) if 'remote' in r]
    assert received[0]['remote'] == event('a')
    assert received[1]['received_at_utc'] < received[0]['received_at_utc']
    assert received[1]['received_monotonic_ns'] >= received[0]['received_monotonic_ns']
    assert received[0]['receiver_session_id'] == received[1]['receiver_session_id']
    assert 'receiver_boot_id' in received[0]


def test_replayed_source_is_deduplicated_across_restart(store):
    assert store.receive(event())
    assert not store.receive(event())
    output = store.output
    store.close()
    reopened = receiver.EvidenceStore(output)
    try:
        assert not reopened.receive(event())
        assert reopened.receive(event('two'))
        assert len([r for r in records(reopened) if 'remote' in r]) == 2
    finally:
        reopened.close()


def test_lock_blocks_duplicate_stream_and_can_be_reacquired(store):
    with pytest.raises(ValueError, match='already owns'):
        receiver.EvidenceStore(store.output)
    store.close()
    replacement = receiver.EvidenceStore(store.output)
    replacement.close()


def test_new_boot_and_incident_get_context_without_replay_bundle_explosion(store):
    store.receive(event('old'))
    store.receive(event('new', boot='boot-b'))
    store.receive(event('incident', boot='boot-b', stream='incident', warning='synthetic'))
    store.receive(event('kernel-old', boot='boot-a', stream='kernel'))
    bundles = sorted((store.output / 'bundles').glob('*.jsonl'))
    assert len(bundles) == 3
    incident = [json.loads(line) for line in bundles[-1].read_text().splitlines()]
    assert incident[0]['data']['reason'] == 'incident'
    assert any(r.get('remote', {}).get('source_id') == 'new' for r in incident)
    assert any(r.get('remote', {}).get('source_id') == 'incident' for r in incident)
    assert store.last_boot == 'boot-b'


def test_storage_is_bounded_and_oldest_bundles_are_pruned(tmp_path):
    result = receiver.EvidenceStore(tmp_path / 'bounded', max_file_bytes=2 * 1024 * 1024,
                                    max_total_bytes=8 * 1024 * 1024, max_bundles=3)
    try:
        for index in range(60):
            result.receive(event(str(index), stream='incident', sample='x' * 200000))
        files = result.files()
        assert sum(p.stat().st_size for p in files) <= result.max_total_bytes
        assert all(p.stat().st_size <= result.max_file_bytes for p in files)
        assert len([p for p in files if p.parent.name == 'bundles']) <= 3
        assert any(r.get('remote', {}).get('source_id') == '59' for r in records(result))
    finally:
        result.close()


def test_private_files_and_output_reject_checkout(store, tmp_path):
    store.receive(event())
    assert stat.S_IMODE(store.output.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in store.files())
    with pytest.raises(ValueError, match='checkout'):
        receiver.validate_output(ROOT / 'workbench/should-not-create')
    linked = tmp_path / 'link'
    linked.symlink_to(store.output, target_is_directory=True)
    with pytest.raises(ValueError, match='symbolic link'):
        receiver.validate_output(linked)


def test_spool_symlink_is_rejected(store, tmp_path):
    outside = tmp_path / 'outside'
    outside.write_text('preserve')
    (store.output / 'streams/000000000001-health.jsonl').symlink_to(outside)
    with pytest.raises(ValueError, match='spool entry'):
        store.prune()
    assert outside.read_text() == 'preserve'


@pytest.mark.parametrize('bad', [None, {}, event(boot=3), event(identity=''),
                                  dict(event(), monotonic_ns=-1), dict(event(), data=[]),
                                  dict(event(), stream='configuration')])
def test_invalid_envelopes_rejected_without_export(store, bad):
    with pytest.raises(ValueError):
        store.receive(bad)
    assert records(store) == []


def test_ssh_command_is_one_read_only_quoted_installed_helper():
    command = receiver.ssh_command('receiver.example', "token';echo unsafe")
    assert command[:2] == ['/usr/bin/ssh', '-T']
    assert 'BatchMode=yes' in command
    assert command[-2] == 'receiver.example'
    import shlex
    assert shlex.split(command[-1]) == ['/usr/bin/python3', '-I', receiver.REMOTE_HELPER,
                                        '--stream', '--since-token', "token';echo unsafe"]
    assert not any('sudo' in value for value in command)
    for bad in ('-x', 'host;pwd', 'host with space', ''):
        with pytest.raises(ValueError):
            receiver.ssh_command(bad)


def test_local_stream_records_disconnect_and_redacts_arbitrary_stderr(store, monkeypatch):
    script = ('import sys; print(' + repr(json.dumps(event())) + '); '
              'print("invalid-json"); sys.stderr.write("permission denied secret-environment-value"); sys.exit(7)')
    monkeypatch.setattr(receiver, 'ssh_command', lambda *_, **__: [sys.executable, '-u', '-c', script])
    assert receiver.stream_once(store, 'synthetic', threading.Event(), idle_timeout=5) == 1
    output = records(store)
    assert any(r.get('data', {}).get('event') == 'invalid_stream_record' for r in output)
    disconnected = next(r['data'] for r in output if r.get('data', {}).get('event') == 'ssh_disconnected')
    assert disconnected['returncode'] == 7
    assert disconnected['error_category'] == 'authentication'
    assert 'secret-environment-value' not in json.dumps(output)


def test_local_oversized_stream_is_stopped_and_reported(store, monkeypatch):
    script = 'import sys; sys.stdout.write("x" * 1100000); sys.stdout.flush()'
    monkeypatch.setattr(receiver, 'ssh_command', lambda *_, **__: [sys.executable, '-u', '-c', script])
    assert receiver.stream_once(store, 'synthetic', threading.Event(), idle_timeout=5) == 0
    assert records(store)[-1]['data']['reason'] == 'oversized_stream_record'


def test_stop_terminates_the_only_child_without_waiting_for_remote_exit(store, monkeypatch):
    script = 'import time; time.sleep(30)'
    monkeypatch.setattr(receiver, 'ssh_command', lambda *_, **__: [sys.executable, '-u', '-c', script])
    stop = threading.Event()
    timer = threading.Timer(0.05, stop.set)
    timer.start()
    try:
        receiver.stream_once(store, 'synthetic', stop, idle_timeout=5)
    finally:
        timer.cancel()
    assert records(store)[-1]['data']['reason'] == 'receiver_stopping'


def test_backoff_is_capped_without_parallel_streams(store, monkeypatch):
    class Stop:
        def __init__(self):
            self.delays = []
        def is_set(self):
            return len(self.delays) >= 10
        def wait(self, seconds):
            self.delays.append(seconds)
    stop = Stop()
    monkeypatch.setattr(receiver, 'stream_once', lambda *a, **kw: 0)
    receiver.run(store, 'synthetic', stop)
    assert stop.delays == [2, 4, 8, 16, 32, 60, 60, 60, 60, 60]


def installer_args(tmp_path, kind='launchd'):
    return SimpleNamespace(receiver=DEPLOY / 'diagnostics_receiver.py', python=Path(sys.executable),
                           label=installer.LABEL, host='receiver.example', output_dir=tmp_path / 'evidence', kind=kind)


def test_inactive_launchd_installer_writes_private_file_without_activation(tmp_path):
    args = installer_args(tmp_path)
    raw = installer.prepare(args)
    document = plistlib.loads(raw)
    assert document['KeepAlive'] is True
    assert document['ProgramArguments'][-2:] == ['--output-dir', str(args.output_dir)]
    output = tmp_path / 'LaunchAgents/service.plist'
    installer.install(raw, output, args.output_dir)
    assert output.read_bytes() == raw
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert list(args.output_dir.iterdir()) == []


def test_systemd_service_is_user_only_and_escaped(tmp_path):
    args = installer_args(tmp_path, kind='systemd')
    args.output_dir = tmp_path / 'quoted%"$output'
    text = installer.prepare(args).decode()
    assert 'Restart=always' in text
    assert '%%' in text and '$$' in text and '\\"' in text
    assert 'sudo' not in text
    assert 'WantedBy=default.target' in text


def test_restart_restores_health_context_for_next_boot(store):
    store.receive(event('before-receiver-restart'))
    output = store.output
    store.close()
    reopened = receiver.EvidenceStore(output)
    try:
        reopened.receive(event('after-receiver-restart', boot='boot-b'))
        newest = sorted((output / 'bundles').glob('*.jsonl'))[-1].read_text()
        assert 'before-receiver-restart' in newest
        assert 'after-receiver-restart' in newest
    finally:
        reopened.close()


def test_first_incident_on_new_boot_preserves_separate_boot_and_incident_bundles(store):
    store.receive(event('first-incident', stream='incident'))
    assert len(list((store.output / 'bundles').glob('*-boot.jsonl'))) == 1
    assert len(list((store.output / 'bundles').glob('*-incident.jsonl'))) == 1


def test_small_file_count_is_bounded_across_many_restarts(store, monkeypatch):
    monkeypatch.setattr(receiver, 'MAX_STREAM_FILES', 4)
    for index in range(10):
        store.current = {}
        store.status('synthetic-restart', index=index)
    assert len(list((store.output / 'streams').glob('*.jsonl'))) == 4


def test_replay_checkpoint_is_batched_at64_updates_and_forced_on_close(store, monkeypatch):
    monkeypatch.setattr(receiver.time, 'monotonic', lambda: 100.0)
    store._checkpoint_last = 100.0
    for index in range(63):
        assert store.receive(event(str(index)))
    assert not store.state_path.exists()
    # JSONL evidence remains durable even before its replay checkpoint is saved.
    assert len([r for r in records(store) if 'remote' in r]) == 63
    assert store.receive(event('sixty-four'))
    assert json.loads(store.state_path.read_text())['last_source_id'] == 'sixty-four'
    assert store.receive(event('final-on-close'))
    assert json.loads(store.state_path.read_text())['last_source_id'] == 'sixty-four'
    store.close()
    assert json.loads(store.state_path.read_text())['last_source_id'] == 'final-on-close'


def test_quiet_stream_tick_flushes_pending_checkpoint_after_one_second(store, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(receiver.time, 'monotonic', lambda: clock[0])
    store._checkpoint_last = clock[0]
    store.receive(event('waiting-for-timer'))
    assert not store.state_path.exists()
    clock[0] += 1.01
    assert store.checkpoint(changed=False) is True
    assert json.loads(store.state_path.read_text())['last_source_id'] == 'waiting-for-timer'
    clock[0] += 10
    assert store.checkpoint(changed=False) is False


def ssh_config_file(tmp_path):
    path = tmp_path / 'dedicated ssh.conf'
    path.write_text('Host receiver.example\n  IdentitiesOnly yes\n')
    path.chmod(0o600)
    return path


def test_dedicated_ssh_config_and_exact_account_are_separate_argv_items(tmp_path):
    path = ssh_config_file(tmp_path)
    command = receiver.ssh_command('observer@receiver.example', ssh_config=path)
    assert command[:4] == ['/usr/bin/ssh', '-F', str(path), '-T']
    assert command[-2] == 'observer@receiver.example'
    assert command.count(str(path)) == 1
    assert path.read_text() == 'Host receiver.example\n  IdentitiesOnly yes\n'


def test_dedicated_ssh_config_validation_rejects_unsafe_paths(tmp_path, monkeypatch):
    path = ssh_config_file(tmp_path)
    assert receiver.validate_ssh_config(path) == path
    for invalid in (Path('relative.conf'), tmp_path, tmp_path / 'missing.conf'):
        with pytest.raises(ValueError, match='absolute regular file'):
            receiver.validate_ssh_config(invalid)
    linked = tmp_path / 'linked.conf'
    linked.symlink_to(path)
    with pytest.raises(ValueError, match='symbolic link'):
        receiver.validate_ssh_config(linked)
    path.chmod(0o622)
    with pytest.raises(ValueError, match='group/world writable'):
        receiver.validate_ssh_config(path)
    path.chmod(0o600)
    monkeypatch.setattr(receiver.os, 'access', lambda *args: False)
    with pytest.raises(ValueError, match='readable'):
        receiver.validate_ssh_config(path)


def test_dedicated_ssh_config_passes_through_runner_and_transport(store, tmp_path, monkeypatch):
    path = ssh_config_file(tmp_path)
    calls = []

    def command(host, since_token=None, *, ssh_config=None):
        calls.append((host, ssh_config))
        return [sys.executable, '-u', '-c', 'print(' + repr(json.dumps(event())) + ')']

    monkeypatch.setattr(receiver, 'ssh_command', command)
    receiver.run(store, 'observer@receiver.example', threading.Event(), once=True, ssh_config=path)
    assert calls == [('observer@receiver.example', path)]
    assert any(r.get('remote', {}).get('source_id') == 'one' for r in records(store))


@pytest.mark.parametrize('kind', ['launchd', 'systemd'])
def test_service_includes_dedicated_ssh_config_and_exact_account(tmp_path, kind):
    args = installer_args(tmp_path, kind=kind)
    args.ssh_config = ssh_config_file(tmp_path)
    args.host = 'observer@receiver.example'
    raw = installer.prepare(args)
    if kind == 'launchd':
        command = plistlib.loads(raw)['ProgramArguments']
        assert command[command.index('--host') + 1] == 'observer@receiver.example'
        assert command[command.index('--ssh-config') + 1] == str(args.ssh_config)
    else:
        text = raw.decode()
        assert '"--host" "observer@receiver.example"' in text
        assert '"--ssh-config" "' + str(args.ssh_config) + '"' in text
