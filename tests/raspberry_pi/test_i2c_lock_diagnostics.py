import json
import os

import pytest

from pendulum_pi import i2c_bus, i2c_diagnostics


@pytest.fixture
def hold_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(i2c_diagnostics, 'HOLD_LOG_DIR', tmp_path)
    (tmp_path / 'clients').mkdir()
    (tmp_path / 'recovery').mkdir()
    return tmp_path


@pytest.mark.parametrize('owner,subdir', [
    ('oled', 'clients'),
    ('motion', 'clients'),
    ('sht4x', 'clients'),
    ('bmp280', 'clients'),
    ('recovery', 'recovery'),
])
def test_record_slow_hold_with_process_and_clock_information(hold_logs, owner, subdir):
    acquired = 1_000_000_000
    released = acquired + 120_000_000
    i2c_diagnostics.record_lock_hold(owner, acquired, released)

    path = hold_logs / subdir / f'{owner}.jsonl'
    row = json.loads(path.read_text())
    assert row['owner'] == owner
    assert row['pid'] == os.getpid()
    assert 'boot_id' in row
    assert row['acquired_monotonic_ns'] == acquired
    assert row['released_monotonic_ns'] == released
    assert row['hold_ms'] == pytest.approx(120)
    assert row['host_epoch'] > 0


def test_hold_log_keeps_only_one_previous_generation(hold_logs, monkeypatch):
    path = hold_logs / 'clients' / 'oled.jsonl'
    previous = path.with_suffix('.jsonl.1')
    threshold = i2c_diagnostics.LONG_HOLD_NS
    first = 1_000_000_000
    second = first * 2
    third = first * 3
    i2c_diagnostics.record_lock_hold('oled', first, first + threshold)
    monkeypatch.setattr(i2c_diagnostics, 'MAX_LOG_BYTES', path.stat().st_size)
    i2c_diagnostics.record_lock_hold('oled', second, second + threshold)
    i2c_diagnostics.record_lock_hold('oled', third, third + threshold)

    assert json.loads(path.read_text())['acquired_monotonic_ns'] == third
    assert json.loads(previous.read_text())['acquired_monotonic_ns'] == second
    assert sorted(p.name for p in path.parent.glob('*.jsonl*')) == ['oled.jsonl', 'oled.jsonl.1']


@pytest.mark.parametrize('hold_ns,expect_record', [
    (i2c_diagnostics.LONG_HOLD_NS - 1, False),
    (i2c_diagnostics.LONG_HOLD_NS, True),
])
@pytest.mark.parametrize('raises', [False, True])
def test_bus_reports_slow_hold_after_releasing_lock(tmp_path, monkeypatch, hold_ns, expect_record, raises):
    (tmp_path / 'bus-1.lock').touch()
    started = 1_000_000_000
    ended = started + hold_ns
    clock = iter((started, ended))
    monkeypatch.setattr(i2c_bus, 'monotonic_ns', lambda: next(clock))
    published = []

    def record(owner, started_ns, ended_ns):
        # A separate fd on the same inode can acquire the lock before logging.
        with i2c_bus.bus_lock(tmp_path):
            published.append((owner, started_ns, ended_ns))

    monkeypatch.setattr(i2c_bus, 'record_lock_hold', record)
    if raises:
        with pytest.raises(OSError, match='sensor read failed'):
            with i2c_bus.bus_lock(tmp_path, owner='bmp280'):
                raise OSError('sensor read failed')
    else:
        with i2c_bus.bus_lock(tmp_path, owner='bmp280'):
            pass

    assert published == ([('bmp280', started, ended)] if expect_record else [])


def test_unavailable_hold_log_preserves_transaction_error_and_releases_lock(tmp_path, monkeypatch):
    (tmp_path / 'bus-1.lock').touch()
    unavailable = tmp_path / 'unavailable'
    unavailable.touch()
    monkeypatch.setattr(i2c_diagnostics, 'HOLD_LOG_DIR', unavailable)
    clock = iter((1_000_000_000, 2_000_000_000))
    monkeypatch.setattr(i2c_bus, 'monotonic_ns', lambda: next(clock))

    with pytest.raises(OSError, match='sensor read failed'):
        with i2c_bus.bus_lock(tmp_path, owner='bmp280'):
            raise OSError('sensor read failed')
    with i2c_bus.bus_lock(tmp_path):
        pass


@pytest.fixture
def lock_proc(tmp_path):
    lock = tmp_path / 'bus-1.lock'
    lock.touch()
    proc = tmp_path / 'proc'
    proc.mkdir()
    info = lock.stat()
    identity = f'{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}'
    return lock, proc, identity


def test_observe_lock_owner_matches_inode_and_ignores_waiters(lock_proc):
    lock, proc, identity = lock_proc
    pid = 412
    owner = proc / str(pid)
    owner.mkdir()
    (owner / 'cgroup').write_text('0::/system.slice/pendulum-oled.service\n')
    (owner / 'comm').write_text('python3\n')
    major, minor, inode = identity.split(':')
    other = f'{major}:{minor}:{int(inode) + 1}'
    (proc / 'locks').write_text(
        f'1: FLOCK ADVISORY WRITE 999 {other} 0 EOF\n'
        f'2: POSIX ADVISORY WRITE 198 {identity} 0 EOF\n'
        f'3: -> FLOCK ADVISORY WRITE 777 {identity} 0 EOF\n'
        f'3: FLOCK ADVISORY WRITE {pid} {identity} 0 EOF\n'
    )

    observed = i2c_diagnostics.observe_lock_owner(lock, proc_dir=proc)
    assert observed['pid'] == pid
    assert observed['unit'] == 'pendulum-oled.service'
    assert observed['observed_monotonic_ns'] > 0


def test_observe_lock_owner_falls_back_to_command_when_cgroup_missing(lock_proc):
    lock, proc, identity = lock_proc
    pid = 731
    owner = proc / str(pid)
    owner.mkdir()
    (owner / 'comm').write_text('worker\n')
    (proc / 'locks').write_text(f'1: FLOCK ADVISORY WRITE {pid} {identity} 0 EOF\n')

    observed = i2c_diagnostics.observe_lock_owner(lock, proc_dir=proc)
    assert observed['pid'] == pid
    assert observed['comm'] == 'worker'


def test_observe_lock_owner_tolerates_no_readable_owner(lock_proc):
    lock, proc, identity = lock_proc
    assert i2c_diagnostics.observe_lock_owner(lock, proc_dir=proc) is None
    (proc / 'locks').write_text(
        f'1: -> FLOCK ADVISORY WRITE 777 {identity} 0 EOF\n'
        'malformed row\n'
        f'2: FLOCK ADVISORY WRITE 888 xz:03:{lock.stat().st_ino} 0 EOF\n'
    )
    assert i2c_diagnostics.observe_lock_owner(lock, proc_dir=proc) is None
