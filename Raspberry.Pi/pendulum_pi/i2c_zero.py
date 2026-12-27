"""Bus clear for the explicitly dedicated Zero 2 W BSC0 pinctrl mux.

The station operator reserves the whole BSC0 hierarchy, including the CSI/DSI
channel, and all motion transactions use the bus-0 lock. File-descriptor and
kernel-client checks can detect existing users but cannot exclude a new,
noncooperating opener. The physical controllers remain bound throughout.
"""
from contextlib import contextmanager
import mmap
import os
from pathlib import Path
import stat
import struct
import time


class PiBus0:
    platform = Path('/sys/bus/platform/devices')
    drivers = Path('/sys/bus/platform/drivers')
    devices = Path('/sys/bus/i2c/devices')
    tree = Path('/sys/firmware/devicetree/base')
    proc = Path('/proc')
    gpiomem = Path('/dev/gpiomem')

    def __init__(self):
        if not (self.tree / 'model').read_bytes().startswith(b'Raspberry Pi Zero 2 W'):
            raise RuntimeError('Bus-0 recovery requires a Raspberry Pi Zero 2 W')
        self.controller = self.platform / '3f205000.i2c'
        self.mux = self.platform / 'soc:i2c0mux'
        self.driver = self.drivers / 'i2c-mux-pinctrl'
        # The parent, platform device and DT survive a mux-only unbind. Do not
        # require the child adapters here; startup may need to restore them.
        self._validate_parent()
        self.clock_hz, = struct.unpack('>I', (self.controller / 'of_node/clock-frequency').read_bytes())
        if self.clock_hz not in (100000, 400000):
            raise RuntimeError('Expected a fixed 100 or 400 kHz BSC0 clock')
        self.chip = self.gpiod = None

    def _load_gpio(self):
        if self.chip is None:
            import gpiod
            from .i2c_recovery import find_bcm2835_gpiochip
            self.chip = find_bcm2835_gpiochip(gpiod)
            self.gpiod = gpiod

    def _validate_parent(self):
        soc = self.tree / 'soc'
        node = soc / 'i2c0mux'
        parent = soc / 'i2c@7e205000'
        def same(link, target):
            return link.resolve(strict=True) == target.resolve(strict=True)

        if not (same(self.controller / 'driver', self.drivers / 'i2c-bcm2835')
                and same(self.controller / 'of_node', parent)
                and same(self.devices / 'i2c-11', self.controller / 'i2c-11')
                and same(self.mux / 'of_node', node)
                and (node / 'compatible').read_bytes() == b'i2c-mux-pinctrl\0'
                and (node / 'i2c-parent').read_bytes() == (parent / 'phandle').read_bytes()
                and (node / 'pinctrl-names').read_bytes() == b'i2c0\0i2c_csi_dsi\0'):
            raise RuntimeError('Unexpected BSC0 controller or pinctrl mux')
        for channel, pin, function in ((0, 0, 4), (1, 44, 5)):
            group = soc / 'gpio@7e200000' / f'i2c0if-gpio{pin}'
            if not ((node / f'pinctrl-{channel}').read_bytes() == (group / 'phandle').read_bytes()
                    and (group / 'brcm,pins').read_bytes() == struct.pack('>II', pin, pin + 1)
                    and (group / 'brcm,function').read_bytes() == struct.pack('>I', function)):
                raise RuntimeError('Unexpected BSC0 mux pin assignment')

    def _validate_adapters(self, bound):
        self._validate_parent()
        controller = self.controller.resolve(strict=True)
        parent = controller / 'i2c-11'
        expected = {parent}
        if bound:
            if (self.mux / 'driver').resolve(strict=True) != self.driver.resolve(strict=True):
                raise RuntimeError('Unexpected BSC0 mux driver')
            if {p.name for p in self.mux.iterdir() if p.name.startswith('channel-')} != {'channel-0', 'channel-1'}:
                raise RuntimeError('Unexpected BSC0 mux channels')
            for channel, number in ((0, 0), (1, 10)):
                adapter = (self.devices / f'i2c-{number}').resolve(strict=True)
                if not (adapter == parent / f'i2c-{number}'
                        and (adapter / 'mux_device').resolve(strict=True) == self.mux.resolve(strict=True)
                        and (self.mux / f'channel-{channel}').resolve(strict=True) == adapter):
                    raise RuntimeError('Unexpected BSC0 mux child adapter')
                expected.add(adapter)
        elif (self.mux / 'driver').is_symlink():
            raise RuntimeError('BSC0 mux still bound')
        found = set()
        for entry in self.devices.iterdir():
            if entry.name.startswith(('0-', '10-', '11-')):
                raise RuntimeError('BSC0 has kernel clients')
            if entry.name.startswith('i2c-'):
                adapter = entry.resolve(strict=True)
                if entry.name == 'i2c-1' and controller in adapter.parents:
                    raise RuntimeError('Bus 1 shares the BSC0 controller')
                if controller in adapter.parents:
                    found.add(adapter)
                elif entry.name in ('i2c-0', 'i2c-10', 'i2c-11'):
                    raise RuntimeError('BSC0 adapter number in use on another controller')
        if found != expected:
            raise RuntimeError('Unexpected BSC0 adapter hierarchy')

    def levels(self):
        self._validate_adapters(bound=True)
        self._load_gpio()
        with self.gpiomem.open('rb', buffering=0) as stream:
            with mmap.mmap(stream.fileno(), 4096, access=mmap.ACCESS_READ) as registers:
                header = struct.unpack_from('<I', registers, 0)[0] & 0x3f
                camera = struct.unpack_from('<I', registers, 0x10)[0]
                value = struct.unpack_from('<I', registers, 0x34)[0]
        if any((camera >> offset) & 7 == 5 for offset in (12, 15)):
            raise RuntimeError('BSC0 CSI/DSI pin group selected')
        if header == 0:
            # Mux reprobe creates adapters but first transfer selects ALT0.
            # Between them both lines may still be released inputs.
            with self.gpiod.Chip(str(self.chip)) as chip:
                if any(chip.get_line_info(pin).used for pin in (0, 1)):
                    raise RuntimeError('BSC0 GPIO inputs have another owner')
        elif header != (4 | (4 << 3)):
            raise RuntimeError('GPIO0/1 are not assigned to BSC0 or released inputs')
        return bool(value & 1), bool(value & 2)

    def handles_open(self):
        # pathlib.glob can silently skip permission errors. An incomplete
        # scan (other than an exiting process/fd) must defer the unbind.
        deadline = time.monotonic() + 2
        with os.scandir(self.proc) as processes:
            for process in processes:
                if time.monotonic() >= deadline:
                    raise RuntimeError('BSC0 descriptor check timed out')
                if not process.name.isdigit():
                    continue
                try:
                    with os.scandir(os.path.join(process.path, 'fd')) as fds:
                        for fd in fds:
                            if time.monotonic() >= deadline:
                                raise RuntimeError('BSC0 descriptor check timed out')
                            try:
                                info = fd.stat()
                            except FileNotFoundError:
                                continue
                            if (stat.S_ISCHR(info.st_mode) and os.major(info.st_rdev) == 89
                                    and os.minor(info.st_rdev) in (0, 10, 11)):
                                return True
                except (FileNotFoundError, ProcessLookupError):
                    continue
        return False

    def restore(self):
        if not (self.mux / 'driver').is_symlink():
            self._validate_adapters(bound=False)
            (self.driver / 'bind').write_text(self.mux.name)
        self._validate_adapters(bound=True)

    @contextmanager
    def gpio(self):
        self.levels()
        if self.handles_open():
            raise RuntimeError('BSC0 acquired another open handle')
        try:
            (self.driver / 'unbind').write_text(self.mux.name)
            self._validate_adapters(bound=False)
            if self.handles_open():
                raise RuntimeError('Physical BSC0 has an open handle')
            from .i2c_recovery import open_drain_lines
            with open_drain_lines(self.gpiod, self.chip, 0, 1) as lines:
                yield lines
        finally:
            self.restore()
