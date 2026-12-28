"""Synthetic daily execution checks: activity is evidence, not panel numbering."""
import json
from pathlib import Path

import pytest

from pendulum_analysis import daily
from pendulum_analysis.report_reuse import seal_report


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def panel(number, session):
    return dict(id=f'part-{number:04d}', session=session, segments=[1],
                counts=dict(CPS=2, CSW=1), coverage={'CPS': {'first': 'synthetic', 'last': 'synthetic'}})


def inputs(run, p):
    source = run / 'sources' / p['session'] / 'segment-000001/manifest.json'
    write(source, {'contract': {'cfg': {'nominal_hz': 16000000}}})
    for kind in ('window', 'swing_input'):
        folder = run / 'parts' / p['id'] / kind
        folder.mkdir(parents=True)
        (folder / 'PCPS.CSV').write_text('seq,edge_tcb0\n1,10\n2,20\n')
        (folder / 'PCPS_provenance.csv').write_text('source_row,seq,selection_epoch\n2,1,100\n3,2,101\n')


def product(folder, input_dir):
    folder.mkdir(parents=True)
    (folder / 'report.html').write_text('<h1>Synthetic report</h1>')
    (folder / 'csv').mkdir()
    (folder / 'csv/intervals.csv.gz').write_bytes(b'synthetic unchanged derived bytes')
    package = 'swing' if input_dir.name == 'swing_input' else 'pps'
    settings = daily.resolved_settings(package, input_dir)['config']
    summary = dict(complete=True, schema='synthetic',
        provenance={'inputs': {'pcps': {'path': str(input_dir / 'PCPS.CSV'),
            'sha256': daily._sha(input_dir / 'PCPS.CSV'), 'bytes': (input_dir / 'PCPS.CSV').stat().st_size}}})
    summary['config' if package == 'pps' else 'settings'] = settings
    write(folder / 'summary.json', summary)


@pytest.fixture
def runs(tmp_path, monkeypatch):
    source = tmp_path / 'checkout'
    (source / 'pendulum_analysis').mkdir(parents=True)
    (source / 'pendulum_analysis/example.py').write_text('synthetic implementation')
    old = tmp_path / 'old'
    new = tmp_path / 'new'
    active, frozen = panel(1, 'active-synthetic'), panel(2, 'frozen-synthetic')
    old_binding = dict(path=str(source), commit='a' * 40, production_ref='origin/main')
    new_binding = dict(old_binding, commit='b' * 40)
    for root, binding in ((old, old_binding), (new, new_binding)):
        root.mkdir()
        write(root / 'production-checkout.json', binding)
        write(root / 'operator-context.json', dict(schema='pendulum-operator-context.v1', events=[]))
        write(root / 'selection-audit.json', {'panels': [active, frozen], 'pps_panels': [active, frozen]})
        write(root / 'download-audit.json', {'active_path': 'active-synthetic/segment-000001'})
        write(root / 'run-context.json', {'previous_target': str(old)})
        for p in (active, frozen):
            inputs(root, p)
    monkeypatch.setattr(daily, 'runtime', lambda: {'python': 'synthetic-runtime'})
    monkeypatch.setattr(daily, 'verify_checkout', lambda binding: (source, {'package': str(source)}))
    for package in ('pps', 'swing'):
        for p in (active, frozen):
            folder = old / (package + '_analysis') / p['id']
            product(folder, daily._input_dir(old, p, package))
            request = daily.request_for_panel(old, p, package, source=source)
            seal_report(folder, request, origin=old_binding)
    return old, new, active, frozen, source, new_binding


def fake_compute(monkeypatch):
    commands = []
    def compute(command, **kwargs):
        commands.append(command)
        product(Path(command[command.index('--out') + 1]), Path(command[4]))
    monkeypatch.setattr(daily.subprocess, 'run', compute)
    return commands


