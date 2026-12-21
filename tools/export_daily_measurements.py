#!/usr/bin/env python3
"""Consolidate each UTC day from the bench Mac's verified Pi nightly snapshot."""

import argparse
import csv
from datetime import date, datetime, time, timedelta, timezone
import fcntl
import gzip
import hashlib
import json
from pathlib import Path
import tempfile


FILES = ('PCPS.CSV', 'PCSW.CSV')
DAY = timedelta(days=1)


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError(f'Missing UTC offset: {value}')
    return stamp.astimezone(timezone.utc)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def source_name(path):
    return Path(*Path(path).parts[-3:]).as_posix()


def snapshot(run):
    audit = load(run / 'selection-audit.json')
    if not load(run / 'final-verification.json')['complete']:
        raise ValueError(f'Nightly run is unverified: {run.name}')
    receipts = {item['path']: item for item in load(run / 'download-audit.json')['verified']}
    boundaries = {(source_name(item['from_path']), source_name(item['to_path'])): item
                  for item in audit['boundary_checks']}
    sources = []
    for path in sorted((run / 'sources').glob('*/segment-*/manifest.json')):
        manifest = load(path)
        segment = manifest['segment']
        session = manifest['session']
        if path.parent.name != f'segment-{segment:06d}' or path.parent.parent.name != session:
            raise ValueError(f'Source identity disagrees with manifest: {path}')
        name = path.parent.relative_to(run).as_posix()
        sources.append((session, segment, name, manifest))
    return audit, receipts, boundaries, sorted(sources)


def read_rows(run, source, logical, receipts, start, end):
    candidates = [f'{source}/{logical}{suffix}' for suffix in ('', '.gz')]
    paths = [name for name in candidates if name in receipts]
    if not paths:
        return None
    if len(paths) != 1:
        raise ValueError(f'Multiple verified copies of {logical} in {source}')
    name = paths[0]
    path = run / name
    receipt = receipts[name]
    with path.open('rb') as stream:
        if (path.stat().st_size != receipt['bytes'] or
                hashlib.file_digest(stream, 'sha256').hexdigest() != receipt['sha256']):
            raise ValueError(f'Nightly source no longer matches its receipt: {name}')
    open_text = gzip.open if path.suffix == '.gz' else open
    with open_text(path, 'rt', newline='', encoding='utf-8') as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader)
        received = header.index('receipt_utc')
        rows = []
        for row in reader:
            if len(row) != len(header):
                raise ValueError(f'Malformed CSV row in {name}')
            if start <= utc(row[received]) < end:
                rows.append(row)
    return header, rows, receipt


def combine(part, file, writer):
    spans, gaps = [], []
    previous_seq = None
    row_number = 2
    header = None
    for _, _, source, _, data in part:
        incoming, rows, receipt = data[file]
        if header is None:
            header = incoming
            writer.writerow(header)
        elif header != incoming:
            raise ValueError(f'CSV header changed within a continuous run: {source}/{file}')
        sequence = header.index('seq')
        spans.append(dict(source=receipt['path'], sha256=receipt['sha256'],
                          first_output_row=row_number, rows=len(rows)))
        for row in rows:
            current = int(row[sequence])
            if previous_seq is not None and (current - previous_seq) % (2**32) != 1:
                gaps.append(dict(output_row=row_number, previous_seq=previous_seq, seq=current))
            writer.writerow(row)
            previous_seq = current
            row_number += 1
    return dict(rows=row_number - 2, sources=spans, sequence_discontinuities=gaps)


def export_day(run, out, day, audit, receipts, boundaries, sources):
    target = out / day.isoformat()
    if target.is_dir():
        return
    start = datetime.combine(day, time(), timezone.utc)
    end = start + DAY
    parts, breaks, unavailable = [], [], []
    for session, segment, name, manifest in sources:
        low = manifest.get('min_record_utc') or manifest.get('first_record_utc') or manifest.get('started_utc')
        high = manifest.get('max_record_utc') or manifest.get('last_record_utc') or manifest.get('closed_utc')
        if (low and utc(low) >= end) or (high and utc(high) < start):
            continue
        if not manifest.get('measurement_schema'):
            unavailable.append(dict(segment=name, reason='Legacy CSV has no canonical receipt timestamps'))
            continue
        data = {file: read_rows(run, name, file, receipts, start, end) for file in FILES}
        if any(value is None for value in data.values()):
            if low or high or any(value and value[1] for value in data.values()):
                unavailable.append(dict(segment=name, missing=[file for file in FILES if data[file] is None]))
            continue
        if not any(value[1] for value in data.values()):
            continue
        prior = parts[-1][-1] if parts else None
        if prior:
            boundary = boundaries.get((prior[2], name), {})
            if (session != prior[0] or segment != prior[1] + 1 or
                    prior[3].get('closed_reason') != 'rotation' or
                    manifest.get('contract') != prior[3].get('contract') or
                    manifest.get('measurement_schema') != prior[3].get('measurement_schema') or
                    not boundary.get('contiguous')):
                breaks.append(dict(before=prior[2], after=name,
                                   reasons=boundary.get('reasons') or ['No verified continuous rotation']))
                parts.append([])
        else:
            parts.append([])
        parts[-1].append((session, segment, name, manifest, data))

    with tempfile.TemporaryDirectory(prefix=f'.{day}-', dir=out) as temporary:
        stage = Path(temporary) / day.isoformat()
        stage.mkdir()
        inventory = []
        for index, part in enumerate(parts, 1):
            directory = stage / f'part-{index:03d}'
            directory.mkdir()
            manifest = part[0][3]
            metadata = {key: manifest[key] for key in ('session', 'measurement_schema', 'capture_timing', 'contract')}
            metadata['source_segments'] = [item[2] for item in part]
            metadata['files'] = {}
            for file in FILES:
                with (directory / file).open('w', newline='', encoding='utf-8') as stream:
                    writer = csv.writer(stream, lineterminator='\n')
                    metadata['files'][file] = combine(part, file, writer)
            save(directory / 'manifest.json', metadata)
            inventory.append(dict(path=directory.name, session=metadata['session'],
                                  rows={file: info['rows'] for file, info in metadata['files'].items()}))
        save(stage / 'manifest.json', dict(
            format_version=1, utc_day=day.isoformat(), selection='original Pi receipt_utc, half-open UTC day',
            nightly_snapshot=run.name, nightly_cutoff_utc=audit['requested_end_utc_exclusive'],
            parts=inventory, breaks=breaks, unavailable=unavailable,
        ))
        stage.rename(target)
    print(f'{target}: {len(inventory)} continuous file set(s)', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--nightly-root', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--first-day', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.out / '.export.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run = (args.nightly_root / 'latest').resolve(strict=True)
        audit, receipts, boundaries, sources = snapshot(run)
        first = utc(audit['requested_start_utc'])
        stop = utc(audit['requested_end_utc_exclusive']).date()
        day = args.first_day
        while day < stop:
            if not (args.out / day.isoformat()).exists() and datetime.combine(day, time(), timezone.utc) < first:
                raise ValueError(f'Nightly snapshot starts too late for {day}')
            export_day(run, args.out, day, audit, receipts, boundaries, sources)
            day += DAY


if __name__ == '__main__':
    main()
