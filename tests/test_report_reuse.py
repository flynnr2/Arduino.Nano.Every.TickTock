"""Synthetic content certification, independent copying and provenance rebasing."""
from copy import deepcopy
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from pendulum_analysis import report_reuse as reuse


def fingerprint(path):
    return dict(path=str(path), bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.fixture
def case(tmp_path):
    old = tmp_path / 'previous run'
    current = tmp_path / 'current run'
    inputs = old / 'parts/panel/swing_input'
    inputs.mkdir(parents=True)
    for name, text in {
        'PCPS.CSV': 'seq,edge_tcb0\n1,1000\n2,16001000\n',
        'PCSW.CSV': 'seq,edge0_tcb0,edge4_tcb0\n1,1000,32001000\n',
        'STS.CSV': 'ts_ms,raw\n0,"STS,nhz=16000000"\n',
        'PCPS_provenance.csv': 'source_row,seq,selection_epoch\n2,1,981000001\n',
        'PCSW_provenance.csv': 'source_row,seq,selection_epoch\n2,1,981000002\n',
        'extra.json': '{"source":"synthetic fixture"}\n',
    }.items():
        (inputs / name).write_text(text)
    new_inputs = current / 'parts/panel/swing_input'
    shutil.copytree(inputs, new_inputs)
    report = old / 'swing_analysis/panel'
    (report / 'csv').mkdir(parents=True)
    (report / 'plots').mkdir()
    origin = dict(path='/synthetic/production', commit='old-commit', production_ref='origin/main')
    summary = dict(complete=True, production_source=origin,
        provenance=dict(inputs={role: fingerprint(inputs / name) for role, name in
            [('pcps', 'PCPS.CSV'), ('pcsw', 'PCSW.CSV'), ('sts', 'STS.CSV')]}),
        nested=dict(input=str(inputs / 'PCPS.CSV'), report=str(report / 'report.html'),
                    run=str(old / 'operator-context.json')),
        science=dict(calibrated=15, anchor=7, periods=[2.0, 2.000001]))
    (report / 'summary.json').write_text(json.dumps(summary))
    (report / 'report.html').write_text(
        f'<a href="{inputs}/PCPS.CSV">input</a><a href="{report}/details.json">detail</a>'
        f'<a href="{old}/operator-context.json">context</a>')
    (report / 'report.md').write_text(f'[data](file://{quote(str(inputs), safe="/")}/PCSW.CSV)')
    (report / 'details.json').write_text(json.dumps({str(inputs / 'PCPS.CSV'):
        [str(report / 'report.html')], 'history': {'report': str(report)}}))
    (report / 'csv/intervals.csv.gz').write_bytes(gzip.compress(b'seq,value\n1,2\n', mtime=0))
    (report / 'plots/data.json').write_text('{"period_s":[2.0,2.000001]}')
    (report / 'plots/data.js').write_text('window.syntheticPeriods=[2.0,2.000001];')
    (report / 'plots/plot.png').write_bytes(b'synthetic immutable bitmap')
    values = dict(settings={'nominal_hz': 16000000, 'pps_window_seconds': 61,
                            'motion_distributions': True, 'motion_split_hours': 24},
        operator_context={'schema': 'pendulum-operator-context.v1', 'events': [
            {'receipt_utc': '2001-02-03T12:00:00Z', 'approximate': True, 'event': 'Synthetic adjustment'}]},
        implementation={'timescale.py': 'code-hash', 'motion.js': 'asset-hash'},
        runtime={'python': '3.synthetic', 'numpy': 'synthetic'},
        identity={'session': 'synthetic-session', 'segments': [1, 2]})

    def request(folder=new_inputs, **overrides):
        return reuse.build_request('swing', folder, **{**deepcopy(values), **overrides})

    return SimpleNamespace(old=old, current=current, inputs=inputs, new_inputs=new_inputs,
        report=report, destination=current/'swing_analysis/panel', origin=origin,
        values=values, request=request)


def seal(case, **kwargs):
    return reuse.seal_report(case.report, case.request(case.inputs), origin=case.origin, **kwargs)


def attempt(case, **kwargs):
    return reuse.try_reuse(case.report, case.destination, case.request(),
        input_dir=case.new_inputs, validation_source={'commit': 'current-commit'}, frozen=True, **kwargs)


def no_stage(case):
    assert not case.destination.exists()
    assert not list(case.current.rglob('.report-reuse-*'))


def test_path_independent_request_and_independent_rebased_copy(case):
    old_request = case.request(case.inputs)
    assert old_request == case.request()
    assert str(case.old) not in json.dumps(old_request)
    manifest = seal(case)
    assert manifest['request'] == old_request
    assert manifest['origin'] == case.origin
    assert reuse.verify_report(case.report) == manifest
    preserved = {p.relative_to(case.report): p.read_bytes()
                 for p in case.report.rglob('*') if p.is_file()}
    outcome = attempt(case)
    assert outcome['hit'], outcome
    assert outcome['sealed'] is False
    assert not (case.destination / reuse.MANIFEST).exists()
    summary = json.loads((case.destination / 'summary.json').read_text())
    assert summary['production_source'] == case.origin
    assert summary['analysis_origin'] == case.origin
    assert summary['validation_source'] == {'commit': 'current-commit'}
    assert summary['provenance']['reuse']['key'] == old_request['key']
    assert summary['nested'] == dict(input=str(case.new_inputs/'PCPS.CSV'),
        report=str(case.destination/'report.html'), run=str(case.current/'operator-context.json'))
    for role, name in [('pcps','PCPS.CSV'), ('pcsw','PCSW.CSV'), ('sts','STS.CSV')]:
        assert summary['provenance']['inputs'][role] == fingerprint(case.new_inputs/name)
    for role in ('pcps', 'pcsw'):
        assert summary['provenance']['receipt_files'][role] == fingerprint(
            case.new_inputs/(role.upper()+'_provenance.csv'))
    for name in ('report.html', 'report.md'):
        text = (case.destination/name).read_text()
        assert str(case.old) not in text and quote(str(case.old), safe='/') not in text
    detail = json.loads((case.destination/'details.json').read_text())
    assert str(case.new_inputs/'PCPS.CSV') in detail
    assert detail['history']['report'] == str(case.report)
    for relative, original in preserved.items():
        assert (case.report/relative).read_bytes() == original
        if relative.parts[0] in ('csv', 'plots'):
            assert (case.destination/relative).read_bytes() == original
            assert (case.destination/relative).stat().st_ino != (case.report/relative).stat().st_ino
    shutil.rmtree(case.old)
    assert json.loads((case.destination/'summary.json').read_text())['science']['anchor'] == 7
    assert (case.destination/'plots/data.js').read_bytes() == preserved[Path('plots/data.js')]
    final = reuse.seal_report(case.destination, case.request(), origin=case.origin)
    assert reuse.verify_report(case.destination) == final


@pytest.mark.parametrize('name', ['PCPS.CSV','PCSW.CSV','STS.CSV',
                                  'PCPS_provenance.csv','PCSW_provenance.csv','extra.json'])
def test_every_input_including_receipt_and_support_bytes_invalidates(case, name):
    seal(case)
    target=case.new_inputs/name
    target.write_bytes(target.read_bytes()+b'changed')
    assert attempt(case)['reason'] == 'request_mismatch'
    no_stage(case)


@pytest.mark.parametrize('field', ['settings','operator_context','implementation','runtime','identity'])
def test_every_resolved_option_context_code_runtime_and_identity_invalidates(case, field):
    seal(case)
    value = deepcopy(case.values[field])
    value['synthetic_change'] = True
    changed = case.request(**{field: value})
    result = reuse.try_reuse(case.report, case.destination, changed,
        input_dir=case.new_inputs, validation_source={}, frozen=True)
    assert result['reason'] == 'request_mismatch'
    no_stage(case)


def test_nested_dataclass_settings_are_canonical(case):
    @dataclass
    class Options:
        window: int = 61
    assert case.request(settings=Options()) == case.request(settings={'window': 61})


def test_inventory_covers_added_inputs_empty_directories_and_nesting(case):
    seal(case)
    (case.new_inputs/'support').mkdir()
    (case.new_inputs/'support/context.csv').write_text('synthetic PPS context\n')
    assert attempt(case)['reason'] == 'request_mismatch'
    no_stage(case)


@pytest.mark.parametrize('change', ['corrupt','missing','extra','empty_directory','symlink','directory_symlink'])
def test_exact_output_inventory_rejects_every_change(case, change):
    seal(case)
    target=case.report/'plots/data.js'
    if change=='corrupt':
        target.write_text('changed science')
    elif change=='missing':
        target.unlink()
    elif change=='extra':
        (case.report/'extra.csv').write_text('extra')
    elif change=='empty_directory':
        (case.report/'extra-directory').mkdir()
    elif change=='symlink':
        target.unlink(); target.symlink_to(case.inputs/'PCPS.CSV')
    else:
        (case.report/'linked-directory').symlink_to(case.inputs, target_is_directory=True)
    with pytest.raises(ValueError):
        reuse.verify_report(case.report)
    assert not attempt(case)['hit']
    no_stage(case)


def test_missing_seal_is_never_implicitly_bootstrapped_and_active_is_always_miss(case):
    assert attempt(case)['reason']=='missing_seal'
    seal(case)
    result=reuse.try_reuse(case.report,case.destination,case.request(),
        input_dir=case.new_inputs,validation_source={},frozen=False)
    assert result['reason']=='not_frozen'
    no_stage(case)


@pytest.mark.parametrize('location', ['file','directory','root','ancestor'])
def test_input_symlinks_are_rejected(case, tmp_path, location):
    if location=='file':
        (case.new_inputs/'link.csv').symlink_to(case.inputs/'PCPS.CSV'); root=case.new_inputs
    elif location=='directory':
        (case.new_inputs/'linked').symlink_to(case.inputs,target_is_directory=True);root=case.new_inputs
    elif location=='root':
        root=tmp_path/'linked-input';root.symlink_to(case.inputs,target_is_directory=True)
    else:
        link=tmp_path/'linked-ancestor';link.symlink_to(case.current,target_is_directory=True)
        root=link/'parts/panel/swing_input'
    with pytest.raises(ValueError, match='real directory|Symlinks'):
        case.request(root)


def test_bad_existing_seal_cannot_be_recertified(case):
    seal(case)
    (case.report/reuse.MANIFEST).write_text('{invalid')
    with pytest.raises(ValueError,match='seal already exists'):
        seal(case)
    assert not attempt(case)['hit']


def test_stale_current_inputs_and_forged_request_key_miss(case):
    seal(case)
    request=case.request()
    (case.new_inputs/'PCPS_provenance.csv').write_text('changed after request')
    result=reuse.try_reuse(case.report,case.destination,request,
        input_dir=case.new_inputs,validation_source={},frozen=True)
    assert result['reason']=='input_mismatch'
    request['settings']['pps_window_seconds']=121
    result=reuse.try_reuse(case.report,case.destination,request,
        input_dir=case.new_inputs,validation_source={},frozen=True)
    assert not result['hit']
    no_stage(case)


def test_native_role_fingerprint_is_checked_even_with_a_sealed_inventory(case):
    seal(case)
    summary=json.loads((case.report/'summary.json').read_text())
    summary['provenance']['inputs']['pcps']['sha256']='wrong'
    (case.report/'summary.json').write_text(json.dumps(summary))
    # Simulate an inconsistent legacy certification with an otherwise valid key.
    manifest=json.loads((case.report/reuse.MANIFEST).read_text())
    manifest['outputs']['summary.json']={k:v for k,v in fingerprint(case.report/'summary.json').items() if k!='path'}
    (case.report/reuse.MANIFEST).write_text(json.dumps(manifest))
    assert not attempt(case)['hit']
    no_stage(case)


@pytest.mark.parametrize('race', ['source','copy','input','destination'])
def test_copy_races_leave_no_published_partial_report(case, monkeypatch, race):
    seal(case)
    original=reuse.shutil.copy2
    changed=False
    def racing(source,destination,*args,**kwargs):
        nonlocal changed
        result=original(source,destination,*args,**kwargs)
        if not changed and Path(source).name=='data.js':
            changed=True
            if race=='source':Path(source).write_text('source changed during copy')
            elif race=='copy':Path(destination).write_text('copy corrupted')
            elif race=='input':(case.new_inputs/'PCPS.CSV').write_text('new input changed during copy')
            else:
                case.destination.mkdir(parents=True)
                (case.destination/'marker').write_text('another writer')
        return result
    monkeypatch.setattr(reuse.shutil,'copy2',racing)
    result=attempt(case)
    assert changed and not result['hit'],result
    if race=='destination':
        assert sorted(p.name for p in case.destination.iterdir())==['marker']
        assert not list(case.current.rglob('.report-reuse-*'))
    else:no_stage(case)


def test_explicit_legacy_copy_bootstrap_and_evidence_survive_final_seals(case, tmp_path):
    candidate=tmp_path/'bootstrap/candidate'
    shutil.copytree(case.report,candidate)
    proof=dict(scope='Explicit validation of synthetic published report',
               original_report_root=str(case.report),validation_sha256='synthetic-proof')
    manifest=reuse.seal_report(candidate,case.request(case.inputs),origin=case.origin,bootstrap=proof)
    assert manifest['bootstrap']==proof
    result=reuse.try_reuse(candidate,case.destination,case.request(),
        input_dir=case.new_inputs,validation_source={'commit':'new-commit'},frozen=True)
    assert result['hit'],result
    assert result['bootstrap']==proof
    summary=json.loads((case.destination/'summary.json').read_text())
    assert summary['provenance']['reuse']['history']['bootstrap']==proof
    assert str(case.old) not in (case.destination/'report.html').read_text()
    assert not (case.report/reuse.MANIFEST).exists()
    reuse.seal_report(case.destination,case.request(),origin=case.origin)
    third=case.current/'next-report'
    result=reuse.try_reuse(case.destination,third,case.request(),
        input_dir=case.new_inputs,validation_source={'commit':'third-commit'},frozen=True)
    assert result['hit'] and result['bootstrap']==proof
    assert json.loads((third/'summary.json').read_text())['analysis_origin']==case.origin


def test_existing_destination_is_preserved(case):
    seal(case)
    case.destination.mkdir(parents=True)
    (case.destination/'marker').write_text('existing')
    assert attempt(case)['reason']=='destination_exists'
    assert (case.destination/'marker').read_text()=='existing'


@pytest.mark.parametrize('malformed', [None, [], 42, {}, {'schema':reuse.SEAL_SCHEMA},
                                      {'schema':'unknown'}])
def test_malformed_seals_are_misses_and_verifier_errors(case, malformed):
    (case.report/reuse.MANIFEST).write_text(json.dumps(malformed))
    with pytest.raises(ValueError):
        reuse.verify_report(case.report)
    assert not attempt(case)['hit']
    no_stage(case)


def test_package_and_effective_motion_options_are_in_key(case):
    request=case.request()
    changed=deepcopy(case.values)
    changed['settings']['motion_split_hours']=48
    assert case.request(**changed)['key']!=request['key']
    assert reuse.build_request('pps',case.new_inputs,**case.values)['key']!=request['key']


def test_symlink_seal_and_destination_ancestor_rejected(case, tmp_path):
    seal(case)
    real=tmp_path/'real-seal.json'
    shutil.move(case.report/reuse.MANIFEST,real)
    (case.report/reuse.MANIFEST).symlink_to(real)
    with pytest.raises(ValueError):
        reuse.verify_report(case.report)
    assert not attempt(case)['hit']
    (case.report/reuse.MANIFEST).unlink();shutil.move(real,case.report/reuse.MANIFEST)
    link=tmp_path/'destination-link';link.symlink_to(case.current,target_is_directory=True)
    result=reuse.try_reuse(case.report,link/'unsafe-output',case.request(),
        input_dir=case.new_inputs,validation_source={},frozen=True)
    assert not result['hit'] and not (case.current/'unsafe-output').exists()


def test_dotdot_cannot_publish_inside_original_report(case):
    seal(case)
    target=case.current/'..'/'previous run'/'swing_analysis/panel'/'nested'
    result=reuse.try_reuse(case.report,target,case.request(),
        input_dir=case.new_inputs,validation_source={},frozen=True)
    assert result['reason']=='unsafe_destination'
    assert not (case.report/'nested').exists()


def test_seal_never_overwrites_a_concurrent_or_bad_certification(case, monkeypatch):
    publish=reuse._rename_new
    def concurrent(source,destination):
        Path(destination).write_text('another writer certification')
        return publish(source,destination)
    monkeypatch.setattr(reuse,'_rename_new',concurrent)
    with pytest.raises(OSError):
        seal(case)
    assert (case.report/reuse.MANIFEST).read_text()=='another writer certification'
    assert not list(case.report.glob('.report-reuse-seal-*'))


def test_malformed_summary_cannot_be_sealed_or_reused(case):
    original=(case.report/'summary.json').read_text()
    (case.report/'summary.json').write_text('[]')
    with pytest.raises(ValueError):
        seal(case)
    (case.report/'summary.json').write_text(original)
    seal(case)
    (case.report/'summary.json').write_text('[]')
    manifest=json.loads((case.report/reuse.MANIFEST).read_text())
    manifest['outputs']['summary.json']={k:v for k,v in fingerprint(case.report/'summary.json').items() if k!='path'}
    (case.report/reuse.MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        reuse.verify_report(case.report)
    assert not attempt(case)['hit']