def test_only_active_session_computes_even_when_it_is_not_last(runs, monkeypatch):
    old, new, active, frozen, _, binding = runs
    commands = fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        result = daily.run_package(new, package)
        assert [x['action'] for x in result['executions']] == ['computed', 'reused']
        assert result['executions'][1]['analysis_origin']['commit'] == 'a' * 40
        copied = json.loads((new / (package + '_analysis') / frozen['id'] / 'summary.json').read_text())
        assert copied['validation_source'] == binding
        assert Path(copied['provenance']['inputs']['pcps']['path']).is_relative_to(new)
    assert len(commands) == 2
    assert all('--export-intervals' in command for command in commands)
    swing = commands[1]
    assert swing[swing.index('--motion-split-hours') + 1] == '24'
    assert '--motion-distributions' in swing and '--impulse-alignment' in swing
    sealed = daily.seal_run(new)
    assert len(sealed['reports']) == 4
    daily.validate_run(new)
    # Deleting the old result must not remove science or receipt witnesses.
    import shutil
    shutil.rmtree(old)
    daily.validate_run(new)
    assert (new / 'pps_analysis' / frozen['id'] / 'csv/intervals.csv.gz').read_bytes() == b'synthetic unchanged derived bytes'


def test_frozen_reuse_accepts_legacy_chart_fingerprint(runs, monkeypatch):
    old, new, _, frozen, source, _ = runs
    chart = 'pendulum_analysis/diagnostic_plots.py'
    implementation = daily.implementation
    with monkeypatch.context() as legacy:
        legacy.setattr(daily, 'implementation', lambda source, archive: implementation(source, archive) | {chart: 'old'})
        request = daily.request_for_panel(old, frozen, 'pps', source=source)
    folder = old / 'pps_analysis' / frozen['id']
    seal = folder / 'report-reuse.json'
    seal.unlink()
    binding = daily._json(old / 'production-checkout.json')
    seal_report(folder, request, origin=binding)
    original = seal.read_bytes()

    commands = fake_compute(monkeypatch)
    result = daily.run_package(new, 'pps')
    active_report, frozen_report = result['executions']
    assert len(commands) == 1 and active_report['action'] == 'computed'
    assert frozen_report['action'] == 'reused'
    assert chart not in frozen_report['request']['implementation']
    assert frozen_report['analysis_origin'] == binding
    assert seal.read_bytes() == original


def test_unknown_activity_recomputes_all(runs, monkeypatch):
    _, new, _, _, _, _ = runs
    write(new / 'download-audit.json', {})
    commands = fake_compute(monkeypatch)
    assert all(x['action'] == 'computed' for x in daily.run_package(new, 'pps')['executions'])
    assert len(commands) == 2


def test_missing_seal_is_not_implicitly_bootstrapped(runs, monkeypatch):
    old, new, _, frozen, _, _ = runs
    (old / 'pps_analysis' / frozen['id'] / 'report-reuse.json').unlink()
    commands = fake_compute(monkeypatch)
    result = daily.run_package(new, 'pps')
    assert len(commands) == 2
    assert result['executions'][1]['action'] == 'computed'


def test_corrupted_seal_cannot_trigger_legacy_bootstrap(runs, monkeypatch):
    old, new, _, frozen, _, _ = runs
    (old / 'pps_analysis' / frozen['id'] / 'csv/intervals.csv.gz').write_bytes(b'changed')
    commands = fake_compute(monkeypatch)
    result = daily.run_package(new, 'pps', bootstrap_previous=True)
    assert len(commands) == 2 and result['executions'][1]['action'] == 'computed'


def test_input_or_contract_change_invalidates_frozen_group(runs, monkeypatch):
    _, new, _, frozen, _, _ = runs
    write(new / 'sources' / frozen['session'] / 'segment-000001/manifest.json', {'contract': {'changed': True}})
    commands = fake_compute(monkeypatch)
    result = daily.run_package(new, 'pps')
    assert len(commands) == 2 and result['executions'][1]['action'] == 'computed'


