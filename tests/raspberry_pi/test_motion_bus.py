"""Verify a dedicated motion adapter without touching I2C hardware."""
from dataclasses import replace
from datetime import datetime, timezone
import csv
import gzip
import json
from threading import Event
from types import SimpleNamespace

import pytest

from pendulum_pi import i2c_bus, motion_logger, motion_recording
from pendulum_pi.config import Settings, load_settings, update_settings


@pytest.fixture
def station(tmp_path):
    runtime = tmp_path / 'run'
    runtime.mkdir()
    return replace(Settings(), runtime_dir=runtime, data_dir=tmp_path / 'data', min_free_mb=0)


def test_legacy_config_keeps_motion_on_bus_one(tmp_path):
    config = tmp_path / 'config.json'
    config.write_text('{"sensor_bus": 1, "oled_bus": 1}')
    assert load_settings(config).motion_bus == 1


@pytest.mark.parametrize('invalid', [-1, 256, False, 0.5, '0'])
def test_motion_bus_config_requires_a_valid_adapter_number(invalid):
    with pytest.raises(ValueError, match='motion_bus'):
        update_settings(Settings(), {'motion_bus': invalid}, hot_only=False)


@pytest.mark.parametrize(('bus', 'other_workers_disabled'), [(0, False), (0, True), (1, False)])
def test_motion_run_routes_through_chosen_adapter(
        tmp_path, monkeypatch, station, bus, other_workers_disabled):
    epoch = datetime(2026, 12, 23, 12, tzinfo=timezone.utc).timestamp()
    clock = SimpleNamespace(time=lambda: epoch)
    monkeypatch.setattr(motion_logger, 'time', clock)
    monkeypatch.setattr(motion_recording, 'time', clock)
    bus_path = tmp_path / 'shared-i2c'
    bus_path.mkdir()
    (bus_path / 'bus-1.lock').touch()
    (bus_path / 'status.json').write_text('{"generation": "test-generation"}')
    monkeypatch.setattr(i2c_bus, 'RECOVERY_DIR', bus_path)

    def record(coordinator, address, duration, enqueue, stop):
        assert coordinator.number == bus and address == 0x19
        assert (station.runtime_dir / f'motion-i2c-{bus}-19.lock').is_file()
        assert duration is None
        with coordinator.transaction() as generation:
            assert generation == ('test-generation' if bus == 1 else None)
            if bus == 1:
                with pytest.raises(i2c_bus.BusBusy), i2c_bus.bus_lock(bus_path):
                    pytest.fail('Motion on bus 1 must hold the shared lock')
            else:
                with i2c_bus.bus_lock(bus_path):
                    pass
        start_ms = int(epoch * 1000)
        enqueue([(start_ms, 1, 2, 0, 1, 2, 3), (start_ms + 10, 1, 3, 10, 4, 5, 6)])

    monkeypatch.setattr(motion_logger, '_record', record)
    settings = replace(station, motion_bus=bus)
    if other_workers_disabled:
        settings = replace(settings, sensor_bus=bus, oled_bus=bus, sensors_enabled=False, oled_enabled=False)
    result = motion_logger.run_motion(settings, Event(), tmp_path / 'motion')
    assert result['samples'] == 2
    assert list(station.runtime_dir.glob('*.lock')) == [station.runtime_dir / f'motion-i2c-{bus}-19.lock']

    events, = (tmp_path / 'motion' / '2026-12-23').glob('session-*/events.jsonl')
    start = json.loads(events.read_text().splitlines()[0])
    assert start['kind'] == 'start' and start['bus'] == bus and start['sample_rate_hz'] == 100
    chunk, = events.parent.glob('raw-*.csv.gz')
    with gzip.open(chunk, 'rt', newline='') as stream:
        samples = list(csv.DictReader(stream))
    assert [int(row['elapsed_ms']) for row in samples] == [0, 10]


@pytest.mark.parametrize('bus_owner', ['sensor_bus', 'oled_bus'])
def test_motion_rejects_a_shared_nonstandard_bus(tmp_path, station, bus_owner):
    with pytest.raises(ValueError, match=r'(?i)dedicated|shared|conflict'):
        settings = replace(station, motion_bus=0, **{bus_owner: 0})
        motion_logger.run_motion(settings, Event(), tmp_path / 'motion')
    assert not (tmp_path / 'motion').exists()
    assert not list(station.runtime_dir.iterdir())
