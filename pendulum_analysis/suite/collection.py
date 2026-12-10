"""Read rotated recordings without pooling independent receiver sessions.

Contiguous, closed segments with identical contracts are streamed to temporary
CSV inputs on the analysis machine. No source is rewritten. Unknown gaps,
missing files and session changes split reports; the index lists exclusions.
"""
from __future__ import annotations

import csv
import gzip
import html
import json
from pathlib import Path
import re
import shutil
import tempfile

from .common import fingerprint, write_json

_SEGMENT = re.compile(r'segment-[0-9]+\Z')


def _root(path):
    path = Path(path)
    return path.parent if path.name == 'catalogue.json' else path


def is_collection(path):
    path = Path(path)
    if path.is_file():
        return path.name == 'catalogue.json'
    if not path.is_dir() or (path / 'manifest.json').is_file():
        return False
    return any(_SEGMENT.fullmatch(p.name) and p.is_dir() for p in path.iterdir()) or any(
        p.is_dir() and not p.is_symlink() and any(_SEGMENT.fullmatch(q.name) for q in p.iterdir())
        for p in path.iterdir()
    )


def _source(directory, name):
    candidates = [directory / name, directory / (name + '.gz')]
    present = [p for p in candidates if p.exists()]
    if any(p.is_symlink() or not p.is_file() for p in present):
        raise ValueError(f'Unsafe recording file in {directory}: {name}')
    if len(present) > 1:
        raise ValueError(f'Both compressed and original {name} exist in {directory}; finish storage maintenance first')
    return present[0] if present else None


def _read_text(path):
    return gzip.open(path, 'rt', newline='') if path.suffix == '.gz' else path.open(newline='')


def _segments(root, required_roles=('pcps', 'pcsw')):
    candidates = []
    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        if _SEGMENT.fullmatch(child.name):
            candidates.append(child)
        else:
            candidates.extend(p for p in sorted(child.iterdir())
                              if not p.is_symlink() and p.is_dir() and _SEGMENT.fullmatch(p.name))
    found, excluded = [], []
    for directory in candidates:
        path = directory / 'manifest.json'
        if not path.is_file() or path.is_symlink():
            excluded.append(dict(path=str(directory), reason='missing or unsafe manifest'))
            continue
        with path.open() as stream:
            manifest = json.load(stream)
        if not isinstance(manifest, dict):
            raise ValueError(f'Invalid recording manifest: {path}')
        if (not manifest.get('closed_utc') or manifest.get('error')
                or manifest.get('closed_reason') in {'failed', 'error', 'write_error'}):
            excluded.append(dict(path=str(directory), reason='segment is active or interrupted'))
            continue
        session, segment = manifest.get('session'), manifest.get('segment')
        if not isinstance(session, str) or not session or type(segment) is not int or segment < 1:
            raise ValueError(f'Missing recording identity: {path}')
        files = {role: _source(directory, name) for role, name in
                 [('pcps', 'PCPS.CSV'), ('pcsw', 'PCSW.CSV'), ('sts', 'STS.CSV')]}
        if any(files[role] is None for role in required_roles):
            excluded.append(dict(path=str(directory), session=session, segment=segment,
                                 reason='measurement file expired or missing; use full archive'))
            continue
        found.append(dict(path=directory, session=session, segment=segment,
                          contract=manifest.get('contract'), manifest=manifest, files=files))
    found.sort(key=lambda item: (item['session'], item['segment']))
    identities = [(s['session'], s['segment']) for s in found]
    if len(identities) != len(set(identities)):
        raise ValueError('Duplicate session/segment identities in recording collection')
    return found, excluded


def _groups(segments):
    groups = []
    for segment in segments:
        previous = groups[-1][-1] if groups else None
        if previous is None or any((segment['session'] != previous['session'],
                                    segment['segment'] != previous['segment'] + 1,
                                    segment['contract'] != previous['contract'],
                                    segment['manifest'].get('measurement_schema') != previous['manifest'].get('measurement_schema'),
                                    previous['manifest'].get('closed_reason') != 'rotation')):
            groups.append([])
        groups[-1].append(segment)
    return groups


def _combine(group, destination):
    counts, provenance = {}, []
    for role, name in [('pcps', 'PCPS.CSV'), ('pcsw', 'PCSW.CSV'), ('sts', 'STS.CSV')]:
        header = None
        row_count = 0
        with (destination / name).open('w', newline='') as output:
            writer = csv.writer(output, lineterminator='\n')
            for item in group:
                source = item['files'][role]
                if source is None:
                    continue
                with _read_text(source) as stream:
                    reader = csv.reader(stream, strict=True)
                    incoming = next(reader, None)
                    if incoming is None:
                        raise ValueError(f'Empty recording file: {source}')
                    if header is None:
                        header = incoming
                        writer.writerow(header)
                    elif incoming != header:
                        raise ValueError(f'CSV header changed inside a contiguous recording: {source}')
                    first_row = row_count + 2
                    for row in reader:
                        if len(row) != len(header):
                            raise ValueError(f'Malformed recording row in {source}')
                        writer.writerow(row)
                        row_count += 1
                    provenance.append(dict(role=role, session=item['session'], segment=item['segment'],
                                           combined_first_row=first_row, rows=row_count + 2 - first_row,
                                           **fingerprint(source)))
        if header is None:
            (destination / name).unlink()
        counts[role] = row_count
    return counts, provenance