def test_docs_only_commit_does_not_invalidate_implementation(tmp_path):
    source = tmp_path / 'source'
    (source / 'pendulum_analysis').mkdir(parents=True)
    (source / 'pendulum_analysis/core.py').write_text('analysis')
    before = daily.implementation(source)
    (source / 'README.md').write_text('documentation revision')
    assert daily.implementation(source) == before
    (source / 'pendulum_analysis/core.py').write_text('changed algorithm')
    assert daily.implementation(source) != before


def test_final_validation_joins_seal_to_execution_and_current_request(runs, monkeypatch):
    _, new, _, frozen, _, _ = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(new, package)
    daily.seal_run(new)
    path = new / 'analysis-reuse.json'
    audit = json.loads(path.read_text())
    audit['reports'].pop()
    write(path, audit)
    with pytest.raises(ValueError, match='exactly cover'):
        daily.validate_run(new)


def test_reused_computation_cannot_be_relabelled_current(runs, monkeypatch):
    _, new, _, frozen, _, binding = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(new, package)
    path = new / 'pps_analysis' / frozen['id'] / 'summary.json'
    value = json.loads(path.read_text())
    value['production_source'] = binding
    write(path, value)
    with pytest.raises(ValueError, match='origin'):
        daily.seal_run(new)


def test_postexecution_receipt_change_blocks_sealing(runs, monkeypatch):
    _, new, _, frozen, _, _ = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(new, package)
    receipt = daily._input_dir(new, frozen, 'pps') / 'PCPS_provenance.csv'
    receipt.write_text(receipt.read_text().replace('100', '999'))
    with pytest.raises(ValueError, match='dependencies changed'):
        daily.seal_run(new)


def test_dirty_or_moved_checkout_is_rejected(tmp_path, monkeypatch):
    binding = dict(path=str(tmp_path), commit='a' * 40)
    def moved(command, **kwargs):
        return 'b' * 40 if command[1]=='rev-parse' else ''
    monkeypatch.setattr(daily.subprocess, 'check_output', moved)
    with pytest.raises(ValueError, match='moved or is dirty'):
        daily.verify_checkout(binding)
    monkeypatch.setattr(daily.subprocess, 'check_output', lambda command, **kwargs:
                        'a' * 40 if command[1]=='rev-parse' else ' M uncommitted.py')
    with pytest.raises(ValueError, match='moved or is dirty'):
        daily.verify_checkout(binding)


def legacy_evidence(old, frozen, source):
    import zipfile
    binding = json.loads((old / 'production-checkout.json').read_text())
    write(old / 'final-verification.json', dict(complete=True, production_source=binding))
    report = old / 'pps_analysis' / frozen['id']
    (report / 'report-reuse.json').unlink()
    write(old / 'earthquake-verification.json', {'clock_product_hashes': {
        str((report / 'summary.json').relative_to(old)): daily._sha(report / 'summary.json')}})
    with zipfile.ZipFile(old / 'analysis-source.zip', 'w') as archive:
        archive.writestr('pendulum_analysis/example.py', (source / 'pendulum_analysis/example.py').read_bytes())


def test_explicit_legacy_bootstrap_checks_archive_against_committed_source(runs, monkeypatch, tmp_path):
    import zipfile
    old, _, _, frozen, source, _ = runs
    legacy_evidence(old, frozen, source)
    def git(command, **kwargs):
        return 'pendulum_analysis/example.py\n' if command[1] == 'ls-tree' else b'different committed source'
    monkeypatch.setattr(daily.subprocess, 'check_output', git)
    with pytest.raises(ValueError, match='differs from committed origin'):
        daily._legacy_candidate(old, frozen, 'pps', tmp_path / 'stage', daily.runtime())


