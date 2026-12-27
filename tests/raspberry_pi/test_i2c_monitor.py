import json
import time

from pendulum_pi import i2c_monitor as module


def event(kind):
    return json.dumps(dict(host_epoch=time.time(), kind=kind)) + '\n'


def test_monitor_tracks_driver_recovery_without_historical_replay(tmp_path, monkeypatch):
    path = tmp_path / 'events.jsonl'
    path.write_text(event('i2c_error') + event('generation'))
    monkeypatch.setattr(module, 'motion_stream', lambda: path)
    log = tmp_path / 'history'
    m = module.Monitor(tmp_path, log)
    m.tick({'state': 'idle'})
    assert m.buses['0']['faults'] == 0 and m.buses['0']['state'] == 'idle'
    partial = event('i2c_error')
    with path.open('a') as out:
        out.write(partial[:-1])
    m.observe_motion(path)
    assert m.buses['0']['faults'] == 0
    with path.open('a') as out:
        out.write('\n' + event('i2c_error') + event('i2c_error'))
    m.observe_motion(path)
    assert m.buses['0']['state'] == 'persistent'
    assert m.buses['0']['persistent'] == 1
    m.tick({'state': 'idle'})
    m = module.Monitor(tmp_path, log)
    with path.open('a') as out:
        out.write(event('generation'))
    m.tick({'state': 'idle'})
    assert m.buses['0']['faults'] == 3
    assert m.buses['0']['resumed'] == 1 and m.buses['0']['attempts'] == 0
    assert m.buses['1']['faults'] == 0
    assert [json.loads(line)['event'] for line in log.read_text().splitlines()] == [
        'fault', 'persistent', 'resumed']
    stamp = m.path.stat().st_mtime_ns
    m.tick({'state': 'idle'})
    assert m.path.stat().st_mtime_ns == stamp


def test_missing_stream_or_oversized_backlog_becomes_unknown(tmp_path):
    m = module.Monitor(tmp_path, tmp_path / 'log')
    p = tmp_path / 'events'
    p.write_text(event('generation'))
    m.observe_motion(p)
    m.observe_motion(None)
    assert m.buses['0']['state'] == 'unknown'
    p.write_text('a' * 70000)
    m.observe_motion(p)
    assert m.cursor is None


def test_electrical_release_is_not_client_recovery(tmp_path, monkeypatch):
    m = module.Monitor(tmp_path, tmp_path / 'log')
    monkeypatch.setattr(module, 'motion_stream', lambda: None)
    monkeypatch.setattr(module, 'clients_healthy', lambda *_: False)
    m.fault('1')
    m.event('1', 'attempt')
    m.event('1', 'released', {'pulses': 3})
    m.tick({'state': 'verifying'})
    m.tick({'state': 'idle'})
    assert not m.buses['1']['resumed']
    monkeypatch.setattr(module, 'clients_healthy', lambda *_: True)
    m.next_clients = 0
    m.tick({'state': 'idle'})
    assert m.buses['1']['resumed'] == 1 and m.buses['1']['releases'] == 1
    assert m.buses['0']['state'] == 'unknown'


def test_fresh_data_required_from_both_sensors_and_display(tmp_path):
    row = {'ok': True, 'last_good_monotonic': 55}
    (tmp_path / 'sensors.json').write_text(json.dumps(dict(sht4x=row, bmp280=row)))
    (tmp_path / 'oled.json').write_text(json.dumps(row))
    assert module.clients_healthy(50, 60, tmp_path)
    assert not module.clients_healthy(55, 60, tmp_path)
    assert not module.clients_healthy(50, 130, tmp_path)
    (tmp_path / 'oled.json').write_text('{}')
    assert not module.clients_healthy(50, 60, tmp_path)
