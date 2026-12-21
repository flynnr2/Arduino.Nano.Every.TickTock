"""Read-only, hash-checked historical capture index for the response worker.

Only our own canonical captures and receipt provenance enter the derived cache.
Never read a partial/uncommitted record, infer time across boots, or join a
rotation without positive capture evidence. No scientific imports here.
"""
from __future__ import annotations
from contextlib import contextmanager, nullcontext
import csv
import gzip
import hashlib
import io
import json
import math
import sqlite3
import struct
import tempfile

from .exports import secure_open
from .measurement_csv import format_receipt, recorded_wire_columns, recorded_wire_values
from .protocol import CPS_FIELDS, CPS_V2_FIELDS, CSW_FIELDS, decode, ProtocolError
from .rebuild import archive_inventory, archive_member_spec, committed_lines, source_manifest
from .storage import storage_lock

FIELDS = {'CPS': CPS_FIELDS, 'CSW': CSW_FIELDS}
FILES = {'CPS': 'PCPS.CSV', 'CSW': 'PCSW.CSV'}
VERSION = 6
COMPACT_PPS_FORMAT = '<' + 'I' * len(CPS_V2_FIELDS)


def pack_values(tag, values):
    if tag == 'CPS' and None in values:
        full = dict(zip(CPS_FIELDS, values))
        if {key for key, value in full.items() if value is not None} != set(CPS_V2_FIELDS):
            raise ValueError('Partial PPS witness')
        return struct.pack(COMPACT_PPS_FORMAT, *(full[key] for key in CPS_V2_FIELDS))
    return struct.pack('<' + 'I' * len(values), *values)


def unpack_values(tag, data):
    if tag == 'CPS' and len(data) == struct.calcsize(COMPACT_PPS_FORMAT):
        compact = dict(zip(CPS_V2_FIELDS, struct.unpack(COMPACT_PPS_FORMAT, data)))
        return tuple(compact.get(key) for key in CPS_FIELDS)
    return struct.unpack('<' + 'I' * len(FIELDS[tag]), data)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def discover(roots):
    found = {}
    for index, root in enumerate(roots):
        for path in root.glob('*/segment-*/manifest.json'):
            identity = path.parent.relative_to(root).as_posix()
            if identity not in found:
                found[identity] = source_manifest(root, identity, archived=index > 0)
    sessions = {}
    for identity, info in found.items():
        sessions.setdefault(info['session'], []).append((identity, info))
    result, visited, visiting = [], set(), set()
    def visit(session):
        if session not in sessions or session in visited:
            return
        if session in visiting:
            raise ValueError('Cyclic receiver-session provenance')
        visiting.add(session)
        visit(sessions[session][0][1].get('previous_session'))
        result.extend(sorted(sessions[session], key=lambda item: int(item[1]['segment'])))
        visiting.remove(session)
        visited.add(session)
    # Causality takes priority over misdated session names.
    for session in sorted(sessions, key=lambda s: min(x[1].get('started_utc', '') for x in sessions[s])):
        visit(session)
    return result


def descriptors(roots, identity, info, catalogue):
    result = {}
    for logical in (*FILES.values(), 'RAW.jsonl'):
        expected = catalogue.get(identity, {}).get('files', {}).get(logical, {})
        for index, root in enumerate(roots):
            archive = None
            if index:
                try:
                    archive = archive_inventory(root, identity, 'nano')
                except FileNotFoundError:
                    continue
            for name in (logical, logical+'.gz'):
                if archive is not None and name not in archive:
                    continue
                try:
                    with secure_open(root, identity+'/'+name) as stream:
                        stat = __import__('os').fstat(stream.fileno())
                except FileNotFoundError:
                    continue
                compressed = name.endswith('.gz')
                use_catalogue = bool(expected) and bool(expected.get('compressed')) == compressed
                if archive is not None:
                    physical = archive_member_spec(archive, identity, name)
                else:
                    physical = expected if use_catalogue else {}
                result[logical] = dict(root=str(root), name=name, compressed=compressed,
                    size=stat.st_size, fingerprint=[stat.st_size, stat.st_mtime_ns, stat.st_ino],
                    limit=(info.get('committed_bytes') or {}).get(logical, (info.get('files') or {}).get(logical, {}).get('bytes')),
                    sha256=physical.get('sha256'), expected_size=physical.get('bytes'),
                    raw_sha256=expected.get('uncompressed_sha256') if use_catalogue else None,
                    raw_size=expected.get('uncompressed_bytes') if use_catalogue else None)
                break
            if logical in result:
                break
        if logical not in result:
            raise ValueError(f'Missing retained capture evidence: {identity}/{logical}')
    return result