def test_explicit_legacy_bootstrap_retains_honest_validation_scope(runs, monkeypatch, tmp_path):
    old, _, _, frozen, source, _ = runs
    legacy_evidence(old, frozen, source)
    report = old / 'pps_analysis' / frozen['id'] / 'summary.json'
    summary = json.loads(report.read_text())
    summary['provenance']['implementation'] = {'example.py': daily._sha(source / 'pendulum_analysis/example.py')}
    write(report, summary)
    write(old / 'earthquake-verification.json', {'clock_product_hashes': {
        str(report.relative_to(old)): daily._sha(report)}})
    monkeypatch.setattr(daily, 'runtime', lambda: {'python': 'synthetic-runtime', 'python_implementation': 'CPython'})
    def git(command, **kwargs):
        return ('pendulum_analysis/example.py\n' if command[1] == 'ls-tree'
                else (source / 'pendulum_analysis/example.py').read_bytes())
    monkeypatch.setattr(daily.subprocess, 'check_output', git)
    candidate = daily._legacy_candidate(old, frozen, 'pps', tmp_path / 'stage', daily.runtime())
    manifest = json.loads((candidate / 'report-reuse.json').read_text())
    assert 'not independently rederived' in manifest['bootstrap']['scope']
    assert manifest['bootstrap']['validation_runtime'] == daily.runtime()
    assert manifest['origin']['commit'] == 'a' * 40
    assert not (old / 'pps_analysis' / frozen['id'] / 'report-reuse.json').exists()


def test_valid_seal_for_different_request_cannot_pass_current_validation(runs, monkeypatch):
    from pendulum_analysis.report_reuse import build_request
    _, new, _, frozen, _, _ = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(new, package)
    daily.seal_run(new)
    folder = new / 'pps_analysis' / frozen['id']
    original = json.loads((folder / 'report-reuse.json').read_text())
    request = original['request']
    different = build_request('pps', daily._input_dir(new, frozen, 'pps'),
        settings=request['settings'], implementation=request['implementation'],
        runtime=request['runtime'], identity=request['identity'],
        operator_context={'different': 'annotation request'})
    (folder / 'report-reuse.json').unlink()
    seal_report(folder, different, origin=original['origin'])
    audit = json.loads((new / 'analysis-reuse.json').read_text())
    for row in audit['reports']:
        if row['package'] == 'pps' and row['panel'] == frozen['id']:
            row['seal_sha256'] = daily._sha(folder / 'report-reuse.json')
    write(new / 'analysis-reuse.json', audit)
    with pytest.raises(ValueError, match='Sealed request/origin'):
        daily.validate_run(new)


def test_daily_seal_finalizes_default_pooled_pps_after_reuse_audit(runs, monkeypatch):
    from pendulum_analysis import pps_presentation
    _, run, _, _, _, binding = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(run, package)
    (run / 'pps_analysis/summary.json').write_text(json.dumps(dict(
        schema='pendulum-combined-analysis.v1', complete=True, package='pps')))
    observed = []
    def refresh(directory, *, context_run, presentation_source):
        audit = json.loads((run / 'analysis-reuse.json').read_text())
        assert len(audit['reports']) == 4
        assert all((run / (row['package'] + '_analysis') / row['panel'] / 'report-reuse.json').is_file()
                   for row in audit['reports'])
        observed.append((directory, context_run, presentation_source))
    monkeypatch.setattr(pps_presentation, 'refresh', refresh)
    daily.seal_run(run)
    assert observed == [(run / 'pps_analysis', run, binding)]


def test_default_report_requires_native_verification_then_preserves_origins(runs, monkeypatch):
    from pendulum_analysis.review import entry, verify_review
    _, run, _, _, _, binding = runs
    old_page = '<h1>Synthetic recording audit</h1>'
    (run / 'report.html').write_text(old_page)
    before = (run / 'production-checkout.json').read_bytes()
    write(run / 'final-verification.json', dict(complete=True, production_source=binding))
    monkeypatch.setattr(daily, 'validate_run', lambda source: None)
    def build(arguments):
        assert arguments == [str(run)]
        out = run / 'analysis_report'
        out.mkdir()
        (out / 'report.html').write_text('<h1>Synthetic pooled report</h1>')
        write(out / 'build.json', dict(complete=True, timing_reference='midpoint'))
    monkeypatch.setattr(entry, 'main', build)
    monkeypatch.setattr(verify_review, 'verify', lambda out, source: dict(status='verified', rows=7))
    result = daily.install_report(run)
    assert result['validation']['rows'] == 7
    assert result['timing_reference'] == 'midpoint'
    assert not result['historical_comparison_default']
    assert 'analysis_report/report.html' in (run / 'report.html').read_text()
    assert (run / 'recording-audit.html').read_text() == old_page
    assert (run / 'production-checkout.json').read_bytes() == before
    assert json.loads((run / 'final-verification.json').read_text())['report_sha256'] == daily._sha(run / 'report.html')