def _retain_receipts(group, provenance, out):
    """Keep optional audited row-to-receipt witnesses through temporary assembly.

    A missing witness remains missing; manifest times are never row timestamps.
    Combined source_row uses the same CSV line numbering as the package reader.
    """
    retained = {}
    for role in ('pcps', 'pcsw'):
        rows, header = [], None
        for source in (p for p in provenance if p['role'] == role):
            item = next(s for s in group if s['session'] == source['session'] and s['segment'] == source['segment'])
            witness = _source(item['path'], role.upper() + '_provenance.csv')
            if witness is None:
                continue
            with _read_text(witness) as stream:
                reader = csv.DictReader(stream)
                if not {'source_row', 'seq'}.issubset(reader.fieldnames or []):
                    raise ValueError(f'Invalid receipt witness: {witness}')
                if header is None:
                    header = reader.fieldnames
                elif reader.fieldnames != header:
                    raise ValueError('Receipt witness headers differ within a recording group')
                for row in reader:
                    local = int(row['source_row'])
                    if local < 2 or local >= source['rows'] + 2:
                        raise ValueError('Receipt source row outside recording segment')
                    row['source_row'] = local - 2 + source['combined_first_row']
                    rows.append(row)
        if header:
            path = out / 'csv' / ('receipt_' + role + '.csv')
            path.parent.mkdir(exist_ok=True)
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=header)
                writer.writeheader(); writer.writerows(rows)
            retained[role] = fingerprint(path)
    return retained


def run_collection(input_path, out, cfg, export_intervals, progress, run_single,
                   *, required_roles=('pcps', 'pcsw'), collection_mode='separate', operator_context=None,
                   detail_reports=False, regimes=None):
    if collection_mode not in {'separate', 'combined'}:
        raise ValueError('collection_mode must be separate or combined')
    from ..operator_context import load_operator_context, apply_operator_context
    context = load_operator_context(operator_context)
    root, out = _root(input_path).resolve(), Path(out).resolve()
    if out == root or root.is_relative_to(out):
        raise ValueError('Output must be a separate analysis directory')
    segments, excluded = _segments(root, required_roles)
    if not segments:
        raise ValueError('No completed segments with retained measurements; select the archive or close recording first')
    if any(out == s['path'] or out.is_relative_to(s['path']) for s in segments):
        raise ValueError('Output cannot be inside a recording segment')
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    for index, group in enumerate(_groups(segments), 1):
        name = (f'data/run-{index:04d}' if collection_mode == 'combined' and not detail_reports
                else f'part-{index:04d}')
        progress(f"Reading session {group[0]['session']}, segments {group[0]['segment']}–{group[-1]['segment']} …")
        with tempfile.TemporaryDirectory(prefix='.pendulum-input-', dir=out) as temporary:
            stage = Path(temporary)
            counts, provenance = _combine(group, stage)
            manifest = group[0]['manifest']
            if 'measurement_schema' in manifest:
                write_json(stage / 'manifest.json', {key: manifest[key] for key in
                           ('measurement_schema', 'capture_timing', 'session')})
            if not counts['pcps']:
                excluded.extend(dict(path=str(s['path']), reason='metadata-only segment group') for s in group)
                continue
            if not counts['pcsw']:
                (stage / 'PCSW.CSV').unlink(missing_ok=True)
            result = run_single(stage, out / name, cfg,
                                export_intervals or collection_mode == 'combined', progress,
                                **({'render_detail': detail_reports} if collection_mode == 'combined' else {}))
            # Temporary assembled inputs no longer exist after this scope. Preserve
            # their hashes as derived input provenance and add original source rows.
            result['provenance']['recording_segments'] = [dict(path=str(s['path']), manifest=s['manifest']) for s in group]
            if 'recording_manifest' in result['provenance']:
                result['provenance']['recording_manifest'] = fingerprint(group[0]['path'] / 'manifest.json')
            result['provenance']['source_files'] = provenance
            receipts = _retain_receipts(group, provenance, out / name)
            if receipts:
                result['provenance']['receipt_files'] = receipts
            result['provenance']['input_assembly'] = 'Contiguous segments within one receiver session and identical contract; temporary CSV copies on analysis host.'
            # Grouping and computation have already finished. Operator events
            # annotate their results; they never supply capture boundaries.
            apply_operator_context(out / name, result, context)
            write_json(out / name / 'summary.json', result)
            reports.append(dict(path=name, session=group[0]['session'],
                                first_segment=group[0]['segment'], last_segment=group[-1]['segment'],
                                records=counts))
    result = dict(schema='pendulum-recording-collection.v1', complete=True,
                  input_path=str(root), reports=reports, excluded=excluded,
                  time_semantics='Separate reports across sessions, missing segments or changed contracts. No UTC continuity inferred.')
    if collection_mode == 'combined':
        from ..combined import write_combined_report
        return write_combined_report([out / r['path'] for r in reports], out, metadata=result,
                                     detail_reports=detail_reports, regimes=regimes)
    items = ''.join(f'<li><a href="{r["path"]}/report.html">{html.escape(r["session"])}: segments {r["first_segment"]}–{r["last_segment"]}</a></li>' for r in reports)
    omissions = ''.join(f'<li>{html.escape(e["path"])}: {html.escape(e["reason"])}</li>' for e in excluded)
    (out / 'report.html').write_text('<!doctype html><html lang="en"><meta charset="utf-8"><title>Recording collection</title><h1>Recording collection</h1>'
        '<p>Contiguous segments are analysed together. Sessions and unknown gaps remain separate.</p><ul>' + items + '</ul>'
        '<h2>Unavailable or excluded segments</h2><ul>' + omissions + '</ul></html>', encoding='utf-8')
    apply_operator_context(out, result, context)
    write_json(out / 'summary.json', result)
    progress(f"Complete: {out / 'report.html'}")
    return result
