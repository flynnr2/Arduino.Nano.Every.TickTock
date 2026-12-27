"""Synthetic Nano timing status replay through the decoder and acquisition."""
import csv
import json
import time

import pytest

from pendulum_pi.config import Settings
from pendulum_pi.protocol import SCHEMAS, decode
from pendulum_pi.service import Acquisition
from pendulum_pi.timing_diagnostics import RECENT_TRANSITIONS, decode_timing_status
from pendulum_pi.transport import Input


REF_EVT = (b'STS,PROGRESS_UPDATE,REF_EVT,v=1,seq=1,ms=2200,prev=0000,fail=80a4,lost=3,'
           b'src=0,nav_age=45,step=-2,step_known=1,rmc=65,parse=9,cfg=3,err=0,bad=4,'
           b'rmc_invalid=2\r\n')
PPS_EVT = (b'STS,PROGRESS_UPDATE,PPS_EVT,v=1,seq=2,ms=2201,prev=10,fail=C7,lost=1,from=2,to=3,'
           b'ref=80A4,isr_age=1250,proc_age=-1,dt=32000000,cls=1,streak=0,hg=2\n')
PPS_DIAG = (b'STS,PROGRESS_UPDATE,PPS_DIAG,v=1,seq=4,ms=4500,fail=00,state=2,ref=0000,'
            b'isr_age=5,proc_age=4,dt=0,cls=255,streak=10,hg=0,lost=3\n')
REF_DIAG = (b'STS,PROGRESS_UPDATE,ref,src=gnss,stable=1,model=NEO,baud=9600,cfg=4,err=0,bad=4,'
            b'eligible=1,pps=2,pps_health=1,blocked=LOW,external_ok=0,v=1,seq=4,ref_fail=0000,'
            b'lost=0,ms=4500,rmc_invalid=2\n')


def timing(raw):
    return decode_timing_status(decode(raw).fields)


@pytest.mark.parametrize('record', [REF_EVT, REF_DIAG])
@pytest.mark.parametrize('mask', [b'00', b'09'])
def test_reference_rx_evidence_is_additive(record, mask):
    original = timing(record)
    with_rx = timing(record.rstrip(b'\r\n') + b',rx=' + mask + b'\n')
    assert original['decode_status'] == with_rx['decode_status'] == 'decoded'
    original_fields = original.get('extra_fields', {})
    assert 'rx' not in original_fields
    assert with_rx['extra_fields'] == {**original_fields, 'rx': mask.decode('ascii')}
    assert with_rx['masks'] == original['masks']
    assert with_rx['values'] == original['values']


@pytest.mark.parametrize('record', [PPS_EVT, PPS_DIAG])
@pytest.mark.parametrize('mask', [b'00', b'01', b'02', b'03'])
def test_pps_rejection_evidence_is_additive(record, mask):
    original = timing(record)
    observed = timing(record.rstrip(b'\r\n') + b',rej=' + mask + b'\n')
    assert observed['decode_status'] == original['decode_status'] == 'decoded'
    assert 'rej' not in original.get('extra_fields', {})
    assert observed['extra_fields'] == {**original.get('extra_fields', {}),
                                       'rej': mask.decode('ascii')}
    assert observed['masks'] == original['masks']
    assert observed['values'] == original['values']


def test_reason_masks_keep_all_known_reasons_and_unknown_bits():
    ref = timing(REF_EVT)
    assert ref['decode_status'] == 'decoded'
    assert ref['masks']['prev']['value'] == 0
    assert ref['masks']['prev']['reasons'] == []
    assert ref['masks']['fail'] == {
        'value': 0x80a4, 'hex': '80A4', 'unknown_bits': 0x8000,
        'reasons': ['Receiver not ready', 'Navigation progression unqualified',
                    'External PPS unqualified'],
    }
    assert ref['values']['seq'] == 1 and ref['values']['lost'] == 3
    assert ref['values']['step'] == -2 and 'tp_age' not in ref['values']
    assert ref['values']['rmc_invalid'] == 2
    assert ref['labels'] == {'src': 'GNSS', 'rmc': 'A', 'parse': 'RMC timestamp went backward'}
    pps = timing(PPS_EVT)
    assert pps['masks']['fail'] == {
        'value': 0xc7, 'hex': 'C7', 'unknown_bits': 0x80,
        'reasons': ['PPS interrupt stale', 'PPS processing stale', 'PPS interval gap',
                    'Timing reference blocked'],
    }
    assert pps['masks']['ref'] == ref['masks']['fail']
    assert pps['values']['dt'] == 32000000 and pps['values']['proc_age'] is None
    assert pps['labels'] == {'from': 'Disciplined', 'to': 'Holdover', 'cls': 'Gap'}


