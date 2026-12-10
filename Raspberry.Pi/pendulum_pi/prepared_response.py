"""Versioned offline response artifacts and bounded read-only dashboard lookup.

Artifacts are derived views, never evidence or live causal estimator state.
Content hashes establish identity and accidental-corruption detection, not trust
in a sender. Import belongs behind the dashboard's administrative authorization.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

from pendulum_analysis.operator_context import load_station_reference, reference_epoch, valid_reference_epoch

from .common import atomic_json
from .config import Settings, load_settings
from .exports import secure_open

SCHEMA = 'pendulum.prepared-response.v1'
MODEL = 'historical_independent_cycle_15_frozen_phase_v1'
MAX_BYTES = 16 * 1024**2
MAX_RESULTS = 32
MAX_INDEX_BYTES = 64 * 1024
SHA = re.compile(r'[0-9a-f]{64}')


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def validate_range(start, end, session=None, max_points=1200):
    if (any(type(v) not in (int, float) or not math.isfinite(v) for v in (start, end))
            or not 0 <= start < end or end-start > 366*86400
            or type(max_points) is not int or not 32 <= max_points <= 2000):
        raise ValueError('Use a finite range up to 366 days and 32–2000 display bins')
    if session is not None and (not isinstance(session, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', session)):
        raise ValueError('Invalid history session')


def _read(path, maximum=MAX_BYTES):
    # No symlinks, devices, directories, oversized or partially received JSON.
    with secure_open(path.parent, path.name) as stream:
        import stat
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('Prepared response file exceeds its size limit')
        raw = stream.read(maximum+1)
    if len(raw) > maximum:
        raise ValueError('Prepared response file exceeds its size limit')
    def bad(value):
        raise ValueError('Non-finite JSON number: '+value)
    return json.loads(raw, parse_constant=bad)


def validate_prepared_response(value):
    if not isinstance(value, dict) or set(value) != {'schema', 'id', 'created_at', 'coverage', 'model', 'inputs', 'reference_lineage', 'result'}:
        raise ValueError('Invalid prepared response fields')
    if value['schema'] != SCHEMA or not isinstance(value['id'], str) or not SHA.fullmatch(value['id']):
        raise ValueError('Unsupported prepared response schema or identity')
    if _digest({k:v for k,v in value.items() if k != 'id'}) != value['id']:
        raise ValueError('Prepared response content hash mismatch')
    coverage, result, model = value['coverage'], value['result'], value['model']
    if not isinstance(coverage, dict) or set(coverage) != {'start', 'end', 'session', 'max_points', 'clean_boundary', 'spans_clean_boundary'}:
        raise ValueError('Invalid coverage declaration')
    validate_range(coverage['start'], coverage['end'], coverage['session'], coverage['max_points'])
    boundary = coverage['clean_boundary']
    if boundary is not None and not valid_reference_epoch(boundary):
        raise ValueError('Invalid clean-data boundary declaration')
    spans_boundary = boundary is not None and coverage['start'] < boundary < coverage['end']
    if coverage['spans_clean_boundary'] is not spans_boundary:
        raise ValueError('Invalid clean-data boundary declaration')
    if not isinstance(model, dict) or set(model) != {'name', 'algorithm', 'implementation_sha256', 'reference_sha256'} or model['name'] != MODEL or model['algorithm'] != 3:
        raise ValueError('Unsupported scientific model')
    if any(not isinstance(model[k], str) or not SHA.fullmatch(model[k]) for k in ('implementation_sha256', 'reference_sha256')):
        raise ValueError('Invalid model identity')
    result_fields = {'implementation_sha256', 'model', 'cycles', 'swings', 'counts', 'references', 'warnings', 'panels', 'source_audit', 'generated_at', 'target_period_s', 'requested_start', 'requested_end', 'reduced', 'time_semantics', 'message'}
    if not isinstance(result, dict) or set(result) != result_fields or result.get('model') != MODEL or result.get('implementation_sha256') != model['implementation_sha256']:
        raise ValueError('Result model differs from declaration')
    if result.get('requested_start') != coverage['start'] or result.get('requested_end') != coverage['end']:
        raise ValueError('Result coverage differs from declaration')
    if model['reference_sha256'] != _digest(result.get('references')):
        raise ValueError('Frozen reference identity mismatch')
    for name in ('cycles', 'swings', 'references', 'panels', 'source_audit', 'warnings'):
        if not isinstance(result.get(name), list):
            raise ValueError('Missing result population: '+name)
    if sum(len(result[n]) for n in ('cycles', 'swings')) > 160000:
        raise ValueError('Too many display points')
    counts = result.get('counts')
    if (not isinstance(counts, dict) or set(counts) != {'cycles', 'swings'}
            or any(type(counts[k]) is not int or counts[k] < len(result[k]) or len(result[k]) > 80000 for k in ('cycles', 'swings'))):
        raise ValueError('Invalid original response populations')
    for reference in result['references']:
        if (not isinstance(reference, dict) or not isinstance(reference.get('run'), str)
                or reference.get('training_cycles') != 20
                or not isinstance(reference.get('offsets_s'), list) or len(reference['offsets_s']) != 15
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in reference['offsets_s'])
                or any(type(reference.get(k)) not in (int, float) or not math.isfinite(reference[k]) for k in ('training_start_receipt', 'training_end_receipt'))
                or not reference['training_start_receipt'] <= reference['training_end_receipt']):
            raise ValueError('Invalid frozen phase reference')
    refs = {r['run'] for r in result['references']}
    for name in ('cycles', 'swings'):
        for point in result[name]:
            if (not isinstance(point, dict) or type(point.get('time')) not in (int, float)
                    or not math.isfinite(point['time']) or not coverage['start'] <= point['time'] <= coverage['end']
                    or type(point.get('period_s')) not in (int, float) or not math.isfinite(point['period_s']) or point['period_s'] <= 0
                    or not isinstance(point.get('run'), str)):
                raise ValueError('Invalid or out-of-coverage display point')
            if name == 'cycles' and (point.get('count') != 15 or not coverage['start'] <= point.get('start_receipt', -1) <= point.get('end_receipt', -1) <= coverage['end']):
                raise ValueError('Response cycles must contain 15 complete selected periods')
            if name == 'cycles' and (type(point.get('duration_s')) not in (int, float) or not math.isfinite(point['duration_s']) or point['duration_s'] <= 0):
                raise ValueError('Invalid cycle duration')
            if name == 'swings' and (point.get('run') not in refs or type(point.get('raw_period_s')) not in (int, float) or not math.isfinite(point['raw_period_s']) or point['raw_period_s'] <= 0):
                raise ValueError('Period has no frozen reference or valid raw period')
    for panel in result['panels']:
        if (not isinstance(panel, dict) or not isinstance(panel.get('panel'), str)
                or any(type(panel.get(k)) is not int or panel[k] < 0 for k in ('records', 'excluded', 'cycles', 'swings'))
                or any(type(panel.get(k)) not in (int, float) or not math.isfinite(panel[k]) for k in ('first_receipt', 'last_receipt'))):
            raise ValueError('Invalid continuous-panel population')
    inputs = value['inputs']
    if not isinstance(inputs, dict) or set(inputs) != {'files', 'sha256'} or not isinstance(inputs['files'], list) or len(inputs['files']) > 50000 or inputs['sha256'] != _digest(inputs['files']):
        raise ValueError('Invalid input evidence inventory')
    for item in inputs['files']:
        if (not isinstance(item, dict) or set(item) != {'root', 'path', 'bytes', 'sha256'}
                or item['root'] not in ('data', 'archive') or not isinstance(item['path'], str)
                or Path(item['path']).is_absolute() or '..' in Path(item['path']).parts
                or type(item['bytes']) is not int or item['bytes'] < 0
                or not isinstance(item['sha256'], str) or not SHA.fullmatch(item['sha256'])):
            raise ValueError('Invalid input evidence identity')
    lineage = value['reference_lineage']
    if (not isinstance(lineage, dict) or lineage.get('mode') not in ('preserved-cache', 'explicit-new-reference')
            or set(lineage) != ({'mode', 'sha256'} if lineage.get('mode') == 'preserved-cache' else {'mode'})):
        raise ValueError('Missing frozen reference lineage')
    if lineage['mode'] == 'preserved-cache' and (not isinstance(lineage.get('sha256'), str) or not SHA.fullmatch(lineage['sha256'])):
        raise ValueError('Missing preserved reference-cache identity')
    if type(value['created_at']) not in (int, float) or not math.isfinite(value['created_at']):
        raise ValueError('Invalid generation time')
    return value


def store_root(settings):
    root = settings.data_dir.parent/'prepared-response'
    # This is a separate derived store, never inside either golden source root.
    for source in (settings.data_dir, settings.archive_dir):
        if source is not None and root.resolve().is_relative_to(source.resolve()):
            raise ValueError('Prepared results must be outside recording roots')
    return root


def _metadata(value):
    return dict(id=value['id'], start=value['coverage']['start'], end=value['coverage']['end'],
                session=value['coverage']['session'], max_points=value['coverage']['max_points'],
                generated_at=value['created_at'], model=value['model']['name'])


def _index(root):
    try:
        value = _read(root/'index.json', MAX_INDEX_BYTES)
    except FileNotFoundError:
        return []
    if not isinstance(value, dict) or value.get('schema') != SCHEMA or not isinstance(value.get('results'), list) or len(value['results']) > MAX_RESULTS:
        raise ValueError('Invalid prepared result catalogue')
    for item in value['results']:
        if (not isinstance(item, dict) or set(item) != {'id', 'start', 'end', 'session', 'max_points', 'generated_at', 'model'}
                or not isinstance(item.get('id'), str) or not SHA.fullmatch(item['id'])
                or item.get('model') != MODEL or type(item.get('generated_at')) not in (int, float)
                or not math.isfinite(item['generated_at'])):
            raise ValueError('Invalid prepared result catalogue identity')
        validate_range(item.get('start'), item.get('end'), item.get('session'), item.get('max_points'))
    return value['results']


def list_prepared_responses(settings):
    try:
        return _index(store_root(settings))
    except (OSError, ValueError, TypeError, RecursionError):
        return []


def lookup_prepared_response(settings, start, end, session=None, max_points=1200):
    validate_range(start, end, session, max_points)
    available = list_prepared_responses(settings)
    empty = dict(state='unavailable', updating=False, message='No prepared result for this period',
                 cycles=[], swings=[], requested_start=start, requested_end=end, available=available)
    matching = [r for r in available if (r['start'], r['end'], r.get('session')) == (start, end, session)]
    if not matching:
        return empty
    chosen = max(matching, key=lambda r:r['generated_at'])
    try:
        value = validate_prepared_response(_read(store_root(settings)/(chosen['id']+'.json')))
        if _metadata(value) != chosen:
            raise ValueError('Catalogue and artifact disagree')
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return dict(empty, message='Prepared result failed validation; import a verified offline result')
    return dict(value['result'], state='ready', updating=False, prepared_id=value['id'],
                coverage=value['coverage'], reference_lineage=value['reference_lineage'], available=available,
                prepared_metadata=dict(model=value['model'], inputs_sha256=value['inputs']['sha256'],
                                       input_file_count=len(value['inputs']['files']), created_at=value['created_at']),
                message='Prepared offline response; original captured evidence is unchanged.')


def import_prepared_response(settings, path):
    """Validate before publication; no extraction, evaluation or input path access."""
    value = validate_prepared_response(_read(Path(path)))
    root = store_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    with (root/'import.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = _index(root)
        if value['id'] not in {r['id'] for r in entries}:
            if len(entries) >= MAX_RESULTS:
                raise ValueError('Prepared result store is full (32 results); explicitly remove an old derived result first')
            atomic_json(root/(value['id']+'.json'), value, durable=True)
            entries.append(_metadata(value))
        atomic_json(root/'index.json', dict(schema=SCHEMA, results=entries), durable=True)
    return _metadata(value)


def _sha_file(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        while block := stream.read(1024**2):
            checksum.update(block)
    return checksum.hexdigest()


def _evidence_inventory(data_root, archive_root):
    files = []
    for label, root in (('data', data_root), ('archive', archive_root)):
        if root is None:
            continue
        # Includes every enriched segment member, not just inputs consumed by
        # this metrology calculation. No sensor associations are reconstructed.
        candidates = list(root.glob('*/segment-*/*'))
        if (root/'catalogue.json').exists():
            candidates.append(root/'catalogue.json')
        for path in sorted(candidates):
            if path.is_symlink():
                raise ValueError('Evidence copies must not contain symlink members')
            if path.is_file():
                files.append(dict(root=label, path=path.relative_to(root).as_posix(), bytes=path.stat().st_size, sha256=_sha_file(path)))
    if not files:
        raise ValueError('No copied recording evidence found')
    return dict(files=files, sha256=_digest(files))


def _timestamp(value):
    try:
        return float(value)
    except ValueError:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise argparse.ArgumentTypeError('Use UTC Z or an explicit timezone offset')
        return parsed.timestamp()


def offline_main(argv=None):
    parser = argparse.ArgumentParser(description='Calculate a prepared response on a computer from quiescent COPIES of enriched recordings.')
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare')
    prepare.add_argument('--data-root', type=Path, required=True, help='copied active/retained recording root')
    prepare.add_argument('--archive-root', type=Path, help='copied archive recording root (union with data root)')
    prepare.add_argument('--cache-dir', type=Path, required=True, help='separate analysis workspace; retain its frozen reference state')
    prepare.add_argument('--output', type=Path, required=True)
    prepare.add_argument('--start', type=_timestamp, required=True)
    prepare.add_argument('--end', type=_timestamp, required=True)
    prepare.add_argument('--station-reference', type=Path, help='optional station-reference JSON for the recordings')
    prepare.add_argument('--session', help='saved observation session UUID; requires copied history database')
    prepare.add_argument('--max-points', type=int, default=1200)
    prepare.add_argument('--target-period', type=float)
    references = prepare.add_mutually_exclusive_group(required=True)
    references.add_argument('--reference-cache', type=Path, help='copied frozen captures.sqlite3; read-only online backup seeds an empty workspace')
    references.add_argument('--new-reference', action='store_true', help='explicitly start a new scientific reference lineage')
    install = sub.add_parser('import')
    install.add_argument('--config', type=Path, required=True)
    install.add_argument('--input', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == 'import':
        print(json.dumps(import_prepared_response(load_settings(args.config), args.input), indent=2))
        return
    validate_range(args.start, args.end, args.session, args.max_points)
    try:
        boundary = reference_epoch(load_station_reference(args.station_reference))
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))
    roots = [p.resolve(strict=True) for p in (args.data_root, args.archive_root) if p is not None]
    for destination in (args.cache_dir, args.output):
        if any(destination.resolve().is_relative_to(root) for root in roots):
            parser.error('Analysis workspace and output must be outside copied recording roots')
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    lineage_path = args.cache_dir/'reference-lineage.json'
    if lineage_path.exists():
        lineage = _read(lineage_path)
        if args.reference_cache and lineage != dict(mode='preserved-cache', sha256=_sha_file(args.reference_cache)):
            parser.error('Workspace reference lineage differs; choose a new empty workspace')
        if args.new_reference and lineage.get('mode') != 'explicit-new-reference':
            parser.error('Workspace has preserved references; choose a new empty workspace')
    else:
        if (args.cache_dir/'captures.sqlite3').exists():
            parser.error('Unidentified analysis cache; choose a new empty workspace')
        if args.reference_cache:
            if any(p.exists() and p.stat().st_size for p in (Path(str(args.reference_cache)+'-wal'), Path(str(args.reference_cache)+'-journal'))):
                parser.error('Reference cache must be an online SQLite backup snapshot, without a live WAL or journal')
            lineage = dict(mode='preserved-cache', sha256=_sha_file(args.reference_cache))
            source = sqlite3.connect(args.reference_cache.resolve().as_uri()+'?mode=ro', uri=True)
            target = sqlite3.connect(args.cache_dir/'captures.sqlite3')
            try:
                source.backup(target)
                if _sha_file(args.reference_cache) != lineage['sha256']:
                    raise ValueError('Reference cache changed while it was copied')
                if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('Reference cache failed SQLite integrity check')
            finally:
                target.close(); source.close()
        else:
            lineage = dict(mode='explicit-new-reference')
        atomic_json(lineage_path, lineage, durable=True)
    inputs = _evidence_inventory(args.data_root, args.archive_root)
    settings = Settings(data_dir=args.data_root, archive_dir=args.archive_root,
                        runtime_dir=args.cache_dir/'runtime', target_period_s=args.target_period)
    from .response_history import ALGORITHM, calculate
    result = calculate(settings, dict(start=args.start, end=args.end, session=args.session, max_points=args.max_points),
                       lambda message:print(message, file=sys.stderr), cache_dir=args.cache_dir, read_only_sources=True)
    if inputs != _evidence_inventory(args.data_root, args.archive_root):
        raise ValueError('Evidence copy changed during analysis; use a quiescent snapshot')
    value = dict(schema=SCHEMA, created_at=time.time(),
                 coverage=dict(start=args.start, end=args.end, session=args.session, max_points=args.max_points,
                               clean_boundary=boundary,
                               spans_clean_boundary=boundary is not None and args.start < boundary < args.end),
                 model=dict(name=MODEL, algorithm=ALGORITHM, implementation_sha256=result['implementation_sha256'],
                            reference_sha256=_digest(result['references'])),
                 inputs=inputs, reference_lineage=lineage, result=result)
    value['id'] = _digest(value)
    validate_prepared_response(value)
    if len(json.dumps(value).encode()) > MAX_BYTES:
        raise ValueError('Prepared result exceeds 16 MiB; choose a shorter range or fewer display bins')
    atomic_json(args.output, value, durable=True)
    print(json.dumps(dict(id=value['id'], output=str(args.output), counts=result['counts'], reference_lineage=lineage), indent=2))


if __name__ == '__main__':
    offline_main()
