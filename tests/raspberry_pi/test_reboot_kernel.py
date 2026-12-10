"""Synthetic WiFi/MMC kernel evidence; no hardware or live kernel reads."""
import errno
import importlib.util
import json
import os
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/reboot_health.py'
SPEC = importlib.util.spec_from_file_location('reboot_kernel_test', SCRIPT)
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)

# Representative message shapes, deliberately synthetic rather than copied logs.
MESSAGES = (
    'brcmfmac: brcmf_sdio_bus_rxctl: resumed on timeout\n',
    'brcmfmac: brcmf_sdio_bus_rxctl: response timeout\n',
    'brcmfmac: brcmf_sdio_checkdied: firmware trap in dongle\n',
    'mmc1: Timeout waiting for hardware interrupt.\n',
    'mmc1: Controller never released inhibit bit(s).\n',
    'brcmfmac: brcmf_sdio_readframes: RXHEADER FAILED: -110\n',
    'brcmfmac: brcmf_sdio_isr: failed backplane access\n',
    'brcmfmac: mmc_submit_one: CMD53 sg block read failed -5\n',
    'mmc1: sdhci: ============ SDHCI REGISTER DUMP ===========\n',
    'mmc1: sdhci: Int stat:  0x00000000\n',
    'sdhost-bcm2835 3f202000.mmc: timeout waiting for hardware interrupt.\n',
    'INFO: task synthetic-worker:123 blocked for more than 120 seconds.\n',
    'Call trace:\n',
    ' __schedule+0x123/0x456\n',
)


def capture(monkeypatch, directory, entries, writer=None):
    """Drive the real reader through one nonblocking batch, keeping other I/O real."""
    kernel_fd = 987654
    actual_open, actual_read, actual_close = os.open, os.read, os.close
    pending, closed = iter(entries), []
    class Stop:
        stopped = False
        def is_set(self):
            return self.stopped
        def wait(self, seconds):
            assert seconds == .5
            self.stopped = True
    def open_device(path, flags, *args, **kwargs):
        if path == '/dev/kmsg':
            assert flags & os.O_NONBLOCK
            return kernel_fd
        return actual_open(path, flags, *args, **kwargs)
    def read_device(fd, count):
        if fd != kernel_fd:
            return actual_read(fd, count)
        assert count == 8192
        entry = next(pending, BlockingIOError())
        if isinstance(entry, Exception):
            raise entry
        return entry
    def close_device(fd):
        if fd == kernel_fd:
            closed.append(fd)
        else:
            actual_close(fd)
    with monkeypatch.context() as patch:
        patch.setattr(health.os, 'open', open_device)
        patch.setattr(health.os, 'read', read_device)
        patch.setattr(health.os, 'close', close_device)
        health.kernel_loop(directory, Stop(), writer)
    assert closed == [kernel_fd]


def entries(messages=MESSAGES):
    return [f'{index % 8},{100 + index},{2000000 + index},-;{message}'.encode()
            for index, message in enumerate(messages)]


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_kernel_reader_preserves_wifi_mmc_and_blocked_task_evidence(tmp_path, monkeypatch):
    capture(monkeypatch, tmp_path, entries())
    saved = records(tmp_path / 'kernel.jsonl')
    assert [item['message'] for item in saved] == list(MESSAGES)
    assert [item['kernel_sequence'] for item in saved] == [str(100 + i) for i in range(len(MESSAGES))]
    assert [item['kernel_monotonic_us'] for item in saved] == [str(2000000 + i) for i in range(len(MESSAGES))]
    assert all(item['event'] == 'kernel' and item['truncated'] is False for item in saved)
    assert len({item['record_id'] for item in saved}) == len(saved)