def test_failed_default_report_check_keeps_the_previous_main_report(runs, monkeypatch):
    from pendulum_analysis.review import entry, verify_review
    _, run, _, _, _, binding = runs
    (run / 'report.html').write_text('Synthetic prior verified report')
    write(run / 'final-verification.json', dict(complete=True, production_source=binding))
    monkeypatch.setattr(daily, 'validate_run', lambda source: None)
    before = (run / 'final-verification.json').read_bytes()
    monkeypatch.setattr(entry, 'main', lambda arguments: None)
    def rejected(*args):
        raise AssertionError('Synthetic source-row mismatch')
    monkeypatch.setattr(verify_review, 'verify', rejected)
    with pytest.raises(AssertionError, match='source-row mismatch'):
        daily.install_report(run)
    assert (run / 'report.html').read_text() == 'Synthetic prior verified report'
    assert (run / 'final-verification.json').read_bytes() == before


def presentation_refresh(runs, monkeypatch):
    """Original sealed native products plus an explicit new presentation checkout."""
    import shutil
    _, run, _, _, native_source, binding = runs
    fake_compute(monkeypatch)
    for package in ('pps', 'swing'):
        daily.run_package(run, package)
    daily.seal_run(run)
    write(run / 'final-verification.json', dict(complete=True, production_source=binding))
    source = run.parent / 'presentation-checkout'
    shutil.copytree(native_source, source)
    (source / 'pendulum_analysis/review').mkdir()
    (source / 'pendulum_analysis/review/report.py').write_text('synthetic restored diagnostics')
    (source / 'pendulum_analysis/daily.py').write_text('synthetic presentation orchestration change')
    presentation = dict(path=str(source), commit='c' * 40, production_ref='origin/main')
    verified = []
    def checkout(selected):
        verified.append(selected)
        if selected != presentation:
            raise ValueError('Bound production checkout moved or is dirty; retain published reports')
        return source, {'package': str(source)}
    monkeypatch.setattr(daily, 'verify_checkout', checkout)
    def ancestry(command, **kwargs):
        assert command == ['git', 'merge-base', '--is-ancestor', presentation['commit'], 'origin/main']
        assert kwargs['cwd'] == source
        return ''
    monkeypatch.setattr(daily.subprocess, 'check_output', ancestry)
    return run, source, binding, presentation, verified


def native_snapshot(run):
    paths = [p for family in ('pps_analysis', 'swing_analysis') for p in (run / family).rglob('*') if p.is_file()]
    paths += [run / name for name in ('production-checkout.json', 'analysis-reuse.json',
                                     'pps-production-execution.json', 'swing-production-execution.json')]
    return {p.relative_to(run).as_posix(): p.read_bytes() for p in paths}


def fake_presentation(monkeypatch, run):
    from pendulum_analysis.review import entry, verify_review
    builds = []
    def build(arguments):
        assert arguments[0] == str(run)
        assert arguments[1] == '--out'
        candidate = Path(arguments[2])
        assert candidate != run / 'analysis_report'
        assert not candidate.is_relative_to(run)
        # The previously published presentation is still available while building.
        if (run / 'analysis_report/report.html').is_file():
            assert (run / 'analysis_report/report.html').read_text() == 'Previous verified pooled report'
        candidate.mkdir()
        (candidate / 'report.html').write_text('Restored synthetic diagnostics')
        (candidate / 'Open report.command').write_text('temporary launcher')
        write(candidate / 'build.json', dict(complete=True, timing_reference='midpoint'))
        builds.append(candidate)
    monkeypatch.setattr(entry, 'main', build)
    monkeypatch.setattr(verify_review, 'verify', lambda candidate, source: dict(status='verified', rows=7))
    return builds


