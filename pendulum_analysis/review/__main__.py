"""Build the supported pooled report from verified daily analysis products."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile

from pendulum_analysis.profile import load_profile
from .inputs import load_run, read_json, sha256
from .observations import build_observations
from .quality import build_quality
from .sections import initial_html
from .selection import SelectionContext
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
        return value.replace('/base/', '')
    if isinstance(value, list):
        return [_local_links(v) for v in value]
    if isinstance(value, dict):
        return {k: _local_links(v) for k, v in value.items()}
    return value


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
    for part in observations['parts']:
        rows = part.pop('overview')
        fields = list(dict.fromkeys(k for row in rows for k in row))
        part['overviewFields'] = fields
        part['overviewRows'] = [[row.get(k) for k in fields] for row in rows]
    write_js(stage / 'assets/scopes.js', 'window.REVIEW=', shell)
    write_js(stage / 'assets/observations.js', 'window.REVIEW.observations=', observations)
    write_js(stage / 'assets/phase_history.js', 'window.REVIEW.observations.phase_history=', history)
    for name in ('style.css', 'report.js', 'explorer.js', 'explorer.css', 'variation.js', 'selection.js', 'selection.css'):
        shutil.copyfile(Path(__file__).with_name(name), stage / 'assets' / name)
    template = Path(__file__).with_name('report.html').read_text()
    template = template.replace('<div id="recording-selection"></div>',
        '<div id="recording-selection"></div><p class="calculator-note">'
        'To choose recordings or compare exit timing, open <strong>Open report.command</strong> '
        'in this report folder. Saved views and individual period records work here without the calculator.</p>')
    brief = ('<p>Rate and stability describe timekeeping. Individual periods, swing-duration patterns and '
             'motion show how that behaviour develops within the impulse cycle.</p>')
    opening = opening_swing_history(observations['parts'], colours, stage, 'all', history)
    (stage / 'report.html').write_text(initial_html(template, shell, 'all', brief, opening))
    manifest = dict(schema='pendulum-pooled-report.v1', complete=True, timing_reference=timing_reference,
        source=run.name, selected_start=audit['requested_start_utc'], selected_end=audit['requested_end_utc_exclusive'],
        swing_rows=audit['counts']['CSW'], selected_pps=audit['counts']['CPS'],
        reference=list(calculator.reference), comparison_available=calculator.reference_available,
        eligible=sum(int(p['frame'].calibrated_valid.sum()) for p in parts), datasets=list(labels)[1:],
        events=len(observations['events']), chunks=sum(len(p['chunks']) for p in observations['parts']),
        diagnostic_sections=shell['diagnostic_sections'],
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