@contextmanager
def snapshot(identity, spec):
    """Small memory spool, verified compressed bytes and exact committed prefix."""
    from pathlib import Path
    with secure_open(Path(spec['root']), identity+'/'+spec['name']) as raw, tempfile.SpooledTemporaryFile(max_size=1024**2) as spool:
        physical = hashlib.sha256()
        while block := raw.read(1024**2):
            physical.update(block)
        if spec['sha256'] and (physical.hexdigest() != spec['sha256'] or raw.tell() != spec['expected_size']):
            raise ValueError('Closed capture hash/size mismatch: '+identity+'/'+spec['name'])
        raw.seek(0)
        stream = gzip.GzipFile(fileobj=raw) if spec['compressed'] else raw
        limit = spec['limit']
        if not isinstance(limit, int) or limit < 0:
            raise ValueError('Missing committed frontier: '+identity)
        checksum, size = hashlib.sha256(), 0
        try:
            for line, offset in committed_lines(stream, limit):
                spool.write(line); checksum.update(line); size = offset
            # A closed compressed file must consist of exactly this frontier.
            if spec['compressed'] and stream.read(1):
                raise ValueError('Compressed capture extends beyond its manifest frontier')
        finally:
            if stream is not raw:
                stream.close()
        if spec['raw_sha256'] and (checksum.hexdigest() != spec['raw_sha256'] or size != spec['raw_size']):
            raise ValueError('Decompressed capture hash/size mismatch: '+identity)
        # Interrupted/active files have no immutable catalogue hash. Verify a
        # second complete prefix through the same open descriptor before use.
        if not spec['compressed'] and not spec['sha256']:
            raw.seek(0); second = hashlib.sha256()
            for line, _ in committed_lines(raw, limit):
                second.update(line)
            if second.hexdigest() != checksum.hexdigest():
                raise ValueError('Capture prefix changed during snapshot')
        spool.seek(0)
        yield spool, checksum.hexdigest()


