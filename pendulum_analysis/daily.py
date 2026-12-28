"""Guarded daily panel execution and conservative reuse of completed receivers.

Capture selection and pooled reporting stay with the audited caller. This module
never retrieves data, changes a receiver, or joins independent capture inputs.
"""
from dataclasses import asdict
from datetime import datetime, timezone
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

from .operator_context import load_operator_context
from .pps.core import PpsConfig, discover, read_status
from .report_reuse import _request
from .suite.common import Settings

ORCHESTRATION = {'daily.py', 'report_reuse.py'}
# Acquisition diagnostics are built from the sealed native PPS and swing products.
REPORT_ONLY = {
    'pendulum_analysis/diagnostic_contention.py',
    'pendulum_analysis/diagnostic_evidence.py',
    'pendulum_analysis/diagnostic_ir_pps_history.py',
    'pendulum_analysis/diagnostic_ir_pps_phase.py',
    'pendulum_analysis/diagnostic_plots.py',
    'pendulum_analysis/diagnostic_presentation.py',
}
SOURCE_SUFFIXES = {'.py', '.yaml', '.js', '.css', '.html', '.svg'}


def _json(path):
    return json.loads(Path(path).read_text())


def _write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def _native_implementation_file(name):
    path = Path(name)
    if not name.startswith('pendulum_analysis/') or path.suffix not in SOURCE_SUFFIXES:
        return False
    relative = path.relative_to('pendulum_analysis')
    return ('__pycache__' not in relative.parts and relative.parts[0] != 'review'
            and relative.as_posix() not in ORCHESTRATION and name not in REPORT_ONLY)


def implementation(source=None, archive=None):
    """Fingerprint package code used to produce native PPS and swing results.

    A Git revision alone is deliberately not an invalidator. Documentation-only
    commits can reuse byte-identical analysis. Changing the reuse protocol must
    change report_reuse's schema, not this exclusion list.
    """
    if archive is not None:
        with zipfile.ZipFile(archive) as zipped:
            return {name: hashlib.sha256(zipped.read(name)).hexdigest()
                    for name in sorted(zipped.namelist()) if _native_implementation_file(name)}
    source = Path(source)
    return {p.relative_to(source).as_posix(): _sha(p)
            for p in sorted((source / 'pendulum_analysis').rglob('*'))
            if p.is_file() and _native_implementation_file(p.relative_to(source).as_posix())}


def _same_native_request(recorded, current):
    if recorded == current:
        return True
    # Verify both original keys, then compare without the old chart-only dependencies.
    left, right = _request(recorded), _request(current)
    for request in (left, right):
        request.pop('key')
        for name in REPORT_ONLY:
            request['implementation'].pop(name, None)
    return left == right


def runtime():
    return dict(python=platform.python_version(), python_implementation=platform.python_implementation(),
                system=platform.system(), machine=platform.machine(),
                **{name: importlib.metadata.version(name)
                   for name in ('numpy', 'pandas', 'scipy', 'matplotlib', 'Pillow')})


def verify_checkout(binding):
    source = Path(binding['path']).resolve(strict=True)
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    dirty = subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'],
                                    cwd=source, text=True)
    if head != binding['commit'] or dirty:
        raise ValueError('Bound production checkout moved or is dirty; retain published reports')
    import pendulum_analysis
    from .suite import impulse_alignment
    from . import operator_context, report_reuse, combined
    probe = {name: module.__file__ for name, module in (
        ('package', pendulum_analysis), ('impulse_alignment', impulse_alignment),
        ('operator_context', operator_context), ('report_reuse', report_reuse), ('combined', combined))}
    if not all(Path(path).resolve().is_relative_to(source) for path in probe.values()):
        raise ValueError('Analysis imports do not come from the bound production checkout')
    return source, probe


