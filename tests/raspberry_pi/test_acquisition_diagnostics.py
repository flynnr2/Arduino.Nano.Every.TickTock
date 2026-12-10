"""Synthetic evidence and blocked-I/O checks; no live device or process signals."""
import importlib.util
import json
import os
from pathlib import Path
import threading
import time

import pytest

from pendulum_pi import acquisition_diagnostics as diagnostic
from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings
from pendulum_pi.service import Acquisition
from pendulum_pi.transport import Input


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run', min_free_mb=0)


def test_nested_stage_restores_outer_operation_and_completes_on_error():
    stage = diagnostic.Stage()
    with stage.operation('outer'):
        started = stage.current[1]
        with pytest.raises(OSError), stage.operation('inner'):
            assert stage.snapshot(time.monotonic())['operation'] == 'inner'
            raise OSError('synthetic')
        assert stage.current[0] == 'outer' and stage.current[1] == started
    assert stage.snapshot(time.monotonic())['operation'] == 'idle'
    assert stage.current[2] == 2
    assert stage.completed is not None


def test_python_evidence_is_bounded_rate_limited_and_omits_locals(settings):
    stages = [diagnostic.Stage() for _ in range(3)]
    publisher = diagnostic.AcquisitionDiagnostics(settings.runtime_dir, 'synthetic', *stages)
    private_token = 'secret-locals-must-never-appear'
    publisher.publish(now=100)
    publisher.publish(now=101)
    assert len(publisher.stacks) == 1
    for now in (160, 220, 280, 340):
        publisher.publish(now=now)
    raw = (settings.runtime_dir/diagnostic.DOCUMENT).read_bytes()
    assert private_token.encode() not in raw and len(raw) <= diagnostic.MAX_BYTES
    value = json.loads(raw)
    assert len(value['python_stacks']) == 3
    assert all(len(stack['threads']) <= diagnostic.MAX_THREADS for stack in value['python_stacks'])
    assert all(len(thread['frames']) <= diagnostic.MAX_FRAMES
               for stack in value['python_stacks'] for thread in stack['threads'])
    assert all(set(frame) == {'file', 'function', 'line'}
               for stack in value['python_stacks'] for thread in stack['threads'] for frame in thread['frames'])


def test_receiver_publishes_stall_frames_while_fsync_blocks_main(settings, monkeypatch):
    import pendulum_pi.recording as recording
    import pendulum_pi.service as service
    app = Acquisition(settings)
    app.recorder.start('synthetic')
    entered, release = threading.Event(), threading.Event()
    real_sync = recording.os.fsync
    heartbeats = []
    monkeypatch.setattr(service, 'notify_watchdog', lambda: heartbeats.append(True))
    monkeypatch.setattr(diagnostic, 'STALL_SECONDS', .01)
    monkeypatch.setattr(diagnostic, 'STALL_STACK_SECONDS', 0)
    def blocked_sync(fd):
        entered.set()
        assert release.wait(5)
        return real_sync(fd)
    monkeypatch.setattr(recording.os, 'fsync', blocked_sync)
    app.recorder.last_sync = float('-inf')
    worker = threading.Thread(target=lambda: app.periodic(force=True), name='synthetic-consumer')
    publisher = threading.Thread(target=app.receiver_health, name='synthetic-publisher')
    worker.start()
    assert entered.wait(2)
    publisher.start()
    try:
        deadline = time.monotonic() + 3
        found = None
        while time.monotonic() < deadline:
            try:
                value = json.loads((settings.runtime_dir/diagnostic.DOCUMENT).read_text())
                found = next((stack for stack in value['python_stacks'] if stack['reason'] == 'operation_stall'), None)
                if found:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.01)
        assert found is not None
        assert found['stages']['recorder']['operation'].startswith('fsync:')
        consumer = next(thread for thread in found['threads'] if thread['name'] == 'synthetic-consumer')
        assert any(frame['function'] == 'blocked_sync' for frame in consumer['frames'])
        assert not heartbeats
        assert app.recorder.committed_capture is None
    finally:
        release.set()
        worker.join(3)
        app.stop.set()
        publisher.join(2)
        monkeypatch.setattr(recording.os, 'fsync', real_sync)
        app.recorder.close()
    assert not worker.is_alive() and heartbeats == [True]