def read_source(identity, specs, *, pps_schema=None):
    rows, keys, hashes, columns = {}, {}, {}, {}
    for tag, logical in FILES.items():
        with snapshot(identity, specs[logical]) as (stream, checksum):
            text = io.TextIOWrapper(stream, encoding='ascii')
            reader = csv.DictReader(text)
            rows[tag] = []
            columns[tag] = recorded_wire_columns(tag, reader.fieldnames or [])
            for line, row in enumerate(reader, 2):
                values = recorded_wire_values(row, columns[tag])
                if any(value is not None and not 0 <= value < 2**32 for value in values):
                    raise ValueError('Non-canonical capture integer')
                key = (tag, values)
                embedded = (row['receipt_utc'], int(row['receipt_mono_ms'])) if 'receipt_utc' in row else None
                keys.setdefault(key, []).append((line, embedded))
                if len(keys) > 200000:
                    raise ValueError('Capture segment exceeds response indexing memory budget')
            # Detach so TextIOWrapper does not close the context-managed spool.
            text.detach()
            reader = None
            hashes[logical] = checksum
    matches = {}
    with snapshot(identity, specs['RAW.jsonl']) as (stream, checksum):
        while line := stream.readline():
            offset = stream.tell()-len(line)
            receipt = json.loads(line)
            if receipt.get('fragment'):
                continue
            try:
                record = decode(bytes.fromhex(receipt['raw_hex']), pps_schema=pps_schema)
            except (ProtocolError, ValueError):
                continue
            if record.tag not in FIELDS:
                continue
            key = (record.tag, tuple(record.values.get(k) for k in columns[record.tag]))
            if key in keys:
                epoch, mono = float(receipt['epoch']), float(receipt['ts_ms'])/1000
                if not (epoch > 0 and math.isfinite(epoch) and math.isfinite(mono)):
                    raise ValueError('Invalid RAW receipt time')
                wire = tuple(record.values.get(k) for k in FIELDS[record.tag])
                matches.setdefault(key, []).append((epoch, mono, offset, wire))
        hashes['RAW.jsonl'] = checksum
    for key, canonical in keys.items():
        tag, _ = key
        candidates = matches.get(key, [])
        if len(canonical) != 1 or len(candidates) != 1:
            raise ValueError(f'Ambiguous or unmatched accepted {tag} capture in {identity}')
        line, embedded = canonical[0]
        epoch, mono, offset, values = candidates[0]
        if embedded is not None and embedded != (format_receipt(epoch), round(mono * 1000)):
            raise ValueError(f'CSV and RAW host receipts differ for {tag} in {identity}')
        rows[tag].append(dict(tag=tag, row=line, values=values, epoch=epoch, raw_epoch=epoch,
                              mono=mono, offset=offset, inferred=False))
    return sorted(rows['CPS']+rows['CSW'], key=lambda row: row['offset']), hashes


def repair_boot_labels(rows, predecessor_epoch):
    """Only repair a pre-sync prefix with this session's own monotonic anchor."""
    if not rows or predecessor_epoch is None or rows[0]['epoch'] >= predecessor_epoch-60:
        return None
    anchor = None
    for i in range(len(rows)-4):
        group = rows[i:i+5]
        if group[0]['epoch'] >= predecessor_epoch and group[-1]['mono'] > group[0]['mono'] and all(
                b['mono'] >= a['mono'] and abs((b['epoch']-a['epoch'])-(b['mono']-a['mono'])) < .5
                for a, b in zip(group, group[1:])):
            anchor = group[0]; break
    if anchor is None:
        raise ValueError('Unresolved startup receipt UTC: no reliable same-session anchor')
    repaired = [r for r in rows if r['offset'] < anchor['offset']]
    for row in repaired:
        row['epoch'] = anchor['epoch']+row['mono']-anchor['mono']
        row['inferred'] = True
    return dict(records=len(repaired), anchor_raw_epoch=anchor['raw_epoch'], anchor_mono=anchor['mono'],
                first_inferred_epoch=rows[0]['epoch'], semantics='Inferred receipt label from same-session monotonic time; raw UTC retained')


def adjacent(a, b, tag):
    av, bv = dict(zip(FIELDS[tag], a['values'])), dict(zip(FIELDS[tag], b['values']))
    return ((bv['seq']-av['seq']) % 2**32 == 1 and
            (tag != 'CSW' or bv['edge0_tcb0'] == av['edge4_tcb0']) and
            all(av[k] == bv[k] for k in FIELDS[tag] if k.startswith('drop_') and (tag != 'CSW' or k != 'drop_pps')) and
            0 < b['mono']-a['mono'] <= (10 if tag == 'CSW' else 5) and
            abs((b['epoch']-a['epoch'])-(b['mono']-a['mono'])) <= .5)