def _presentation_checkout(binding):
    """An explicit presentation refresh must use reviewed, merged clean code."""
    source, probe = verify_checkout(binding)
    try:
        subprocess.check_output(['git', 'merge-base', '--is-ancestor', binding['commit'], 'origin/main'],
                                cwd=source, text=True, stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as error:
        raise ValueError('Presentation checkout is not reachable from origin/main; retain published reports') from error
    return source, probe


def resolved_settings(package, input_dir):
    if package == 'pps':
        _, metadata = read_status(discover(input_dir).get('sts'))
        hz = metadata.get('nhz', metadata.get('f_cpu', '16000000'))
        cfg = PpsConfig() if hz == 'multiple values' else PpsConfig(nominal_hz=float(hz))
    else:
        cfg = Settings(profile='synchronome', impulse_alignment=True,
                       motion_distributions=True, motion_split_hours=24)
    return dict(config=asdict(cfg), export_intervals=True, collection_mode='separate', detail_reports=True)


def panel_identity(run, panel):
    contracts = {}
    for number in panel['segments']:
        manifest = Path(run) / 'sources' / panel['session'] / f'segment-{number:06d}' / 'manifest.json'
        contracts[str(number)] = _json(manifest)['contract']
    return {**{key: panel[key] for key in ('session', 'segments', 'counts', 'coverage')},
            'contracts': contracts}


def active_session(run):
    """Every group of the current session is ineligible, irrespective of IDs."""
    path = _json(Path(run) / 'download-audit.json').get('active_path')
    if not isinstance(path, str) or len(Path(path).parts) != 2:
        return None
    return Path(path).parts[0]


def _input_dir(run, panel, package):
    return Path(run) / 'parts' / panel['id'] / ('window' if package == 'pps' else 'swing_input')


def request_for_panel(run, panel, package, *, source=None, archive=None, versions=None):
    from .report_reuse import build_request
    folder = _input_dir(run, panel, package)
    return build_request(package, folder, settings=resolved_settings(package, folder),
        operator_context=load_operator_context(Path(run) / 'operator-context.json'),
        implementation=implementation(source, archive), runtime=versions or runtime(),
        identity=panel_identity(run, panel))


def _legacy_candidate(previous, panel, package, temporary, versions):
    """Explicit one-time seed from fully verified published evidence, never in place.

    Unrecorded legacy dependency versions are a *validation* snapshot, not a
    claim about the historical environment. Recorded versions must match.
    """
    from .report_reuse import seal_report
    verified = _json(previous / 'final-verification.json')
    old_binding = _json(previous / 'production-checkout.json')
    if not verified.get('complete') or verified.get('production_source') != old_binding:
        raise ValueError('Legacy report is not a verified published baseline')
    folder = previous / (package + '_analysis') / panel['id']
    summary = _json(folder / 'summary.json')
    if not summary.get('complete'):
        raise ValueError('Legacy native report is incomplete')
    for name, version in summary['provenance'].items():
        if name in {'python', 'numpy', 'pandas', 'scipy', 'matplotlib', 'Pillow'} and version != versions[name]:
            raise ValueError('Recorded legacy runtime differs: ' + name)
    expected = resolved_settings(package, _input_dir(previous, panel, package))['config']
    if summary.get('config' if package == 'pps' else 'settings') != expected:
        raise ValueError('Legacy report settings differ')
    protected = _json(previous / 'earthquake-verification.json')['clock_product_hashes']
    native_prefix = folder.relative_to(previous).as_posix() + '/'
    hashes = {name: digest for name, digest in protected.items() if name.startswith(native_prefix)}
    if not hashes or native_prefix + 'summary.json' not in hashes:
        raise ValueError('Legacy native product verification is absent')
    for name, digest in hashes.items():
        if _sha(previous / name) != digest:
            raise ValueError('Legacy verified product changed: ' + name)
    for item in summary['provenance']['inputs'].values():
        if _sha(item['path']) != item['sha256']:
            raise ValueError('Legacy input changed')
    archived = implementation(archive=previous / 'analysis-source.zip')
    origin = summary.get('analysis_origin', summary.get('production_source', old_binding))
    for revision in {old_binding['commit'], origin['commit']}:
        names = subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', revision,
                                         '--', 'pendulum_analysis'], cwd=old_binding['path'], text=True).splitlines()
        names = {name for name in names if _native_implementation_file(name)}
        if names != set(archived):
            raise ValueError('Legacy source archive does not cover its committed implementation')
        for name, digest in archived.items():
            code = subprocess.check_output(['git', 'show', revision + ':' + name], cwd=old_binding['path'])
            if hashlib.sha256(code).hexdigest() != digest:
                raise ValueError('Legacy source archive differs from committed origin: ' + name)
    recorded = summary['provenance']
    code_maps = [recorded.get('implementation', {})]
    code_maps += [{('pps/' + name if name != 'environment_presentation.py' else name): digest
                   for name, digest in recorded.get('analysis_source_sha256', {}).items()},
                  recorded.get('presentation_source_sha256', {})]
    for mapping in code_maps:
        for name, digest in mapping.items():
            if archived.get('pendulum_analysis/' + name) != digest:
                raise ValueError('Native implementation differs from legacy archive: ' + name)
    request = request_for_panel(previous, panel, package,
                                archive=previous / 'analysis-source.zip', versions=versions)
    candidate = Path(temporary) / 'candidate'
    shutil.copytree(folder, candidate, symlinks=True)
    seal_report(candidate, request, origin=origin, bootstrap=dict(
        scope='Explicit seed from verified published native products and committed source archive; '
              'full output inventory sealed at validation, not independently rederived.',
        original_report_root=str(folder),
        prior_verification_sha256=_sha(previous / 'final-verification.json'),
        prior_archive_sha256=_sha(previous / 'analysis-source.zip'),
        native_recorded_runtime={k: v for k, v in summary['provenance'].items() if k in {'python', 'numpy', 'pandas', 'scipy', 'matplotlib', 'Pillow'}},
        validation_runtime=versions))
    return candidate


