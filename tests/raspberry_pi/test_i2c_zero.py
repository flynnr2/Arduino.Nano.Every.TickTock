"""Synthetic Zero 2 W mux sysfs, GPIO registers and file descriptors."""
from contextlib import contextmanager
from pathlib import Path
import os
import stat
import struct
from types import SimpleNamespace
import sys

import pytest

from pendulum_pi import i2c_recovery, i2c_zero
from pendulum_pi.i2c_zero import PiBus0


def prop(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack('>I', value) if isinstance(value, int) else value)


@pytest.fixture
def station(tmp_path, monkeypatch):
    for name in ('platform', 'drivers', 'devices', 'tree', 'proc'):
        path = tmp_path / name
        path.mkdir()
        monkeypatch.setattr(PiBus0, name, path)
    gpio = tmp_path / 'gpiomem'
    regs = bytearray(4096)
    struct.pack_into('<I', regs, 0, 4 | 4 << 3)
    struct.pack_into('<I', regs, 0x34, 3)
    gpio.write_bytes(regs)
    monkeypatch.setattr(PiBus0, 'gpiomem', gpio)
    prop(PiBus0.tree / 'model', b'Raspberry Pi Zero 2 W Rev 1.0\0')
    soc = PiBus0.tree / 'soc'
    mux_dt, parent_dt = soc / 'i2c0mux', soc / 'i2c@7e205000'
    prop(parent_dt / 'clock-frequency', 100000)
    prop(parent_dt / 'phandle', 111)
    prop(mux_dt / 'compatible', b'i2c-mux-pinctrl\0')
    prop(mux_dt / 'i2c-parent', 111)
    prop(mux_dt / 'pinctrl-names', b'i2c0\0i2c_csi_dsi\0')
    for channel, pin, function in ((0, 0, 4), (1, 44, 5)):
        state = soc / 'gpio@7e200000' / f'i2c0if-gpio{pin}'
        prop(state / 'phandle', 222 + channel)
        prop(mux_dt / f'pinctrl-{channel}', 222 + channel)
        prop(state / 'brcm,pins', struct.pack('>II', pin, pin + 1))
        prop(state / 'brcm,function', function)
    mux = PiBus0.platform / 'soc:i2c0mux'
    mux.mkdir()
    (mux / 'of_node').symlink_to(mux_dt)
    root = PiBus0.platform / '3f205000.i2c'
    bus1 = PiBus0.platform / '3f804000.i2c/i2c-1'
    parent = root / 'i2c-11'
    for path in (bus1, parent, PiBus0.drivers / 'i2c-bcm2835', PiBus0.drivers / 'i2c-mux-pinctrl'):
        path.mkdir(parents=True)
    (root / 'of_node').symlink_to(parent_dt)
    (root / 'driver').symlink_to(PiBus0.drivers / 'i2c-bcm2835')
    (PiBus0.devices / 'i2c-11').symlink_to(parent)
    (PiBus0.devices / 'i2c-1').symlink_to(bus1)
    events = []
    def bind():
        (mux / 'driver').symlink_to(PiBus0.drivers / 'i2c-mux-pinctrl')
        for channel, number in ((0, 0), (1, 10)):
            adapter = parent / f'i2c-{number}'
            adapter.mkdir()
            (adapter / 'mux_device').symlink_to(mux)
            (mux / f'channel-{channel}').symlink_to(adapter)
            (PiBus0.devices / adapter.name).symlink_to(adapter)
    def unbind():
        (mux / 'driver').unlink()
        for channel, number in ((0, 0), (1, 10)):
            adapter = parent / f'i2c-{number}'
            (mux / f'channel-{channel}').unlink()
            (adapter / 'mux_device').unlink()
            (PiBus0.devices / adapter.name).unlink()
            adapter.rmdir()
    bind()
    def driver_write(path, value):
        assert path.parent == PiBus0.drivers / 'i2c-mux-pinctrl' and value == 'soc:i2c0mux'
        {'bind': bind, 'unbind': unbind}[path.name]()
        events.append(path.name)
    monkeypatch.setattr(Path, 'write_text', driver_write)
    line = SimpleNamespace(used=False)
    @contextmanager
    def chip(path):
        yield SimpleNamespace(get_line_info=lambda pin: line)
    monkeypatch.setitem(sys.modules, 'gpiod', SimpleNamespace(Chip=chip))
    monkeypatch.setattr(i2c_recovery, 'find_bcm2835_gpiochip', lambda module: '/dev/gpiochip0')
    return SimpleNamespace(backend=PiBus0(), mux=mux, parent=parent, bus1=bus1, events=events, line=line)


