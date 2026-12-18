"""Decode observational Nano status snapshots independently of capture data."""
from __future__ import annotations

from collections import deque
import re

from .protocol import UINT32, sequence_step

RECENT_TRANSITIONS = 16
REF_REASONS = (
    (0x0001, 'Source selector unstable'),
    (0x0002, 'Receiver UART unavailable'),
    (0x0004, 'Receiver not ready'),
    (0x0008, 'Navigation time unseen'),
    (0x0010, 'Navigation time invalid'),
    (0x0020, 'Navigation progression unqualified'),
    (0x0040, 'Navigation time stale'),
    (0x0080, 'External PPS unqualified'),
    (0x0100, 'Time pulse unseen'),
    (0x0200, 'Time pulse invalid'),
    (0x0400, 'Time pulse progression unqualified'),
    (0x0800, 'Time pulse stale'),
    (0x1000, 'Survey status unseen'),
    (0x2000, 'Survey status invalid'),
    (0x4000, 'Survey status stale'),
)
REF_REASONS_V2 = REF_REASONS + ((0x8000, 'RMC reporting hold'),)

PPS_REASONS = (
    (0x01, 'PPS interrupt stale'),
    (0x02, 'PPS processing stale'),
    (0x04, 'PPS interval gap'),
    (0x08, 'PPS hard-glitch limit reached'),
    (0x10, 'PPS reseed pending'),
    (0x20, 'Awaiting valid PPS streak'),
    (0x40, 'Timing reference blocked'),
)
STATES = {0: 'Free run', 1: 'Acquiring', 2: 'Disciplined', 3: 'Holdover'}
CLASSES = {0: 'OK', 1: 'Gap', 2: 'Duplicate', 3: 'Hard glitch', 255: 'No sample'}
RMC_RESULTS = {
    0: 'None or unavailable', 1: 'Invalid RMC frame or checksum',
    2: 'Malformed or missing RMC fields', 3: 'RMC status other than A',
    4: 'Invalid RMC date or time', 5: 'First RMC timestamp accepted',
    6: 'RMC timestamp advanced one second', 7: 'RMC timestamp accepted after forward gap',
    8: 'Duplicate RMC timestamp', 9: 'RMC timestamp went backward',
}
RMC_RESULTS_V2 = {
    **RMC_RESULTS,
    7: 'RMC timestamp advanced with a forward gap',
    8: 'Exact repeated RMC timestamp',
    10: 'Different fractional timestamp within the same UTC second',
    11: 'Non-whole-second RMC observation',
}
TRANSITIONS = {'REF_EVT', 'PPS_EVT'}
PERIODIC = {'ref': 'reference', 'PPS_DIAG': 'pps'}


def _pairs(tokens):
    values = {}
    for token in tokens:
        name, delimiter, value = token.partition('=')
        if not delimiter or not name or name in values:
            raise ValueError('Expected distinct key=value fields')
        values[name] = value
    return values


def _integer(raw, name, minimum=0, maximum=UINT32):
    token = raw.get(name, '')
    if not re.fullmatch(r'-?[0-9]{1,10}' if minimum < 0 else r'[0-9]{1,10}', token):
        raise ValueError(f'Invalid or missing {name}')
    value = int(token)
    if not minimum <= value <= maximum:
        raise ValueError(f'Out-of-range {name}')
    return value


def _mask(raw, name, width, reasons):
    token = raw.get(name, '')
    if not re.fullmatch(r'[0-9a-fA-F]{%s}' % width, token):
        raise ValueError(f'Invalid or missing {name} mask')
    value = int(token, 16)
    return {'value': value, 'hex': f'{value:0{width}X}',
            'reasons': [label for bit, label in reasons if value & bit],
            'unknown_bits': value & ~sum(bit for bit, _ in reasons)}


def _reference(kind, raw, values, masks, labels):
    reasons = REF_REASONS_V2 if int(raw['v']) == 2 else REF_REASONS
    if kind == 'REF_EVT':
        values['src'] = _integer(raw, 'src', maximum=255)
        labels['src'] = {0: 'GNSS', 1: 'External PPS'}.get(values['src'], 'Unknown')
        masks['prev'] = _mask(raw, 'prev', 4, reasons)
        masks['fail'] = _mask(raw, 'fail', 4, reasons)
    else:
        values['src'] = raw.get('src') or None
        labels['src'] = {'gnss': 'GNSS', 'external': 'External PPS'}.get(values['src'], 'Unknown')
        masks['ref_fail'] = _mask(raw, 'ref_fail', 4, reasons)
    for name in ('cfg', 'err'):
        values[name] = _integer(raw, name, maximum=255)
    values['bad'] = _integer(raw, 'bad')
    values['rmc_invalid'] = _integer(raw, 'rmc_invalid')
    if kind == 'ref':
        return
    nav_age = _integer(raw, 'nav_age', minimum=-1)
    values['nav_age'] = nav_age if nav_age != -1 else None
    step = _integer(raw, 'step', minimum=-UINT32)
    values['step_known'] = bool(_integer(raw, 'step_known', maximum=1))
    values['step'] = step if values['step_known'] else None
    values['rmc'] = _integer(raw, 'rmc', maximum=255)
    labels['rmc'] = chr(values['rmc']) if 32 <= values['rmc'] <= 126 else None
    values['parse'] = _integer(raw, 'parse', maximum=255)
    outcomes = RMC_RESULTS_V2 if int(raw['v']) == 2 else RMC_RESULTS
    labels['parse'] = outcomes.get(values['parse'], 'Unknown')


