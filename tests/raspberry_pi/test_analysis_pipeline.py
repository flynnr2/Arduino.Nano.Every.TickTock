"""Durable replay, atomic recovery and capture-time metrology regression tests."""
from copy import deepcopy
from dataclasses import replace
import json
import sqlite3
import time

import pytest

from pendulum_pi.analysis import Analysis
from pendulum_pi.common import atomic_json, boot_id
from pendulum_pi.config import Settings
from pendulum_pi.display import DisplayEstimator
from pendulum_pi.history import query_history
from pendulum_pi.recording import ANALYSIS_INPUT
from pendulum_pi.service import Acquisition, environment_snapshot
from pendulum_pi.storage import maintain_storage, analysis_consumed, storage_lock
from pendulum_pi.transport import Input

HZ = 16_000_000
MASK = 0xffffffff


@pytest.fixture
def rig(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run',
                        min_free_mb=0, forecast_cycle_length=15, target_period_s=2)
    acquisition = Acquisition(settings)
    acquisition.reader.connected = True
    acquisition.reader.generation = 1
    acquisition.recorder.start('service_start_serial')
    from pendulum_pi.protocol import SCHEMAS
    rows = [b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=test\n']
    rows += [(','.join(['SCH', tag, ident, *fields])+'\n').encode() for tag, (ident, fields) in SCHEMAS.items()]
    event = acquisition.recorder.event

    def startup_event(*args, **kwargs):
        kwargs.setdefault('received_mono', 999.)
        return event(*args, **kwargs)

    # The startup diagnostic and captures must use the same synthetic clock.
    # A host-uptime timestamp here could sort after a later recorded setting.
    with monkeypatch.context() as startup:
        startup.setattr(acquisition.recorder, 'event', startup_event)
        for raw in rows:
            acquisition.process(Input('line', raw, 1000., 1_800_000_000., 1))
    yield acquisition
    acquisition.recorder.close()


def captures(app, first, last, reference=None):
    for seq in range(first, last):
        edge = seq * HZ & MASK
        values = dict(seq=seq, edge_tcb0=edge, gps_status=2, holdover_age_ms=0,
                      edge_timer=edge & 65535, latency_ticks=64, isr_tcb0=(edge+64)&MASK, drop_pps=0)
        raw = f'CPS,{seq},{edge},2,0,{edge & 65535},64,{(edge+64)&MASK},0\n'.encode()
        app.process(Input('line', raw, 1000.+seq, 1_800_000_000.+seq, 1))
        if reference: reference.observe('CPS', values, HZ, 1000.+seq, 1_800_000_000.+seq)
        if seq and not seq % 2:
            edges = [((seq-2)*HZ + n) & MASK for n in (0, 15600000, 16000000, 31600000, 32000000)]
            values = dict(seq=seq//2, **{f'edge{i}_tcb0': e for i,e in enumerate(edges)}, drop_ir=0, drop_swing=0, drop_pps=0)
            raw = ('CSW,'+','.join(map(str,[seq//2,*edges,0,0,0]))+'\n').encode()
            app.process(Input('line', raw, 1000.+seq+.001, 1_800_000_000.+seq+.001, 1))
            if reference: reference.observe('CSW', values, HZ, 1000.+seq+.001, 1_800_000_000.+seq+.001)


def catch_up(worker):
    while worker.step() == 128:
        pass


def test_uncommitted_tail_is_not_read_and_delay_does_not_make_history_stale(rig):
    captures(rig, 0, 40)
    assert 'display' not in rig.snapshot()
    worker = Analysis(rig.settings)
    try:
        assert worker.step() == 0
        rig.recorder.sync()
        catch_up(worker)
        assert worker.result['updated_monotonic'] == 1039
        assert worker.result['display']['stale'] is False
        history = query_history(rig.settings.data_dir, 1_800_000_000., 1_800_000_040.)
        assert history['points'][-1]['window_period_s'] == pytest.approx(2.)
        assert not any(p['gap_reason'] == 'stale' for p in history['points'])
    finally:
        worker.close()


def test_restart_preserves_full_causal_state_and_no_history_duplicates(rig):
    reference = DisplayEstimator(forecast_cycle_length=15)
    captures(rig, 0, 310, reference)
    rig.recorder.sync()
    worker = Analysis(rig.settings)
    catch_up(worker)
    before = worker.state()
    count = worker.connection.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
    worker.close()
    worker = Analysis(rig.settings)
    try:
        assert worker.state() == before
        assert worker.step() == 0
        assert worker.connection.execute('SELECT COUNT(*) FROM observations').fetchone()[0] == count
        captures(rig, 310, 650, reference)
        rig.recorder.sync()
        catch_up(worker)
        assert worker.display.snapshot(1649) == reference.snapshot(1649)
        assert worker.result['display']['window']['learning'] is False
    finally:
        worker.close()


def test_upgrade_retains_saved_periods_and_recalculates_beats_per_minute(rig):
    captures(rig, 0, 20)
    rig.recorder.sync()
    worker = Analysis(rig.settings)
    try:
        catch_up(worker)
        state = worker.state()
        state['version'][1] = 'swing_mean_300swings_pps_dual_ewma_v1'
        window = state['models']['window']
        window['filling_swings'] = window.pop('filling_periods')
        display = state['models']['display']
        display['last_swing_at'] = display.pop('last_period_at')
        display['previous_swing'] = display.pop('previous_period')
        # Older results used 30 oscillations/min for a 2 s period.
        previous = state['result']['display']['window']
        previous.pop('beats_per_minute')
        previous['bpm'] = 30
        count = previous['count']
        worker.connection.execute('UPDATE analysis_state SET payload=? WHERE id=1', (json.dumps(state),))
        worker.connection.commit()
    finally:
        worker.close()

    restored = Analysis(rig.settings)
    try:
        result = restored.result['display']['window']
        assert result['beats_per_minute'] == pytest.approx(60)
        assert result['period_us'] == pytest.approx(2_000_000)
        assert result['count'] == count
        assert 'bpm' not in result
        assert restored.step() == 0
    finally:
        restored.close()


def test_failed_history_transaction_rolls_back_model_outputs_and_cursor(rig, monkeypatch):
    captures(rig, 0, 5)
    rig.recorder.sync()
    worker = Analysis(rig.settings)
    original = worker.history._summarize
    def fail(*_):
        raise sqlite3.OperationalError('injected disk failure after observation insert')
    before = deepcopy(worker.state())
    monkeypatch.setattr(worker.history, '_summarize', fail)
    try:
        with pytest.raises(sqlite3.OperationalError): worker.step()
        assert worker.state() == before
        assert worker.connection.execute('SELECT COUNT(*) FROM observations').fetchone()[0] == 0
        assert worker.connection.execute('SELECT COUNT(*) FROM analysis_offsets').fetchone()[0] == 0
        monkeypatch.setattr(worker.history, '_summarize', original)
        catch_up(worker)
        assert worker.latest['CSW']['seq'] == 2
    finally:
        worker.close()


def test_storage_pins_input_until_consumed_then_compresses(rig):
    captures(rig, 0, 5)
    path = rig.recorder.path
    rig.recorder.close()
    manifest = json.loads((path/'manifest.json').read_text())
    assert not analysis_consumed(rig.settings.data_dir, path, manifest)
    status = maintain_storage(rig.settings)
    assert status['analysis_pending_segments'] == 1
    assert (path/ANALYSIS_INPUT).exists()
    worker = Analysis(rig.settings)
    try: catch_up(worker)
    finally: worker.close()
    assert analysis_consumed(rig.settings.data_dir, path, manifest)
    status = maintain_storage(rig.settings)
    assert not status['errors']
    assert (path/(ANALYSIS_INPUT+'.gz')).exists()
    worker = Analysis(rig.settings)
    try: assert worker.step() == 0
    finally: worker.close()


def test_live_analysis_continues_while_maintenance_holds_export_lock(rig):
    captures(rig, 0, 20)
    rig.recorder.sync()
    worker = Analysis(rig.settings)
    try:
        with storage_lock(rig.settings.data_dir):
            catch_up(worker)
            assert worker.result['updated_monotonic'] == 1019.
            captures(rig, 20, 24)
            rig.recorder.sync()
            catch_up(worker)
            assert worker.result['updated_monotonic'] == 1023.
            assert worker.result['display']['stale'] is False
    finally:
        worker.close()


def test_maintenance_cannot_compress_replay_input_before_transaction_commits(rig, monkeypatch):
    captures(rig, 0, 5)
    path = rig.recorder.path
    rig.recorder.close()
    manifest = json.loads((path/'manifest.json').read_text())
    worker = Analysis(rig.settings)
    save_state = worker.save_state
    pending = []

    def maintain_before_commit():
        save_state()
        # Even the fully advanced, but uncommitted, cursor must not release
        # the storage pin seen by maintenance's independent connection.
        assert not analysis_consumed(rig.settings.data_dir, path, manifest)
        pending.append(maintain_storage(rig.settings)['analysis_pending_segments'])
        assert (path/ANALYSIS_INPUT).exists()

    monkeypatch.setattr(worker, 'save_state', maintain_before_commit)
    try:
        catch_up(worker)
        assert pending == [1]
        assert analysis_consumed(rig.settings.data_dir, path, manifest)
        assert not maintain_storage(rig.settings)['errors']
        assert (path/(ANALYSIS_INPUT+'.gz')).exists()
    finally:
        worker.close()


def test_retired_consumed_segment_does_not_block_new_captures(rig):
    import shutil

    captures(rig, 0, 5)
    old_path = rig.recorder.path
    rig.recorder.close()
    worker = Analysis(rig.settings)
    try:
        catch_up(worker)
        rig.recorder.start('service_start_serial')
        captures(rig, 5, 10)
        rig.recorder.sync()
        worker.discover()
        assert old_path.relative_to(rig.settings.data_dir).as_posix() in worker.paths
        shutil.rmtree(old_path)
        catch_up(worker)
        assert worker.result['updated_monotonic'] == 1009.
    finally:
        worker.close()


def test_restart_continues_analysis_after_verified_replay_expiry(rig, tmp_path, monkeypatch):
    from pendulum_pi import replay_retention

    archive = tmp_path/'archive'
    archive.mkdir()
    settings = replace(rig.settings, archive_dir=archive, replay_expiry_enabled=True)
    captures(rig, 0, 5)
    original = rig.recorder.path
    identity = original.relative_to(settings.data_dir)
    rig.recorder.close()
    worker = Analysis(settings)
    try:
        catch_up(worker)
        assert worker.latest['CPS']['seq'] == 4
    finally:
        worker.close()

    receipt = tmp_path/'backup-status.json'
    now = time.time() + 8 * 86400
    replay = archive/'.replay'/identity/(ANALYSIS_INPUT+'.gz')
    assert not maintain_storage(settings, now=now, backup_status_path=receipt)['errors']
    assert replay.is_file()
    with sqlite3.connect(settings.data_dir/'observatory-history.sqlite3') as db:
        token = db.execute('SELECT token FROM analysis_retirement_batch').fetchone()[0]
    monkeypatch.setattr(replay_retention, '_backup_token', lambda _path: token)
    assert not maintain_storage(settings, now=now, backup_status_path=receipt)['errors']
    assert not replay.exists()
    assert (archive/identity/'PCPS.CSV.gz').is_file()

    rig.recorder.start('service_start_serial')
    captures(rig, 5, 10)
    rig.recorder.sync()
    worker = Analysis(settings)
    try:
        assert worker.latest['CPS']['seq'] == 4
        catch_up(worker)
        assert worker.latest['CPS']['seq'] == 9
        assert worker.result['updated_monotonic'] == 1009.
    finally:
        worker.close()


def test_sensor_as_of_join_uses_pre_capture_reading(rig, monkeypatch):
    from pendulum_pi import sensor_history
    monkeypatch.setattr(sensor_history, 'boot_id', lambda: 'test-boot')
    history = sensor_history.SensorHistory(rig.settings)
    try:
        for now, temperature in ((100.,20.),(102.,25.)):
            snapshot = dict(updated_monotonic=now, temperature_C=temperature,
                            sht4x={'last_good_monotonic':now}, bmp280={})
            history.append(snapshot)
        atomic_json(rig.settings.runtime_dir/'sensors.json', snapshot)
        result = environment_snapshot(rig.settings, now=101.)
        assert result['temperature_C'] == 20.
        assert result['sht4x']['age_seconds'] == 1.
    finally: history.close()


def test_configuration_change_replays_at_its_saved_capture_frontier(rig):
    captures(rig, 0, 20)
    worker = Analysis(rig.settings)
    try:
        rig.recorder.sync()
        catch_up(worker)
        revision = worker.display.estimate_revision
        forecast_revision = worker.display.forecaster.revision
        rig.settings = replace(rig.settings, target_period_s=2.001, forecast_cycle_length=1)
        captures(rig, 20, 22)
        rig.recorder.sync()
        catch_up(worker)
        assert worker.display.estimate_revision == revision
        assert worker.display.forecaster.revision == forecast_revision + 1
        assert worker.result['display']['target_period_s'] == 2.001
        assert worker.result['display']['window']['gain_seconds_per_day'] == pytest.approx(43.2)
    finally:
        worker.close()


def test_motion_geometry_replay_and_restart_keep_captured_dimensions(rig):
    captures(rig, 0, 20)
    rig.settings = replace(rig.settings, optical_path_mm=5.2, pivot_to_beam_mm=248.5)
    captures(rig, 20, 26)
    rig.recorder.sync()
    # A future station setting cannot change the historical calculation.
    current = replace(rig.settings, optical_path_mm=7.0)
    worker = Analysis(current)
    try:
        catch_up(worker)
        motion = worker.result['display']['motion']
        assert motion['effective_path_mm'] == 5.2
        assert motion['count'] == 3
        assert motion['mean']['tick_velocity_mm_s'] == pytest.approx(208)
        assert worker.result['display']['window']['count'] > motion['count']
        points = query_history(current.data_dir, 1_800_000_000., 1_800_000_030.)['points']
        before = next(point for point in reversed(points) if point['window_period_s'] is not None
                      and point['motion_geometry']['effective_path_mm'] == 3.79)
        assert points[-1]['motion_geometry']['effective_path_mm'] == 5.2
        assert before['continuity']['motion'] != points[-1]['continuity']['motion']
        assert before['continuity']['timing'] == points[-1]['continuity']['timing']
    finally:
        worker.close()
    worker = Analysis(current)
    try:
        assert worker.display.motion.snapshot(True)['mean'] == motion['mean']
        assert worker.display.motion.geometry() == (motion['model'], 5.2, 248.5)
    finally:
        worker.close()


def test_committed_partial_tail_never_advances_progress(rig):
    captures(rig, 0, 2)
    rig.recorder.sync()
    path = rig.recorder.path
    worker = Analysis(rig.settings)
    try:
        catch_up(worker)
        before = deepcopy(worker.state())
        progress = list(worker.connection.execute('SELECT * FROM analysis_offsets'))
        assert rig.recorder.write(ANALYSIS_INPUT, b'{"partial":')
        rig.recorder.sync()
        with pytest.raises(ValueError, match='Incomplete'):
            worker.step()
        assert worker.state() == before
        assert list(worker.connection.execute('SELECT * FROM analysis_offsets')) == progress
    finally:
        worker.close()


def test_phase_tail_obeys_zero_and_partial_commit_frontiers(tmp_path):
    from pendulum_pi.phase import capture_tail
    path = tmp_path/'PCSW.CSV'
    path.write_bytes(b'seq,value\n1,2\n2,3\n')
    with pytest.raises(ValueError, match='header'):
        capture_tail(tmp_path, 'PCSW.CSV', 100, 0)
    names, rows, *_ = capture_tail(tmp_path, 'PCSW.CSV', 100, len(b'seq,value\n1,2\n'))
    assert rows == [['1', '2']]


def test_analysis_publication_stays_fresh_after_one_storage_lock_retry(tmp_path, monkeypatch):
    from pendulum_pi import analysis

    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run')
    clock = [100.]
    visible_ages = []

    class Worker:
        def __init__(self, settings):
            self.settings = settings
            self.health = {}
            self.result_at = 99.
            self.passes = 0
            self.closed = False

        def step(self):
            self.passes += 1
            if self.passes == 2:
                raise BlockingIOError('maintenance temporarily holds storage lock')
            # Committed captures arrive on a two-second recorder sync cadence.
            self.result_at = clock[0] - clock[0] % 2 - 1
            return 3

        def publish(self):
            visible_ages.append(clock[0] - self.result_at)

        def close(self):
            self.closed = True

    worker = Worker(settings)

    class Stop:
        def is_set(self):
            return clock[0] >= 112.

        def wait(self, seconds):
            clock[0] += seconds
            # The browser can poll immediately before the next publication.
            visible_ages.append(clock[0] - worker.result_at)

    monkeypatch.setattr(analysis, 'Analysis', lambda settings: worker)
    monkeypatch.setattr(analysis, 'load_settings', lambda _: settings)
    analysis.run_analysis(settings, tmp_path/'config.json', stop=Stop())
    assert max(visible_ages) < 10
    assert worker.closed


def test_logbook_failure_does_not_interrupt_analysis_publication(tmp_path, monkeypatch):
    from pendulum_pi import analysis

    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run')
    clock = [100.]
    observations, publications = [], []

    class Worker:
        def __init__(self):
            self.settings, self.health = settings, {}

        def step(self):
            return 1

        def publish(self):
            publications.append(dict(self.health))

        def close(self):
            pass

    class Stop:
        def is_set(self):
            return clock[0] >= 112

        def wait(self, seconds):
            clock[0] += seconds

    def observe(root, snapshot):
        observations.append((clock[0], root, snapshot))
        if len(observations) == 1:
            raise OSError('logbook storage unavailable')

    monkeypatch.setattr(analysis, 'Analysis', lambda _: Worker())
    monkeypatch.setattr(analysis, 'load_settings', lambda _: settings)
    monkeypatch.setattr(analysis.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(analysis, 'saved_status', lambda _: {'fresh': True})
    monkeypatch.setattr(analysis, 'observe_runtime', observe)
    analysis.run_analysis(settings, tmp_path/'config.json', stop=Stop())
    assert publications[0]['logbook_error'] == 'logbook storage unavailable'
    assert 'logbook_error' not in publications[-1]
    assert len(publications) > len(observations) >= 2
    assert all(b[0] - a[0] >= 5 for a, b in zip(observations, observations[1:]))
    assert all(root == settings.data_dir and snapshot == {'fresh': True}
               for _, root, snapshot in observations)


@pytest.mark.parametrize('archive_size', [1, 512])
def test_steady_analysis_polls_only_the_open_segment(rig, monkeypatch, archive_size):
    from pendulum_pi import analysis

    worker = Analysis(rig.settings)
    try:
        for segment in range(1, archive_size + 1):
            path = f'past/segment-{segment:06d}'
            atomic_json(rig.settings.data_dir/path/'manifest.json', {
                'session': 'past', 'segment': segment, 'closed_utc': '2026-01-01T00:00:00Z',
                'files': {ANALYSIS_INPUT: {'bytes': 123}}, 'committed_bytes': {ANALYSIS_INPUT: 123}})
            worker.connection.execute('INSERT INTO analysis_offsets VALUES (?,123)', (path,))
        worker.connection.commit()
        assert worker.step() == 0
        captures(rig, 0, 2)
        rig.recorder.sync()
        reads, queries = [], []
        read = analysis.read_json

        def observe(path, *args):
            if path.name == 'manifest.json':
                reads.append(path.parent)
            return read(path, *args)

        monkeypatch.setattr(analysis, 'read_json', observe)
        worker.connection.set_trace_callback(queries.append)
        assert worker.step() == 2
        assert worker.step() == 0
        assert reads == [rig.recorder.path] * 2
        offsets = [q for q in queries if q.startswith('SELECT') and 'analysis_offsets' in q]
        assert len(offsets) == 2 and all('WHERE path=' in q for q in offsets)
    finally:
        worker.close()


def test_missed_rotations_and_new_session_replay_in_order_with_stale_status(rig, monkeypatch):
    captures(rig, 0, 2)
    rig.recorder.sync()
    atomic_json(rig.settings.runtime_dir/'status.json', rig.snapshot())
    worker = Analysis(rig.settings)
    try:
        assert worker.step() == 2
        first = rig.recorder.path
        captures(rig, 2, 4)
        assert rig.recorder.close('rotation')
        rig.recorder._open()
        second = rig.recorder.path
        captures(rig, 4, 6)
        rig.recorder.start('service_start_serial')
        captures(rig, 6, 8)
        rig.recorder.sync()
        consumed = []
        consume = worker.consume

        def trace(value, path, *args, **kwargs):
            if value['tag'] == 'CPS':
                consumed.append((rig.settings.data_dir/path, value['values']['seq']))
            return consume(value, path, *args, **kwargs)

        monkeypatch.setattr(worker, 'consume', trace)
        while worker.step(max_records=2) == 2:
            pass
        assert consumed == [(first, 2), (first, 3), (second, 4), (second, 5),
                            (rig.recorder.path, 6), (rig.recorder.path, 7)]
        assert len(worker.paths) == 1
    finally:
        worker.close()


@pytest.mark.parametrize('status_changed', [False, True])
def test_status_change_or_periodic_reconciliation_recovers_a_missed_hint(rig, status_changed):
    from pendulum_pi.analysis import RECONCILE_SECONDS

    worker = Analysis(rig.settings)
    try:
        assert worker.step() == 0
        # Simulate a missing marker update. Status is only a trigger. It must
        # never supply the path or extend the manifest's committed frontier.
        directory = rig.settings.data_dir/'additional'/'segment-000001'
        atomic_json(directory/'manifest.json', {
            'session': 'additional', 'segment': 1, 'files': {ANALYSIS_INPUT: {}},
            'committed_bytes': {ANALYSIS_INPUT: 0}})
        if status_changed:
            atomic_json(rig.settings.runtime_dir/'status.json', {'logging': {
                'session': 'additional', 'segment': 1, 'path': '../../invalid',
                'committed_bytes': {ANALYSIS_INPUT: 100}}})
        else:
            worker.last_scan -= RECONCILE_SECONDS
        assert worker.step() == 0
        assert 'additional/segment-000001' in worker.paths
    finally:
        worker.close()


def test_closed_cursor_regression_is_detected_on_reconciliation(rig):
    captures(rig, 0, 3)
    assert rig.recorder.close()
    worker = Analysis(rig.settings)
    try:
        catch_up(worker)
        assert not worker.paths
        path = rig.recorder.path/'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['committed_bytes'][ANALYSIS_INPUT] -= 1
        atomic_json(path, manifest)
        worker.last_scan = float('-inf')
        with pytest.raises(ValueError, match='backwards'):
            worker.step()
    finally:
        worker.close()


def test_closed_work_survives_failed_commit_and_cannot_disappear(rig, monkeypatch):
    captures(rig, 0, 3)
    assert rig.recorder.close()
    worker = Analysis(rig.settings)
    try:
        def fail():
            raise sqlite3.OperationalError('injected failure after draining the closed segment')

        with monkeypatch.context() as m:
            m.setattr(worker, 'save_state', fail)
            with pytest.raises(sqlite3.OperationalError):
                worker.step()
        assert worker.health['processed_records'] == 0
        assert worker.connection.execute('SELECT COUNT(*) FROM analysis_offsets').fetchone()[0] == 0
        path = rig.recorder.path/'manifest.json'
        hidden = path.rename(path.with_suffix('.hidden'))
        with pytest.raises(ValueError, match='disappeared'):
            worker.step()
        hidden.rename(path)
        assert worker.step() == 4
        assert worker.step() == 0
        assert not worker.paths
    finally:
        worker.close()


@pytest.mark.parametrize('damaged', ['{', 'null', 'false', '{"files":null}'])
def test_unrelated_unreadable_history_does_not_block_live_data(rig, damaged):
    captures(rig, 0, 3)
    rig.recorder.sync()
    old = rig.settings.data_dir/'legacy'/'segment-000001'/'manifest.json'
    old.parent.mkdir(parents=True)
    old.write_text(damaged)
    worker = Analysis(rig.settings)
    try:
        assert worker.step() > 0
        assert worker.health['unreadable_manifests'] == 1
        # A real unconsumed journal with a damaged manifest is different.
        (old.parent/ANALYSIS_INPUT).write_text('{}\n')
        worker.last_scan = float('-inf')
        with pytest.raises(ValueError, match='unreadable'):
            worker.step()
    finally:
        worker.close()


def test_pending_capture_cannot_shrink_to_an_already_committed_cursor(rig):
    captures(rig, 0, 3)
    rig.recorder.sync()
    worker = Analysis(rig.settings)
    try:
        assert worker.step(max_records=1) == 1
        path = rig.recorder.path/'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['committed_bytes'][ANALYSIS_INPUT] = worker.result['capture_provenance']['offset']
        atomic_json(path, manifest)
        # Detect both the routine check and the recovery rescan.
        for _ in range(2):
            with pytest.raises(ValueError, match='backwards'):
                worker.step()
        assert worker.health['processed_records'] == 1
    finally:
        worker.close()


def test_idle_worker_skips_rollback_image_and_mutating_batch_takes_only_one(rig, monkeypatch):
    worker = Analysis(rig.settings)
    snapshots = []
    state = worker.state

    def observe():
        snapshots.append(worker.health['processed_records'])
        return state()

    monkeypatch.setattr(worker, 'state', observe)
    try:
        assert worker.step() == 0
        assert not snapshots
        captures(rig, 0, 3)
        rig.recorder.sync()
        assert worker.step() == 4
        assert worker.step() == 0
        # The second image is the durable state committed with all four inputs.
        assert snapshots == [0, 4]
    finally:
        worker.close()


def test_discovery_preserves_long_reverse_clock_chain_without_full_manifests(tmp_path, monkeypatch):
    import gc
    import weakref
    from pendulum_pi import analysis

    settings = Settings(data_dir=tmp_path/'data', runtime_dir=tmp_path/'run')
    worker = Analysis(settings)
    sessions = [f'past-{i:04d}' for i in reversed(range(1100))]
    paths = [settings.data_dir/session/'segment-000001'/'manifest.json' for session in sessions]
    previous = dict(zip(sessions, [None, *sessions[:-1]]))
    references = []

    class Manifest(dict):
        pass

    def read(path):
        session = path.parent.parent.name
        value = Manifest(session=session, segment=1, previous_session=previous[session],
                         files={ANALYSIS_INPUT: {}}, committed_bytes={ANALYSIS_INPUT: 0})
        if len(references) == len(sessions) - 1:
            gc.collect()
            # At most the preceding manifest is still in the loop variable.
            assert sum(ref() is not None for ref in references) <= 1
        references.append(weakref.ref(value))
        return value

    try:
        monkeypatch.setattr(type(settings.data_dir), 'glob', lambda *_: iter(reversed(paths)))
        monkeypatch.setattr(analysis, 'read_json', read)
        worker.discover(hint=(None, None, None))
        assert list(worker.paths) == [f'{s}/segment-000001' for s in sessions]
    finally:
        worker.close()