def _executions(run, binding, *, request_source=None):
    selection = _json(run / 'selection-audit.json')
    result = []
    for package in ('pps', 'swing'):
        execution = _json(run / (package + '-production-execution.json'))
        if execution['production_source'] != binding or not execution['source_clean_before_and_after']:
            raise ValueError('Execution does not belong to the bound clean source')
        panels = selection.get('pps_panels', selection['panels']) if package == 'pps' else selection['panels']
        lookup = {p['id']: p for p in panels}
        records = execution['executions']
        if len(records) != len(lookup) or {r['panel'] for r in records} != set(lookup):
            raise ValueError('Execution records do not exactly cover selected panels')
        for record in records:
            panel = lookup[record['panel']]
            request = request_for_panel(run, panel, package, source=request_source if request_source is not None else binding['path'])
            if not _same_native_request(record['request'], request):
                raise ValueError('Analysis dependencies changed after execution')
            if record['action'] not in {'computed', 'reused'}:
                raise ValueError('Invalid execution action')
            if (active_session(run) is None or panel['session'] == active_session(run)) and record['action'] != 'computed':
                raise ValueError('Active or unknown receiver was incorrectly reused')
            result.append((package, record, record['request']))
    return result


def _native_identity(summary, request, origin, binding):
    if (summary.get('complete') is not True or summary.get('analysis_origin') != origin
            or summary.get('production_source') != origin or summary.get('validation_source') != binding):
        raise ValueError('Native computation origin or current validation changed')
    field = 'config' if request['package'] == 'pps' else 'settings'
    if summary.get(field) != request['settings']['config']:
        raise ValueError('Native report settings differ from requested settings')
    if summary.get('operator_context') != request['operator_context']:
        raise ValueError('Native operator annotations differ from requested context')


