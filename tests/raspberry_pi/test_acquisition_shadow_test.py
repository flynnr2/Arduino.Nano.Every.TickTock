"""Local synthetic checks for the finite shadow driver; never starts systemd."""
import importlib.util
import json
from pathlib import Path
import threading
import time

import pytest

from pendulum_pi.acquisition_diagnostics import AcquisitionDiagnostics, DOCUMENT, Stage


@pytest.fixture
def shadow():
    path = Path(__file__).resolve().parents[2]/'Raspberry.Pi/deploy/acquisition_shadow_test.py'
    spec = importlib.util.spec_from_file_location('shadow_watchdog_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shadow_unit_has_real_watchdog_limits_no_restarts_and_unique_scope(shadow, tmp_path):
    unit = 'pendulum-shadow-watchdog-012345abcdef-28s.service'
    args = shadow.unit_command(unit, '/usr/bin/python3', tmp_path/'28s', 28, 'a'*40)
    for option in ('--user', '--property=WatchdogSec=30s', '--property=NotifyAccess=main',
                   '--property=Restart=no', '--property=LimitCORE=0', '--property=MemoryMax=96M',
                   '--property=MemorySwapMax=0', '--property=CPUQuota=25%', '--property=RuntimeMaxSec=75s',
                   '--property=RemainAfterExit=yes'):
        assert option in args
    venv = shadow.unit_command(unit, '/opt/pendulum/venv/bin/python', tmp_path/'28s', 28, 'a'*40)
    assert '/opt/pendulum/venv/bin/python' in venv
    assert 'worker' in args and '--seconds' in args
    with pytest.raises(ValueError):
        shadow.unit_command('pendulum-acquire.service', '/usr/bin/python3', tmp_path, 28, 'a'*40)
    with pytest.raises(ValueError):
        shadow.stop_shadow('pendulum-acquire.service')


def successful_case():
    observations = dict(peak_queue=36, stack_during_wait=True, heartbeat_constant_during_wait=True,
                        heartbeat_advanced_during_wait=False, durable_frontier_frozen_during_wait=True,
                        incoming_bytes_grew_during_wait=True, watchdog_timestamp_available=True,
                        maximum_watchdog_age_during_wait_seconds=28.5)
    final = dict(injected=True, events=[dict(event='wait_finished', requested_seconds=28,
                 actual_wait_seconds=28.01, ended_monotonic=200), dict(event='catchup_finished')],
                 counters={key: 0 for key in ('pps_missing', 'swing_missing', 'receiver_queue_drops',
                                              'storage_lost_CPS', 'storage_lost_CSW')},
                 transport=dict(dropped_events=0, queued=0),
                 logging=dict(committed_capture=dict(monotonic=201)), frontier_validation=dict(verified=True))
    service = dict(Result='success', ExecMainStatus='0', NRestarts='0')
    return observations, final, service


def test_assessment_requires_frontier_catchup_no_loss_and_no_helper_heartbeat(shadow):
    observations, final, service = successful_case()
    assert shadow.assess_case(observations, final, service)['passed']
    observations['heartbeat_advanced_during_wait'] = True
    assert not shadow.assess_case(observations, final, service)['passed']
    observations['heartbeat_advanced_during_wait'] = False
    final['logging']['committed_capture']['monotonic'] = 199
    assert 'durable_frontier_did_not_catch_up' in shadow.assess_case(observations, final, service)['reasons']
    final['counters']['pps_missing'] = 1
    assert 'capture_loss_or_missing_counters' in shadow.assess_case(observations, final, service)['reasons']


def test_watchdog_failure_cannot_be_reported_as_a_pass(shadow):
    observations, final, service = successful_case()
    service.update(Result='watchdog', ExecMainStatus='6')
    assert not shadow.assess_case(observations, final, service)['passed']
    assert not shadow.assess_case(observations, {}, service)['passed']


def test_single_consumer_wait_exposes_python_stack_from_independent_observer(shadow, tmp_path):
    stages = [Stage(), Stage(), Stage()]
    publisher = AcquisitionDiagnostics(tmp_path, 'synthetic', *stages)
    records = []
    worker = threading.Thread(target=lambda: shadow.wait_in_sync(stages[1], .15,
                              lambda event, **values: records.append(dict(event=event, **values))),
                              name='shadow-test-consumer')
    worker.start()
    try:
        deadline = time.monotonic() + 1
        while stages[1].current[0] != 'shadow_injected_sync_wait' and time.monotonic() < deadline:
            time.sleep(.001)
        publisher.publish()
        value = json.loads((tmp_path/DOCUMENT).read_text())
        assert value['stages']['recorder']['operation'] == 'shadow_injected_sync_wait'
        assert any(frame['function'] == 'wait_in_sync' for thread in value['python_stacks'][-1]['threads']
                   if thread['name'] == 'shadow-test-consumer' for frame in thread['frames'])
    finally:
        worker.join(1)
    assert records[-1]['actual_wait_seconds'] >= .15
    assert stages[1].current[0] == 'idle'


def test_tmpfs_check_rejects_disk_backed_or_unowned_root(shadow, tmp_path):
    mountinfo = tmp_path/'mountinfo'
    mountinfo.write_text('1 0 1:1 / / rw - ext4 /dev/test rw\n')
    with pytest.raises(ValueError, match='tmpfs'):
        shadow.owned_tmpfs(tmp_path, mountinfo)
    mountinfo.write_text('1 0 1:1 / / rw - tmpfs tmpfs rw\n')
    assert shadow.owned_tmpfs(tmp_path, mountinfo) == tmp_path.resolve()


def test_archive_is_bounded_and_never_follows_symlinks(shadow, tmp_path):
    root, output = tmp_path/'root', tmp_path/'output'
    root.mkdir(); output.mkdir()
    (root/'synthetic.json').write_text('{}')
    shadow.archive_root(root, output)
    assert (output/'isolated-shadow-evidence.tar.gz').is_file()
    (root/'forbidden').symlink_to(tmp_path)
    with pytest.raises(ValueError):
        shadow.archive_root(root, output)


def test_frontier_is_derived_from_real_synthetic_recording_bytes(shadow, tmp_path):
    from pendulum_pi.common import atomic_json
    from pendulum_pi.config import Settings
    from pendulum_pi.protocol import SCHEMAS
    from pendulum_pi.service import Acquisition
    from pendulum_pi.transport import Input, Reader
    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run', min_free_mb=0)
    app = Acquisition(settings, reader=Reader(settings, source='demo'))
    app.recorder.start('synthetic-shadow-frontier')
    metadata = [b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=synthetic\n']
    metadata += [(','.join(['SCH', tag, ident, *fields])+'\n').encode()
                 for tag, (ident, fields) in SCHEMAS.items()]
    for raw in [*metadata, b'CPS,1,16000000,2,0,9216,64,16000064,0\n']:
        app.process(Input('line', raw, time.monotonic(), time.time()))
    app.recorder.close()
    result = shadow.validate_frontier(app.recorder.path, app.recorder.snapshot())
    assert result['verified'] and result['derived']['tag'] == 'CPS' and result['canonical_seq'] == 1
    with (app.recorder.path/'PCPS.CSV').open('ab') as stream:
        stream.write(b'2,synthetic-corrupt-tail\n')
    assert not shadow.validate_frontier(app.recorder.path, app.recorder.snapshot())['verified']


def test_stale_wait_stage_after_release_is_unknown_not_heartbeat_evidence(shadow):
    sample = dict(diagnostics=dict(stages=dict(recorder=dict(operation='shadow_injected_sync_wait'))),
                  wait=dict(events=[dict(event='wait_started', started_monotonic=100, requested_seconds=28)]))
    service = dict(query_started_monotonic=110, query_completed_monotonic=110.1)
    assert shadow.wait_window(sample, service, 110.2) == 'confirmed_wait'
    sample['wait']['events'].append(dict(event='wait_finished'))
    assert shadow.wait_window(sample, service, 110.2) == 'boundary_or_stale_stage_unknown'
    sample['wait']['events'].pop()
    service.update(query_started_monotonic=127.7, query_completed_monotonic=127.85)
    assert shadow.wait_window(sample, service, 127.9) == 'boundary_or_stale_stage_unknown'
