"""Synthetic historical-file, seam, immutable-reference and range regressions."""
import gzip
import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest
from pendulum_pi.common import atomic_json
from pendulum_pi.config import Settings
from pendulum_pi.protocol import CPS_FIELDS, CPS_V2_FIELDS, CSW_FIELDS
from pendulum_pi.response_sources import CaptureIndex, repair_boot_labels, snapshot
from pendulum_pi.response_history import Envelope, calculate, request_response
from test_phase import captures

BASE=1800000000.


def write_segment(root,identity,sw,pp,*,closed='rotation',previous=None,clock_shift=0,compact_pps=False):
    path=root/identity;path.mkdir(parents=True,exist_ok=True)
    records=[]
    if compact_pps:
        pp = pp.assign(cap16=None, latency16=None, now32=None)
    for tag,frame,fields,name in [('CPS',pp,CPS_FIELDS,'PCPS.CSV'),('CSW',sw,CSW_FIELDS,'PCSW.CSV')]:
        frame.to_csv(path/name,index=False)
        if tag == 'CPS' and compact_pps:
            fields = CPS_V2_FIELDS
        for row in frame.to_dict('records'):
            # In this synthetic fixture SW receipt occurs just after edge4.
            mono=float(row['seq']*(2 if tag=='CSW' else 1)+(3 if tag=='CSW' else 0))
            raw=(tag+','+','.join(str(int(row[k])) for k in fields)+'\n').encode()
            records.append(dict(raw_hex=raw.hex(),epoch=BASE+mono+clock_shift,ts_ms=mono*1000,fragment=False))
    records.sort(key=lambda r:r['ts_ms'])
    (path/'RAW.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in records))
    info=dict(session=identity.split('/')[0],segment=int(identity[-6:]),closed_reason=closed,
        contract=dict(cfg=dict(nhz=16000000)),previous_session=previous,
        started_utc='2027-01-15T08:00:00+00:00',files={},committed_bytes={})
    if compact_pps:
        info['contract']['cfg']['cps'] = 'canonical_pps_v2'
    for name in ['PCSW.CSV','PCPS.CSV','RAW.jsonl']:
        size=(path/name).stat().st_size;info['files'][name]=dict(bytes=size);info['committed_bytes'][name]=size
    atomic_json(path/'manifest.json',info)
    return info


def setup(tmp_path,n=4000,split=1733,*,compact_pps=False):
    settings=Settings(data_dir=tmp_path/'data',runtime_dir=tmp_path/'runtime',archive_dir=None,target_period_s=2.)
    sw,pp=captures(n)
    cut=split*2+3
    write_segment(settings.data_dir,'one/segment-000001',sw.iloc[:split],pp[pp.seq<cut],compact_pps=compact_pps)
    write_segment(settings.data_dir,'one/segment-000002',sw.iloc[split:],pp[pp.seq>=cut],compact_pps=compact_pps)
    return settings,sw,pp


def test_historical_range_crosses_verified_file_rotation_and_chunk(tmp_path):
    settings,sw,pp=setup(tmp_path)
    job=dict(start=BASE,end=BASE+9000,max_points=1000)
    result=calculate(settings,job)
    assert len(result['panels'])==1
    assert result['source_audit'][1]['boundary']=='verified_rotation'
    assert result['counts']['swings']>3900
    assert result['counts']['cycles']>250
    assert len({p['run'] for p in result['cycles']})==1
    assert any(c['first_source']!=c['last_source'] for c in result['cycles'])
    assert min(p['time'] for p in result['swings'])<BASE+100
    assert max(p['time'] for p in result['swings'])>BASE+7800
    assert all(p['raw_receipt_utc']==p['time'] and p['source_row']>=2 for p in result['swings'])
    # A repeat request reuses calibrated chunks and does not refit references.
    again=calculate(settings,job)
    assert again['cycles']==result['cycles'] and again['swings']==result['swings']
    assert again['references']==result['references']
    cut=dict(job,start=BASE+3500,end=BASE+7200)
    selected=calculate(settings,cut)
    assert all(c['start_receipt']>=cut['start'] and c['end_receipt']<=cut['end'] for c in selected['cycles'])
    assert all(cut['start']<=p['time']<=cut['end'] for p in selected['swings'])
    assert selected['references'][0]['offsets_s']==result['references'][0]['offsets_s']


def test_historical_compact_pps_preserves_calibration_and_cached_rotation(tmp_path):
    settings, _, pps = setup(tmp_path, n=420, split=210, compact_pps=True)
    result = calculate(settings, dict(start=BASE, end=BASE+900, max_points=1000))
    assert result['source_audit'][1]['boundary'] == 'verified_rotation'
    assert result['counts']['swings'] > 400
    index = CaptureIndex(settings)
    try:
        audit = index.refresh()
        panel = result['panels'][0]['panel']
        first = dict(zip(CPS_FIELDS, next(index.rows(panel, 'CPS'))['values']))
        assert first['edge_tcb0'] == pps.iloc[0]['edge_tcb0']
        assert all(first[name] is None for name in ('cap16', 'latency16', 'now32'))
        assert audit[1]['boundary'] == 'verified_rotation'
    finally:
        index.close()


@pytest.mark.parametrize('kind',['segment_missing','contract','shutdown','sequence','edge','drop','clock'])
def test_never_join_unverified_rotation_or_capture_break(tmp_path,kind):
    settings,sw,pp=setup(tmp_path,n=900,split=450)
    path=settings.data_dir/'one/segment-000002'
    if kind=='segment_missing':path.rename(path.with_name('segment-000003'));path=path.with_name('segment-000003')
    elif kind in ('sequence','edge','drop'):
        key={'sequence':'seq','edge':'edge0_tcb0','drop':'drop_ir'}[kind]
        sw.loc[450:,key]+=1
        write_segment(settings.data_dir,'one/segment-000002',sw.iloc[450:],pp[pp.seq>=903])
    elif kind=='clock':write_segment(settings.data_dir,'one/segment-000002',sw.iloc[450:],pp[pp.seq>=903],clock_shift=3600)
    info=json.loads((path/'manifest.json').read_text())
    if kind=='contract':info['contract']['cfg']['nhz']=16000001
    if kind=='segment_missing':info['segment']=3
    atomic_json(path/'manifest.json',info)
    if kind=='shutdown':
        first=settings.data_dir/'one/segment-000001/manifest.json';a=json.loads(first.read_text());a['closed_reason']='shutdown';atomic_json(first,a)
    index=CaptureIndex(settings)
    try:
        audit=index.refresh()
        assert audit[1]['boundary']!='verified_rotation'
        assert index.db.execute("SELECT COUNT(DISTINCT panel) FROM captures WHERE tag='CSW'").fetchone()[0]>=2
    finally:index.close()


def test_compressed_archive_hashes_and_active_prefix_integrity(tmp_path):
    settings,_,_=setup(tmp_path,n=500,split=250)
    archive=tmp_path/'archive';source=settings.data_dir/'one/segment-000001';target=archive/'one/segment-000001';target.mkdir(parents=True)
    (target/'manifest.json').write_bytes((source/'manifest.json').read_bytes())
    expected={}
    for name in ['PCSW.CSV','PCPS.CSV','RAW.jsonl']:
        data=gzip.compress((source/name).read_bytes());(target/(name+'.gz')).write_bytes(data)
        expected[name+'.gz']=dict(sha256=hashlib.sha256(data).hexdigest(),bytes=len(data));(source/name).unlink()
    manifest = (target/'manifest.json').read_bytes()
    expected['manifest.json'] = dict(sha256=hashlib.sha256(manifest).hexdigest(), bytes=len(manifest))
    metadata = dict(format_version=2, kind='nano', id='one/segment-000001', files=expected)
    settings=replace(settings,archive_dir=archive)
    index=CaptureIndex(settings)
    try:
        atomic_json(target/'archive.json', dict(format_version=1, id=metadata['id'], files=expected))
        with pytest.raises(ValueError, match='Combined archive requires offline conversion'):
            index.refresh()
        atomic_json(target/'archive.json', metadata)
        assert len(index.refresh())==2
        # A changed previously accepted prefix is not silently recalibrated.
        path=settings.data_dir/'one/segment-000002/RAW.jsonl';data=path.read_text();path.write_text(data.replace(str(BASE+503),str(BASE+504),1))
        with pytest.raises(ValueError,match='prefix changed'):index.refresh()
    finally:index.close()
    path=target/'RAW.jsonl.gz';data=bytearray(path.read_bytes());data[-1]^=1;path.write_bytes(data)
    index=CaptureIndex(settings)
    try:
        with pytest.raises(ValueError,match='hash/size'):index.refresh()
    finally:index.close()


def test_ambiguous_receipt_is_an_error_not_an_invented_timestamp(tmp_path):
    settings,_,_=setup(tmp_path,n=100,split=50)
    path=settings.data_dir/'one/segment-000001/RAW.jsonl'
    path.write_bytes(path.read_bytes()+path.read_bytes().splitlines(keepends=True)[0])
    manifest=path.with_name('manifest.json');info=json.loads(manifest.read_text());info['committed_bytes']['RAW.jsonl']=path.stat().st_size;atomic_json(manifest,info)
    index=CaptureIndex(settings)
    try:
        with pytest.raises(ValueError,match='Ambiguous'):index.refresh()
    finally:index.close()


def test_boot_label_repair_keeps_raw_epochs_and_uses_only_own_monotonic_anchor():
    rows=[dict(epoch=BASE-1000000+i,raw_epoch=BASE-1000000+i,mono=i,offset=i,inferred=False) for i in range(10)]
    for r in rows[4:]:r['epoch']=r['raw_epoch']=BASE+r['mono']
    audit=repair_boot_labels(rows,BASE-30)
    assert audit['records']==4
    assert rows[0]['epoch']==BASE and rows[0]['raw_epoch']==BASE-1000000
    assert rows[0]['inferred'] and not rows[-1]['inferred']
    bad=[dict(epoch=1,raw_epoch=1,mono=i,offset=i) for i in range(5)]
    with pytest.raises(ValueError,match='Unresolved'):repair_boot_labels(bad,BASE)


def test_display_reduction_keeps_extremes_and_separate_runs():
    envelope=Envelope(0,100,32)
    for i in range(1000):envelope.add(dict(time=i/10,period_s=2+(.01 if i==457 else 0),run='a' if i<500 else 'b',seq=i))
    points=envelope.points()
    assert envelope.count==1000 and len(points)<200
    assert any(p['seq']==457 for p in points)
    assert {p['run'] for p in points}=={'a','b'}


def test_missing_source_cannot_leave_stale_cached_captures_in_population(tmp_path):
    settings,_,_=setup(tmp_path,n=900,split=450)
    index=CaptureIndex(settings)
    try:
        index.refresh()
        assert index.db.execute('SELECT COUNT(*) FROM captures').fetchone()[0]>1000
    finally:index.close()
    # An expired/missing manifest is not an invitation to replay cached records.
    path=settings.data_dir/'one/segment-000001/manifest.json';path.unlink()
    index=CaptureIndex(settings)
    try:
        audit=index.refresh()
        assert len(audit)==1 and audit[0]['boundary']!='verified_rotation'
        panel=index.db.execute("SELECT panel FROM captures WHERE source IN (SELECT source_id FROM current_sources) LIMIT 1").fetchone()[0]
        assert all(row['source'].endswith('000002') for row in index.rows(panel,'CSW'))
    finally:index.close()


def test_calibration_cache_is_bound_to_implementation_and_previous_reference(tmp_path,monkeypatch):
    settings,_,_=setup(tmp_path,n=2000,split=1000)
    job=dict(start=BASE,end=BASE+5000,max_points=1000)
    first=calculate(settings,job)
    import pendulum_pi.phase as phase
    native=phase.phase_statistics;calls=[]
    def count(*args,**kwargs):calls.append(1);return native(*args,**kwargs)
    monkeypatch.setattr(phase,'phase_statistics',count)
    assert calculate(settings,job)['counts']==first['counts']
    assert not calls
    monkeypatch.setattr('pendulum_pi.response_history.implementation_signature',lambda:'new-reviewed-implementation')
    assert calculate(settings,job)['counts']==first['counts']
    assert len(calls)==2


def test_expired_legacy_manifest_outside_selected_receipt_window_is_not_ingested(tmp_path):
    settings,_,_=setup(tmp_path,n=900,split=450)
    legacy=settings.data_dir/'old/segment-000001/manifest.json'
    # Format-1 sets have lifecycle dates but no committed-file inventory. Their
    # valid lifecycle end still bounds selection; missing dates are not infinity.
    atomic_json(legacy,dict(format_version=1,session='old',segment=1,
        started_utc='2026-09-01T12:00:00+00:00',closed_utc='2026-09-01T13:00:00+00:00',closed_reason='shutdown'))
    result=calculate(settings,dict(start=BASE,end=BASE+2000,max_points=1000))
    assert len(result['source_audit'])==2
    assert result['counts']['swings']>800
    # Selecting the legacy window must report unavailable evidence explicitly.
    index=CaptureIndex(settings)
    try:
        with pytest.raises(ValueError,match='Missing retained capture evidence'):
            index.refresh(start=1788264000,end=1788267600)
    finally:index.close()


def test_empty_bootstrap_segment_does_not_hide_same_session_clock_repair(tmp_path):
    settings=Settings(data_dir=tmp_path/'data',runtime_dir=tmp_path/'run',archive_dir=None)
    sw,pp=captures(500)
    write_segment(settings.data_dir,'before/segment-000001',sw,pp,closed='shutdown')
    write_segment(settings.data_dir,'after/segment-000000',sw.iloc[:0],pp.iloc[:0],closed='new_contract',previous='before')
    empty=settings.data_dir/'after/segment-000000/manifest.json'
    info=json.loads(empty.read_text());info['committed_bytes']=None;atomic_json(empty,info)
    write_segment(settings.data_dir,'after/segment-000001',sw,pp,closed='rotation',previous='before',clock_shift=2000)
    path=settings.data_dir/'after/segment-000001/RAW.jsonl'
    rows=[json.loads(line) for line in path.read_text().splitlines()]
    for row in rows[:44]:row['epoch']-=1000000
    path.write_text(''.join(json.dumps(row)+'\n' for row in rows))
    manifest=path.with_name('manifest.json');info=json.loads(manifest.read_text());info['committed_bytes']['RAW.jsonl']=path.stat().st_size;atomic_json(manifest,info)
    index=CaptureIndex(settings)
    try:
        audit=index.refresh()
        repaired=[a['clock_repair'] for a in audit if a['clock_repair']]
        assert len(repaired)==1 and repaired[0]['records']==44
        assert index.db.execute('SELECT COUNT(*) FROM captures WHERE inferred=1').fetchone()[0]==44
        assert all(raw<corrected for raw,corrected in index.db.execute('SELECT raw_epoch,epoch FROM captures WHERE inferred=1'))
    finally:index.close()


def test_isolated_index_waits_for_maintenance_and_finishes_same_job(tmp_path):
    import threading
    from pendulum_pi.storage import storage_lock
    settings,_,_=setup(tmp_path,n=100,split=50)
    entered,done=threading.Event(),threading.Event();results=[];errors=[]
    def work():
        index=CaptureIndex(settings)
        try:
            entered.set();results.extend(index.refresh())
        except Exception as error:errors.append(error)
        finally:index.close();done.set()
    with storage_lock(settings.data_dir,exclusive=True):
        worker=threading.Thread(target=work);worker.start()
        assert entered.wait(2)
        assert not done.wait(.1),'The same queued calculation should wait, not fail when maintenance owns the lock'
        assert request_response(settings,BASE,BASE+100)['state']=='unavailable','Read-only lookup stays independent of the storage lock'
    assert done.wait(5)
    worker.join()
    assert not errors and len(results)==2


def test_pps_support_range_uses_receipt_index_without_rescanning_whole_panel(tmp_path):
    settings,_,_=setup(tmp_path,n=900,split=450)
    index=CaptureIndex(settings)
    try:
        index.refresh()
        panel=index.db.execute("SELECT panel FROM captures WHERE tag='CSW' LIMIT 1").fetchone()[0]
        expected=[r for r in index.rows(panel,'CPS') if 500<=r['mono']<=700]
        statements=[];index.db.set_trace_callback(statements.append)
        selected=list(index.rows(panel,'CPS',mono_start=500,mono_end=700))
        index.db.set_trace_callback(None)
        assert selected==expected and len(selected)==201
        sql=next(q for q in statements if q.startswith('SELECT sources.identity'))
        plan=' '.join(r[-1] for r in index.db.execute('EXPLAIN QUERY PLAN '+sql))
        assert 'cps_receipt_ranges' in plan and 'mono' in plan
    finally:index.close()