def run_package(run, package, *, bootstrap_previous=False):
    from .report_reuse import try_reuse
    run = Path(run).resolve()
    binding = _json(run / 'production-checkout.json')
    source, probe = verify_checkout(binding)
    audit = _json(run / 'selection-audit.json')
    context = _json(run / 'run-context.json')
    previous = Path(context['previous_target']).resolve()
    if previous == run:
        raise ValueError('Previous run must be independent of the destination')
    previous_audit = _json(previous / 'selection-audit.json') if previous.is_dir() else {}
    panels = audit.get('pps_panels', audit['panels']) if package == 'pps' else audit['panels']
    old_panels = previous_audit.get('pps_panels', previous_audit.get('panels', [])) if package == 'pps' else previous_audit.get('panels', [])
    active = active_session(run)
    versions = runtime()
    env = os.environ.copy()
    env['PYTHONPATH'] = str(source) + os.pathsep + str(source / 'Raspberry.Pi')
    executions = []
    for panel in panels:
        verify_checkout(binding)
        name = panel['id']
        request = request_for_panel(run, panel, package, source=source, versions=versions)
        target = run / (package + '_analysis') / name
        if target.exists():
            raise ValueError('Daily output already exists; use a fresh run directory')
        frozen = active is not None and panel['session'] != active
        old = next((p for p in old_panels if p['session'] == panel['session']
                    and p['segments'] == panel['segments']), None)
        outcome = dict(hit=False, reason='active_session' if not frozen else 'no_previous_panel')
        if frozen and old is not None:
            old_report = previous / (package + '_analysis') / old['id']
            candidate = old_report
            try:
                with tempfile.TemporaryDirectory(prefix='.reuse-bootstrap-', dir=run) as temporary:
                    if bootstrap_previous and not (old_report / 'report-reuse.json').exists():
                        candidate = _legacy_candidate(previous, old, package, temporary, versions)
                    outcome = try_reuse(candidate, target, request, input_dir=_input_dir(run, panel, package),
                                        validation_source=binding, frozen=True, requests_match=_same_native_request)
            except (ValueError, OSError, KeyError) as error:
                outcome = dict(hit=False, reason='candidate_rejected', detail=str(error))
        action = 'reused' if outcome['hit'] else 'computed'
        command = None
        if not outcome['hit']:
            print('Computing', package, name, outcome['reason'], flush=True)
            module = 'pendulum_analysis.pps.historical_main' if package == 'pps' else 'pendulum_analysis.suite'
            command = [sys.executable, '-u', '-m', module, str(_input_dir(run, panel, package)),
                       '--out', str(target), '--export-intervals', '--collection-mode', 'separate',
                       '--operator-context', str(run / 'operator-context.json')]
            if package == 'swing':
                command += ['--profile', 'synchronome', '--impulse-alignment',
                            '--motion-distributions', '--motion-split-hours', '24']
            subprocess.run(command, check=True, cwd=source, env=env)
            summary_path = target / 'summary.json'
            summary = _json(summary_path)
            summary['analysis_origin'] = binding
            summary['production_source'] = binding
            summary['validation_source'] = binding
            _write(summary_path, summary)
        else:
            print('Reused', package, name, flush=True)
        summary = _json(target / 'summary.json')
        executions.append(dict(panel=name, session=panel['session'], frozen=frozen,
            action=action, reuse=outcome, request=request, command=command, cwd=str(source),
            production_commit=binding['commit'], analysis_origin=summary.get('analysis_origin', binding)))
    verify_checkout(binding)
    result = dict(production_source=binding, module_probe=probe, source_clean_before_and_after=True,
                  active_session=active, executions=executions)
    _write(run / (package + '-production-execution.json'), result)
    return result