def previous_presentation(run):
    (run / 'analysis_report').mkdir()
    (run / 'analysis_report/report.html').write_text('Previous verified pooled report')
    (run / 'report.html').write_text('Previous redirect: analysis_report/report.html')
    write(run / 'analysis-report.json', dict(previous='verified report metadata'))


def test_explicit_merged_review_revision_preserves_all_native_origins_and_bytes(runs, monkeypatch):
    run, source, native, presentation, verified = presentation_refresh(runs, monkeypatch)
    previous_presentation(run)
    before = native_snapshot(run)
    builds = fake_presentation(monkeypatch, run)
    report = daily.install_report(run, presentation_source=presentation)
    assert len(builds) == 1
    assert report['production_source'] == native
    assert report['presentation_source'] == presentation
    assert report['validation']['status'] == 'verified'
    assert native_snapshot(run) == before
    assert (run / 'analysis_report/report.html').read_text() == 'Restored synthetic diagnostics'
    launcher = (run / 'analysis_report/Open report.command').read_text()
    assert str(run / 'analysis_report') in launcher
    assert str(builds[0]) not in launcher
    final = json.loads((run / 'final-verification.json').read_text())
    assert final['production_source'] == native
    assert final['default_analysis_report']['production_source'] == native
    assert final['default_analysis_report']['presentation_source'] == presentation
    assert json.loads((run / 'analysis-report.json').read_text()) == report
    assert len(verified) >= 4 and all(item == presentation for item in verified)


def test_presentation_refresh_checks_legacy_seal_after_chart_change(runs, monkeypatch):
    report_only = dict.fromkeys(daily.REPORT_ONLY, 'old')
    implementation = daily.implementation
    with monkeypatch.context() as legacy:
        legacy.setattr(daily, 'implementation', lambda source, archive: implementation(source, archive) | report_only)
        run, source, _, presentation, _ = presentation_refresh(runs, legacy)
    # Keep the clean presentation binding checks from the synthetic checkout.
    monkeypatch.setattr(daily, '_presentation_checkout', lambda binding: (source, {}))
    for name in report_only:
        (source / name).write_text('synthetic acquisition report change')
    before = native_snapshot(run)
    assert daily.validate_run(run, presentation_source=presentation)['reports']
    assert native_snapshot(run) == before


@pytest.mark.parametrize('changed', ['native_source', 'settings', 'runtime'])
def test_presentation_refresh_rejects_changed_native_dependencies(runs, monkeypatch, changed):
    run, source, _, presentation, _ = presentation_refresh(runs, monkeypatch)
    previous_presentation(run)
    if changed == 'native_source':
        (source / 'pendulum_analysis/example.py').write_text('changed native numerical implementation')
    elif changed == 'settings':
        original = daily.resolved_settings
        def settings(package, input_dir):
            result = original(package, input_dir)
            result['config']['nominal_hz'] += 100
            return result
        monkeypatch.setattr(daily, 'resolved_settings', settings)
    else:
        monkeypatch.setattr(daily, 'runtime', lambda: {'python': 'different-runtime'})
    before = native_snapshot(run)
    builds = fake_presentation(monkeypatch, run)
    final = (run / 'final-verification.json').read_bytes()
    with pytest.raises(ValueError, match='dependencies changed'):
        daily.install_report(run, presentation_source=presentation)
    assert not builds
    assert native_snapshot(run) == before
    assert (run / 'final-verification.json').read_bytes() == final
    assert (run / 'analysis_report/report.html').read_text() == 'Previous verified pooled report'


