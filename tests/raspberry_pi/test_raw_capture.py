"""Run the real serial owner and restart its separate consumer on a synthetic UART."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from dataclasses import replace
import json
import os
from pathlib import Path
import pty
import select
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from pendulum_pi import optical_calibration
from pendulum_pi.common import atomic_json, read_json
from pendulum_pi.config import Settings, save_settings
from pendulum_pi.protocol import SCHEMAS
from pendulum_pi.raw_capture import ACK, DATABASE, STATUS, append, open_journal, prune
from pendulum_pi.journal_reader import JournalReader
from pendulum_pi.optical_calibration import geometry_at, save_geometry
from pendulum_pi.sensor_history import SensorHistory
from pendulum_pi.service import Acquisition
from pendulum_pi.transport import Input


def wait_until(condition, processes):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        for process in processes:
            if process.poll() is not None:
                raise AssertionError(process.stderr.read().decode())
        if condition():
            return
        time.sleep(.05)
    raise AssertionError('Timed out waiting for receiver')


def input_lines(seq):
    return (f'CPS,{seq},{seq * 16000000},2,0,0,64,64,0\n'
            f'CSW,{seq},0,15600000,16000000,31600000,32000000,0,0,0\n').encode()


def test_restart_enrichment_with_inflight_raw_and_commands(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    processes = []
    config = tmp_path / 'config.json'
    data = tmp_path / 'data'
    package = Path(__file__).resolve().parents[2] / 'Raspberry.Pi'

    monkeypatch.syspath_prepend(str(package / 'deploy'))
    from capture_continuity import capture_progress, capture_snapshot

    def launch(*module):
        # Non-Linux hosts lack /proc's boot UUID. Supply one synthetic clock
        # epoch to both subprocesses so the production guard can fail closed.
        start = ("import sys, runpy, pendulum_pi.common as common; "
                 "common.boot_id = lambda: 'synthetic-boot'; "
                 "sys.argv.pop(0); runpy.run_module(sys.argv[0], run_name='__main__')")
        process = subprocess.Popen([sys.executable, '-c', start, *module, '--config', str(config)],
                                   cwd=package, stderr=subprocess.PIPE)
        processes.append(process)
        return process

    def stop(process, *, crash=False):
        processes.remove(process)
        if crash:
            process.kill()
        else:
            process.terminate()
        process.wait(timeout=8)
        if not crash:
            assert process.returncode == 0, process.stderr.read().decode()

    def committed():
        for path in data.glob('*/segment-*/manifest.json'):
            info = read_json(path)
            if info and info.get('nano_cursor'):
                yield path.parent, info

    def recorded(seq):
        return any(info['nano_cursor']['previous_seq'] == {'CPS': seq, 'CSW': seq}
                   for _, info in committed())

    with tempfile.TemporaryDirectory(dir='/tmp') as name:
        runtime = Path(name)
        settings = Settings(data_dir=data, runtime_dir=runtime, min_free_mb=0, flush_seconds=.3,
                            serial_port=os.ttyname(slave))
        save_settings(config, settings)
        try:
            raw = launch('pendulum_pi.raw_capture')
            worker = launch('pendulum_pi', 'acquire')
            wait_until(lambda: select.select([master], [], [], .1)[0], processes)
            assert b'emit meta\n' in os.read(master, 1024)
            metadata = b'partial\nCFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=demo\n'
            for tag, (schema, fields) in SCHEMAS.items():
                metadata += (','.join(['SCH', tag, schema, *fields]) + '\n').encode()
            os.write(master, metadata + input_lines(1))
            wait_until(lambda: recorded(1), processes)
            wait_until(lambda: read_json(runtime / 'status.json', {}).get('latest', {}).get(
                'CSW', {}).get('seq') == 1, processes)
            before = capture_snapshot(config, acquire_restart=True)
            session = read_json(data / 'last_session.json')['session']
            stop(worker)
            generation = next(committed())[1]['nano_cursor']['generation']
            os.write(master, b''.join(input_lines(i) for i in range(2, 10)))
            with closing(sqlite3.connect(data / DATABASE)) as db:
                wait_until(lambda: db.execute('SELECT 1 FROM events WHERE raw=?',
                                              (input_lines(9).splitlines(True)[1],)).fetchone(), processes)
            worker = launch('pendulum_pi', 'acquire')
            after = capture_progress(config, before, acquire_restart=True)
            assert after['journal']['committed_id'] >= after['journal']['catch_up_id']
            wait_until(lambda: recorded(9), processes)
            os.write(master, input_lines(10))
            stop(worker, crash=True)
            worker = launch('pendulum_pi', 'acquire')
            os.write(master, input_lines(11))
            wait_until(lambda: recorded(11), processes)
            assert read_json(runtime / STATUS)['transport']['generation'] == generation
            assert read_json(data / 'last_session.json')['session'] == session
            ident = 'f' * 32
            atomic_json(runtime / 'commands' / (ident + '.json'),
                        dict(id=ident, command='set ppsFastShift 6', created_monotonic=time.monotonic()))
            received = bytearray()

            def command_sent():
                if select.select([master], [], [], .1)[0]:
                    received.extend(os.read(master, 4096))
                return b'set ppsFastShift 6\n' in received

            wait_until(command_sent, processes)
            os.write(master, b'STS,OK,set,ppsFastShift,6\n')
            wait_until(lambda: read_json(runtime / 'results' / (ident + '.json'), {}).get('state') == 'ok', processes)
            save_settings(config, replace(settings, logging_enabled=False))
            wait_until(lambda: read_json(runtime / STATUS).get('logging_enabled') is False, processes)
            os.write(master, b'STS,OK,monitor-only\n' + input_lines(12))
            wait_until(lambda: read_json(runtime / 'status.json', {}).get('latest', {}).get(
                'CPS', {}).get('seq') == 12, processes)
            save_settings(config, settings)
            wait_until(lambda: read_json(runtime / STATUS).get('logging_enabled') is True, processes)
            os.write(master, input_lines(13))
            wait_until(lambda: recorded(13), processes)
            stop(worker)
            stop(raw)
            wire = []
            for directory, info in sorted(committed()):
                length = info['committed_bytes']['RAW.jsonl']
                for line in (directory / 'RAW.jsonl').read_bytes()[:length].splitlines():
                    wire.append(bytes.fromhex(json.loads(line)['raw_hex']))
            assert b''.join(wire).startswith(metadata + b''.join(input_lines(i) for i in range(1, 12)))
            assert b'monitor-only' not in b''.join(wire)
            for file in ('PCPS.CSV', 'PCSW.CSV'):
                sequences = []
                for directory, info in sorted(committed()):
                    length = info['committed_bytes'][file]
                    lines = (directory / file).read_bytes()[:length].decode().splitlines()
                    sequences.extend(int(row['seq']) for row in csv.DictReader(lines))
                assert sequences == [*range(1, 12), 13]
        finally:
            for process in processes:
                process.kill()
                process.wait()
            os.close(slave)
            os.close(master)


def test_reclaim_only_durable_acknowledged_prefix(tmp_path):
    settings = replace(Settings(), data_dir=tmp_path, runtime_dir=tmp_path)
    with closing(open_journal(settings)) as db:
        identity, = db.execute('SELECT identity FROM journal').fetchone()
        append(db, [Input('line', b'a'), Input('line', b'b')], 'boot', settings)
        atomic_json(tmp_path / ACK, {'identity': 'another journal', 'id': 2})
        prune(db, tmp_path, identity)
        assert db.execute('SELECT count(*) FROM events').fetchone() == (2,)
        atomic_json(tmp_path / ACK, {'identity': identity, 'id': 1})
        prune(db, tmp_path, identity)
        assert db.execute('SELECT raw FROM events').fetchall() == [(b'b',)]


@pytest.mark.parametrize('geometry', [{}, {'optical_path_mm': 5.2, 'pivot_to_beam_mm': 248.5}])
def test_replay_after_reboot_uses_original_boot_settings_and_sensor_time(tmp_path, geometry):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run', min_free_mb=0)
    history = SensorHistory(settings)
    history.boot = 'old-boot'
    for mono, temperature in ((99., 19.), (102., 25.)):
        history.append(dict(updated_monotonic=mono, temperature_C=temperature,
                            sht4x={'last_good_monotonic': mono}))
    history.close()
    reader = JournalReader(settings)
    reader.identity = 'test-journal'
    app = Acquisition(settings, reader=reader)
    app.start_recording()
    atomic_json(settings.runtime_dir / 'sensors.json', dict(updated_monotonic=90., temperature_C=31.,
                                                           sht4x={'last_good_monotonic': 90.}))
    lines = [b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=test\n']
    for tag, (schema, fields) in SCHEMAS.items():
        lines.append((','.join(['SCH', tag, schema, *fields]) + '\n').encode())
    lines.extend(input_lines(1).splitlines(True))
    context = dict(pps_holdover_seconds=30, target_period_s=2.05, forecast_cycle_length=0)
    for index, raw in enumerate(lines, 1):
        app.consume(Input('line', raw, mono=100., epoch=1800000000., generation=1,
                          journal_id=index, receipt_boot='old-boot', measurement_settings={**context, **geometry}))
    app.recorder.close()
    journal = (app.recorder.path / 'ANALYSIS.jsonl').read_text().splitlines()
    assert len(journal) == 2
    for line in journal:
        value = json.loads(line)
        assert value['boot_id'] == 'old-boot'
        assert value['settings'] == context
        assert value.get('optical_geometry', {}) == geometry
        assert value['environment']['temperature_C'] == 19.
        assert value['mono'] == 100.


def test_calibration_changes_follow_durable_receipt_order_through_backlog(tmp_path):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run', min_free_mb=0)
    old = {'optical_path_mm': 3.2, 'pivot_to_beam_mm': 240.0}
    configured = replace(settings, **old)
    headers = [b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=test\n']
    headers.extend((','.join(['SCH', tag, schema, *fields])+'\n').encode()
                   for tag, (schema, fields) in SCHEMAS.items())
    with closing(open_journal(settings)) as db:
        journal, = db.execute('SELECT identity FROM journal').fetchone()
        append(db, [Input('line', raw, mono=90., epoch=1800000010., generation=1) for raw in headers],
               'same-boot', configured)
        for seq, patch in enumerate((None, {'optical_path_mm': 5.2, 'pivot_to_beam_mm': 248.5},
                                     {'optical_path_mm': 6.4}, dict.fromkeys(old)), 1):
            if patch is not None:
                save_geometry(configured, patch)
            rows = [Input('line', raw, mono=90.+seq, epoch=1800000010.-seq, generation=1)
                    for raw in input_lines(seq).splitlines(True)]
            append(db, rows, 'same-boot', configured)
        receipts = db.execute('SELECT id, raw, mono, epoch, generation, settings FROM events ORDER BY id').fetchall()
        assert all(json.loads(context)['optical_path_mm'] == old['optical_path_mm'] for *_, context in receipts)

    reader = JournalReader(settings)
    reader.identity = journal
    app = Acquisition(settings, reader=reader)
    app.start_recording()
    for receipt, raw, mono, epoch, generation, context in receipts:
        app.consume(Input('line', raw, mono=mono, epoch=epoch, generation=generation,
                          journal_id=receipt, receipt_boot='same-boot', measurement_settings=json.loads(context)))
    app.recorder.close()
    records = [json.loads(line) for line in (app.recorder.path / 'ANALYSIS.jsonl').read_text().splitlines()]
    assert [row.get('optical_geometry') for row in records if row['tag'] == 'CSW'] == [
        old, {'optical_path_mm': 5.2, 'pivot_to_beam_mm': 248.5},
        {'optical_path_mm': 6.4, 'pivot_to_beam_mm': 248.5}, None,
    ]


def test_calibration_change_after_ack_uses_the_persistent_receipt_frontier(tmp_path):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run')
    with closing(open_journal(settings)) as db:
        identity, = db.execute('SELECT identity FROM journal').fetchone()
        append(db, [Input('line', b'one')], 'previous-boot', settings)
        with db:
            db.execute('DELETE FROM events')
        save_geometry(settings, {'optical_path_mm': 5.2})
        assert geometry_at(settings.data_dir, identity, 1) is None
        append(db, [Input('line', b'two')], 'current-boot', settings)
        assert geometry_at(settings.data_dir, identity, 2) == (5.2, None)


def test_calibration_save_fences_enrichment_without_blocking_the_raw_writer(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run')
    selected, commit = threading.Event(), threading.Event()
    original = optical_calibration._journal_frontier

    def pause_save(data_dir):
        frontier = original(data_dir)
        selected.set()
        assert commit.wait(2)
        return frontier

    with closing(open_journal(settings)) as db, ThreadPoolExecutor(max_workers=2) as pool:
        identity, = db.execute('SELECT identity FROM journal').fetchone()
        append(db, [Input('line', b'one')], 'boot', settings)
        monkeypatch.setattr(optical_calibration, '_journal_frontier', pause_save)
        save = pool.submit(save_geometry, settings, {'optical_path_mm': 5.2})
        try:
            assert selected.wait(2)
            append(db, [Input('line', b'two')], 'boot', settings)
            lookup = pool.submit(geometry_at, settings.data_dir, identity, 2)
            with pytest.raises(TimeoutError):
                lookup.result(timeout=.05)
        finally:
            commit.set()
        save.result(timeout=2)
        assert lookup.result(timeout=2) == (5.2, None)
        assert geometry_at(settings.data_dir, identity, 1) is None


def test_failed_enrichment_retains_uncommitted_input(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'run', min_free_mb=0)
    reader = JournalReader(settings)
    reader.identity = 'test-journal'
    worker = Acquisition(settings, reader=reader)
    worker.start_recording()
    worker.consume(Input('line', b'STS,OK\n', generation=2, journal_id=1, receipt_boot=worker.boot_id))
    worker.recorder.sync()
    original = worker.recorder.path

    def fail(*args):
        raise OSError('synthetic enrichment failure')

    monkeypatch.setattr(worker.recorder, 'status_line', fail)
    event = Input('line', b'STS,OK,new\n', generation=2, journal_id=2, receipt_boot=worker.boot_id)
    with pytest.raises(OSError, match='synthetic enrichment failure'):
        worker.consume(event)
    worker.recorder.close()
    assert read_json(original / 'manifest.json')['nano_cursor']['id'] == 1
    assert read_json(settings.runtime_dir / ACK)['id'] == 1
    resumed = Acquisition(settings, reader=JournalReader(settings))
    resumed.start_recording()
    assert resumed.reader.position == 1
    resumed.consume(event)
    resumed.recorder.close()
    assert read_json(settings.runtime_dir / ACK)['id'] == 2
    assert len((resumed.recorder.path / 'RAW.jsonl').read_text().splitlines()) == 1


@pytest.mark.parametrize('earlier_rows', [0, 2])
def test_restored_inbox_allocates_after_committed_outputs(tmp_path, earlier_rows):
    settings = Settings(data_dir=tmp_path / 'data', runtime_dir=tmp_path / 'runtime', min_free_mb=0)
    with closing(open_journal(settings)) as db:
        identity, = db.execute('SELECT identity FROM journal').fetchone()
        if earlier_rows:
            append(db, [Input('line', b'old')] * earlier_rows, 'old', settings)
    worker = Acquisition(settings, reader=JournalReader(settings))
    worker.reader.identity = identity
    worker.start_recording()
    worker.consume(Input('line', b'STS,OK\n', generation=1, journal_id=7, receipt_boot=worker.boot_id))
    worker.recorder.close()
    # A temporary rollback to the legacy service updates only its own pointer.
    atomic_json(settings.data_dir / 'last_session.json', {'session': 'legacy'})
    resumed = Acquisition(settings, reader=JournalReader(settings))
    resumed.start_recording()
    assert resumed.reader.position == 7
    resumed.recorder.close()
    with closing(open_journal(settings)) as db:
        append(db, [Input('line', b'new')], 'new', settings)
        assert db.execute('SELECT id FROM events WHERE raw=?', (b'new',)).fetchone() == (8,)
