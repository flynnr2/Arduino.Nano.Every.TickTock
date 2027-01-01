"""Bounded, single-flight Nano commands. Never automatically retry a mutation."""
from __future__ import annotations

from pathlib import Path
import queue
import re
import time
import uuid

from .common import atomic_json, read_json

IDENT = re.compile(r'[a-f0-9]{32}\Z')
COMMAND = re.compile(r'(get [A-Za-z][A-Za-z0-9_]*|set [A-Za-z][A-Za-z0-9_]* [0-9]+|emit (meta|startup)|repair eeprom)\Z')
AUTOMATIC_READ_INTERVAL_SECONDS = 5.0

# Mirrors Nano.Every/src/TunableRegistry.cpp and Config.h. Defaults describe the
# firmware; they must never be presented as values read from a connected Nano.
NANO_TUNABLES = {
    key: dict(type='integer', min=low, max=high, default=default,
              label=label, description=description)
    for key, low, high, default, label, description in (
        ('ppsFastShift', 1, 15, 3, 'Fast PPS shift', 'Fast frequency EWMA shift.'),
        ('ppsSlowShift', 1, 15, 8, 'Slow PPS shift', 'Slow frequency EWMA shift; must be at least the fast shift.'),
        ('ppsBlendLoPpm', 0, 20000, 50, 'Blend low (ppm)', 'Prefer the slow estimate below this drift; must be below blend high.'),
        ('ppsBlendHiPpm', 1, 20000, 150, 'Blend high (ppm)', 'Prefer the fast estimate above this drift; must exceed blend low.'),
        ('ppsLockRppm', 0, 20000, 175, 'Lock drift (ppm)', 'Maximum frequency error to enter disciplined mode.'),
        ('ppsLockMadTicks', 0, 20000, 600, 'Lock MAD (ticks)', 'Maximum residual spread to enter disciplined mode.'),
        ('ppsLockCount', 1, 60, 30, 'Lock count', 'Consecutive good PPS samples required to lock.'),
        ('ppsUnlockRppm', 0, 20000, 300, 'Unlock drift (ppm)', 'Frequency error to leave disciplined mode; must be at least lock drift.'),
        ('ppsUnlockMadTicks', 0, 20000, 900, 'Unlock MAD (ticks)', 'Residual spread to leave disciplined mode; must be at least lock MAD.'),
        ('ppsUnlockCount', 1, 60, 5, 'Unlock count', 'Consecutive bad PPS samples required to unlock.'),
        ('ppsHoldoverMs', 1, 65535, 60000, 'Holdover (ms)', 'Holdover dwell before free-running mode.'),
        ('ppsStaleMs', 1, 30000, 2200, 'PPS stale (ms)', 'Freshness timeout for processed PPS samples.'),
        ('ppsIsrStaleMs', 1, 30000, 2200, 'ISR stale (ms)', 'Freshness timeout for PPS interrupt activity.'),
        ('ppsCfgReemitDelayMs', 1, 65535, 2000, 'Configuration replay delay (ms)', 'Startup delay before repeating PPS configuration.'),
        ('ppsAcquireMinMs', 1, 65535, 60000, 'Minimum acquisition (ms)', 'Minimum acquisition dwell before disciplined mode.'),
        ('ppsMetrologyGraceMs', 1, 86400000, 120000, 'Metrology grace (ms)', 'Retired. Read-only value retained for older EEPROM records.'),
    )
}
NANO_TUNABLES['ppsMetrologyGraceMs']['mutable'] = False

# This is the order of the commissioning fields in settings status version 1.
# They are observed passively and do not take part in the PPS command batch.
COMMISSIONING_FIELDS = (
    ('opticalBlockedHigh', 0, 1, 'Optical beam polarity', ('Low when blocked', 'High when blocked')),
    ('receiverProfile', 0, 6, 'GNSS receiver profile',
     ('None', 'NEO-M8T', 'NEO-F10T', 'MAX-M10S', 'ZED-F9T', 'Adafruit', 'MAX-M8Q')),
    ('receiverTimingMode', 0, 2, 'GNSS receiver timing mode', ('Navigation', 'Survey-in', 'Fixed ECEF')),
    ('externalPpsQualified', 0, 1, 'External PPS operator assurance', ('Unassured', 'Operator-assured')),
    ('surveyMinSeconds', 1, 86400, 'Minimum survey duration', 's'),
    ('positionAccuracyCm', 1, 1000000, 'Position accuracy limit', 'cm'),
    ('fixedXcm', -700000000, 700000000, 'Fixed ECEF X', 'cm'),
    ('fixedYcm', -700000000, 700000000, 'Fixed ECEF Y', 'cm'),
    ('fixedZcm', -700000000, 700000000, 'Fixed ECEF Z', 'cm'),
)
SETTINGS_V1_RANGES = ((0, 0xffffffff),
                      *((low, high) for _, low, high, _, _ in COMMISSIONING_FIELDS),
                      *((meta['min'], meta['max']) for meta in NANO_TUNABLES.values()))


