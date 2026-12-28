"""Acquisition service: one serial owner, bounded receive queue, durable analysis journal; estimators run separately."""
from __future__ import annotations

from dataclasses import replace
import fcntl
import json
import math
from pathlib import Path
import queue
import signal
import sqlite3
import threading
import time

from . import __version__
from .acquisition_diagnostics import AcquisitionDiagnostics, Stage, staged
from .commands import Commands
from .common import atomic_json, read_json, utc_now, notify_watchdog, boot_id
from .config import HOT_FIELDS, MEASUREMENT_FIELDS, OPTICAL_GEOMETRY_FIELDS, load_settings, settings_to_dict
from .display import MEAN_MODEL
from .forecast import MODEL as FORECAST_MODEL, VERSION as FORECAST_VERSION, HALF_LIFE_SECONDS
from .gps_health import GPSHealthCollector
from .time_health import UTCHealthCollector
from .optical_calibration import geometry_at
from .protocol import Contract, ContractChanged, ProtocolError, decode, decode_pps_utc, sequence_step
from .journal_reader import JournalReader, latest_segment
from .recording import Recorder
from .results import capture_processing_status
from .timing_diagnostics import TimingDiagnostics, TRANSITIONS
from .transport import Reader


def environment_snapshot(settings, now: float | None = None, source='serial', *, receipt_boot=None) -> dict:
    if source == 'demo':
        return {'temperature_C': 21.5, 'humidity_pct': 48.0, 'pressure_hPa': 1013.25,
                'simulated': True, 'sht4x': {'ok': True}, 'bmp280': {'ok': True}}
    result = read_json(settings.runtime_dir / 'sensors.json', {})
    result = dict(result) if isinstance(result, dict) else {}
    if now is not None and (receipt_boot is not None or not result
                            or result.get('updated_monotonic', float('-inf')) > now):
        from .sensor_history import as_of
        try:
            result = as_of(settings, now, receipt_boot=receipt_boot)
        except (OSError, ValueError, sqlite3.Error):
            result = {}
    # The independent sensor writer can publish while this file is being read.
    # Observe its age after the read, unless the caller requests a fixed cutoff.
    if now is None:
        now = time.monotonic()
    for device, names in (('sht4x', ('temperature_C', 'humidity_pct')), ('bmp280', ('pressure_hPa',))):
        state = result.get(device, {})
        state = dict(state) if isinstance(state, dict) else {}
        timestamp = state.get('last_good_monotonic')
        age = now - timestamp if isinstance(timestamp, (int, float)) else None
        fresh = settings.sensors_enabled and age is not None and math.isfinite(age) and 0 <= age <= settings.sensor_stale_seconds
        state.update(fresh=bool(fresh), age_seconds=age if age is not None and math.isfinite(age) else None)
        result[device] = state
        for name in names:
            value = result.get(name)
            if not fresh or type(value) not in (int, float) or not math.isfinite(value):
                result[name] = None
    return result


