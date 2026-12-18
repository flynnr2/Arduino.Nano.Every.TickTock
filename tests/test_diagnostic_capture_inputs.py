"""Trace cohort joins use saved native input witnesses and explicit panel links."""

import hashlib
import json

from pendulum_analysis.diagnostic_capture_inputs import resolve_capture_inputs


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def witness(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def evidence(path, session=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    selected = {'id': 'trace#2', 'source': str(path), 'session': session}
    return {'coverage': {'selected_cohort': selected['id']}, 'nano': {'cohorts': [selected]}}


def native_report(directory, captures, *, swing=True):
    captures.mkdir(parents=True, exist_ok=True)
    pcps = captures / 'PCPS.CSV'
    pcps.write_text('seq,edge_tcb0\n1,16000000\n')
    inputs = {'pcps': witness(pcps)}
    receipt_files = {}
    if swing:
        pcsw = captures / 'PCSW.CSV'
        pcsw.write_text('seq,edge0_tcb0\n1,16000000\n')
        inputs['pcsw'] = witness(pcsw)
        receipt = captures / 'PCSW_provenance.csv'
        receipt.write_text('source_row,seq,selection_epoch\n2,1,1796033307\n')
        receipt_files['pcsw'] = witness(receipt)
    return write_json(directory / 'summary.json', {
        'config': {'swing_period_s': 2.0},
        'provenance': {'inputs': inputs, 'receipt_files': receipt_files},
    })


def combined(*reports):
    return {'provenance': {'independent_reports': [{'summary': witness(path)} for path in reports]}}


def test_resolves_same_directory_inputs_and_native_period(tmp_path):
    output = tmp_path / 'reports'
    recording = tmp_path / 'recording'
    native = native_report(output / 'part-0001', recording)
    unrelated = native_report(output / 'part-0002', tmp_path / 'other-recording')
    found = resolve_capture_inputs(evidence(recording / 'STS.CSV'), combined(unrelated, native), output)

    assert found == {
        role: (recording / filename, witness(recording / filename)['sha256'])
        for role, filename in [('pcps', 'PCPS.CSV'), ('pcsw', 'PCSW.CSV'), ('pcsw_receipt', 'PCSW_provenance.csv')]
    } | {'swing_period_s': 2.0}


def test_previous_native_report_without_bound_summaries_can_supply_pcps(tmp_path):
    output = tmp_path / 'reports'
    recording = tmp_path / 'recording'
    native_report(output / 'part-0001', recording, swing=False)
    (recording / 'PCSW.CSV').touch()
    combined_summary = {'reports': [{'path': 'part-0001'}]}
    found = resolve_capture_inputs(evidence(recording / 'STS.CSV'), combined_summary, output)

    assert set(found) == {'pcps', 'swing_period_s'}


def test_stitched_mapping_must_bind_the_exact_panel_and_session(tmp_path):
    context = tmp_path / 'run'
    output = context / 'pps_analysis'
    captures = context / 'parts' / 'part-0016' / 'window'
    selected = evidence(context / 'verified-continuous-trace' / 'STS.CSV', 'recording-1')
    native = native_report(output / 'part-0016', captures)
    wrong = native_report(output / 'part-0017', context / 'parts' / 'part-0017' / 'window')
    write_json(context / 'trace-cohort-inventory.json', {
        'stitched_views': [{'session': 'recording-1', 'panel': 'part-0016', 'path': 'verified-continuous-trace'}],
    })
    audit = context / 'selection-audit.json'
    write_json(audit, {'pps_panels': [{'session': 'recording-1', 'id': 'part-0016'}]})

    assert resolve_capture_inputs(selected, combined(wrong, native), output, context)['pcps'][0] == captures / 'PCPS.CSV'
    assert resolve_capture_inputs(selected, combined(wrong), output, context) == {}
    write_json(audit, {'pps_panels': [{'session': 'recording-2', 'id': 'part-0016'}]})
    assert resolve_capture_inputs(selected, combined(native), output, context) == {}


def test_changed_optional_files_skip_the_data_but_keep_verified_pps(tmp_path):
    output = tmp_path / 'reports'
    recording = tmp_path / 'recording'
    native = native_report(output / 'part-0001', recording)
    summary = combined(native)
    selected = evidence(recording / 'STS.CSV')
    (recording / 'PCSW_provenance.csv').write_text('changed')

    assert set(resolve_capture_inputs(selected, summary, output)) == {'pcps', 'pcsw', 'swing_period_s'}
    (recording / 'PCSW.CSV').write_text('changed')
    assert set(resolve_capture_inputs(selected, summary, output)) == {'pcps', 'swing_period_s'}
    native.write_text(native.read_text() + '\n')
    assert resolve_capture_inputs(selected, summary, output) == {}


def test_multiple_native_reports_from_same_directory_are_ambiguous(tmp_path):
    output = tmp_path / 'reports'
    recording = tmp_path / 'recording'
    first = native_report(output / 'part-0001', recording)
    second = native_report(output / 'part-0002', recording)

    assert resolve_capture_inputs(evidence(recording / 'STS.CSV'), combined(first, second), output) == {}