@pytest.mark.parametrize('failure', [None, 'acquire', 'operation'])
def test_bus0_clear_only_detaches_mux_and_restores_after_errors(station, monkeypatch, failure):
    backend = station.backend
    @contextmanager
    def request(module, chip, sda, scl):
        assert (sda, scl) == (0, 1)
        assert (backend.devices / 'i2c-1').resolve(strict=True) == station.bus1
        assert (backend.controller / 'driver').is_symlink()
        assert not (backend.devices / 'i2c-0').exists()
        if failure == 'acquire':
            raise OSError(failure)
        try:
            yield object()
        finally:
            station.events.append('release')
    monkeypatch.setattr(i2c_recovery, 'open_drain_lines', request)
    assert backend.clock_hz == 100000 and backend.levels() == (True, True)
    def operate():
        with backend.gpio():
            if failure:
                raise OSError(failure)
    if failure:
        with pytest.raises(OSError, match=failure):
            operate()
    else:
        operate()
    assert station.events == (['unbind', 'bind'] if failure == 'acquire' else ['unbind', 'release', 'bind'])
    assert backend.levels() == (True, True)


def test_interrupted_recovery_can_rebind_once_with_gpio_offline(station, monkeypatch):
    backend = station.backend
    (backend.driver / 'unbind').write_text(backend.mux.name)
    monkeypatch.setitem(sys.modules, 'gpiod', None)
    restarted = PiBus0()
    restarted.restore()
    restarted.restore()
    assert station.events == ['unbind', 'bind']


@pytest.mark.parametrize('change', ['client0', 'client10', 'client11', 'new_peer', 'wrong_mux',
                                    'wrong_driver', 'wrong_channel', 'bus1_on_parent', 'pin_assignment',
                                    'parent_phandle', 'extra_channel'])
def test_unsafe_topology_never_detaches(station, change):
    backend = station.backend
    if change.startswith('client'):
        (backend.devices / (change[6:] + '-0068')).mkdir()
    elif change == 'new_peer':
        (station.parent / 'i2c-13').mkdir()
        (backend.devices / 'i2c-13').symlink_to(station.parent / 'i2c-13')
    elif change == 'wrong_mux':
        link = backend.devices / 'i2c-0/mux_device'
        link.unlink()
        link.symlink_to(backend.controller)
    elif change == 'wrong_driver':
        (station.mux / 'driver').unlink()
        (station.mux / 'driver').symlink_to(backend.drivers / 'i2c-bcm2835')
    elif change == 'wrong_channel':
        (station.mux / 'channel-0').unlink()
        (station.mux / 'channel-0').symlink_to(station.parent / 'i2c-10')
    elif change == 'bus1_on_parent':
        (backend.devices / 'i2c-1').unlink()
        (station.parent / 'i2c-1').mkdir()
        (backend.devices / 'i2c-1').symlink_to(station.parent / 'i2c-1')
    elif change == 'pin_assignment':
        prop(backend.tree / 'soc/gpio@7e200000/i2c0if-gpio0/brcm,pins', struct.pack('>II', 2, 3))
    elif change == 'parent_phandle':
        prop(backend.tree / 'soc/i2c0mux/i2c-parent', 999)
    else:
        (station.mux / 'channel-2').symlink_to(station.bus1)
    with pytest.raises(RuntimeError):
        with backend.gpio():
            pytest.fail('unsafe GPIO access')
    assert station.events == []