def commissioning_from_settings(fields):
    if len(fields) != 4 + len(SETTINGS_V1_RANGES) or fields[3] != '1':
        return {}
    values = []
    for token, (low, high) in zip(fields[4:], SETTINGS_V1_RANGES):
        if not re.fullmatch(r'-?[0-9]{1,10}' if low < 0 else r'[0-9]{1,10}', token):
            return {}
        value = int(token)
        if not low <= value <= high:
            return {}
        values.append(value)
    return {
        key: {'label': label, 'value': value,
              'display': choices[value] if isinstance(choices, tuple) else f'{value} {choices}'}
        for (key, _, _, label, choices), value in zip(COMMISSIONING_FIELDS, values[1:])
    }


def validate_command(command):
    if not isinstance(command, str) or len(command) > 63 or not COMMAND.fullmatch(command):
        raise ValueError('Use get PARAM, set PARAM UNSIGNED_INTEGER, emit meta, emit startup or repair eeprom (63 characters maximum)')
    if command.startswith('set '):
        _, parameter, value = command.split()
        if int(value) > 0xffffffff:
            raise ValueError('value exceeds an unsigned 32-bit integer')
        for key, meta in NANO_TUNABLES.items():
            if key.lower() == parameter.lower() and not meta.get('mutable', True):
                raise ValueError(f'{key} is read-only')
    return command


