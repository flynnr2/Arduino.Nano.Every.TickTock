"""Build the supported pooled report from verified daily analysis products."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile

from pendulum_analysis.profile import load_profile
from .inputs import load_run, read_json, sha256
from .daily_history import build_daily_history, render_daily_history
from .observations import build_observations
from .quality import build_quality
from .sections import initial_html
from .selection import SelectionContext
from .server import rebase_html
from .time_windows import PRESETS, resolve_window
from .trends import opening_swing_history


def utc(value):
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Recording bounds must include a timezone')
    return stamp.timestamp()


def date(value):
    return datetime.fromtimestamp(float(value), timezone.utc).strftime('%d %b %Y %H:%M')


def write_js(path, assignment, value):
    path.write_text(assignment + json.dumps(value, allow_nan=False, separators=(',', ':')) + ';\n')


def report_fingerprint(run, timing_reference, reference):
    """Identify source evidence and installed calculation/presentation bytes."""
    package = Path(__file__).resolve().parents[1]
    code = {p.relative_to(package).as_posix(): sha256(p) for p in sorted(package.rglob('*'))
            if p.is_file() and p.suffix in {'.py', '.yaml', '.js', '.css', '.html', '.svg'}}
    sources = {run / name for name in ('selection-audit.json', 'operator-context.json', 'operating-regimes.json')}
    for family in ('pps_analysis', 'swing_analysis'):
        sources.update(p for p in (run / family).rglob('*') if p.is_file())
    sources.update((run / 'parts').glob('*/swing_input/PCSW_provenance.csv'))
    sources.update((run / 'parts').glob('*/window/PCPS_provenance.csv'))
    return dict(implementation=code, sources={p.relative_to(run).as_posix(): sha256(p) for p in sorted(sources)},
                timing_reference=timing_reference, historical_reference=reference)


def _local_links(value):
    if isinstance(value, str):
        return value.replace('"/base/', '"') if not value.startswith('/base/') else value.removeprefix('/base/')
    if isinstance(value, list):
        return [_local_links(v) for v in value]
    if isinstance(value, dict):
        return {k: _local_links(v) for k, v in value.items()}
    return value


def _previous_daily_history(run):
    """Read an optional cache from the previously verified daily publication."""
    try:
        previous = Path(read_json(run / 'run-context.json')['previous_target']).resolve()
        if previous == run:
            return None
        record = read_json(previous / 'analysis-report.json')
        root = previous / 'analysis_report'
        manifest_path = root / 'build.json'
        if record.get('complete') is not True or record.get('build_sha256') != sha256(manifest_path):
            return None
        manifest = read_json(manifest_path)
        name = 'assets/daily-history.json'
        history = root / name
        if (manifest.get('source') == previous.name and manifest.get('complete') is True
                and manifest.get('output_hashes', {}).get(name) == sha256(history)):
            return read_json(history)
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        # A missing or damaged previous cache makes this day's build cold.
        pass
    return None


def _compact_observations(observations):
    for part in observations['parts']:
        rows = part.pop('overview')
        fields = list(dict.fromkeys(k for row in rows for k in row))
        part['overviewFields'] = fields
        part['overviewRows'] = [[row.get(k) for k in fields] for row in rows]


def rebase_window(payload, prefix):
    """Prefix window-local paths while retaining references to base evidence."""
    for scope in payload['scopes'].values():
        for key, value in scope.items():
            if isinstance(value, str):
                scope[key] = rebase_html(value, prefix)
    for part in payload['observations']['parts']:
        for chunk in part['chunks']:
            if not chunk['url'].startswith('/'):
                chunk['url'] = prefix + chunk['url']
    for chunk in payload['observations'].get('event_chunks', []):
        chunk['url'] = prefix + chunk['url']


def _saved_windows(calculator, stage, timing_reference, base):
    ids = list(calculator.by_id)
    ranges, initial = {}, base
    for preset in (*PRESETS, 'since-rating', 'all'):
        try:
            window = resolve_window(calculator.audit, preset, events=calculator.context)
        except ValueError:
            if preset == 'since-rating':
                continue
            raise
        ranges[preset] = dict(window.as_dict(), url=None)
        if preset == 'all' or window.start <= utc(calculator.audit['requested_start_utc']):
            continue
        path = Path('ranges') / preset
        directory = stage / path
        directory.mkdir(parents=True)
        if any(p['frame'].receipt_utc.between(window.start, window.end, inclusive='left').any()
               for p in calculator.parts):
            payload = calculator.build(ids, directory, timing_reference=timing_reference,
                                       window=window, share_window_chunks=True)
        else:
            message = '<p>No pendulum observations fall within this time range.</p>'
            view = {key: '' for key in base['scopes']['all']}
            view.update(metrics=message, exceptions=[], span='No recorded coverage')
            payload = dict(title=base['title'], labels={'all': 'Selected time range'},
                           scopes={'all': view}, coverage='No recorded periods',
                           legend='', sessionColours=base['sessionColours'],
                           observations=dict(parts=[], groups=[], events=[], reference={},
                                             phase_history=dict(parts=[])),
                           selection=dict(time_window=window.as_dict()))
        rebase_window(payload, path.as_posix() + '/')
        payload = _local_links(payload)
        _compact_observations(payload['observations'])
        ranges[preset]['url'] = (path / 'payload.js').as_posix()
        (directory / 'payload.js').write_text(
            'window.REVIEW_RANGES=window.REVIEW_RANGES||{};\n'
            'window.REVIEW_RANGES[' + json.dumps(preset) + ']='
            + json.dumps(payload, allow_nan=False, separators=(',', ':')) + ';\n')
        if preset == '7d':
            initial = payload
    return ranges, initial


def make_report(run, stage, ref_bounds=None, timing_reference='midpoint'):
    print('Checking period exports, optical boundaries and receipt identities', flush=True)
    audit, pooled, parts = loaded = load_run(run, timing_reference)
    if not parts:
        raise ValueError('The pooled clock report requires at least one recording with optical period records')
    profile = load_profile(pooled['shared_settings']['profile'])
    context = read_json(run / 'operator-context.json')['events']
    end = utc(audit['requested_end_utc_exclusive'])
    regimes = [dict(r, start_utc=utc(r['start_utc']), end_utc=utc(r['end_utc']) if r.get('end_utc') else end)
               for r in read_json(run / 'operating-regimes.json')['regimes']]
    (stage / 'assets').mkdir()
    quality = build_quality(run, parts, stage)
    labels = {'all': 'Selected recordings · pooled'}
    for part in parts:
        frame = part['frame']
        labels[part['id']] = (f"Recording {int(part['id'].split('-')[-1])} · "
                              f"{date(frame.receipt_utc.min())[:6]} – {date(frame.receipt_utc.max())[:6]}")
    palette = ['#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd', '#8c564b', '#e377c2',
               '#7f7f7f', '#bcbd22', '#17becf']
    colours = {part['id']: palette[i % len(palette)] for i, part in enumerate(parts)}
    print('Writing individual period records and source evidence', flush=True)
    observations = build_observations(parts, stage, regimes, (0., 1.), profile.name)
    shared = dict(labels=labels, scopes=quality, sessionColours=colours, observations=observations)
    calculator = SelectionContext(run, stage, loaded=loaded, shared_manifest=shared, reference=ref_bounds)
    print('Building pooled and recording views with historical comparison off', flush=True)
    shell = _local_links(calculator.build([p['id'] for p in parts], stage, timing_reference=timing_reference))
    observations = shell.pop('observations')
    history = observations.pop('phase_history')
    _compact_observations(observations)
    print('Updating daily performance history and saved time ranges', flush=True)
    daily = build_daily_history(parts, profile, regimes, utc(audit['requested_start_utc']), end,
                                previous=_previous_daily_history(run))
    (stage / 'assets/daily-history.json').write_text(json.dumps(daily, allow_nan=False, indent=2) + '\n')
    ranges, initial = _saved_windows(calculator, stage, timing_reference, shell)
    shell.update(timeRanges=ranges, initial_range='7d', dailyHistory=daily)
    if any(d['eligible_rows'] for d in daily['days']):
        shell['dailyHistoryChart'] = 'assets/daily-history.png'
        render_daily_history(daily, context, stage / shell['dailyHistoryChart'])
    write_js(stage / 'assets/scopes.js', 'window.REVIEW=', shell)
    write_js(stage / 'assets/observations.js', 'window.REVIEW.observations=', observations)
    write_js(stage / 'assets/phase_history.js', 'window.REVIEW.observations.phase_history=', history)
    for name in ('style.css', 'report.js', 'explorer.js', 'explorer.css', 'variation.js', 'selection.js', 'selection.css'):
        shutil.copyfile(Path(__file__).with_name(name), stage / 'assets' / name)
    template = Path(__file__).with_name('report.html').read_text()
    template = template.replace('<div id="recording-selection"></div>',
        '<div id="recording-selection"></div><p class="calculator-note">'
        'For custom dates, recording selections or an exit timing comparison, '
        'open <strong>Open report.command</strong> in this report folder.</p>')
    if ranges['7d']['url']:
        template = template.replace('<script src="assets/report.js">',
                                    f'<script src="{ranges["7d"]["url"]}"></script><script src="assets/report.js">')
    brief = ('<p>Rate and stability describe timekeeping. Individual periods, swing-duration patterns and '
             'motion show how that behaviour develops within the impulse cycle.</p>')
    opening = (opening_swing_history(observations['parts'], colours, stage, 'all', history)
               if initial is shell else '')
    (stage / 'report.html').write_text(initial_html(template, initial, 'all', brief, opening))
    manifest = dict(schema='pendulum-pooled-report.v1', complete=True, timing_reference=timing_reference,
        source=run.name, selected_start=audit['requested_start_utc'], selected_end=audit['requested_end_utc_exclusive'],
        swing_rows=audit['counts']['CSW'], selected_pps=audit['counts']['CPS'],
        reference=list(calculator.reference), comparison_available=calculator.reference_available,
        eligible=sum(int(p['frame'].calibrated_valid.sum()) for p in parts), datasets=list(labels)[1:],
        events=len(observations['events']), chunks=sum(len(p['chunks']) for p in observations['parts']),
        diagnostic_sections=shell['diagnostic_sections'],
        initial_range='7d', time_ranges=ranges,
        alignment=[p['alignment'] for p in parts if p['alignment']],
        acquisition_hashes={p['id']: p['checked']['acquisition_intervals']['sha256'] for p in parts
                            if 'acquisition_intervals' in p['checked']},
        source_hashes={p['id']: p['checked']['intervals']['sha256'] for p in parts},
        code_hashes={p.name: sha256(p) for p in Path(__file__).parent.iterdir()
                     if p.suffix in {'.py', '.js', '.css', '.html'}})
    (stage / 'build.json').write_text(json.dumps(manifest, indent=2) + '\n')


def build_report(run, out, timing_reference='midpoint', reference=None):
    """Build atomically; reopen a complete current report without recalculating."""
    run, out = Path(run).resolve(), Path(out).resolve()
    if timing_reference not in {'midpoint', 'exit'}:
        raise ValueError('Timing reference must be midpoint or exit')
    if out == run or run.is_relative_to(out) or (out.is_relative_to(run) and out != run / 'analysis_report'):
        raise ValueError('Use RUN/analysis_report or a separate output directory')
    fingerprint = report_fingerprint(run, timing_reference, reference)
    manifest = out / 'build.json'
    if manifest.is_file():
        saved = read_json(manifest)
        if saved.get('schema') != 'pendulum-pooled-report.v1':
            raise ValueError('Output belongs to another report format; choose a separate directory')
        inventory = saved.get('output_hashes', {})
        if (saved.get('complete') and saved.get('fingerprint') == fingerprint and inventory
                and all((out / p).is_file() and sha256(out / p) == digest for p, digest in inventory.items())):
            return out
    elif out.exists():
        raise ValueError('Output already exists without a completed pooled report; choose another directory')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pooled-report-', dir=out.parent) as temporary:
        stage = Path(temporary) / 'report'
        stage.mkdir()
        make_report(run, stage, reference, timing_reference)
        saved = read_json(stage / 'build.json')
        saved['fingerprint'] = fingerprint
        saved['output_hashes'] = {p.relative_to(stage).as_posix(): sha256(p) for p in sorted(stage.rglob('*'))
                                 if p.is_file() and p.name != 'build.json'}
        (stage / 'build.json').write_text(json.dumps(saved, indent=2) + '\n')
        old = Path(temporary) / 'previous'
        if out.exists():
            os.replace(out, old)
        try:
            os.replace(stage, out)
        except OSError:
            if old.exists():
                os.replace(old, out)
            raise
    return out


def main(argv=None):
    from .entry import main as entry_main
    return entry_main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