def seal_run(run):
    """Call after native verification/annotations and before final publication checks."""
    from .report_reuse import seal_report
    run = Path(run).resolve()
    binding = _json(run / 'production-checkout.json')
    source, _ = verify_checkout(binding)
    records = []
    for package, item, request in _executions(run, binding):
        folder = run / (package + '_analysis') / item['panel']
        summary = _json(folder / 'summary.json')
        expected_origin = item['analysis_origin']
        _native_identity(summary, request, expected_origin, binding)
        seal_report(folder, request, origin=expected_origin)
        records.append(dict(package=package, panel=item['panel'], action=item['action'],
                            analysis_origin=expected_origin, validation_source=binding,
                            seal_sha256=_sha(folder / 'report-reuse.json')))
    result = dict(schema='pendulum-daily-reuse.v1', sealed_utc=datetime.now(timezone.utc).isoformat(),
                  production_source=binding, reports=records, pooled_reports_always_rebuilt=True)
    _write(run / 'analysis-reuse.json', result)
    # This runs after supplementary audits and any historical annotations. The
    # maintained final presentation keeps their detail below the PPS results.
    pooled_summary = run / 'pps_analysis/summary.json'
    if pooled_summary.is_file():
        from .pps_presentation import refresh
        refresh(pooled_summary.parent, context_run=run, presentation_source=binding)
    return result


def validate_run(run, *, presentation_source=None):
    from .report_reuse import verify_report
    run = Path(run).resolve()
    binding = _json(run / 'production-checkout.json')
    source, _ = (_presentation_checkout(presentation_source) if presentation_source is not None
                 else verify_checkout(binding))
    audit = _json(run / 'analysis-reuse.json')
    # Native origins and validation bindings remain frozen. Only the dependency
    # request is rebuilt from the explicitly selected current presentation code;
    # the native request comparison still rejects code, runtime, settings or input changes.
    expected = {(package, record['panel']): (record, request)
                for package, record, request in _executions(run, binding, request_source=source)}
    actual = audit['reports']
    if (audit['production_source'] != binding or len(actual) != len(expected)
            or {(r['package'], r['panel']) for r in actual} != set(expected)):
        raise ValueError('Sealed report audit does not exactly cover current executions')
    for item in audit['reports']:
        folder = run / (item['package'] + '_analysis') / item['panel']
        if _sha(folder / 'report-reuse.json') != item['seal_sha256']:
            raise ValueError('Report reuse seal changed')
        manifest = verify_report(folder)
        record, request = expected[(item['package'], item['panel'])]
        if (manifest['request'] != request or manifest['origin'] != record['analysis_origin']
                or item['analysis_origin'] != record['analysis_origin']
                or item['action'] != record['action'] or item['validation_source'] != binding):
            raise ValueError('Sealed request/origin does not match execution and validation')
        _native_identity(_json(folder / 'summary.json'), request, record['analysis_origin'], binding)
    return audit