class Commands:
    def __init__(self, runtime: Path, reader):
        self.runtime = runtime
        self.reader = reader
        self.pending = None
        self.started = time.monotonic()
        self.blocked = False
        self.readback_generation = None
        self.readback_batch_generation = None
        self.tunable_values = {}
        self.tunable_errors = {}
        self.readback_attempted = set()
        self.tunables_updated = None
        self.readback_fence = None
        self.readback_error = None
        self.failed_fence = None
        self.automatic_stopped = False
        self.last_automatic_sent = None
        self.commissioning_report = None
        for name in ('commands', 'results'):
            (runtime / name).mkdir(parents=True, exist_ok=True)

    def result(self, request, state, response=''):
        if request.get('automatic'):
            if request.get('fence'):
                self.readback_fence = state
                if state in {'error', 'timeout'}:
                    self.readback_error = response
                return
            if state in {'error', 'timeout'}:
                self.tunable_errors[request['command'].split()[1]] = response
                self.automatic_stopped = True
                self.readback_error = response
            return
        atomic_json(self.runtime / 'results' / (request['id'] + '.json'), {
            'id': request['id'], 'command': request['command'], 'state': state,
            'response': response, 'updated_monotonic': time.monotonic(),
        })

    def poll(self, ready, *, generation=None, automatic_readback=False):
        # Bind to the validated connection, even if the reader reconnects during
        # the scan. Its transmit loop rejects commands for an older generation.
        generation = self.reader.generation if generation is None else generation
        if self.failed_fence and self.failed_fence['generation'] != generation:
            self.failed_fence = None
        now = time.monotonic()
        # Do not time out an acknowledgement that is already waiting behind capture rows.
        if self.pending and now - self.pending['started'] > 10 and self.reader.events.empty():
            fence = self.pending.get('fence', False)
            request = self.pending
            read = request['command'].startswith('get ')
            response = ('Read timed out; no current value confirmed. Not retried.' if read else
                        'No matching Nano acknowledgement. Execution/persistence is uncertain; inspect before retrying.')
            self.pending = None
            if fence:
                self.block_fence(request, 'timeout',
                                 'Metadata response fence timed out. Commands paused until a new validated Nano connection.')
            elif read:
                self.prepare_readback(request['generation'])
                self.automatic_stopped = True
                self.readback_error = response
                key = request['command'].split()[1]
                if key in NANO_TUNABLES:
                    self.tunable_errors[key] = response
                self.result(request, 'timeout', response)
                self.start_fence(request['generation'])
            else:
                self.result(request, 'timeout', response)
                self.reset_readback()
                self.blocked = True
                self.reader.ready.clear()
                self.reader.reconnect.set()
        files = sorted((self.runtime / 'results').glob('*.json'), key=lambda p: p.stat().st_mtime)
        for path in files[:-256]:
            path.unlink(missing_ok=True)
        for path in sorted((self.runtime / 'commands').glob('*.json'), key=lambda p: p.stat().st_mtime):
            if not IDENT.fullmatch(path.stem):
                continue
            request = read_json(path, {})
            # HTTP can publish a new request while the queue is being scanned.
            now = time.monotonic()
            if not isinstance(request, dict):
                request = {}
            try:
                if request.get('id') != path.stem:
                    raise ValueError('invalid command identity')
                validate_command(request.get('command'))
                created = request.get('created_monotonic')
                if not isinstance(created, (int, float)) or not 0 <= now - created <= 30:
                    raise ValueError('command expired; it was not sent')
                if created < self.started:
                    raise ValueError('acquisition restarted after this request; not resent, execution may be uncertain')
                if self.reader.source != 'serial':
                    raise ValueError('Nano commands are unavailable in replay/demo mode')
                if self.failed_fence and self.failed_fence['generation'] == generation:
                    raise ValueError('Commands paused after a missing metadata response fence; not sent. Await a new validated Nano connection.')
            except (ValueError, TypeError) as error:
                self.result({'id': path.stem, 'command': request.get('command', '')}, 'error', str(error))
                path.unlink(missing_ok=True)
                continue
            if self.pending or self.blocked or not self.reader.connected or not ready:
                continue
            request['started'] = now
            request['generation'] = generation
            try:
                self.reader.commands.put_nowait((request['id'], request['command'], generation))
            except queue.Full:
                continue
            self.pending = request
            self.result(request, 'queued', 'Acquisition accepted this command; awaiting serial transmission')
            path.unlink(missing_ok=True)
        if automatic_readback:
            self.poll_readback(ready, generation)

    def poll_readback(self, ready, generation):
        # Low priority, single flight, one read per key per connection. This uses
        # the existing UART owner and never changes capture readiness or settings.
        if (self.reader.source != 'serial' or not ready or not self.reader.connected
                or generation != self.reader.generation or self.pending or self.blocked
                or self.failed_fence and self.failed_fence['generation'] == generation
                or not self.reader.events.empty()):
            return
        self.prepare_readback(generation)
        now = time.monotonic()
        if (self.automatic_stopped or self.last_automatic_sent is not None
                and now - self.last_automatic_sent < AUTOMATIC_READ_INTERVAL_SECONDS):
            return
        key = next((key for key in NANO_TUNABLES
                    if key not in self.readback_attempted and key not in self.tunable_values), None)
        if key is None:
            return
        request = {'id': uuid.uuid4().hex, 'command': 'get ' + key,
                   'started': now, 'generation': generation, 'automatic': True}
        try:
            self.reader.commands.put_nowait((request['id'], request['command'], generation))
        except queue.Full:
            return
        self.readback_attempted.add(key)
        self.pending = request

    def start_fence(self, generation):
        # Firmware processes commands and writes their replies in order. Waiting
        # for this distinct ACK drains any late get reply before another request.
        request = {'id': uuid.uuid4().hex, 'command': 'emit meta',
                   'started': time.monotonic(), 'generation': generation,
                   'automatic': True, 'fence': True}
        try:
            self.reader.commands.put_nowait((request['id'], request['command'], generation))
        except queue.Full:
            self.block_fence(request, 'error', 'Metadata response fence could not be queued. Commands paused until a new validated Nano connection.')
            return
        self.pending = request
        self.result(request, 'queued')

    def block_fence(self, request, state, response):
        self.result(request, state, response)
        self.failed_fence = {'generation': request['generation'], 'state': state, 'error': response}
        self.blocked = True

    def prepare_readback(self, generation):
        if self.readback_batch_generation != generation:
            self.reset_readback(clear_batch=True)
            self.readback_batch_generation = generation
        self.readback_generation = generation

    def reset_readback(self, *, clear_batch=False):
        self.readback_generation = None
        self.tunable_values.clear()
        self.tunables_updated = None
        if clear_batch:
            self.readback_batch_generation = None
            self.tunable_errors.clear()
            self.readback_attempted.clear()
            self.readback_fence = None
            self.readback_error = None
            self.automatic_stopped = False
            self.last_automatic_sent = None

    def tunables_snapshot(self, *, generation, connected, ready, now=None):
        now = time.monotonic() if now is None else now
        current = generation == self.readback_generation and connected and ready
        failed_fence = self.failed_fence if self.failed_fence and self.failed_fence['generation'] == generation else None
        values = dict(self.tunable_values) if current else {}
        errors = dict(self.tunable_errors) if current else {}
        complete = len(values) == len(NANO_TUNABLES)
        pending = self.pending['command'].split()[1] if (current and self.pending
                    and self.pending['command'].startswith('get ')) else None
        fencing = bool(current and self.pending and self.pending.get('fence'))
        if self.reader.source != 'serial':
            state = 'unavailable'
        elif not connected:
            state = 'disconnected'
        elif failed_fence:
            state = 'blocked'
        elif not current:
            state = 'waiting'
        elif complete:
            state = 'ready'
        elif fencing:
            state = 'reading'
        elif self.automatic_stopped:
            state = 'partial'
        else:
            state = 'reading' if pending or len(self.readback_attempted | set(values)) < len(NANO_TUNABLES) else 'partial'
        updated = self.tunables_updated if current else None
        commissioning = {}
        if self.reader.source == 'serial' and connected and ready and self.commissioning_report:
            report_generation, fields = self.commissioning_report
            if report_generation == generation:
                commissioning = fields
        return {'generation': generation, 'state': state, 'values': values, 'errors': errors,
                'commissioning': commissioning,
                'pending': pending, 'complete': complete, 'fresh': bool(current and values),
                'automatic_stopped': bool(current and self.automatic_stopped),
                'fence': failed_fence['state'] if failed_fence else self.readback_fence if current else None,
                'error': failed_fence['error'] if failed_fence else self.readback_error if current else None,
                'updated_monotonic': updated,
                'age_seconds': max(0, now - updated) if updated is not None else None}

    def transport_event(self, event):
        if (not self.pending or self.pending['id'] != event.command_id
                or self.pending['generation'] != event.generation):
            return
        if event.kind == 'command_sent':
            self.pending['sent_at'] = event.mono
            if self.pending.get('automatic') and not self.pending.get('fence'):
                self.last_automatic_sent = event.mono
            self.result(self.pending, 'sent', 'Awaiting Nano acknowledgement')
        elif event.kind == 'command_error':
            if self.pending.get('fence'):
                self.block_fence(self.pending, 'error', event.detail + '; response fence not confirmed. Commands paused until a new validated Nano connection.')
            else:
                self.result(self.pending, 'error', event.detail + '; execution may be uncertain')
            if not self.pending.get('automatic'):
                self.reset_readback()
            self.pending = None

    def observe(self, record, event):
        if record.tag != 'STS' or len(record.fields) < 2:
            return
        fields = record.fields
        if self.reader.source == 'serial' and fields[1] == 'PROGRESS_UPDATE' and len(fields) >= 3:
            if fields[2] in {'rstfr', 'Begin setup() ...'}:
                self.commissioning_report = None
            elif fields[2] == 'settings':
                # Startup metadata can precede the journal reader's transport heartbeat.
                # Cache its generation now and expose it only once that connection is ready.
                self.commissioning_report = (event.generation, commissioning_from_settings(fields))
        if not self.pending:
            return
        if ('sent_at' not in self.pending or event.mono < self.pending['sent_at']
                or event.generation != self.pending['generation']):
            return
        if self.pending.get('fence'):
            # Unkeyed error statuses may belong to the timed-out get. Only this
            # exact ordered ACK establishes a safe boundary for later commands.
            if fields == ['STS', 'OK', 'emit', 'meta']:
                self.result(self.pending, 'ok')
                self.pending = None
            return
        parts = self.pending['command'].split()
        if fields[1] == 'OK' and len(fields) >= 4 and fields[2].lower() == parts[0] and fields[3].lower() == parts[1].lower():
            if parts[0] in {'get', 'set'}:
                key = next((key for key in NANO_TUNABLES if key.lower() == fields[3].lower()), None)
                # A malformed value must not complete a read or replace a good value.
                if key is not None:
                    if (len(fields) != 5 or not re.fullmatch(r'[0-9]{1,10}', fields[4])
                            or not NANO_TUNABLES[key]['min'] <= int(fields[4]) <= NANO_TUNABLES[key]['max']):
                        return
                    self.prepare_readback(event.generation)
                    self.tunable_values[key] = int(fields[4])
                    self.tunable_errors.pop(key, None)
                    self.tunables_updated = event.mono
            self.result(self.pending, 'ok', ','.join(fields))
            self.pending = None
        elif fields[1] in {'UNKNOWN_COMMAND', 'INVALID_PARAM', 'INVALID_VALUE', 'INTERNAL_ERROR'}:
            self.result(self.pending, 'error', ','.join(fields))
            self.pending = None

    def interrupted(self, reason):
        self.blocked = False
        self.commissioning_report = None
        if self.pending:
            if self.pending.get('fence'):
                self.block_fence(self.pending, 'error', reason + '; response fence not confirmed. Commands paused until a new validated Nano connection.')
            else:
                self.result(self.pending, 'error', reason + '; execution may be uncertain. Not retried.')
            self.pending = None
        self.reset_readback(clear_batch=self.readback_batch_generation != self.reader.generation)
        while True:
            try:
                self.reader.commands.get_nowait()
            except queue.Empty:
                break
