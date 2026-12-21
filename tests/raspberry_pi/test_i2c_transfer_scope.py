from contextlib import ExitStack
import sys
from types import SimpleNamespace

import pytest

from pendulum_pi import i2c_bus
from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings
from pendulum_pi.i2c_bus import BusBusy, bus_lock
from pendulum_pi.peripherals import SensorChannel


@pytest.mark.parametrize('name', ['sht4x', 'bmp280'])
@pytest.mark.parametrize('interruption', ['contention', 'new_generation', 'suspended'])
def test_sensor_conversion_releases_shared_lock_and_checks_recovery(
        tmp_path, monkeypatch, name, interruption):
    (tmp_path / 'bus-1.lock').touch()
    status_path = tmp_path / 'status.json'
    atomic_json(status_path, {'generation': 'old'})
    monkeypatch.setattr(i2c_bus, 'RECOVERY_DIR', tmp_path)
    operations = []
    other_worker = ExitStack()
    now = 0.

    def assert_shared_lock_held():
        with pytest.raises(BusBusy), bus_lock(tmp_path):
            pytest.fail('Physical bus access was unlocked')

    def retry_sleep(seconds):
        nonlocal now
        assert seconds == pytest.approx(.002)
        assert interruption == 'contention'
        now += seconds
        other_worker.close()
        operations.append('retry')

    monkeypatch.setattr(i2c_bus, 'time', SimpleNamespace(monotonic=lambda: now,
                                                      sleep=retry_sleep))

    class PhysicalBus:
        def __init__(self, number):
            assert_shared_lock_held()
            operations.append('open')

        def try_lock(self):
            with bus_lock(tmp_path):
                return True

        def unlock(self):
            with bus_lock(tmp_path):
                pass

        def deinit(self):
            with bus_lock(tmp_path):
                operations.append('close')

        def writeto(self, address, command):
            assert_shared_lock_held()
            operations.append('write')

        def readfrom_into(self, address, buffer):
            assert_shared_lock_held()
            operations.append('read')

    class Driver:
        def __init__(self, bus, address):
            self.bus, self.address = bus, address
            with bus_lock(tmp_path):
                operations.append('init')

        def _measure(self):
            assert self.bus.try_lock()
            try:
                self.bus.writeto(self.address, b'\x00')
                # Adafruit holds its local lock during this wait. A different
                # worker must still be able to claim the process-shared lock.
                if interruption == 'contention':
                    other_worker.enter_context(bus_lock(tmp_path))
                else:
                    with bus_lock(tmp_path):
                        status = {'generation': 'new'} if interruption == 'new_generation' else {
                            'generation': 'old', 'blocked': True, 'state': 'quiescing'}
                        atomic_json(status_path, status)
                self.bus.readfrom_into(self.address, bytearray(6))
            finally:
                self.bus.unlock()

        @property
        def measurements(self):
            self._measure()
            return 20, 40

        @property
        def pressure(self):
            self._measure()
            return 1000

    monkeypatch.setitem(sys.modules, 'adafruit_extended_bus', SimpleNamespace(ExtendedI2C=PhysicalBus))
    monkeypatch.setitem(sys.modules, 'adafruit_sht4x', SimpleNamespace(
        SHT4x=Driver, Mode=SimpleNamespace(NOHEAT_HIGHPRECISION=1)))
    monkeypatch.setitem(sys.modules, 'adafruit_bmp280', SimpleNamespace(Adafruit_BMP280_I2C=Driver))
    channel = SensorChannel(name)
    with other_worker:
        channel.poll(Settings(), 0, clock=lambda: 0)
    assert channel.consecutive_failures == 0
    if interruption == 'contention':
        assert operations == ['open', 'init', 'write', 'retry', 'read']
        assert channel.ok is (name == 'sht4x')
        assert channel.warming_up is (name == 'bmp280')
    else:
        assert operations == ['open', 'init', 'write', 'close']
        assert channel.sensor is None and not channel.values
        if interruption == 'suspended':
            assert channel.error == 'I2C bus recovery: quiescing'
