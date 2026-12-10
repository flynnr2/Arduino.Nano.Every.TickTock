"""Offline historical response, independently calibrated across verified panels.

Native PPS fits and frozen references retain the established scientific method;
display reduction keeps original extrema, never averages periods.
"""
from __future__ import annotations
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import time
import zlib

from .response_sources import CaptureIndex, FIELDS, digest

ALGORITHM = 3
CHUNK = 1800
SUPPORT = 90


@lru_cache(maxsize=1)
def implementation_signature():
    import pendulum_analysis
    package=Path(pendulum_analysis.__file__).parent
    paths=sorted(package.rglob('*.py'))+[Path(__file__),Path(__file__).with_name('response.py'),
        Path(__file__).with_name('phase.py'),Path(__file__).with_name('response_sources.py')]
    checksum=hashlib.sha256()
    for path in paths:
        checksum.update(str(path.relative_to(package) if path.is_relative_to(package) else path.name).encode())
        checksum.update(path.read_bytes())
    return checksum.hexdigest()


def request_response(settings, start, end, session=None, max_points=1200):
    """Read a prepared result; this entry point never schedules computation."""
    from .prepared_response import lookup_prepared_response
    return lookup_prepared_response(settings, start, end, session, max_points)


class Envelope:
    """First/last/min/max original points per bin AND continuous run."""
    def __init__(self,start,end,bins):
        self.start,self.end,self.bins = start,end,bins
        self.groups = {}; self.count = 0
    def add(self,point):
        if not self.start <= point['time'] <= self.end:
            return
        self.count += 1
        key = (point['run'],min(self.bins-1,int((point['time']-self.start)/(self.end-self.start)*self.bins)))
        old = self.groups.get(key)
        if old is None:
            self.groups[key] = [point,point,point,point]
        else:
            old[1] = point
            if point['period_s'] < old[2]['period_s']: old[2] = point
            if point['period_s'] > old[3]['period_s']: old[3] = point
        if len(self.groups)>20000:
            raise ValueError('Too many independent breaks for this range; choose a shorter range')
    def points(self):
        result = {}
        for group in self.groups.values():
            for point in group:
                result[(point['run'],point['time'],point.get('seq',point.get('first_seq')))] = point
        return sorted(result.values(),key=lambda p:p['time'])


def prepare_chunk(index,panel,first,last,previous):
    from .phase import phase_statistics
    from .response import response_statistics
    # Thirty context periods preserve a complete cross-file/cross-chunk cycle and
    # the preceding reference witness. They are never exported a second time.
    periods = list(index.rows(panel,'CSW',first=max(1,first-30),last=last))
    if not periods:
        return dict(cycles=[],swings=[],references=[],records=0),previous
    pps = list(index.rows(panel,'CPS',mono_start=periods[0]['mono']-SUPPORT,mono_end=periods[-1]['mono']+SUPPORT))
    signature = digest([ALGORITHM,implementation_signature(),periods,pps,previous])
    saved = index.db.execute('SELECT signature,payload FROM chunks WHERE panel=? AND first_slot=?',(panel,first)).fetchone()
    if saved and saved[0] == signature:
        value = json.loads(zlib.decompress(saved[1])); return value['data'],value['state']
    old = json.loads(zlib.decompress(saved[1]))['state'] if saved else None
    # Reuse a frozen reference from this same chunk while its committed terminal
    # support grows. Never refit a reference already shown to the user.
    states = [s for s in (previous,old) if s]
    prior = dict(model='independent_cycle_15_frozen_phase_v1',source_key=panel,
                 runs=[r for s in states for r in s.get('runs',[])])
    source = json.loads(index.db.execute('SELECT meta FROM sources WHERE identity=?',(periods[0]['source'],)).fetchone()[0])
    nominal = float(source['info']['contract']['cfg']['nhz'])
    first_seq = next(index.rows(panel,'CSW'))['values'][0]
    sw_data = (FIELDS['CSW'],[s['values'] for s in periods],False,first_seq)
    pp_data = (FIELDS['CPS'],[p['values'] for p in pps],False,pps[0]['values'][0] if pps else None)
    frame, calibration = phase_statistics(sw_data,pp_data,nominal,frame_only=True)
    if frame.empty:
        data,state = dict(cycles=[],swings=[],references=[],records=len(periods),excluded=len(periods),warnings=['Waiting for PPS support']),prior
    else:
        receipts = [(r['epoch'],r['mono'],r['offset']) for r in periods]
        data,state = response_statistics(frame,[],panel,prior,audited_receipts=receipts,freeze_before_receipt=pps[-1]['epoch']-SUPPORT if pps else -1)
        lookup = {(r['values'][0],r['epoch']):r for r in periods}
        for point in data['swings']:
            row = lookup[(point['seq'],point['time'])]
            point.update(source=row['source'],source_row=row['row'],raw_byte_offset=row['offset'],
                         raw_receipt_utc=row['raw_epoch'],inferred_receipt_utc=row['inferred'],slot=row['slot'])
        by_seq = {r['values'][0]:r for r in periods}
        for cycle in data['cycles']:
            a,b = by_seq[cycle['first_seq']],by_seq[cycle['last_seq']]
            cycle.update(first_source=a['source'],first_row=a['row'],last_source=b['source'],last_row=b['row'],slot=b['slot'])
        data['swings'] = [p for p in data['swings'] if first<=p['slot']<=last]
        data['cycles'] = [p for p in data['cycles'] if first<=p['slot']<=last]
        core = frame.iloc[min(30,first-1):]
        data['records'] = len(core)
        data['excluded'] = int((~core.calibrated_valid).sum())
        data['excluded_receipts'] = [dict(time=r['epoch'],source=r['source']) for r,valid in zip(periods[min(30,first-1):],core.calibrated_valid) if not valid]
        data['calibration'] = calibration
    if 'excluded_receipts' not in data:
        data['excluded_receipts'] = [dict(time=r['epoch'],source=r['source']) for r in periods if r['slot']>=first]
    data['first_receipt'] = next(r['epoch'] for r in periods if r['slot']==first)
    data['last_receipt'] = periods[-1]['epoch']
    # Native fitting can reject ambiguous counter epochs. Keep the rejection and
    # its warning; never choose the epoch with maximum apparent coverage.
    with index.db:
        index.db.execute('INSERT OR REPLACE INTO chunks VALUES (?,?,?,?)',
            (panel,first,signature,zlib.compress(json.dumps(dict(data=data,state=state),allow_nan=False).encode())))
    index.check_budget()
    return data,state