def test_absent_legacy_and_unknown_values_remain_distinct_from_zero():
    assert timing(b'STS,OK,get,ppsFastShift,3\n') is None
    legacy = timing(b'STS,PROGRESS_UPDATE,ref,enabled=0,mode=legacy_pps\n')
    assert legacy['decode_status'] == 'legacy' and 'masks' not in legacy
    assert timing(b'STS,PROGRESS_UPDATE,ref,src=gnss,eligible=1\n')['decode_status'] == 'legacy'
    assert timing(REF_DIAG.replace(b'v=1,', b''))['decode_status'] == 'malformed'
    assert timing(REF_EVT.replace(b'v=1,', b''))['decode_status'] == 'malformed'
    current = timing(REF_DIAG)
    assert current['masks']['ref_fail']['value'] == 0
    assert 'step' not in current['values'] and 'rmc' not in current['labels']
    assert current['values']['rmc_invalid'] == 2
    known_step = (REF_EVT.replace(b'step=-2', b'step=-2147483648')
                  .replace(b'rmc=65', b'rmc=0').replace(b'nav_age=45', b'nav_age=-1'))
    unknown_step = timing(known_step.replace(b'step_known=1', b'step_known=0'))
    assert unknown_step['values']['step'] is None and unknown_step['labels']['rmc'] is None
    assert unknown_step['values']['nav_age'] is None
    assert timing(known_step)['values']['step'] == -2147483648
    for signed in (b'-4294967295', b'4294967295'):
        assert timing(known_step.replace(b'-2147483648', signed))['values']['step'] == int(signed)
    assert current['extra_fields']['eligible'] == '1'
    pps = timing(PPS_DIAG.replace(b'state=2', b'state=10,extra=value'))
    assert pps['values']['state'] == 10 and pps['labels']['state'] == 'Unknown'
    assert pps['values']['dt'] is None and pps['labels']['cls'] == 'No sample'
    assert pps['extra_fields'] == {'extra': 'value'}
    duplicate = timing(PPS_EVT.replace(b'dt=32000000,cls=1', b'dt=0,cls=2'))
    assert duplicate['values']['dt'] == 0 and duplicate['labels']['cls'] == 'Duplicate'


@pytest.mark.parametrize('before,after', [
    (b'v=1,', b''), (b'fail=C7', b'fail=oops'), (b'fail=C7', b'fail=7'),
    (b'seq=2', b'seq=4294967296'), (b'lost=1', b'lost=1,lost=2'),
    (b'proc_age=-1', b'proc_age=-2'), (b'from=2,', b''),
    (b'from=2', b'unknown field,from=2'), (b'isr_age=1250', b'isr_age=-1'),
    (b'hg=2', b'hg=256'), (b'streak=0', b'streak=65536'),
])
def test_malformed_status_is_recognized_and_left_undecoded(before, after):
    result = timing(PPS_EVT.replace(before, after))
    assert result['decode_status'] == 'malformed'
    assert result['error'] and result['raw_tokens']
    assert 'masks' not in result


def test_unknown_version_keeps_raw_fields_without_decoding_masks():
    result = timing(PPS_EVT.replace(b'v=1', b'v=2').replace(b'fail=C7', b'future=changed'))
    assert result['decode_status'] == 'unsupported_version'
    assert result['version'] == 2 and result['raw_fields']['future'] == 'changed'
    assert 'masks' not in result


@pytest.fixture
def acquisition(tmp_path):
    settings = Settings(data_dir=tmp_path/'logs', runtime_dir=tmp_path/'runtime', min_free_mb=0)
    app = Acquisition(settings)
    app.reader.connected, app.reader.generation = True, 1
    app.recorder.start('test')
    try:
        yield app
    finally:
        app.recorder.close()


def send(app, raw):
    sample = Input('line', raw, time.monotonic(), time.time(), app.reader.generation)
    app.process(sample)
    return sample


