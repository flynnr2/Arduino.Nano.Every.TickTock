"""Native encrypted-volume orchestration, with no real images or credentials."""
import argparse
import importlib.util
from pathlib import Path
import plistlib
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/macos-backup-run.py'
spec = importlib.util.spec_from_file_location('macos_backup_run', SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    image = tmp_path / 'backup image.sparsebundle'; image.mkdir(mode=0o700)
    mount = tmp_path / 'encrypted mount'; mount.mkdir(mode=0o700)
    client = tmp_path / 'backup_client.py'; client.touch()
    args = argparse.Namespace(image=image, mountpoint=mount, client=client,
                              destination=mount / 'backup', password_file=mount / '.credentials/key',
                              host='synthetic-pi', keychain_service='synthetic-backup', publish_receipt=True)
    state = {'mounted': False, 'encrypted': True, 'image': image, 'client_code': 0, 'owners': True}
    calls = []

    def invoke(command, **kwargs):
        calls.append((command, kwargs))
        data = b''
        if command[0] == runner.HDIUTIL:
            verb = command[1]
            if verb == 'isencrypted':
                if state['mounted']:
                    raise subprocess.CalledProcessError(1, command, stderr=b'Resource temporarily unavailable')
                data = plistlib.dumps({'encrypted': state['encrypted']})
            elif verb == 'info':
                images = []
                if state['mounted']:
                    entry = {'image-path': str(state['image']), 'system-entities': [
                        {'mount-point': str(mount), 'dev-entry': '/dev/disk42s1'}]}
                    encrypted = state.get('mounted_encryption', state['encrypted'])
                    if encrypted is not None:
                        entry['image-encrypted'] = encrypted
                    images.append(entry)
                data = plistlib.dumps({'images': images})
            elif verb == 'attach':
                state['mounted'] = True
                data = plistlib.dumps({'system-entities': [
                    {'mount-point': str(mount), 'dev-entry': '/dev/disk42s1'}]})
            elif verb == 'detach':
                state['mounted'] = False
        elif command[0] == runner.DISKUTIL:
            data = plistlib.dumps({'GlobalPermissionsEnabled': state['owners']})
        elif command[0] == runner.SECURITY:
            data = b'synthetic image secret\n'
        else:
            return subprocess.CompletedProcess(command, state['client_code'])
        return subprocess.CompletedProcess(command, 0, stdout=data)

    monkeypatch.setattr(runner.sys, 'platform', 'darwin')
    monkeypatch.setattr(runner.subprocess, 'run', invoke)
    return args, state, calls


def test_unlock_passes_secret_only_on_stdin_and_detaches_owned_mount(setup):
    args, state, calls = setup
    assert runner.run(args) == 0
    assert not state['mounted']
    assert [cmd[1] for cmd, _ in calls[:3]] == ['info', 'isencrypted', 'find-generic-password']
    attach = next((cmd, kw) for cmd, kw in calls if cmd[1] == 'attach')
    assert attach[1]['input'] == b'synthetic image secret\0'
    assert attach[1]['capture_output'] is True
    assert attach[0][attach[0].index('-owners') + 1] == 'on'
    assert (args.mountpoint / '.metadata_never_index').is_file()
    assert all('synthetic image secret' not in repr(cmd) for cmd, _ in calls)
    assert all('env' not in kw for _, kw in calls)
    client = next(cmd for cmd, _ in calls if cmd[0] == runner.sys.executable)
    assert client == [runner.sys.executable, '-I', str(args.client), '--host', 'synthetic-pi',
                      '--destination', str(args.destination), '--password-file', str(args.password_file),
                      '--publish-receipt']
    assert calls[-1][0] == [runner.HDIUTIL, 'detach', '/dev/disk42s1']


def test_client_failure_still_detaches_and_preserves_failure(setup):
    args, state, calls = setup
    state['client_code'] = 17
    assert runner.run(args) == 17
    assert calls[-1][0][1] == 'detach'


def test_reuses_matching_mount_without_opening_the_image_or_detaching(setup):
    args, state, calls = setup
    state['mounted'] = True
    assert runner.run(args) == 0
    assert state['mounted']
    assert not any(cmd[0] == runner.SECURITY or cmd[1] in ('isencrypted', 'attach', 'detach')
                   for cmd, _ in calls)


@pytest.mark.parametrize('encrypted', [False, None, 1])
def test_existing_mount_requires_positive_image_encryption_evidence(setup, encrypted):
    args, state, calls = setup
    state.update(mounted=True, mounted_encryption=encrypted)
    with pytest.raises(ValueError, match='must be verified as encrypted'):
        runner.run(args)
    assert state['mounted']
    assert [cmd for cmd, _ in calls] == [[runner.HDIUTIL, 'info', '-plist']]


@pytest.mark.parametrize('problem', ['other-image', 'unencrypted', 'nonempty', 'symlink', 'outside'])
def test_rejects_unsafe_mount_or_plaintext_destination(setup, tmp_path, problem):
    args, state, calls = setup
    if problem == 'other-image':
        state.update(mounted=True, image=tmp_path / 'other-image')
    elif problem == 'unencrypted':
        state['encrypted'] = False
    elif problem == 'nonempty':
        (args.mountpoint / 'plaintext').touch()
    elif problem == 'symlink':
        alias = tmp_path / 'alias'; alias.symlink_to(args.image)
        args.image = alias
    else:
        args.destination = tmp_path / 'outside'
    with pytest.raises(ValueError):
        runner.run(args)
    assert not any(cmd[0] == runner.sys.executable for cmd, _ in calls)
    if problem == 'outside':
        assert calls[-1][0][1] == 'detach'


def test_native_unlock_failure_never_runs_client_or_detaches_unknown_mount(setup, monkeypatch):
    args, _, calls = setup
    original = runner.subprocess.run

    def failed(command, **kwargs):
        if command[0] == runner.SECURITY:
            raise subprocess.CalledProcessError(1, command, stderr=b'synthetic sensitive text')
        return original(command, **kwargs)

    monkeypatch.setattr(runner.subprocess, 'run', failed)
    with pytest.raises(subprocess.CalledProcessError):
        runner.run(args)
    assert not any(cmd[0] == runner.sys.executable or cmd[1] in ('attach', 'detach') for cmd, _ in calls)


@pytest.mark.parametrize('existing_mount', [False, True])
def test_rejects_volume_without_ownership_before_backup(setup, existing_mount):
    args, state, calls = setup
    state.update(mounted=existing_mount, owners=False)
    with pytest.raises(ValueError, match='ownership enabled'):
        runner.run(args)
    assert not any(cmd[0] == runner.sys.executable for cmd, _ in calls)
    assert state['mounted'] == existing_mount


@pytest.mark.parametrize('marker_type', ['regular', 'symlink', 'directory'])
def test_validates_existing_spotlight_exclusion_marker(setup, marker_type):
    args, state, calls = setup
    state['mounted'] = True
    marker = args.mountpoint / '.metadata_never_index'
    if marker_type == 'regular':
        marker.touch()
        assert runner.run(args) == 0
    else:
        if marker_type == 'symlink':
            marker.symlink_to(args.client)
        else:
            marker.mkdir()
        with pytest.raises((OSError, ValueError)):
            runner.run(args)
        assert not any(cmd[0] == runner.sys.executable for cmd, _ in calls)


def test_native_runner_passes_transport_compression_opt_out(setup):
    args, state, calls = setup
    args.no_ssh_compression = True
    assert runner.run(args) == 0
    command = next(cmd for cmd, _ in calls if cmd[0] == runner.sys.executable)
    assert command[-1] == '--no-ssh-compression'


def test_gold_runner_uses_encrypted_mount_and_no_full_receipt(setup, monkeypatch):
    args, state, calls = setup
    args.gold = True
    args.password_file = None
    args.publish_receipt = False
    launched = []
    monkeypatch.setattr(runner, 'run_gold_client', lambda command: launched.append(command) or 0)
    assert runner.run(args) == 0
    assert not state['mounted']
    assert launched == [[runner.sys.executable, '-I', str(args.client), '--host', 'synthetic-pi',
                         '--destination', str(args.destination), '--gold']]
