"""The backup key can dispatch only exact fixed commands; no device access."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2]/'Raspberry.Pi/deploy/backup_ssh.py'
spec = importlib.util.spec_from_file_location('backup_ssh', SCRIPT)
dispatcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatcher)


@pytest.mark.parametrize('helper', dispatcher.HELPERS)
def test_exact_helper_replaces_process_with_fixed_sudo_and_clean_environment(monkeypatch, helper):
    calls = []
    monkeypatch.setattr(dispatcher.sys, 'argv', [str(SCRIPT)])
    monkeypatch.setattr(dispatcher.os, 'environ', {
        'SSH_ORIGINAL_COMMAND': 'sudo -n ' + helper,
        'PATH': '/untrusted/bin', 'PYTHONPATH': '/untrusted/python',
        'LD_PRELOAD': '/untrusted/library', 'SUDO_USER': 'root',
        'SSH_CONNECTION': 'synthetic connection',
    })
    monkeypatch.setattr(dispatcher.os, 'execve', lambda *args: calls.append(args))
    dispatcher.main()
    assert calls == [('/usr/bin/sudo', ['/usr/bin/sudo', '-n', helper],
                      {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C'})]


def test_gold_helper_runs_only_as_the_archive_owner(monkeypatch):
    calls = []
    monkeypatch.setattr(dispatcher.sys, 'argv', [str(SCRIPT)])
    monkeypatch.setenv('SSH_ORIGINAL_COMMAND', 'sudo -n -u pendulum ' + dispatcher.GOLD_HELPER)
    monkeypatch.setattr(dispatcher.os, 'execve', lambda *args: calls.append(args))
    dispatcher.main()
    assert calls[0][1] == ['/usr/bin/sudo', '-n', '-u', 'pendulum', dispatcher.GOLD_HELPER]


@pytest.mark.parametrize('command', [
    'sudo -n /usr/local/sbin/pendulum-gold-backup',
    'sudo -n -u pendulum /usr/local/sbin/pendulum-gold-backup --initialize',
    None, '', 'sh', 'scp -t /tmp/backup', 'internal-sftp',
    'sudo -n /usr/local/sbin/pendulum-backup-stream --help',
    'sudo -n /usr/local/sbin/pendulum-backup-stream; id',
    'sudo -n /usr/local/sbin/pendulum-backup-stream && id',
    'sudo -n /usr/local/sbin/pendulum-backup-stream | cat',
    'sudo -n /usr/local/sbin/pendulum-backup-stream > /tmp/output',
    'sudo -n /usr/local/sbin/pendulum-backup-stream\n',
    ' sudo -n /usr/local/sbin/pendulum-backup-stream',
    'sudo -n /usr/local/sbin/pendulum-backup-stream ',
    'sudo  -n /usr/local/sbin/pendulum-backup-stream',
    'sudo\t-n /usr/local/sbin/pendulum-backup-stream',
    'sudo -n "/usr/local/sbin/pendulum-backup-stream"',
    'sudo -n /usr/local/sbin/pendulum-backup-$(id)',
    'sudo -n /usr/local/sbin/pendulum-backup-`id`',
    'sudo -n /usr/local/sbin/../sbin/pendulum-backup-stream',
    '/usr/bin/sudo -n /usr/local/sbin/pendulum-backup-stream',
])
def test_other_commands_fail_without_executing_or_echoing_untrusted_input(monkeypatch, capsys, command):
    monkeypatch.setattr(dispatcher.sys, 'argv', [str(SCRIPT)])
    monkeypatch.setattr(dispatcher.os, 'environ', {} if command is None else {'SSH_ORIGINAL_COMMAND': command})
    monkeypatch.setattr(dispatcher.os, 'execve', lambda *args: pytest.fail('Unexpected execution'))
    with pytest.raises(SystemExit, match='Only fixed backup'):
        dispatcher.main()
    assert capsys.readouterr() == ('', '')


def test_cli_arguments_are_rejected_even_with_an_allowed_original_command(monkeypatch):
    monkeypatch.setattr(dispatcher.sys, 'argv', [str(SCRIPT), dispatcher.HELPERS[0]])
    monkeypatch.setenv('SSH_ORIGINAL_COMMAND', 'sudo -n ' + dispatcher.HELPERS[0])
    monkeypatch.setattr(dispatcher.os, 'execve', lambda *args: pytest.fail('Unexpected execution'))
    with pytest.raises(SystemExit, match='does not accept arguments'):
        dispatcher.main()


def test_rejected_real_process_emits_no_stream_bytes_and_does_not_read_stdin():
    # Leaving stdin open would hang a dispatcher that tried to consume a receipt.
    environment = dict(os.environ, SSH_ORIGINAL_COMMAND='sudo -n /untrusted/helper')
    process = subprocess.Popen([sys.executable, '-I', str(SCRIPT)], env=environment,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert process.wait(timeout=5) != 0
        assert process.stdout.read() == b''
        assert b'Only fixed backup' in process.stderr.read()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