def install_report(run, *, presentation_source=None):
    """Promote a verified presentation without relabelling sealed native origins.

    A new presentation revision is opt-in and must be merged on origin/main.
    All original native requests, seals, runtime and settings must still match.
    """
    from .review.entry import main as build, write_command_launcher
    from .review.verify_review import verify
    run = Path(run).resolve()
    binding = _json(run / 'production-checkout.json')
    active_binding = presentation_source if presentation_source is not None else binding
    check_source = _presentation_checkout if presentation_source is not None else verify_checkout
    check_source(active_binding)
    final_path = run / 'final-verification.json'
    final = _json(final_path)
    if not final.get('complete') or final.get('production_source') != binding:
        raise ValueError('Complete native daily verification is required before the pooled report')
    if presentation_source is None:
        validate_run(run)
    else:
        validate_run(run, presentation_source=presentation_source)
    out = run / 'analysis_report'
    # A refresh is built separately so an existing redirect keeps opening the
    # previous verified presentation until the replacement passes its checks.
    with tempfile.TemporaryDirectory(prefix='.presentation-', dir=run.parent) as temporary:
        temporary = Path(temporary)
        candidate = temporary / 'report' if presentation_source is not None else out
        arguments = [str(run)]
        if presentation_source is not None:
            arguments += ['--out', str(candidate)]
        build(arguments)
        launcher = candidate / 'Open report.command'
        if presentation_source is not None and launcher.is_file():
            write_command_launcher(launcher, 'pendulum_analysis.review.entry', [
                str(run), '--out', str(out), '--timing-reference', 'midpoint', '--serve', '--open-browser'])
        checked = verify(candidate, run)
        if presentation_source is not None:
            validate_run(run, presentation_source=presentation_source)
        check_source(active_binding)
        backup = temporary / 'previous'
        protected = [run / name for name in ('report.html', 'recording-audit.html', 'analysis-report.json', 'final-verification.json')]
        previous = {path: path.read_bytes() if path.is_file() else None for path in protected}
        promoted = False
        try:
            if presentation_source is not None:
                if out.exists():
                    os.replace(out, backup)
                try:
                    os.replace(candidate, out)
                except OSError:
                    if backup.exists():
                        os.replace(backup, out)
                    raise
                promoted = True
            page = run / 'report.html'
            if page.is_file() and 'analysis_report/report.html' not in page.read_text():
                shutil.copyfile(page, run / 'recording-audit.html')
            html = ('<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<title>Pooled clock analysis</title><meta http-equiv="refresh" '
                    'content="0;url=analysis_report/report.html">'
                    '<p><a href="analysis_report/report.html">Open the pooled clock report</a></p>'
                    '<p>Use “Open report.command” in analysis_report for custom dates and recording selections.</p></html>')
            with tempfile.NamedTemporaryFile(mode='w', dir=run, prefix='.report-', delete=False) as staged_file:
                staged_file.write(html)
                staged = Path(staged_file.name)
            os.replace(staged, page)
            report = dict(schema='pendulum-default-report.v1', complete=True, timing_reference='midpoint',
                          historical_comparison_default=False, report='analysis_report/report.html',
                          calculator='analysis_report/Open report.command', production_source=binding,
                          presentation_source=active_binding, validation=checked,
                          build_sha256=_sha(out / 'build.json'), report_sha256=_sha(page))
            _write(run / 'analysis-report.json', report)
            final['report_sha256'] = report['report_sha256']
            final['default_analysis_report'] = report
            _write(final_path, final)
            check_source(active_binding)
        except BaseException:
            if presentation_source is not None:
                if promoted:
                    shutil.rmtree(out)
                    if backup.exists():
                        os.replace(backup, out)
                for path, contents in previous.items():
                    if contents is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(contents)
            raise
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('action', choices=('pps', 'swing', 'seal', 'verify', 'report'))
    parser.add_argument('--bootstrap-previous', action='store_true',
                        help='Explicit one-time seed of verified pre-manifest published reports')
    parser.add_argument('--presentation-source', type=Path,
                        help='Explicit JSON binding for a merged presentation-only refresh; report action only')
    parser.add_argument('--detailed', action='store_true',
                        help='Build the full-history Swing Analysis on explicit request; report action only')
    parser.add_argument('--assert-same-build', action='store_true',
                        help='Fail if recorded Nano build identities disagree in the daily acquisition window')
    args = parser.parse_args(argv)
    if args.presentation_source is not None and args.action != 'report':
        parser.error('--presentation-source is supported only for the report action')
    if args.detailed and args.action != 'report':
        parser.error('--detailed is supported only for the report action')
    if args.assert_same_build and (args.action != 'report' or args.detailed):
        parser.error('--assert-same-build applies to the daily acquisition report')
    if args.action in {'pps', 'swing'}:
        run_package(args.run, args.action, bootstrap_previous=args.bootstrap_previous)
    elif args.action == 'seal':
        seal_run(args.run)
    elif args.action == 'report':
        from .review.daily_publication import install_daily_reports
        binding = _json(args.presentation_source) if args.presentation_source is not None else None
        if args.detailed:
            install_report(args.run, presentation_source=binding)
        else:
            install_daily_reports(args.run, presentation_source=binding,
                                  build_identity='assert' if args.assert_same_build else 'assume')
    else:
        validate_run(args.run)


if __name__ == '__main__':
    main()