def test_timing_diagnostics_survive_recording_and_preserve_measurement_path(acquisition):
    app = acquisition
    assert app.snapshot()['timing_diagnostics'] == {
        'current': {'reference': None, 'pps': None}, 'recent_transitions': [],
    }
    cfg = b'CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v1,fw=test\n'
    send(app, cfg)
    for tag, (ident, fields) in SCHEMAS.items():
        send(app, (','.join(['SCH', tag, ident, *fields]) + '\n').encode('ascii'))
    send(app, b'STS,PROGRESS_UPDATE,rstfr,boot_seq=12\n')
    send(app, REF_DIAG)
    send(app, PPS_DIAG)
    sample = send(app, REF_EVT)  # A buffered edge can arrive after a newer current sample.
    send(app, PPS_EVT)
    bad = PPS_EVT.replace(b'fail=C7', b'fail=oops')
    send(app, bad)
    future = PPS_EVT.replace(b'v=1', b'v=2')
    send(app, future)
    valid_pps = b'CPS,1,16000000,2,0,9216,64,16000064,0\n'
    send(app, valid_pps)
    app.periodic(force=True)

    status = json.loads((app.settings.runtime_dir / 'status.json').read_text())
    timing_status = status['timing_diagnostics']
    assert timing_status['current']['reference']['masks']['ref_fail']['value'] == 0
    assert timing_status['current']['pps']['values']['state'] == 2
    assert timing_status['recent_transitions'][0]['received_epoch'] == sample.epoch
    assert timing_status['recent_transitions'][0]['nano_boot_sequence'] == 12
    assert timing_status['recent_transitions'][0]['recording_session'] == app.recorder.session
    assert status['ready'] and status['latest']['CPS'] == decode(valid_pps).values
    assert status['counters']['malformed'] == 0

    path = app.recorder.path
    raw_rows = [json.loads(line) for line in (path / 'RAW.jsonl').read_text().splitlines()]
    assert [bytes.fromhex(row['raw_hex']) for row in raw_rows][-5:] == [
        REF_EVT, PPS_EVT, bad, future, valid_pps,
    ]
    with (path / 'STS.CSV').open(newline='') as stream:
        assert [row['raw'] for row in csv.DictReader(stream)][-4:] == [
            raw.decode('ascii').rstrip('\r\n') for raw in (REF_EVT, PPS_EVT, bad, future)
        ]
    with (path / 'PI.CSV').open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    events = [row for row in rows if row['category'] == 'nano.timing']
    assert [row['value'] for row in events] == ['decoded', 'decoded', 'malformed', 'unsupported_version']
    assert float(events[0]['epoch']) == sample.epoch
    assert json.loads(events[0]['msg']) == timing_status['recent_transitions'][0]
    health = next(row for row in rows if row['category'] == 'health')
    assert json.loads(health['msg'])['timing_diagnostics'] == timing_status['current']


def test_recent_transitions_are_bounded_and_scoped_to_connection_and_boot(acquisition):
    app = acquisition
    boot = b'STS,PROGRESS_UPDATE,rstfr,boot_seq=1\n'
    send(app, boot)
    for seq in range(1, RECENT_TRANSITIONS + 5):
        send(app, PPS_EVT.replace(b'seq=2,', f'seq={seq},'.encode('ascii')))
    send(app, boot)  # Startup metadata can be replayed without a reboot.
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == RECENT_TRANSITIONS and recent[0]['values']['seq'] == 5
    old_scope = recent[-1]['scope']
    send(app, boot.replace(b'boot_seq=1', b'boot_seq=2'))
    send(app, PPS_EVT)
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == 1 and recent[0]['scope'] != old_scope
    assert recent[0]['nano_boot_sequence'] == 2 and recent[0]['values']['seq'] == 2

    # A cold start can reuse the boot counter on the same serial connection.
    send(app, boot.replace(b'boot_seq=1', b'boot_seq=2'))
    send(app, b'STS,PROGRESS_UPDATE,Begin setup() ...\n')
    assert not app.snapshot()['timing_diagnostics']['recent_transitions']
    send(app, PPS_EVT)
    restarted = app.snapshot()['timing_diagnostics']['recent_transitions'][0]
    assert restarted['scope'] != recent[0]['scope']
    assert restarted['nano_boot_sequence'] == 2

    app.reader.generation = 2
    assert not app.snapshot()['timing_diagnostics']['recent_transitions']
    send(app, PPS_EVT)
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == 1 and recent[0]['connection_generation'] == 2
    assert recent[0]['nano_boot_sequence'] is None
    assert recent[0]['recording_session'] == app.recorder.session
    app.reader.closed()
    status = app.snapshot()
    assert not status['connected'] and status['timing_diagnostics']['recent_transitions'] == recent
    app.process(Input('disconnected', generation=2))
    assert not app.snapshot()['timing_diagnostics']['recent_transitions']