class Acquisition:
    def __init__(self, settings, config_path=None, reader=None):
        self.settings = settings
        self.config_path = Path(config_path) if config_path else None
        self.reader = reader or Reader(settings)
        self.diagnostic_stage = Stage()
        self.settings.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.recorder = Recorder(settings, journal=isinstance(self.reader, JournalReader))
        self.contract = Contract()
        self.time_health = UTCHealthCollector()
        self.gps_health = GPSHealthCollector()
        self.timing_diagnostics = TimingDiagnostics()
        self.commands = Commands(settings.runtime_dir, self.reader)
        self.stop = threading.Event()
        self.latest = {}
        self.previous_seq = {}
        self.previous_drops = {}
        self.generation = 0
        self.boot_id = boot_id()
        self.receipt_boot = self.boot_id
        self.deferred_session = None
        self.last_queue_drops = 0
        self.last_line_mono = self.last_capture_mono = self.last_processed_input_mono = None
        self.last_swing_received_monotonic = self.last_pps_received_monotonic = None
        self.start_mono = time.monotonic()
        self.diagnostics = AcquisitionDiagnostics(settings.runtime_dir, self.boot_id,
            self.diagnostic_stage, self.recorder.diagnostic_stage, self.reader.diagnostic_stage)
        self.config_error = None
        self.recorded_display_configuration = None
        self.last_periodic = self.last_diagnostic = 0.0
        self.counters = dict(lines=0, malformed=0, fragments=0, before_ready=0, duplicates=0,
                             swing_missing=0, pps_missing=0, restarts=0, accepted_CSW=0,
                             accepted_CPS=0, storage_lost_CSW=0, storage_lost_CPS=0)
        self.counters.update(not_logged_disabled_CSW=0, not_logged_disabled_CPS=0)

    @staged('recover')
    def recover(self, reason, new_session=True):
        self.reader.ready.clear()
        self.gps_health.set_profile(None, reset=True)
        self.contract = Contract()
        self.latest.clear()
        self.previous_seq.clear()
        self.previous_drops.clear()
        self.timing_diagnostics.clear()
        self.last_capture_mono = None
        self.last_swing_received_monotonic = self.last_pps_received_monotonic = None
        self.commands.interrupted(reason)
        if new_session and self.recorder.journal_pending:
            # A schema/sequence error may be detected after writing the raw
            # line. Close only when that same line's cursor is ready to commit.
            self.deferred_session = reason
        elif new_session:
            self.recorder.start(reason)
        else:
            self.recorder.finish_pps_utc()
        self.recorder.event('acquisition', 'recovery', reason, 'Awaiting fresh CFG and both SCH declarations; no missing captures are replayed.')
        self._record_display_configuration()

    @staged('process')
    def process(self, event):
        if event.generation != self.generation:
            self.recover('serial_reconnected' if self.generation else f'{self.reader.source}_connected', bool(self.generation))
            self.generation = event.generation
        if event.kind == 'disconnected':
            self.recorder.event('serial', 'disconnected', '', event.detail)
            self.recover('serial_disconnected', bool(self.contract.cfg or self.latest))
            return
        if event.kind in {'command_sent', 'command_error'}:
            self.commands.transport_event(event)
            self.recorder.event('command', event.kind, event.command_id, event.detail)
            return
        if event.kind != 'line':
            return
        self.recorder.journal_pending = bool(event.journal_id)
        self.counters['lines'] += 1
        self.last_line_mono = event.mono
        self.recorder.raw(event.raw, event.mono, event.epoch, fragment=event.fragment)
        if event.fragment:
            self.counters['fragments'] += 1
            self.recorder.event('serial', 'fragment', len(event.raw), 'Partial or oversized line retained in RAW.jsonl')
            return
        try:
            record = decode(event.raw, pps_schema=self.contract.pps_schema)
            try:
                self.contract.observe(record)
            except ContractChanged:
                self.recover('contract_changed')
                self.contract.observe(record)
        except ProtocolError as error:
            self.counters['malformed'] += 1
            self.recorder.event('protocol', 'rejected', '', str(error), received_mono=event.mono, epoch=event.epoch)
            rejected_tag = event.raw.split(b',', 1)[0].strip()
            if rejected_tag in {b'CFG', b'SCH'} or rejected_tag not in {b'CSW', b'CPS', b'STS'}:
                self.recover('invalid_metadata', self.contract.ready)
            return
        if record.tag == 'STS':
            self.recorder.status_line(event.raw, event.mono)
            if record.fields[:3] == ['STS', 'PROGRESS_UPDATE', 'build_id']:
                flags = [field for field in record.fields[3:] if field.startswith('gnss_diag=')]
                enabled = {'gnss_diag=0': False, 'gnss_diag=1': True}.get(flags[0]) if len(flags) == 1 else None
                self.gps_health.set_profile(enabled)
            try:
                pps_utc = decode_pps_utc(record.fields)
            except ProtocolError as error:
                self.counters['malformed'] += 1
                self.recorder.event('protocol', 'rejected', 'PPS_UTC', str(error),
                                    received_mono=event.mono, epoch=event.epoch)
                return
            if pps_utc is not None:
                if self.contract.ready:
                    self.recorder.label_pps_utc(*pps_utc, event.mono)
                return
            self.commands.observe(record, event)
            previous_scope = self.timing_diagnostics.scope
            diagnostic = self.timing_diagnostics.observe(
                record.fields, generation=event.generation, session=self.recorder.session,
                received_mono=event.mono, epoch=event.epoch, line_number=self.counters['lines'])
            if self.timing_diagnostics.scope != previous_scope:
                self.gps_health.set_profile(None, reset=True)
            if diagnostic is not None and (diagnostic['kind'] in TRANSITIONS or
                                           diagnostic['decode_status'] in {'malformed', 'unsupported_version'}):
                self.recorder.event('nano.timing', diagnostic['kind'], diagnostic['decode_status'],
                                    json.dumps(diagnostic, allow_nan=False, separators=(',', ':')),
                                    received_mono=event.mono, epoch=event.epoch)
            return
        if record.tag in {'CFG', 'SCH'}:
            self.recorder.event('metadata', record.tag, '', event.raw.decode('ascii').strip())
            if self.contract.ready:
                contract = self.contract.snapshot()
                if contract != self.recorder.contract:
                    self.recorder.set_contract(contract)
                    self.recorder.event('acquisition', 'ready', 1, json.dumps(self.contract.cfg))
                # A backlog may still contain valid metadata from a previous connection.
                self.reader.mark_ready(self.generation)
            return
        if record.tag not in {'CSW', 'CPS'}:
            return
        if not self.contract.ready:
            self.counters['before_ready'] += 1
            return
        tag, values = record.tag, record.values
        kind, missing = sequence_step(self.previous_seq.get(tag), values['seq'])
        if kind == 'duplicate':
            self.counters['duplicates'] += 1
            self.recorder.event('sequence', tag, 'duplicate', str(values['seq']))
            return
        if kind == 'restart':
            self.counters['restarts'] += 1
            self.recorder.event('sequence', tag, 'restart_or_reorder', str(values['seq']))
            self.recover('nano_sequence_restart_or_reorder')
            self.counters['before_ready'] += 1
            return
        self.previous_seq[tag] = values['seq']
        if missing:
            self.counters['swing_missing' if tag == 'CSW' else 'pps_missing'] += missing
            self.recorder.event('sequence', tag, 'missing', str(missing))
        for key, value in values.items():
            if key.startswith('drop_'):
                previous = self.previous_drops.get((tag, key))
                if previous is not None and previous != value:
                    delta = (value - previous) & 0xffffffff
                    self.recorder.event('nano.loss', f'{tag}.{key}', value,
                                        f'increase={delta}' if delta < 0x80000000 else 'counter reset')
                self.previous_drops[tag, key] = value
        self.latest[tag] = dict(values)
        self.counters['accepted_' + tag] += 1
        self.last_capture_mono = event.mono
        if tag == 'CSW':
            self.last_swing_received_monotonic = event.mono
        else:
            self.last_pps_received_monotonic = event.mono
        with self.diagnostic_stage.operation('environment_as_of'):
            previous_boot = event.receipt_boot if event.receipt_boot != self.boot_id else None
            environment = environment_snapshot(self.settings, now=event.mono, source=self.reader.source,
                                               receipt_boot=previous_boot)
        # Never attach an environmental sample obtained after this capture arrived.
        if self.reader.source != 'demo':
            for device, names in (('sht4x', ('temperature_C', 'humidity_pct')), ('bmp280', ('pressure_hPa',))):
                sampled = environment.get(device, {}).get('last_good_monotonic')
                if sampled is not None and sampled > event.mono:
                    for name in names:
                        environment[name] = None
        if not self.recorder.capture(tag, values, environment, event.mono, event.epoch):
            self.counters[('storage_lost_' if self.settings.logging_enabled else 'not_logged_disabled_') + tag] += 1
        self.counters['receiver_queue_drops'] = self.reader.dropped_events
        # A collector sampled after receipt cannot describe the earlier UTC clock.
        if previous_boot:
            time_health = dict(status='unavailable', source='unknown', fresh=False,
                               error='The receipt belongs to an earlier boot')
        elif event.journal_id:
            time_health = self.time_health.snapshot(now=event.mono)
        else:
            time_health = self.time_health.snapshot()
        received = event.measurement_settings
        if not received:
            received = {key: getattr(self.settings, key) for key in MEASUREMENT_FIELDS + OPTICAL_GEOMETRY_FIELDS}
        geometry = {key: received.get(key) for key in OPTICAL_GEOMETRY_FIELDS}
        context = {'version': 1, 'tag': tag, 'values': dict(values),
                   'nominal_hz': self.contract.nominal_hz, 'mono': event.mono, 'epoch': event.epoch,
                   'boot_id': event.receipt_boot or self.boot_id, 'source': self.reader.source,
                   'logging': self.recorder.snapshot(), 'counters': dict(self.counters),
                   'environment': environment, 'time_health': time_health,
                   'settings': {key: received[key] for key in MEASUREMENT_FIELDS if key in received}}
        if event.journal_id or self.reader.source == 'demo':
            try:
                revision = geometry_at(self.settings.data_dir, getattr(self.reader, 'identity', ''),
                                       event.journal_id)
                if revision is not None:
                    geometry = dict(zip(OPTICAL_GEOMETRY_FIELDS, revision))
            except (OSError, ValueError, sqlite3.Error):
                # Continue recording and analysing timing without assuming a geometry.
                context['optical_geometry_unavailable'] = True
        if 'optical_geometry_unavailable' not in context and any(value is not None for value in geometry.values()):
            context['optical_geometry'] = geometry
        if not self.recorder.analysis_input(context):
            self.counters['analysis_input_lost'] = self.counters.get('analysis_input_lost', 0) + 1

    def _record_display_configuration(self):
        # Manifests describe the latest settings. Preserve changes and each
        # recording segment's initial model configuration alongside captures.
        if not self.recorder.active:
            return
        geometry = {key: getattr(self.settings, key) for key in OPTICAL_GEOMETRY_FIELDS}
        identity = (self.recorder.path, self.settings.forecast_cycle_length,
                    self.settings.pps_holdover_seconds, self.settings.target_period_s, *geometry.values())
        if identity == self.recorded_display_configuration:
            return
        detail = {'mean_model': MEAN_MODEL, 'forecast_model': FORECAST_MODEL,
                  'forecast_version': FORECAST_VERSION,
                  'forecast_cycle_length': self.settings.forecast_cycle_length,
                  'forecast_half_life_seconds': HALF_LIFE_SECONDS,
                  'pps_holdover_seconds': self.settings.pps_holdover_seconds,
                  'target_period_s': self.settings.target_period_s,
                  'optical_geometry': geometry, 'capture_frontier': dict(self.previous_seq)}
        if self.recorder.event('display', 'configuration', '',
                               json.dumps(detail, allow_nan=False, separators=(',', ':'))):
            self.recorded_display_configuration = identity

    @staged('reload_settings')
    def reload_settings(self):
        if not self.config_path:
            return
        try:
            updated = load_settings(self.config_path)
            self.settings = replace(self.settings, **{key: getattr(updated, key) for key in HOT_FIELDS})
            if isinstance(self.reader, JournalReader):
                # Follow the serial owner's pause boundary in receipt order.
                self.settings = replace(self.settings, logging_enabled=self.recorder.settings.logging_enabled)
            self.recorder.settings = self.settings
            self.config_error = None
            self._record_display_configuration()
        except (OSError, ValueError, TypeError) as error:
            self.config_error = str(error)

    @staged('snapshot')
    def snapshot(self):
        environment = environment_snapshot(self.settings, source=self.reader.source)
        time_health = self.time_health.snapshot()
        gps_health = self.gps_health.snapshot()
        transport = self.reader.snapshot()
        now = time.monotonic()
        ready = self.contract.ready and self.generation == transport['generation'] and transport['connected']
        return {
            'version': __version__, 'updated_utc': utc_now(), 'updated_monotonic': now,
            'boot_id': self.boot_id,
            'source': self.reader.source, 'uptime_seconds': now - self.start_mono,
            'acquisition_started_monotonic': self.start_mono,
            'connected': transport['connected'], 'ready': ready, 'transport': transport,
            'last_accepted_capture_monotonic': self.last_capture_mono,
            'last_processed_input_monotonic': self.last_processed_input_mono,
            'handled_receiver_queue_drops': self.last_queue_drops,
            **capture_processing_status(now, self.last_capture_mono, self.last_processed_input_mono,
                                        transport, ready, self.last_queue_drops),
            'last_swing_received_monotonic': self.last_swing_received_monotonic,
            'last_pps_received_monotonic': self.last_pps_received_monotonic,
            'logging': self.recorder.snapshot(), 'counters': dict(self.counters),
            'contract': self.contract.snapshot(), 'latest': dict(self.latest),
            'nano_tunables': self.commands.tunables_snapshot(
                generation=transport['generation'], connected=transport['connected'],
                ready=self.contract.ready and self.generation == transport['generation'], now=now),
            'time_health': time_health,
            'gps_health': gps_health,
            'timing_diagnostics': self.timing_diagnostics.snapshot(
                include=self.generation == transport['generation']),
            'environment': environment,
            'oled': read_json(self.settings.runtime_dir / 'oled.json', {}),
            'config_error': self.config_error,
        }

    @staged('periodic')
    def periodic(self, force=False, *, input_mono=None):
        if input_mono is not None:
            self.last_processed_input_mono = input_mono
        now = time.monotonic()
        self.recorder.tick(input_mono=input_mono)
        if now - self.last_periodic < 1 and not force:
            return
        self.last_periodic = now
        self.reload_settings()
        self._record_display_configuration()
        dropped = self.reader.dropped_events
        if dropped != self.last_queue_drops:
            self.recover('receiver_queue_overflow')
            self.recorder.event('receiver.loss', 'queue_drops', max(0, dropped - self.last_queue_drops),
                                f'total_bytes={self.reader.dropped_bytes}')
            self.last_queue_drops = dropped
        # Optional configuration reads yield to the primary capture stream. Wait
        # for accepted period records and PPS to be flowing, and pause reads if either stalls.
        captures_flowing = all(received is not None and 0 <= now - received < limit
                               for received, limit in (
                                   (self.last_swing_received_monotonic, 5),
                                   (self.last_pps_received_monotonic, 3)))
        # Historical replies cannot acknowledge a new live command.
        caught_up = not isinstance(self.reader, JournalReader) or (
            self.reader.events.empty() and self.reader.connected and self.reader.raw_error is None
            and self.reader.position >= (self.reader.raw_last_id or 0))
        self.commands.poll(caught_up and self.contract.ready and self.generation == self.reader.generation,
                           generation=self.generation, automatic_readback=captures_flowing)
        snapshot = self.snapshot()
        with self.diagnostic_stage.operation('publish_status'):
            atomic_json(self.settings.runtime_dir / 'status.json', snapshot)
        notify_watchdog()
        if now - self.last_diagnostic >= 30:
            self.last_diagnostic = now
            self.recorder.event('health', 'snapshot', '', json.dumps({
                'transport': snapshot['transport'], 'counters': snapshot['counters'],
                'capture_state': snapshot['capture_state'],
                'capture_processing_lag_seconds': snapshot['capture_processing_lag_seconds'],
                'logging': snapshot['logging'], 'environment': snapshot['environment'],
                'time_health': snapshot['time_health'],
                'gps_health': snapshot['gps_health'],
                'timing_diagnostics': snapshot['timing_diagnostics']['current'],
                'config_error': self.config_error,
            }, allow_nan=False, separators=(',', ':')))

    def receiver_health(self):
        # This small publisher can keep reporting the finite receive queue while
        # the recording loop waits for storage. It never touches the UART.
        while not self.stop.is_set():
            diagnostic_error = None
            try:
                self.diagnostics.publish()
            except Exception as error:
                # Optional evidence must never suppress the existing receiver health.
                diagnostic_error = type(error).__name__
            try:
                transport = self.reader.snapshot()
                atomic_json(self.settings.runtime_dir / 'receiver.json',
                            {'boot_id': self.boot_id, 'updated_monotonic': time.monotonic(),
                             'acquisition_started_monotonic': self.start_mono,
                             'diagnostic_schema': 1, 'diagnostic_error': diagnostic_error,
                             'transport': transport})
            except OSError:
                pass
            self.stop.wait(1)

    def start_recording(self):
        resume = latest_segment(self.settings.data_dir) if isinstance(self.reader, JournalReader) else None
        if not resume:
            self.recorder.start(f'service_start_{self.reader.source}')
            return
        cursor = resume['nano_cursor']
        self.reader.identity = cursor['identity']
        self.reader.position = cursor['id']
        self.receipt_boot = cursor['boot']
        self.generation = cursor['generation']
        self.contract = Contract(**cursor['contract'])
        if self.contract.ready:
            self.reader.mark_ready(self.generation)
        self.previous_seq = dict(cursor['previous_seq'])
        self.previous_drops = {(tag, key): value for tag, key, value in cursor['drops']}
        self.counters.update(cursor['counters'])
        self.last_queue_drops = self.counters.get('receiver_queue_drops', 0)
        self.reader.dropped_events = self.last_queue_drops
        self.recorder.start('enrichment_resumed', self.contract.snapshot(), resume=resume)
        timing = resume.get('capture_timing', {})
        self.recorder.firmware_build = timing.get('firmware_build')
        self.recorder.settings_report = timing.get('last_settings_report')
        self.recorder.reference_status = timing.get('last_reference_report')

    def consume(self, event):
        if isinstance(self.reader, JournalReader) and bool(event.journal_id) != self.settings.logging_enabled:
            self.settings = replace(self.settings, logging_enabled=bool(event.journal_id))
            self.recorder.settings = self.settings
            self.recorder.last_attempt = float('-inf')
            self.recorder.tick(input_mono=event.mono)
        if not event.journal_id:
            self.process(event)
            return
        if not self.recorder.active:
            raise RuntimeError('Nano backlog retained until recording is available')
        try:
            if event.receipt_boot != self.receipt_boot:
                self.recover('receiver_boot_changed')
                self.generation = 0
                self.receipt_boot = event.receipt_boot
            self.recorder.origin = min(self.recorder.origin, event.mono)
            self.process(event)
            if not self.recorder.active:
                raise RuntimeError('Recording failed, retaining uncommitted Nano input')
            self.recorder.nano_cursor = dict(
                identity=self.reader.identity, id=event.journal_id, boot=event.receipt_boot,
                generation=event.generation, contract=self.contract.snapshot(),
                previous_seq=dict(self.previous_seq), counters=dict(self.counters),
                drops=[[tag, key, value] for (tag, key), value in self.previous_drops.items()])
            self.recorder.journal_pending = False
            if self.deferred_session:
                self.recorder.start(self.deferred_session, self.contract.snapshot())
                self.deferred_session = None
        except BaseException as error:
            # A partial output must never be committed by the shutdown handler.
            self.recorder.abort_input(error)
            raise

    def run(self):
        # Only one process may advance the output frontier or accept a command.
        with (self.settings.runtime_dir / 'acquisition.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError('another acquisition service owns this runtime directory') from error
            receiver_health = threading.Thread(target=self.receiver_health, name="receiver-health", daemon=True)
            receiver_health.start()
            self.start_recording()
            self._record_display_configuration()
            try:
                self.time_health.start()
                self.gps_health.start()
                self.reader.start()
                while not self.stop.is_set():
                    idle_mono = time.monotonic()
                    try:
                        with self.diagnostic_stage.operation('queue_wait'):
                            event = self.reader.events.get(timeout=0.1)
                    except queue.Empty:
                        if self.reader.done.is_set():
                            if self.reader.error:
                                raise RuntimeError(self.reader.error)
                            break
                        # A producer may enqueue just as the wait times out.
                        self.periodic(input_mono=idle_mono)
                    else:
                        self.consume(event)
                        self.periodic(input_mono=event.mono)
                        if event.journal_id and self.recorder.error:
                            raise RuntimeError(self.recorder.error)
            finally:
                self.stop.set()
                self.reader.stop.set()
                if self.reader.ident is not None:
                    self.reader.join(timeout=3)
                # Journal rows stay pending for the next consumer. Drain only
                # ephemeral sources, which have no replay position.
                while not isinstance(self.reader, JournalReader) and not self.reader.events.empty():
                    self.process(self.reader.events.get_nowait())
                self.commands.interrupted('acquisition stopped')
                self.recorder.event('service', 'stop', '', 'Graceful shutdown')
                self.recorder.close()
                self.time_health.close()
                self.gps_health.close()
                self.reader.closed()
                atomic_json(self.settings.runtime_dir / 'status.json', dict(self.snapshot(), stopped=True))


def run_acquisition(settings, config_path, source='serial', replay=None, pace=0, loop=False):
    reader = JournalReader(settings) if source == 'serial' else Reader(settings, source, replay, pace, loop)
    app = Acquisition(settings, config_path, reader)
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: app.stop.set())
    app.run()
