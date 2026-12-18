"""Immutable input evidence, repeatable analysis and private report outputs."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

from .core import analyze_capture
from .features import analyze_features
from .metrology import analyze_metrology
from .report import write_report
from .utc import analyze_utc_receipts
from .stability import analyze_stability
from .disruptions import analyze_disruptions

INPUT_FILES = ('PCPS.CSV', 'PCSW.CSV', 'STS.CSV', 'CFG.CSV', 'HDR.CSV', 'manifest.json', 'wire_raw.log')


def _recording(path):
    path = Path(path).resolve()
    if path.is_file():
        path = path.parent
    for candidate in (path, path/'snapshot'):
        if (candidate/'PCPS.CSV').is_file() and (candidate/'PCSW.CSV').is_file():
            return candidate
    raise ValueError('Input must contain PCPS.CSV and PCSW.CSV, directly or under snapshot/')


def _plain(value):
    if isinstance(value, dict):
        return {str(k): _plain(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    if isinstance(value, (Path, datetime, pd.Timestamp)):
        return str(value)
    return value


def _json(path, value):
    path.write_text(json.dumps(_plain(value), indent=2, allow_nan=False)+'\n', encoding='utf-8')


def _freeze(source, destination):
    """Copy separately sized byte prefixes, never open or control serial."""
    destination.mkdir(parents=True)
    inventory = {}
    for name in INPUT_FILES:
        path = source/name
        if not path.is_file():
            continue
        with path.open('rb') as stream:
            size = path.stat().st_size
            data = stream.read(size)
        if len(data) != size:
            raise ValueError(f'{name} shrank while copying; retry with a stable capture prefix')
        (destination/name).write_bytes(data)
        inventory[name] = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    _json(destination/'snapshot.json', dict(copied_utc=datetime.now(timezone.utc).isoformat(),
        source=str(source), method='Individually frozen byte prefixes; input and serial connection untouched', files=inventory))
    return inventory


def _prefixes(current, previous):
    checked = []
    for name in ('PCPS.CSV', 'PCSW.CSV', 'CFG.CSV', 'HDR.CSV'):
        if not (previous/name).is_file():
            continue
        before = (previous/name).read_bytes()
        if not (current/name).is_file():
            raise ValueError(f'Baseline {name} is absent from current input')
        with (current/name).open('rb') as stream:
            same = stream.read(len(before)) == before
        if not same:
            raise ValueError(f'Baseline {name} is not an unchanged prefix of the current recording; do not join unrelated captures by sequence')
        checked.append(name)
    return checked


def _metrology(core, warmup, window, gates, windows, after_seq=None):
    return analyze_metrology(core['pps'], core['pairs'], nominal_hz=core['summary']['nominal_hz'],
        window_seconds=window, warmup_seconds=warmup, gates=gates,
        comparison_windows=windows, after_seq=after_seq)


def _utc_context(path):
    """Read explicit operator evidence without inferring a clock service."""
    if path is None:
        return {}, None
    raw = Path(path).read_bytes()
    context = json.loads(raw)
    if not isinstance(context, dict) or set(context) - {'clock_boundaries', 'receipt_context', 'analysis_start_utc'}:
        raise ValueError('UTC context must be an object with analysis_start_utc, clock_boundaries and/or receipt_context')
    if 'analysis_start_utc' in context:
        if not isinstance(context['analysis_start_utc'], str):
            raise ValueError('UTC analysis_start_utc must be a timezone-aware timestamp string')
        stamp = pd.Timestamp(context['analysis_start_utc'])
        if pd.isna(stamp) or stamp.tzinfo is None:
            raise ValueError('UTC analysis_start_utc must include a valid timezone-aware timestamp')
    boundaries = context.get('clock_boundaries', [])
    if not isinstance(boundaries, list):
        raise ValueError('UTC clock_boundaries must be a list')
    for boundary in boundaries:
        if not isinstance(boundary, dict) or set(boundary) != {'utc', 'label'}:
            raise ValueError('Each UTC clock boundary requires utc and label')
        if not isinstance(boundary['utc'], str) or not isinstance(boundary['label'], str) or not boundary['label'].strip():
            raise ValueError('UTC clock boundary utc and label must be nonempty strings')
        stamp = pd.Timestamp(boundary['utc'])
        if pd.isna(stamp) or stamp.tzinfo is None:
            raise ValueError('UTC clock boundary must include a valid timezone-aware timestamp')
    if not isinstance(context.get('receipt_context', {}), dict):
        raise ValueError('UTC receipt_context must be an object of declared logger evidence')
    return context, raw


def _utc(core, context, after_seq=None):
    return analyze_utc_receipts(core['source']/'PCPS.CSV', after_seq=after_seq,
        clock_boundaries=context.get('clock_boundaries', ()),
        analysis_start_utc=context.get('analysis_start_utc'),
        byte_limit=core['summary']['inputs']['PCPS.CSV']['manifest_committed_bytes'])


def run_analysis(source, output, *, baseline=None, nominal_hz=None, rising_indices=(1,3),
                 warmup_seconds=90., pps_window_seconds=61.,
                 gates=(1,2,10,60,100,300,600,1000,3600), comparison_windows=(),
                 operator_notes=None, raw_scatter=False, utc_context=None):
    """Create a self-contained private report without changing acquisition.

    Baselines must retain their capture bytes. Their metrics are replayed with
    the same current settings; original earlier report files are not modified.
    """
    source = _recording(source)
    output = Path(output).resolve()
    if output == source or output in source.parents or source in output.parents:
        raise ValueError('Output must be separate from, and outside, the source recording tree')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output is not empty; choose a new report directory')
    if not np.isfinite(warmup_seconds) or warmup_seconds < 0:
        raise ValueError('warmup_seconds must be finite and nonnegative')
    previous = _recording(baseline) if baseline is not None else None
    # A verified baseline carries the operator's selection into later updates.
    # An explicit context file always takes precedence, including an empty one.
    if utc_context is None and previous is not None and previous.name == 'snapshot':
        inherited = previous.parent/'utc-context.json'
        if inherited.is_file():
            utc_context = inherited
    context, context_bytes = _utc_context(utc_context)
    output.mkdir(parents=True, exist_ok=True)
    inventory = _freeze(source, output/'snapshot')
    core_options = dict(nominal_hz=nominal_hz, rising_indices=rising_indices,
                        warmup_seconds=warmup_seconds, gates=gates)
    core = analyze_capture(output/'snapshot', **core_options)
    metrology = _metrology(core, warmup_seconds, pps_window_seconds, gates, comparison_windows)
    features = analyze_features(core['tables'].get('gnss_gates', pd.DataFrame()), core['summary']['nominal_hz'])
    summary = dict(schema='pendulum-dual-pps-analysis.v1', core=core['summary'], metrology=metrology['summary'],
                   features=features['summary'], baseline=None)
    tables = {**{'core_'+k:v for k,v in core['tables'].items()},
              **{'metrology_'+k:v for k,v in metrology['tables'].items()},
              **{'feature_'+k:v for k,v in features['tables'].items()}}
    cutoff = None
    if previous is not None:
        _freeze(previous, output/'baseline'/'snapshot')
        checked = _prefixes(output/'snapshot', output/'baseline'/'snapshot')
        prior_core = analyze_capture(output/'baseline'/'snapshot', **core_options)
        if prior_core['summary']['nominal_hz'] != core['summary']['nominal_hz']:
            raise ValueError('Baseline nominal clock differs from current recording')
        prior_metrology = _metrology(prior_core, warmup_seconds, pps_window_seconds, gates, comparison_windows)
        cutoff = int(prior_core['summary']['coverage']['last_seq'])
        new_core = analyze_capture(output/'snapshot', after_seq=cutoff, **core_options)
        new_metrology = _metrology(core, warmup_seconds, pps_window_seconds, gates, comparison_windows, cutoff)
        summary['baseline'] = dict(cutoff_seq=cutoff, prefix_verified=True, prefix_files=checked,
            method='Earlier frozen input replayed with identical current settings; novel interval ends follow the baseline cutoff',
            previous=dict(core=prior_core['summary'], metrology=prior_metrology['summary']),
            new=dict(core=new_core['summary'], metrology=new_metrology['summary']))
        for prefix,result in [('baseline_core',prior_core),('baseline_metrology',prior_metrology),('new_core',new_core),('new_metrology',new_metrology)]:
            tables.update({prefix+'_'+k:v for k,v in result['tables'].items()})
        summary['baseline']['previous']['utc_receipts'] = _utc(prior_core, context)['summary']
    utc = _utc(core, context, cutoff)
    summary['utc_receipts'] = utc['summary']
    tables.update({'utc_'+k:v for k,v in utc['tables'].items()})
    stability = analyze_stability(core['tables']['pps_intervals'], core['tables']['gnss_gates'],
                                  features['summary'], core['summary']['nominal_hz'], after_seq=cutoff)
    summary['stability'] = stability['summary']
    tables.update({'stability_'+k:v for k,v in stability['tables'].items()})
    disruptions = analyze_disruptions(core, after_seq=cutoff)
    summary['disruptions'] = disruptions['summary']
    tables.update({'disruption_'+k:v for k,v in disruptions['tables'].items()})
    if summary['baseline'] is not None:
        summary['baseline']['new']['utc_receipts'] = utc['summary']['new']
        summary['baseline']['new']['disruptions'] = disruptions['summary']['new']
        _json(output/'baseline-summary.json', summary['baseline'])
    provenance = dict(created_utc=datetime.now(timezone.utc).isoformat(), source=str(source), input_inventory=inventory,
        frozen_inputs='snapshot', raw_scatter=True, raw_scatter_compatibility_flag=bool(raw_scatter),
        visualisation=dict(raw_frequency_points='Every qualified finite one-second interval',
            raw_frequency_default=True, distribution='Exact counts and shares; no display jitter or downsampling',
            units='Raw capture counts; derived equivalent cycles with nominal-frequency nanosecond scales'),
        settings=dict(nominal_hz=core['summary']['nominal_hz'],
            rising_indices=list(rising_indices), warmup_seconds=warmup_seconds, pps_window_seconds=pps_window_seconds,
            gates=list(gates), comparison_windows=list(comparison_windows)),
        acquisition_action='Read files only; no serial, receiver, firmware, service or clock changes')
    if context_bytes is not None:
        (output/'utc-context.json').write_bytes(context_bytes)
        provenance['utc_context_sha256'] = hashlib.sha256(context_bytes).hexdigest()
        provenance['utc_clock_boundaries'] = context.get('clock_boundaries', [])
        provenance['utc_receipt_context'] = context.get('receipt_context', {})
        provenance['utc_analysis_start_utc'] = context.get('analysis_start_utc')
    provenance['implementation_sha256'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(__file__).parent.glob('*.py'))}
    if operator_notes is not None:
        notes = Path(operator_notes).read_bytes()
        (output/'operator-notes.txt').write_bytes(notes)
        provenance['operator_notes'] = notes.decode('utf-8')
        provenance['operator_notes_sha256'] = hashlib.sha256(notes).hexdigest()
    summary['provenance'] = provenance
    (output/'csv').mkdir()
    for name,table in tables.items():
        table.to_csv(output/'csv'/f'{name}.csv', index=False, float_format='%.15g')
    _json(output/'summary.json', summary)
    _json(output/'provenance.json', provenance)
    report = write_report(output, _plain(summary), tables)
    manifest = {str(p.relative_to(output)): dict(bytes=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                for p in sorted(output.rglob('*')) if p.is_file()}
    _json(output/'manifest.json', dict(schema='pendulum-dual-pps-package.v1', files=manifest))
    return dict(report=Path(report), summary=_plain(summary), tables=tables)