def test_blocked_raw_write_keeps_reader_queue_bounded_and_observable(settings):
    app = Acquisition(settings)
    app.recorder.start('synthetic')
    real = app.recorder.handles['RAW.jsonl']
    entered, release = threading.Event(), threading.Event()
    class Blocked:
        def write(self, payload):
            entered.set()
            assert release.wait(5)
            return real.write(payload)
        def close(self):
            real.close()
    app.recorder.handles['RAW.jsonl'] = Blocked()
    worker = threading.Thread(target=lambda: app.process(Input('line', b'STS,OK,test\n', time.monotonic(), time.time())),
                              name='synthetic-raw-consumer')
    worker.start()
    try:
        assert entered.wait(2)
        for _ in range(settings.queue_capacity + 3):
            app.reader.post('line', b'CPS,synthetic\n')
        app.diagnostics.publish()
        value = json.loads((settings.runtime_dir/diagnostic.DOCUMENT).read_text())
        assert value['stages']['main']['operation'] == 'process'
        assert value['stages']['recorder']['operation'] == 'write:RAW.jsonl'
        assert app.reader.events.qsize() == settings.queue_capacity
        assert app.reader.dropped_events == 3
        assert any(frame['function'] == 'write' for thread in value['python_stacks'][-1]['threads']
                   if thread['name'] == 'synthetic-raw-consumer' for frame in thread['frames'])
    finally:
        release.set()
        worker.join(2)
        app.recorder.handles['RAW.jsonl'] = real
        app.recorder.close()


def test_diagnostic_failure_does_not_suppress_receiver_health(settings, monkeypatch):
    app = Acquisition(settings)
    monkeypatch.setattr(app.diagnostics, 'publish', lambda: (_ for _ in ()).throw(ValueError('synthetic')))
    class Once:
        def is_set(self): return False
        def wait(self, timeout): raise StopIteration
    app.stop = Once()
    with pytest.raises(StopIteration):
        app.receiver_health()
    receiver = json.loads((settings.runtime_dir/'receiver.json').read_text())
    assert receiver['transport']['capacity'] == settings.queue_capacity
    assert receiver['diagnostic_schema'] == 1 and receiver['diagnostic_error'] == 'ValueError'