def test_presentation_refresh_requires_explicit_binding_and_merged_revision(runs, monkeypatch):
    run, _, _, presentation, _ = presentation_refresh(runs, monkeypatch)
    with pytest.raises(ValueError, match='moved or is dirty'):
        daily.validate_run(run)
    daily.validate_run(run, presentation_source=presentation)
    def unmerged(command, **kwargs):
        raise daily.subprocess.CalledProcessError(1, command)
    monkeypatch.setattr(daily.subprocess, 'check_output', unmerged)
    with pytest.raises(ValueError, match='not reachable from origin/main'):
        daily.install_report(run, presentation_source=presentation)


def test_presentation_refresh_failed_verification_keeps_previous_presentation(runs, monkeypatch):
    from pendulum_analysis.review import verify_review
    run, _, _, presentation, _ = presentation_refresh(runs, monkeypatch)
    previous_presentation(run)
    before_native = native_snapshot(run)
    protected = {name: (run / name).read_bytes() for name in ('report.html', 'final-verification.json', 'analysis-report.json', 'analysis_report/report.html')}
    builds = fake_presentation(monkeypatch, run)
    def rejected(*args):
        raise AssertionError('Synthetic refreshed observation mismatch')
    monkeypatch.setattr(verify_review, 'verify', rejected)
    with pytest.raises(AssertionError, match='observation mismatch'):
        daily.install_report(run, presentation_source=presentation)
    assert len(builds) == 1 and not builds[0].exists()
    assert native_snapshot(run) == before_native
    assert {name: (run / name).read_bytes() for name in protected} == protected


def test_presentation_refresh_final_source_failure_rolls_back_promoted_report(runs, monkeypatch):
    run, source, _, presentation, _ = presentation_refresh(runs, monkeypatch)
    previous_presentation(run)
    fake_presentation(monkeypatch, run)
    before_native = native_snapshot(run)
    protected = {name: (run / name).read_bytes() for name in ('report.html', 'final-verification.json', 'analysis-report.json', 'analysis_report/report.html')}
    calls = []
    def source_changed(selected):
        calls.append(selected)
        if len(calls) == 5:
            assert (run / 'analysis_report/report.html').read_text() == 'Restored synthetic diagnostics'
            raise ValueError('Bound production checkout moved or is dirty; retain published reports')
        return source, {'package': str(source)}
    monkeypatch.setattr(daily, 'verify_checkout', source_changed)
    with pytest.raises(ValueError, match='moved or is dirty'):
        daily.install_report(run, presentation_source=presentation)
    assert len(calls) == 5
    assert native_snapshot(run) == before_native
    assert {name: (run / name).read_bytes() for name in protected} == protected


def test_report_cli_loads_explicit_presentation_binding(tmp_path, monkeypatch):
    from pendulum_analysis.review import daily_publication

    binding = dict(path='/synthetic/current-presentation', commit='c' * 40)
    path = tmp_path / 'presentation-source.json'
    write(path, binding)
    calls = []
    monkeypatch.setattr(daily_publication, 'install_daily_reports', lambda run, **kwargs: calls.append((run, kwargs)))
    daily.main([str(tmp_path / 'run'), 'report', '--presentation-source', str(path)])
    assert calls == [(tmp_path / 'run', {'presentation_source': binding, 'build_identity': 'assume'})]
    daily.main([str(tmp_path / 'run'), 'report', '--assert-same-build'])
    assert calls[-1] == (tmp_path / 'run', {'presentation_source': None, 'build_identity': 'assert'})
    with pytest.raises(SystemExit):
        daily.main([str(tmp_path / 'run'), 'seal', '--presentation-source', str(path)])


def test_detailed_report_is_explicit(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(daily, 'install_report', lambda run, **kwargs: calls.append((run, kwargs)))
    daily.main([str(tmp_path / 'run'), 'report', '--detailed'])
    assert calls == [(tmp_path / 'run', {'presentation_source': None})]