def calculate(settings,job,progress=lambda message:None, *, cache_dir=None, read_only_sources=False):
    index = CaptureIndex(settings, cache_dir=cache_dir, read_only_sources=read_only_sources)
    try:
        audit = index.refresh(progress,start=job['start'],end=job['end'])
        index.db.execute('CREATE TABLE IF NOT EXISTS chunks(panel TEXT,first_slot INTEGER,signature TEXT,payload BLOB,PRIMARY KEY(panel,first_slot))')
        start,end = job['start'],job['end']
        cycles,periods = Envelope(start,end,job['max_points']),Envelope(start,end,job['max_points'])
        panels = index.db.execute("SELECT panel,MAX(slot),MIN(epoch),MAX(epoch) FROM captures WHERE tag='CSW' AND source IN (SELECT source_id FROM current_sources) GROUP BY panel ORDER BY MIN(epoch)").fetchall()
        selected_sessions = None
        if job.get('session'):
            from .history import DATABASE
            # History UUIDs differ from receiver session names. Resolve only from
            # stored observation provenance, never from guessed UTC boundaries.
            db = __import__('sqlite3').connect(f'file:{settings.data_dir/DATABASE}?mode=ro',uri=True)
            try:
                selected_sessions = set()
                for (payload,) in db.execute('SELECT payload FROM observations WHERE session=?',(job['session'],)):
                    value=json.loads(payload); selected_sessions.add(value.get('recording_session'))
            finally: db.close()
        refs,warnings,counts = {},set(),[]
        for panel,last,lo,hi in panels:
            if hi<start or lo>end: continue
            previous=None; before_cycles,before_periods=cycles.count,periods.count
            records=sum(1 for r in index.rows(panel,'CSW') if start<=r['epoch']<=end and (selected_sessions is None or r['source'].split('/')[0] in selected_sessions))
            if not records: continue
            panel_counts=dict(panel=panel,first_receipt=lo,last_receipt=hi,records=records,excluded=0,cycles=0,swings=0)
            for first in range(1,last+1,CHUNK):
                progress(f'Calibrating continuous run · {first:,} / {last:,} periods')
                data,previous=prepare_chunk(index,panel,first,min(last,first+CHUNK-1),previous)
                # The entire continuous prefix establishes an immutable reference;
                # only the selected receipt window contributes displayed records.
                if data['last_receipt']<start or data['first_receipt']>end: continue
                for point in data['swings']:
                    if selected_sessions is None or point['source'].split('/')[0] in selected_sessions:
                        periods.add(point)
                for point in data['cycles']:
                    if (point['start_receipt']>=start and point['end_receipt']<=end and
                        (selected_sessions is None or point['last_source'].split('/')[0] in selected_sessions)):
                        cycles.add(point)
                for r in data.get('references',[]): refs[r['run']]=r
                warnings.update(data.get('warnings',[]))
                # Counts refer to whole source chunks; exact selected populations
                # are counted separately below and are never inferred from LOD.
                panel_counts['excluded']+=sum(1 for r in data.get('excluded_receipts',[]) if start<=r['time']<=end and (selected_sessions is None or r['source'].split('/')[0] in selected_sessions))
            panel_counts.update(cycles=cycles.count-before_cycles,swings=periods.count-before_periods)
            counts.append(panel_counts)
        return dict(implementation_sha256=implementation_signature(),model='historical_independent_cycle_15_frozen_phase_v1',cycles=cycles.points(),swings=periods.points(),
            counts=dict(cycles=cycles.count,swings=periods.count),references=list(refs.values()),warnings=sorted(warnings),
            panels=counts,source_audit=audit,generated_at=time.time(),target_period_s=settings.target_period_s,
            requested_start=start,requested_end=end,reduced=cycles.count>len(cycles.points()) or periods.count>len(periods.points()),
            time_semantics='RAW receipt UTC; inferred same-session startup labels are flagged, original labels retained',
            message='Historical recordings indexed. Independent plots share this selected receipt-time range.')
    finally: index.close()


def main(argv=None):
    """Offline-only command; never consumes the former Pi job queue."""
    from .prepared_response import offline_main
    return offline_main(argv)


if __name__ == '__main__':
    main()