def _pps(kind, raw, values, masks, labels):
    masks['fail'] = _mask(raw, 'fail', 2, PPS_REASONS)
    if 'rv' in raw:
        values['rv'] = _integer(raw, 'rv')
    reasons = REF_REASONS_V2 if values.get('rv') == 2 else REF_REASONS
    masks['ref'] = _mask(raw, 'ref', 4, reasons)
    if kind == 'PPS_EVT':
        masks['prev'] = _mask(raw, 'prev', 2, PPS_REASONS)
        states = ('from', 'to')
    else:
        states = ('state',)
    for name in states:
        values[name] = _integer(raw, name, maximum=255)
        labels[name] = STATES.get(values[name], 'Unknown')
    values['isr_age'] = _integer(raw, 'isr_age')
    processed_age = _integer(raw, 'proc_age', minimum=-1)
    values['proc_age'] = None if processed_age == -1 else processed_age
    interval = _integer(raw, 'dt')
    values['streak'] = _integer(raw, 'streak', maximum=65535)
    values['hg'] = _integer(raw, 'hg', maximum=255)
    values['cls'] = _integer(raw, 'cls', maximum=255)
    values['dt'] = None if interval == 0 and values['cls'] == 255 else interval
    labels['cls'] = CLASSES.get(values['cls'], 'Unknown')


def decode_timing_status(fields: list[str]) -> dict | None:
    if fields[:2] != ['STS', 'PROGRESS_UPDATE'] or len(fields) < 3:
        return None
    kind = fields[2]
    if kind not in TRANSITIONS and kind not in PERIODIC:
        return None
    result = {'kind': kind, 'version': None}
    try:
        raw = _pairs(fields[3:])
        if kind == 'ref' and 'v' not in raw and 'ref_fail' not in raw:
            return dict(result, decode_status='legacy', raw_fields=raw)
        version = _integer(raw, 'v')
        result['version'] = version
        versions = (1, 2) if kind in {'REF_EVT', 'ref'} else (1,)
        if version not in versions:
            return dict(result, decode_status='unsupported_version', raw_fields=raw)
        if kind in {'PPS_EVT', 'PPS_DIAG'} and 'rv' in raw and _integer(raw, 'rv') not in (1, 2):
            return dict(result, decode_status='unsupported_reference_version', raw_fields=raw)
        values = {name: _integer(raw, name) for name in ('seq', 'lost', 'ms')}
        masks, labels = {}, {}
        if kind in {'REF_EVT', 'ref'}:
            _reference(kind, raw, values, masks, labels)
        else:
            _pps(kind, raw, values, masks, labels)
    except ValueError as error:
        return dict(result, decode_status='malformed', error=str(error), raw_tokens=fields[3:])
    extra = {name: value for name, value in raw.items()
             if name != 'v' and name not in values and name not in masks}
    result.update(decode_status='decoded', values=values, masks=masks, labels=labels)
    if extra:
        result['extra_fields'] = extra
    return result


class TimingDiagnostics:
    """Latest periodic snapshots and a bounded history of received transitions."""

    def __init__(self):
        self.recent = deque(maxlen=RECENT_TRANSITIONS)
        self.current = {}
        self.last_transition = {}
        self.boot_sequence = None
        self.last_reset_line = None
        self.scope = 0

    def clear(self, boot_sequence=None):
        self.recent.clear()
        self.current.clear()
        self.last_transition.clear()
        self.boot_sequence = boot_sequence
        self.last_reset_line = None
        self.scope += 1

    def observe(self, fields, *, generation, session, received_mono, epoch, line_number):
        if fields[:3] == ['STS', 'PROGRESS_UPDATE', 'rstfr']:
            try:
                boot_sequence = _integer(_pairs(fields[3:]), 'boot_seq', maximum=65535)
            except ValueError:
                return None
            if boot_sequence != self.boot_sequence:
                self.clear(boot_sequence)
            self.last_reset_line = line_number
        elif fields == ['STS', 'PROGRESS_UPDATE', 'Begin setup() ...']:
            # Startup emits rstfr immediately before this marker. If that line
            # was lost, the counter held from earlier traffic may be stale.
            self.clear(self.boot_sequence if self.last_reset_line == line_number - 1 else None)

        diagnostic = decode_timing_status(fields)
        if diagnostic is None:
            return None
        kind = diagnostic['kind']
        if kind in TRANSITIONS and diagnostic['decode_status'] == 'decoded':
            # Periodic records report the newest produced sequence, which can
            # be ahead of transitions waiting in the Nano's transmit queue.
            seq = diagnostic['values']['seq']
            payload = fields[3:]
            previous_seq, previous_payload = self.last_transition.get(kind, (None, None))
            step, _ = sequence_step(previous_seq, seq)
            if step == 'restart':
                # The boot status may have been lost on a continuously connected UART.
                self.clear()
            # A firmware retry can repeat a full line if its last LF was fenced.
            diagnostic['duplicate'] = step == 'duplicate' and payload == previous_payload
            self.last_transition[kind] = (seq, payload)
        diagnostic.update(connection_generation=generation, recording_session=session,
                          nano_boot_sequence=self.boot_sequence, scope=self.scope,
                          received_monotonic=received_mono, received_epoch=epoch)
        if kind in TRANSITIONS:
            if not diagnostic.get('duplicate'):
                self.recent.append(diagnostic)
        else:
            self.current[PERIODIC[kind]] = diagnostic
        return diagnostic

    def snapshot(self, include=True):
        return {
            'current': {family: self.current.get(family) if include else None
                        for family in PERIODIC.values()},
            'recent_transitions': list(self.recent) if include else [],
        }