@pytest.fixture
def health():
    path = Path(__file__).resolve().parents[2]/'Raspberry.Pi/deploy/reboot_health.py'
    spec = importlib.util.spec_from_file_location('acquisition_evidence_health', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def synthetic_process(tmp_path, pid='42', start='99'):
    proc, cgroup = tmp_path/'proc', tmp_path/'cgroup.procs'
    base = proc/pid
    (base/'task'/pid).mkdir(parents=True)
    # Fields after comm: state (3), then numeric fields through starttime (22).
    fields = ['S'] + ['0']*19
    for index, value in ((7, '2'), (9, '3'), (11, '4'), (12, '5'), (17, '1'), (19, start)):
        fields[index] = value
    for directory in (base, base/'task'/pid):
        (directory/'stat').write_text(pid+' (synthetic (name)) '+' '.join(fields))
        (directory/'schedstat').write_text('100 200 3')
        (directory/'io').write_text('read_bytes: 4096\nwrite_bytes: 8192\n')
    (base/'cgroup').write_text('0::/system.slice/pendulum-acquire.service\n')
    cgroup.write_text(pid+'\n')
    return proc, cgroup


def test_root_probe_collects_cumulative_preincident_trends_and_legacy_health(tmp_path, health):
    proc, cgroup = synthetic_process(tmp_path)
    atomic_json(tmp_path/'status.json', dict(boot_id='boot', updated_monotonic=100, capture_stale=False,
                                           last_capture_age_seconds=1))
    atomic_json(tmp_path/'receiver.json', dict(boot_id='boot', updated_monotonic=100))
    value = health.acquisition_probe(tmp_path, now=101, boot='boot', proc=proc, cgroup=cgroup)
    assert value['healthy']
    assert value['application_diagnostics'] == {'available': False}
    process = value['process_trends']['processes'][0]
    assert process['user_ticks'] == 4 and process['system_ticks'] == 5
    assert process['scheduling']['runqueue_wait_ns'] == 200
    assert process['io']['write_bytes'] == 8192
    assert process['threads_sampled'][0]['tid'] == 42


def test_root_accepts_only_identity_matched_sanitized_bounded_application_evidence(tmp_path, health):
    proc, cgroup = synthetic_process(tmp_path)
    trends = health._acquisition_trends(proc, cgroup)
    value = dict(version=1, pid=42, process_start_ticks='99', boot_id='boot', updated_monotonic=100,
                 secret='never-export', stages={'main': {'operation': 'process', 'secret': 'never-export'}},
                 python_stacks=[{'threads': [{'name': 'main', 'locals': 'never-export',
                     'frames': [{'file': 'service.py', 'function': 'process', 'line': 100, 'locals': 'never-export'}]}]}])
    path = tmp_path/diagnostic.DOCUMENT
    atomic_json(path, value)
    result = health._acquisition_document(tmp_path, trends, 101, 'boot')
    assert result['age_seconds'] == 1
    assert 'never-export' not in json.dumps(result)
    value['process_start_ticks'] = '100'
    atomic_json(path, value)
    assert health._acquisition_document(tmp_path, trends, 101, 'boot')['error'] == 'process_identity_mismatch'
    path.unlink()
    os.mkfifo(path)
    assert health._acquisition_document(tmp_path, trends, 101, 'boot')['error'] == 'not_regular_file'
    path.unlink()
    path.symlink_to(tmp_path/'status.json')
    assert 'error' in health._acquisition_document(tmp_path, trends, 101, 'boot')


def test_root_rejects_departed_cgroup_member_and_bounds_process_samples(tmp_path, health):
    proc, cgroup = synthetic_process(tmp_path)
    (proc/'42/cgroup').write_text('0::/unrelated.service\n')
    assert health._acquisition_trends(proc, cgroup)['processes'] == []


def test_reader_stage_and_frames_identify_blocked_serial_read(settings, monkeypatch):
    import sys
    from types import SimpleNamespace
    app = Acquisition(settings)
    entered, release = threading.Event(), threading.Event()
    class Port:
        in_waiting = 0
        def __init__(self, **kwargs): pass
        def open(self): pass
        def write(self, payload): return len(payload)
        def read(self, size):
            entered.set()
            assert release.wait(5)
            app.reader.stop.set()
            return b''
        def close(self): pass
    monkeypatch.setitem(sys.modules, 'serial', SimpleNamespace(Serial=Port, SerialException=OSError))
    thread = threading.Thread(target=app.reader.serial_loop, name='synthetic-serial-reader')
    thread.start()
    try:
        assert entered.wait(2)
        app.diagnostics.publish()
        value = json.loads((settings.runtime_dir/diagnostic.DOCUMENT).read_text())
        assert value['stages']['reader']['operation'] == 'serial_read'
        assert value['stages']['main']['operation'] == 'idle'
        frames = next(item['frames'] for item in value['python_stacks'][-1]['threads']
                      if item['name'] == 'synthetic-serial-reader')
        assert any(frame['function'] == 'read' for frame in frames)
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive()


def test_root_periodic_probe_records_each_new_stack_once(tmp_path, health):
    proc, cgroup = synthetic_process(tmp_path)
    value = dict(version=1, pid=42, process_start_ticks='99', boot_id='boot', updated_monotonic=100,
                 python_stacks=[dict(observed_monotonic=99, threads=[])])
    atomic_json(tmp_path/diagnostic.DOCUMENT, value)
    first = health.acquisition_probe(tmp_path, 101, 'boot', proc, cgroup)
    second = health.acquisition_probe(tmp_path, 102, 'boot', proc, cgroup)
    assert len(first['application_diagnostics']['python_stacks']) == 1
    assert second['application_diagnostics']['python_stacks'] == []
    assert second['application_diagnostics']['latest_python_stack_monotonic'] == 99
    # Incident reads independently retain the original history, unaffected by deduplication.
    assert len(health._acquisition_document(tmp_path, first['process_trends'], 102, 'boot')['python_stacks']) == 1


def test_new_stall_gets_early_stack_then_repeat_is_rate_limited(settings):
    stages = [diagnostic.Stage() for _ in range(3)]
    publisher = diagnostic.AcquisitionDiagnostics(settings.runtime_dir, 'synthetic', *stages)
    publisher.publish(now=100)
    stages[0].current = ('synthetic_block', 101, 1, threading.get_ident(), threading.get_native_id())
    publisher.publish(now=105)
    assert len(publisher.stacks) == 1
    publisher.publish(now=106)
    assert len(publisher.stacks) == 2 and publisher.stacks[-1]['reason'] == 'operation_stall'
    publisher.publish(now=107)
    assert len(publisher.stacks) == 2
    publisher.publish(now=116)
    assert len(publisher.stacks) == 3