def test_kernel_reader_marks_ring_overrun_and_long_message_truncation(tmp_path, monkeypatch):
    long_message = 'mmc1: synthetic register dump ' + 'x' * 2500
    capture(monkeypatch, tmp_path, [entries()[0], OSError(errno.EPIPE, 'synthetic ring overrun'),
                                   *entries([long_message])])
    saved = records(tmp_path / 'kernel.jsonl')
    assert [item['event'] for item in saved] == ['kernel', 'kernel_overrun', 'kernel']
    assert saved[0]['message'] == MESSAGES[0]
    assert 'messages lost' in saved[1]['error']
    assert saved[2]['message'] == long_message[:2048]
    assert saved[2]['truncated'] is True


def test_kernel_evidence_reaches_both_sinks_and_resumes_replay(tmp_path, monkeypatch):
    disk, live = tmp_path / 'disk', tmp_path / 'ram'
    disk.mkdir()
    writer = health.DiagnosticWriter(disk, live)
    try:
        capture(monkeypatch, disk, entries(), writer)
    finally:
        status = writer.close(timeout=3)
    for sink in ('disk', 'live'):
        assert status[sink]['completed'] == len(MESSAGES)
        assert status[sink]['dropped'] == status[sink]['errors'] == 0
    saved = records(disk / 'kernel.jsonl')
    assert records(live / 'kernel.jsonl') == saved
    for directory, channel in ((disk, 'disk_kernel'), (live, 'ram_kernel')):
        follower = health.SpoolFollower(directory, 'kernel.jsonl', channel, 3)
        try:
            exported = list(follower.poll())
        finally:
            follower.close()
        assert [item['data']['message'] for item in exported] == list(MESSAGES)
        assert all(item['stream'] == 'kernel' for item in exported)
        assert [item['source_id'] for item in exported] == [item['record_id'] for item in saved]
        resumed = health.SpoolFollower(directory, 'kernel.jsonl', channel, 3,
                                       exported[3]['resume'][channel])
        try:
            assert list(resumed.poll()) == exported[4:]
        finally:
            resumed.close()


def test_journal_independently_exports_kernel_and_reader_errors_without_spools(tmp_path, monkeypatch):
    """A missing kernel spool must not hide journal evidence from the receiver."""
    import threading

    read_fd, write_fd = os.pipe()
    boot = '00000000000000000000000000000001'
    messages = [
        {'MESSAGE': MESSAGES[1], '_TRANSPORT': 'kernel', 'SYSLOG_IDENTIFIER': 'kernel'},
        {'MESSAGE': '{"event":"kernel_error","error":"synthetic read failure"}',
         '_SYSTEMD_UNIT': 'pendulum-health.service', 'SYSLOG_IDENTIFIER': 'python3'},
    ]
    for index, message in enumerate(messages):
        os.write(write_fd, (json.dumps(dict(message, __CURSOR=f'synthetic-{index}',
                    _BOOT_ID=boot, __MONOTONIC_TIMESTAMP=str(2000000 + index))) + '\n').encode())
    class Journal:
        returncode = None
        stdout = os.fdopen(read_fd, 'rb')
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode = -9
        def wait(self, timeout):
            return self.returncode
    journal, launched = Journal(), []
    def launch(args, **kwargs):
        launched.append(args)
        return journal
    monkeypatch.setattr(health.subprocess, 'Popen', launch)
    stream = health.stream_records(tmp_path, threading.Event())
    try:
        exported = [next(stream), next(stream)]
        args = launched[0]
        for match in ('_TRANSPORT=kernel', '_SYSTEMD_UNIT=pendulum-health.service'):
            assert match in args
            assert args[args.index(match) - 1] == '+'
        assert all(item['stream'] == 'journal' for item in exported)
        assert [item['data']['MESSAGE'] for item in exported] == [item['MESSAGE'] for item in messages]
        assert [item['source_id'] for item in exported] == ['journal-synthetic-0', 'journal-synthetic-1']
        assert [item['resume'] for item in exported] == [{'journal': 'synthetic-0'}, {'journal': 'synthetic-1'}]
        assert not (tmp_path / 'kernel.jsonl').exists()
    finally:
        stream.close()
        journal.stdout.close()
        os.close(write_fd)