def test_setup_without_adjacent_reset_metadata_does_not_reuse_old_boot(acquisition):
    app = acquisition
    boot = b'STS,PROGRESS_UPDATE,rstfr,boot_seq=1\n'
    send(app, boot)
    send(app, PPS_EVT)
    send(app, boot)  # Old boot metadata replayed while the Nano was still running.
    send(app, b'CPS,1,16000000,2,0,9216,64,16000064,0\n')
    send(app, b'STS,PROGRESS_UPDATE,Begin setup() ...\n')
    send(app, PPS_EVT)
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == 1 and recent[0]['nano_boot_sequence'] is None

    send(app, boot.replace(b'boot_seq=1', b'boot_seq=2'))
    send(app, PPS_EVT)
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == 1 and recent[0]['nano_boot_sequence'] == 2


def test_latest_periodic_unknown_and_legacy_status_replace_previous_value(acquisition):
    app = acquisition
    send(app, REF_DIAG)
    send(app, PPS_DIAG)
    send(app, b'STS,PROGRESS_UPDATE,ref,enabled=0,mode=legacy_pps\n')
    send(app, PPS_DIAG.replace(b'v=1', b'v=2'))
    current = app.snapshot()['timing_diagnostics']['current']
    assert current['reference']['decode_status'] == 'legacy' and 'masks' not in current['reference']
    assert current['pps']['decode_status'] == 'unsupported_version' and 'masks' not in current['pps']


def test_transition_sequences_wrap_and_detect_missed_boot_marker(acquisition):
    app = acquisition
    send(app, b'STS,PROGRESS_UPDATE,rstfr,boot_seq=5\n')
    send(app, PPS_EVT.replace(b'seq=2,', b'seq=4294967295,'))
    send(app, PPS_EVT.replace(b'seq=2,', b'seq=0,'))
    send(app, PPS_EVT.replace(b'seq=2,', b'seq=300,'))
    send(app, REF_EVT)
    send(app, PPS_DIAG)
    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    assert len(recent) == 4 and all(event['scope'] == recent[0]['scope'] for event in recent)

    send(app, PPS_EVT)
    status = app.snapshot()['timing_diagnostics']
    assert status['current']['pps'] is None
    assert len(status['recent_transitions']) == 1
    new = status['recent_transitions'][0]
    assert new['values']['seq'] == 2 and new['scope'] != recent[0]['scope']
    assert new['nano_boot_sequence'] is None


def test_full_event_completed_by_uart_fence_is_persisted_and_annotated_on_retry(acquisition):
    app = acquisition
    # The firmware wrote the event up to the final LF, then wrote its fence.
    send(app, PPS_EVT[:-1] + b'\n')
    send(app, REF_EVT)
    send(app, PPS_DIAG)
    send(app, PPS_EVT)  # The firmware retried because its initial send reported failure.
    changed = PPS_EVT.replace(b'lost=1', b'lost=2')
    send(app, changed)  # The same sequence can carry a different loss counter.

    recent = app.snapshot()['timing_diagnostics']['recent_transitions']
    recent_pps = [event for event in recent if event['kind'] == 'PPS_EVT']
    assert [event['values']['lost'] for event in recent_pps] == [1, 2]
    assert [event['duplicate'] for event in recent_pps] == [False, False]

    path = app.recorder.path
    raw_rows = [json.loads(line) for line in (path / 'RAW.jsonl').read_text().splitlines()]
    assert [bytes.fromhex(row['raw_hex']) for row in raw_rows] == [
        PPS_EVT, REF_EVT, PPS_DIAG, PPS_EVT, changed,
    ]
    with (path / 'PI.CSV').open(newline='') as stream:
        decoded = [json.loads(row['msg']) for row in csv.DictReader(stream)
                   if row['category'] == 'nano.timing' and row['key'] == 'PPS_EVT']
    assert [event['values']['seq'] for event in decoded] == [2, 2, 2]
    assert [event['duplicate'] for event in decoded] == [False, True, False]


@pytest.mark.parametrize('record', [REF_EVT, REF_DIAG])
def test_reference_v2_hold_mask_does_not_reinterpret_legacy_records(record):
    legacy = timing(record)
    current = record.replace(b'v=1', b'v=2')
    if record == REF_DIAG:
        current = current.replace(b'ref_fail=0000', b'ref_fail=8000')
        key = 'ref_fail'
    else:
        key = 'fail'
    observed = timing(current)
    assert observed['decode_status'] == 'decoded'
    assert observed['version'] == 2
    assert 'RMC reporting hold' in observed['masks'][key]['reasons']
    assert observed['masks'][key]['unknown_bits'] == 0
    assert 'RMC reporting hold' not in legacy['masks'][key]['reasons']
    if record == REF_EVT:
        assert legacy['masks'][key]['unknown_bits'] == 0x8000