class CaptureIndex:
    def __init__(self, settings, *, cache_dir=None, read_only_sources=False):
        self.settings = settings
        self.read_only_sources = read_only_sources
        self.root = cache_dir if cache_dir is not None else settings.runtime_dir/'offline-response-cache'
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root/'captures.sqlite3')
        self.db.executescript('''
          CREATE TEMP TABLE current_sources(source_id INTEGER PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS sources(identity TEXT PRIMARY KEY, signature TEXT, meta TEXT);
          CREATE TABLE IF NOT EXISTS captures(source INTEGER, tag TEXT, row INTEGER, panel TEXT,
            slot INTEGER, epoch REAL, raw_epoch REAL, mono REAL, offset INTEGER, inferred INTEGER, values_blob BLOB,
            PRIMARY KEY(source,tag,row));
          CREATE INDEX IF NOT EXISTS panel_slots ON captures(panel,tag,slot);
          CREATE INDEX IF NOT EXISTS cps_receipt_ranges ON captures(panel,mono) WHERE tag='CPS';
        ''')

    def close(self):
        self.db.close()

    def check_budget(self):
        if sum(p.stat().st_size for p in self.root.iterdir() if p.is_file()) > 512*1024**2:
            raise ValueError('Offline response workspace reached its 512 MiB budget; frozen references and retained recordings are unchanged')

    def refresh(self, progress=lambda message: None, *, start=0, end=float('inf')):
        roots = [self.settings.data_dir]
        if self.settings.archive_dir:
            roots.append(self.settings.archive_dir)
        from .common import read_json
        catalogue = read_json(self.settings.data_dir/'catalogue.json', {}) or {}
        entries = catalogue.get('segments', catalogue.get('entries', []))
        if isinstance(entries, dict):
            entries = entries.values()
        catalogue = {x.get('path', x.get('id', x.get('identity'))): x for x in entries}
        self.db.execute('DELETE FROM current_sources')
        previous, latest_epoch, panel, lasts, slots = None, None, None, {}, {}
        audit = []
        # The isolated child may wait for maintenance without blocking HTTP or
        # the saved-view heartbeat. Release the shared lock after each source.
        ordered = discover(roots)
        from datetime import datetime
        def stamp(value):
            return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp() if value else None
        wanted = set()
        for identity, info in ordered:
            lo = stamp(info.get('min_record_utc') or info.get('first_record_utc') or info.get('started_utc'))
            hi = stamp(info.get('max_record_utc') or info.get('last_record_utc') or info.get('closed_utc'))
            if lo is None or hi is None or (hi >= start-90 and lo <= end+90):
                wanted.add(info['session'])
        for identity, info in ordered:
            if info['session'] not in wanted:
                previous = info
                latest_epoch = stamp(info.get('max_record_utc') or info.get('last_record_utc') or info.get('closed_utc'))
                panel, lasts, slots = None, {}, {}
                continue
            progress('Indexing '+identity)
            with (nullcontext() if self.read_only_sources else
                  storage_lock(self.settings.data_dir, exclusive=False, blocking=True)):
                specs = descriptors(roots, identity, info, catalogue)
                signature = digest([VERSION, info.get('contract'), specs, previous, panel, lasts, slots])
                stored = self.db.execute('SELECT signature,meta FROM sources WHERE identity=?', (identity,)).fetchone()
                if stored and stored[0] == signature:
                    meta = json.loads(stored[1])
                else:
                    cfg = (info.get('contract') or {}).get('cfg') or {}
                    rows, hashes = read_source(identity, specs, pps_schema=cfg.get('cps'))
                    if stored:
                        # Existing accepted rows must remain byte-identical as an
                        # active prefix grows; never rewrite established evidence.
                        new_rows = {(r['tag'],r['row']):r for r in rows}
                        source_id = self.db.execute('SELECT rowid FROM sources WHERE identity=?',(identity,)).fetchone()[0]
                        for old in self.db.execute('SELECT tag,row,raw_epoch,mono,offset,values_blob FROM captures WHERE source=?', (source_id,)):
                            new = new_rows.get((old[0],old[1]))
                            if new is None or (new['raw_epoch'], new['mono'], new['offset'],
                                               pack_values(old[0], new['values'])) != old[2:]:
                                raise ValueError('Previously indexed capture prefix changed: '+identity)
                    same = previous and previous['session'] == info['session']
                    repair = repair_boot_labels(rows, latest_epoch) if not same or not lasts else None
                    by_tag = {tag: [r for r in rows if r['tag']==tag] for tag in FIELDS}
                    joined = bool(same and previous.get('closed_reason')=='rotation' and
                        int(info['segment']) == int(previous['segment'])+1 and previous.get('contract')==info.get('contract') and
                        all(by_tag[t] and t in lasts and adjacent(lasts[t],by_tag[t][0],t) for t in FIELDS) and
                        not info.get('error'))
                    if not joined:
                        panel = digest([identity,'start'])[:24]; lasts = {}; slots = {}
                    boundary = 'verified_rotation' if joined else 'session_or_unverified_boundary'
                    if stored:
                        source_id = self.db.execute('SELECT rowid FROM sources WHERE identity=?',(identity,)).fetchone()[0]
                    else:
                        with self.db:
                            self.db.execute('INSERT INTO sources VALUES (?,?,?)',(identity,'pending','{}'))
                        source_id = self.db.execute('SELECT rowid FROM sources WHERE identity=?',(identity,)).fetchone()[0]
                    inserts = []
                    for row in rows:
                        tag = row['tag']
                        if tag in lasts and not adjacent(lasts[tag],row,tag):
                            panel = digest([identity,row['offset'],'capture_break'])[:24]
                            lasts = {}; slots = {}
                        slots[tag] = slots.get(tag,0)+1
                        row['panel'] = panel; row['slot'] = slots[tag]
                        inserts.append((source_id,tag,row['row'],panel,row['slot'],row['epoch'],row['raw_epoch'],row['mono'],row['offset'],int(row['inferred']),pack_values(tag, row['values'])))
                        lasts[tag] = row
                    latest_epoch = rows[-1]['epoch'] if rows else latest_epoch
                    meta = dict(identity=identity, info=info, hashes=hashes, boundary=boundary,
                        clock_repair=repair, panel=panel, lasts=lasts, slots=slots, latest_epoch=latest_epoch,
                        records={tag:len(by_tag[tag]) for tag in FIELDS})
                    with self.db:
                        self.db.execute('DELETE FROM captures WHERE source=?',(source_id,))
                        self.db.executemany('INSERT INTO captures VALUES (?,?,?,?,?,?,?,?,?,?,?)',inserts)
                        self.db.execute('UPDATE sources SET signature=?,meta=? WHERE identity=?',(signature,json.dumps(meta),identity))
            source_id = self.db.execute('SELECT rowid FROM sources WHERE identity=?',(identity,)).fetchone()[0]
            self.db.execute('INSERT INTO current_sources VALUES (?)',(source_id,))
            previous = info
            panel, lasts, slots, latest_epoch = (meta[k] for k in ('panel','lasts','slots','latest_epoch'))
            audit.append({k:meta[k] for k in ('identity','boundary','clock_repair','records','hashes')})
            self.check_budget()
        return audit

    def rows(self, panel, tag, *, first=None, last=None, mono_start=None, mono_end=None):
        sql, args = 'SELECT sources.identity,row,slot,epoch,raw_epoch,mono,offset,inferred,values_blob FROM captures JOIN sources ON sources.rowid=captures.source WHERE panel=? AND tag=? AND captures.source IN (SELECT source_id FROM current_sources)', [panel,tag]
        for column, op, value in [('slot','>=',first),('slot','<=',last),('mono','>=',mono_start),('mono','<=',mono_end)]:
            if value is not None:
                sql += f' AND {column}{op}?'; args.append(value)
        for r in self.db.execute(sql+' ORDER BY slot',args):
            yield dict(source=r[0],row=r[1],slot=r[2],epoch=r[3],raw_epoch=r[4],mono=r[5],offset=r[6],inferred=bool(r[7]),
                       values=unpack_values(tag, r[8]))
