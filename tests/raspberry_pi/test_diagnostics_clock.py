"""Clock-floor saves require fresh chrony evidence and safe marker ownership."""
import importlib.util
import os
from pathlib import Path
import subprocess
import stat

import pytest

SPEC = importlib.util.spec_from_file_location(
    'diagnostics_clock', Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/diagnostics_clock.py')
clock = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(clock)
NOW = 1800000000.0


def tracking(**changes):
    row = ['47505300', 'SYNTHETIC', '1', str(NOW - 10), '0.000005', '-0.000007',
           '0.000004', '-0.8', '-0.06', '0.6', '0.000000001', '0.000021', '16', 'Normal']
    for index, value in changes.items():
        row[int(index)] = value
    return ','.join(row)


def execute(path, save=True, output=None, now=NOW):
    return clock.run(path, save=save, query=lambda: tracking() if output is None else output, now=now)


@pytest.mark.parametrize('output', [
    tracking(**{'13': 'Not synchronised'}), tracking(**{'13': 'Insert second'}),
    tracking(**{'3': str(NOW - 181)}), tracking(**{'3': str(NOW + 1)}),
    tracking(**{'4': '1'}), tracking(**{'4': '-1'}), tracking(**{'4': 'nan'}),
    tracking(**{'0': '00000000'}), tracking(**{'0': '7F7F0101'}),
    tracking(**{'2': '16'}), tracking(**{'11': '-0.1'}), 'garbage', tracking() + '\n' + tracking(),
])
def test_untrusted_tracking_does_not_create_marker(tmp_path, output):
    marker = tmp_path / 'clock'
    assert execute(marker, output=output)['status'] == 'skipped'
    assert not marker.exists()


@pytest.mark.parametrize('now', [0, float('nan'), 4102444800])
def test_implausible_clock_skips(tmp_path, now):
    assert execute(tmp_path / 'clock', now=now)['status'] == 'skipped'


def test_missing_marker_check_is_read_only_then_save_creates(tmp_path):
    marker = tmp_path / 'clock'
    assert execute(marker, save=False)['action'] == 'would_create'
    assert not marker.exists()
    assert execute(marker)['action'] == 'created'
    assert marker.stat().st_mtime == NOW
    assert marker.read_bytes() == b''


def test_existing_marker_only_advances_and_preserves_inode_owner_and_contents(tmp_path):
    marker = tmp_path / 'clock'
    marker.write_text('preserved')
    os.utime(marker, (NOW - 100, NOW - 100))
    before = marker.stat()
    assert execute(marker, save=False)['action'] == 'would_advance'
    assert marker.stat().st_mtime == NOW - 100
    assert execute(marker)['action'] == 'advanced'
    after = marker.stat()
    assert (before.st_ino, before.st_uid, before.st_gid, before.st_mode) == (
        after.st_ino, after.st_uid, after.st_gid, after.st_mode)
    assert after.st_atime_ns == before.st_atime_ns
    assert marker.read_text() == 'preserved'
    os.utime(marker, (NOW + 100, NOW + 100))
    assert execute(marker)['action'] == 'unchanged'
    assert marker.stat().st_mtime == NOW + 100


def test_marker_and_parent_symlinks_rejected(tmp_path):
    actual = tmp_path / 'actual'
    actual.write_text('safe')
    original = actual.stat().st_mtime_ns
    marker = tmp_path / 'clock'
    marker.symlink_to(actual)
    assert execute(marker)['status'] == 'skipped'
    assert actual.stat().st_mtime_ns == original
    directory = tmp_path / 'linked'
    directory.symlink_to(tmp_path, target_is_directory=True)
    assert execute(directory / 'new')['status'] == 'skipped'
    assert not (tmp_path / 'new').exists()


def test_hardlinks_unsafe_permissions_and_missing_directory_rejected(tmp_path):
    marker = tmp_path / 'clock'
    marker.write_text('safe')
    os.link(marker, tmp_path / 'other')
    assert execute(marker)['status'] == 'skipped'
    (tmp_path / 'other').unlink()
    marker.chmod(0o666)
    assert execute(marker)['status'] == 'skipped'
    marker.unlink()
    tmp_path.chmod(0o777)
    assert execute(marker)['status'] == 'skipped'
    tmp_path.chmod(0o700)
    assert execute(tmp_path / 'missing' / 'clock')['status'] == 'skipped'


def test_probe_is_read_only_bounded_and_unavailable_skips(tmp_path, monkeypatch):
    calls = []

    def unavailable(args, **kwargs):
        calls.append((args, kwargs))
        raise subprocess.TimeoutExpired(args, 2)

    monkeypatch.setattr(clock.subprocess, 'run', unavailable)
    result = clock.run(tmp_path / 'clock', save=True)
    assert result['status'] == 'skipped'
    assert calls == [(['/usr/bin/chronyc', '-c', 'tracking'],
                      dict(capture_output=True, text=True, timeout=2, check=True))]
    assert not (tmp_path / 'clock').exists()


def test_unrelated_marker_owner_rejected(tmp_path, monkeypatch):
    marker = tmp_path / 'clock'
    marker.write_text('safe')
    before = marker.stat().st_mtime_ns
    real_fstat = clock.os.fstat

    class OtherOwner:
        def __init__(self, info):
            self.info = info
            self.st_uid = info.st_uid + 10000

        def __getattr__(self, name):
            return getattr(self.info, name)

    def inspect(fd):
        info = real_fstat(fd)
        return OtherOwner(info) if stat.S_ISREG(info.st_mode) else info

    monkeypatch.setattr(clock.os, 'fstat', inspect)
    assert execute(marker)['status'] == 'skipped'
    assert marker.stat().st_mtime_ns == before


def test_save_fsyncs_inode_then_parent(tmp_path, monkeypatch):
    descriptors = []
    real_fsync = clock.os.fsync

    def synced(fd):
        descriptors.append(os.fstat(fd).st_ino)
        real_fsync(fd)

    monkeypatch.setattr(clock.os, 'fsync', synced)
    marker = tmp_path / 'clock'
    assert execute(marker)['status'] == 'ok'
    assert descriptors == [marker.stat().st_ino, tmp_path.stat().st_ino]