@pytest.mark.parametrize('outcome,label', [
    (8, 'Exact repeated RMC timestamp'),
    (10, 'Different fractional timestamp within the same UTC second'),
    (11, 'Non-whole-second RMC observation'),
])
def test_reference_v2_fractional_classification_is_versioned(outcome, label):
    record = REF_EVT.replace(b'v=1', b'v=2').replace(b'parse=9', f'parse={outcome}'.encode())
    observed = timing(record.rstrip(b'\r\n') + b',rx=08\n')
    assert observed['decode_status'] == 'decoded'
    assert observed['labels']['parse'] == label
    assert observed['extra_fields']['rx'] == '08'
    legacy = timing(record.replace(b'v=2', b'v=1'))
    assert legacy['labels']['parse'] == ('Duplicate RMC timestamp' if outcome == 8 else 'Unknown')


@pytest.mark.parametrize('record', [PPS_EVT, PPS_DIAG])
def test_pps_v1_can_explicitly_select_reference_v2(record):
    observed = timing(record.rstrip(b'\r\n').replace(b'ref=0000', b'ref=8000') + b',rv=2\n')
    assert observed['decode_status'] == 'decoded' and observed['version'] == 1
    assert observed['values']['rv'] == 2
    assert 'RMC reporting hold' in observed['masks']['ref']['reasons']
    assert observed['masks']['ref']['unknown_bits'] == 0
    legacy = timing(record)
    assert 'RMC reporting hold' not in legacy['masks']['ref']['reasons']


def test_unknown_reference_versions_are_preserved_without_guessing():
    future = timing(REF_EVT.replace(b'v=1', b'v=3'))
    assert future['decode_status'] == 'unsupported_version'
    future = timing(PPS_EVT.rstrip(b'\n') + b',rv=3\n')
    assert future['decode_status'] == 'unsupported_reference_version'
    assert future['raw_fields']['rv'] == '3' and 'masks' not in future
    malformed = timing(PPS_EVT.rstrip(b'\n') + b',rv=unknown\n')
    assert malformed['decode_status'] == 'malformed'


def test_v2_reference_and_versioned_pps_replay_do_not_change_capture_contract(acquisition):
    app = acquisition
    send(app, REF_DIAG.replace(b'v=1', b'v=2').replace(b'ref_fail=0000', b'ref_fail=8000'))
    trigger = (REF_EVT.rstrip().replace(b'v=1', b'v=2').replace(b'parse=9', b'parse=10')
               .replace(b'step=-2', b'step=0').replace(b'fail=80a4', b'fail=8020'))
    send(app, trigger + b',rx=08,frac_us=999900\n')
    send(app, PPS_DIAG.rstrip(b'\n') + b',rv=2\n')
    snapshot = app.snapshot()['timing_diagnostics']
    assert snapshot['current']['reference']['version'] == 2
    assert snapshot['current']['reference']['masks']['ref_fail']['value'] == 0x8000
    assert snapshot['current']['pps']['values']['rv'] == 2
    assert snapshot['recent_transitions'][-1]['labels']['parse'].startswith('Different fractional')
    assert snapshot['recent_transitions'][-1]['extra_fields']['frac_us'] == '999900'


@pytest.mark.parametrize('version', [b'2', b'02'])
def test_reference_version_numeric_spelling_does_not_change_meaning(version):
    reference = timing(REF_EVT.replace(b'v=1', b'v=' + version))
    assert reference['decode_status'] == 'decoded'
    assert 'RMC reporting hold' in reference['masks']['fail']['reasons']
    pps = timing(PPS_EVT.rstrip(b'\n') + b',rv=' + version + b'\n')
    assert pps['decode_status'] == 'decoded'
    assert 'RMC reporting hold' in pps['masks']['ref']['reasons']


def test_reference_v2_forward_gap_is_not_a_claim_of_trusted_mapping():
    current = timing(REF_EVT.replace(b'v=1', b'v=2').replace(b'parse=9', b'parse=7'))
    assert current['labels']['parse'] == 'RMC timestamp advanced with a forward gap'
    legacy = timing(REF_EVT.replace(b'parse=9', b'parse=7'))
    assert legacy['labels']['parse'] == 'RMC timestamp accepted after forward gap'