@pytest.mark.parametrize('header,camera,owned,expected', [
    (36, 0, False, (False, True)), (0, 0, False, (False, True)),
    (0, 0, True, None), (36, 5 << 15, False, None), (4, 0, False, None)])
def test_only_header_i2c_or_released_unclaimed_inputs(station, header, camera, owned, expected):
    backend = station.backend
    station.line.used = owned
    regs = bytearray(4096)
    struct.pack_into('<I', regs, 0, header)
    struct.pack_into('<I', regs, 0x10, camera)
    struct.pack_into('<I', regs, 0x34, 2)
    backend.gpiomem.write_bytes(regs)
    if expected is None:
        with pytest.raises(RuntimeError):
            backend.levels()
    else:
        assert backend.levels() == expected


@pytest.mark.parametrize('minor,blocked', [(0, True), (10, True), (11, True), (1, False)])
def test_descriptor_guard_covers_only_bsc0_family(station, monkeypatch, minor, blocked):
    backend = station.backend
    class Entries(list):
        def __enter__(self): return self
        def __exit__(self, *args): pass
    pid = SimpleNamespace(name='123', path=str(backend.proc / '123'))
    fd = SimpleNamespace(stat=lambda: SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(89, minor)))
    monkeypatch.setattr(os, 'scandir', lambda path: Entries([pid] if path == backend.proc else [fd]))
    assert backend.handles_open() is blocked


@pytest.mark.parametrize('checks,events', [([True], []), ([False, True], ['unbind', 'bind'])])
def test_handle_race_rechecks_before_gpio(station, monkeypatch, checks, events):
    backend = station.backend
    seq = iter(checks)
    monkeypatch.setattr(backend, 'handles_open', lambda: next(seq))
    with pytest.raises(RuntimeError, match='handle'):
        with backend.gpio():
            pytest.fail('bus was opened')
    assert station.events == events


def test_inaccessible_process_defers_recovery(station, monkeypatch):
    backend = station.backend
    (backend.proc / '123/fd').mkdir(parents=True)
    scan = os.scandir
    def denied(path):
        if str(path) == str(backend.proc / '123/fd'):
            raise PermissionError('restricted procfs')
        return scan(path)
    monkeypatch.setattr(os, 'scandir', denied)
    with pytest.raises(PermissionError):
        with backend.gpio():
            pytest.fail('uninspected process')
    assert station.events == []


def test_incomplete_descriptor_check_has_a_deadline(station, monkeypatch):
    backend = station.backend
    (backend.proc / '123/fd').mkdir(parents=True)
    clock = iter([0, 3])
    monkeypatch.setattr(i2c_zero.time, 'monotonic', lambda: next(clock))
    with pytest.raises(RuntimeError, match='timed out'):
        backend.handles_open()
    assert station.events == []


def test_shared_line_driver_uses_only_the_selected_pair(monkeypatch):
    pins = {0: True, 1: True}
    @contextmanager
    def request(chip, *, consumer, config):
        assert list(config) == [(0, 1)] and chip == 'gpio'
        yield SimpleNamespace(get_value=pins.__getitem__, set_value=pins.__setitem__)
    line = SimpleNamespace(Direction=SimpleNamespace(OUTPUT='out'), Drive=SimpleNamespace(OPEN_DRAIN='od'),
                           Value=SimpleNamespace(ACTIVE=True, INACTIVE=False))
    monkeypatch.setitem(sys.modules, 'gpiod.line', line)
    gpio = SimpleNamespace(LineSettings=lambda **kwargs: kwargs, request_lines=request)
    with i2c_recovery.open_drain_lines(gpio, 'gpio', 0, 1) as io:
        io.low_scl()
        assert io.sda() and not io.scl()
        io.release_scl()
        io.low_sda()
        assert not io.sda() and io.scl()
        io.release_sda()
    assert pins == {0: True, 1: True}
