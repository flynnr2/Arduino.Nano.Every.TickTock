"""Synthetic event, location, network-budget and independently timed seam regressions."""
from contextlib import contextmanager
from io import BytesIO
import json
import math
from urllib.error import HTTPError
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from pendulum_analysis.seismic.store import Store,Archive,coordinates,validate_config
from pendulum_analysis.seismic.sources import gps_location,resolve_location,geocode,stations,catalogue
from pendulum_analysis.seismic.compare import compare,station_minutes
from pendulum_analysis.seismic.watch import refresh

SITE=dict(latitude=50.,longitude=2.,label='Synthetic site',source='address')


class Response(BytesIO):
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def test_private_store_and_stable_reuse_no_repeat_http(tmp_path):
    store=Store(tmp_path/'cache');calls=[]
    def opener(req,timeout):calls.append(req.full_url);assert req.headers['User-agent'].startswith('Pendulum');return Response(b'example')
    a=Archive(store,opener=opener,sleep=lambda n:None,now=lambda:100000)
    url='https://data.raspberryshake.org/test'
    assert a.get(url)[0]==a.get(url)[0]==b'example'
    assert len(calls)==1
    assert (store.root.stat().st_mode&0o777)==0o700
    assert (store.root/'budget.json').stat().st_mode&0o777==0o600
    meta=list((store.root/'http').glob('*.json'))[0]
    assert not list((store.root/'http').glob('*.body'))
    body=meta.with_suffix('.body');body.write_bytes(b'corrupt')
    b=Archive(store,opener=opener,sleep=lambda n:None,now=lambda:100000)
    b.get(url);assert len(calls)==2 and not body.exists()


def test_retry_after_survives_restart_and_cache_error_expires(tmp_path):
    s=Store(tmp_path);clock=[100000];calls=[]
    def fail(req,timeout):calls.append(1);raise HTTPError(req.full_url,429,'rate',{'Retry-After':'7200'},None)
    a=Archive(s,now=lambda:clock[0],opener=fail,sleep=lambda _:None)
    with pytest.raises(ValueError):a.get('https://data.raspberryshake.org/test')
    assert s.read('budget.json')['cooldown_until']==107200
    clock[0]+=3601
    with pytest.raises(ValueError):Archive(s,now=lambda:clock[0],opener=fail).get('https://data.raspberryshake.org/test')
    assert len(calls)==1
    clock[0]+=4000
    a.opener=lambda *a,**k:Response(b'good')
    assert a.get('https://data.raspberryshake.org/test')[0]==b'good'


def test_byte_budget_and_missing_records_not_global_retry(tmp_path):
    s=Store(tmp_path);s.save_config(dict(max_download_mb_per_day=1))
    def missing(req,timeout):raise HTTPError(req.full_url,404,'no data',{},None)
    a=Archive(s,now=lambda:100000,opener=missing,sleep=lambda _:None)
    assert a.get('https://data.raspberryshake.org/missing')[0]==b''
    assert not s.read('budget.json').get('cooldown_until')
    a.opener=lambda *a,**k:Response(b'x'*(1024**2+1))
    with pytest.raises(ValueError):a.get('https://data.raspberryshake.org/too-big')
    assert s.read('budget.json')['bytes']==1024**2+1


@pytest.mark.parametrize('latitude,longitude',[(True,0),(float('nan'),0),(91,0),(0,181)])
def test_invalid_location(latitude,longitude):
    with pytest.raises(ValueError):coordinates(latitude,longitude)


def test_fresh_gps_and_address_priority():
    gps=dict(active=1,tpv=[dict(mode=3,lat=51.,lon=3.,time='2001-02-03T12:00:00Z')])
    now=pd.Timestamp('2001-02-03T12:00:10Z').timestamp()
    fix=gps_location(gps,now);assert fix['source']=='gps'
    assert gps_location(gps,now+100) is None
    cfg=validate_config(dict(location_mode='address',location=SITE))
    assert resolve_location(cfg,fix)==SITE
    assert resolve_location(validate_config({}),fix)==fix


def test_address_lookup_is_cached_and_does_not_choose_ambiguous_match(tmp_path):
    features={'features':[{'geometry':{'coordinates':[2,50]},'properties':{'name':'Synthetic place','country':'Example'}}]*2}
    count=[]
    def opener(*a,**k):count.append(1);return Response(json.dumps(features).encode())
    a=Archive(Store(tmp_path),opener=opener,sleep=lambda _:None,now=lambda:100000)
    assert len(geocode('Synthetic address',a))==2
    geocode('Synthetic address',a);assert len(count)==1


def test_catalogue_filters_near_small_and_distant_large_and_rejects_path_ids():
    def event(i,mag,lat):return dict(id=i,properties=dict(mag=mag,time=100000000,place='synthetic'),geometry=dict(coordinates=[2,lat,10]))
    payload=dict(features=[event('near',2.5,50.1),event('distant-small',3,10),event('distant-big',6,10),event('../bad',7,10)])
    class A:
        def get(self,*a,**kw):return json.dumps(payload).encode(),{}
    selected,_=catalogue(SITE,100001,A())
    assert {e['id'] for e in selected}=={'near','distant-big'}


def test_comparison_never_spans_reset_or_missing_minute():
    t=pd.date_range('2026-01-01',periods=300,freq='min',tz='UTC')
    clock=pd.DataFrame(dict(period_rms_us=np.ones(300),run=['a']*160+['b']*140,n=30),index=t)
    station=pd.DataFrame(dict(velocity_rms_um_s=np.ones(300)),index=t)
    w=[dict(family='P',start=t[158].timestamp(),end=t[163].timestamp())]
    assert compare(clock,station,w)['status']=='insufficient data'
    clock['run']='one';station.loc[t[161],'velocity_rms_um_s']=np.nan
    assert compare(clock,station,w)['status']=='insufficient data'
    result=compare(clock,station.fillna(1),w)
    assert result['status']=='no clear clock response'
    assert result['tests'][0]['p_background']==1
    # Chart clips to the actual station window, not first rows of the clock's whole history.
    small=station.iloc[180:200]
    assert compare(clock,small,w)['chart'][0]['utc']==t[180].isoformat()


def test_no_location_does_not_request_external_data(tmp_path):
    s=Store(tmp_path);s.save_config(dict(enabled=True))
    class A:
        def get(self,*a,**k):pytest.fail('network request without location')
    assert refresh(s,A(),None,None,now=100000)['state']=='waiting'


def test_seismic_waveform_keeps_post_gap_sample_grid(tmp_path):
    obspy=pytest.importorskip('obspy')
    from obspy.core.inventory import Inventory,Network,Station,Channel,Site,Response
    rate=100;start=obspy.UTCDateTime('2026-01-01T00:00:00Z')
    traces=[]
    for offset in [0,1000.003]:
        tr=obspy.Trace((np.sin(np.arange(80000)*.1)*10000).astype(np.int32))
        tr.stats.update(dict(network='XX',station='TEST',location='00',channel='EHZ',sampling_rate=rate,starttime=start+offset));traces.append(tr)
    stream=obspy.Stream(traces);raw=BytesIO();stream.write(raw,format='MSEED')
    channel=Channel(code='EHZ',location_code='00',latitude=50,longitude=2,elevation=0,depth=0,sample_rate=rate,
        response=Response.from_paz(zeros=[0,0],poles=[-3+3j,-3-3j],stage_gain=1000,input_units='M/S',output_units='COUNTS'))
    inventory=Inventory([Network('XX',stations=[Station('TEST',50,2,0,channels=[channel],site=Site('Synthetic'))])],'Synthetic')
    response=BytesIO();inventory.write(response,format='STATIONXML')
    with pytest.raises(ValueError,match='incomplete coverage'):
        station_minutes(raw.getvalue(),response.getvalue(),start.timestamp,start.timestamp+1800,'raspberryshake')
    # Original grids must remain exact; the regression is also enforced inside station_minutes.
    one=BytesIO();obspy.Stream([traces[0]]).write(one,format='MSEED')
    frame,evidence=station_minutes(one.getvalue(),response.getvalue(),start.timestamp+180,start.timestamp+620,'raspberryshake')
    assert evidence['raw_coverage_fraction']==1
    assert frame.velocity_rms_um_s.notna().any()


def test_worker_lock_excludes_second_fetcher(tmp_path):
    a,b=Store(tmp_path),Store(tmp_path)
    with a.lock():
        with pytest.raises(BlockingIOError):
            with b.lock():pytest.fail('second worker entered')


def test_budget_attempts_do_not_repeat_after_worker_restart(tmp_path,monkeypatch):
    import pendulum_analysis.seismic.watch as watch
    s=Store(tmp_path);s.save_config(dict(enabled=True,location_mode='address',location=SITE,max_events_per_day=1))
    now=1000000.;calls=[]
    monkeypatch.setattr(watch,'catalogue',lambda *a:([dict(id='synthetic1',origin_epoch=now-10000,magnitude=6,place='Synthetic',origin_utc='Synthetic')],{}))
    monkeypatch.setattr(watch,'arrivals',lambda *a:[dict(family='P',start=now-9000,end=now-8000,arrival_epoch=now-8500)])
    def missing(*a):calls.append(1);return [],{}
    monkeypatch.setattr(watch,'stations',missing)
    class A:pass
    first=refresh(s,A(),None,None,now=now)
    second=refresh(Store(tmp_path),A(),None,None,now=now+10)
    assert len(calls)==1
    assert first['events'][0]['status']=='insufficient data'
    assert 'deferred' in second['events'][0]['message']


def test_offline_report_keeps_capture_and_phase_identity_across_a_reset(tmp_path,monkeypatch):
    from pendulum_analysis.seismic.report import attach
    from pendulum_analysis.suite.common import fingerprint
    import hashlib
    monkeypatch.setattr('urllib.request.urlopen',lambda *a,**k:pytest.fail('offline report used network'))
    folder=tmp_path/'report';(folder/'csv').mkdir(parents=True);source=tmp_path/'input';source.mkdir()
    n=7200;when=981201600+np.arange(n)*2
    frame=pd.DataFrame(dict(source_row=np.arange(n)+2,seq=np.tile(np.arange(3600)+1,2),epoch=np.repeat([0,1],3600),calibrated_valid=True,
        full_pps_s=2+np.sin(np.arange(n))*.00001,elapsed_cycles=np.arange(n)*32000000,phase15=np.arange(n)%15))
    path=folder/'csv/swing_intervals.csv.gz';frame.to_csv(path,index=False)
    (source/'PCSW.CSV').write_text('Synthetic source witness')
    pd.DataFrame(dict(source_row=frame.source_row,seq=frame.seq,selection_epoch=when,source_session='synthetic')).to_csv(source/'PCSW_provenance.csv',index=False)
    summary=dict(complete=True,schema='pendulum-clock-swing-suite.v1',swings={},settings={},provenance=dict(inputs=dict(pcsw=fingerprint(source/'PCSW.CSV'))))
    (folder/'summary.json').write_text(json.dumps(summary));(folder/'report.html').write_text('<html><h1>Synthetic report</h1></html>')
    w=dict(family='P',start=int(when[3590]),end=int(when[3620]),arrival_epoch=int(when[3600]))
    station=[dict(utc=pd.Timestamp(t,unit='s',tz='UTC').isoformat(),velocity_rms_um_s=1.) for t in range(int(w['start']//60*60),int(w['end'])+60,60)]
    event=dict(id='synthetic',magnitude=5,place='Synthetic',origin_utc='Synthetic',status='cached',windows=[w],station_minutes=station)
    context=tmp_path/'context.json';context.write_text(json.dumps(dict(schema='pendulum-earthquake-watch.v1',events=[event])))
    original=path.read_bytes();result=attach(folder,context)
    assert result['events'][0]['status']=='insufficient data'
    assert path.read_bytes()==original
    assert pd.read_csv(path).phase15.equals(frame.phase15)
    assert 'seismic/report.html' in (folder/'report.html').read_text()
    saved=json.loads((folder/'seismic/context.json').read_text())
    assert 'station_minutes' not in saved['events'][0] and 'chart' not in saved['events'][0]
    assert result['clock_provenance'][0]['intervals']['sha256']==hashlib.sha256(original).hexdigest()


def test_missing_archive_data_is_rechecked_after_bounded_negative_cache(tmp_path):
    s=Store(tmp_path);now=[100000];responses=[b'',b'arrived later'];calls=[]
    def opener(*a,**kw):calls.append(1);return Response(responses.pop(0))
    a=Archive(s,now=lambda:now[0],opener=opener,sleep=lambda _:None)
    url='https://data.raspberryshake.org/late-archive'
    assert a.get(url)[0]==b''
    now[0]+=100;assert a.get(url)[0]==b'' and len(calls)==1
    now[0]+=86400;assert a.get(url)[0]==b'arrived later' and len(calls)==2


def test_raw_waveforms_are_processed_without_a_disk_archive(tmp_path):
    s=Store(tmp_path);a=Archive(s,now=lambda:100000,opener=lambda *a,**k:Response(b'synthetic waveform'),sleep=lambda _:None)
    raw,witness=a.get('https://data.raspberryshake.org/fdsnws/dataselect/1/query?station=TEST')
    assert raw==b'synthetic waveform' and witness['raw_waveform_retained'] is False
    assert not list((s.root/'http').glob('*.body'))
    s.prune();assert not list((s.root/'http').glob('*.json'))


def test_ram_summary_survives_clock_failure_without_refetch(tmp_path,monkeypatch):
    import pendulum_analysis.seismic.watch as watch
    import pendulum_analysis.seismic.compare as comparison
    s=Store(tmp_path);s.save_config(dict(enabled=True,location_mode='address',location=SITE))
    now=1000000.;event=dict(id='synthetic',origin_epoch=now-10000,origin_utc='Synthetic',magnitude=6,place='Synthetic')
    w=dict(family='P',start=now-9000,end=now-8400,arrival_epoch=now-8700)
    monkeypatch.setattr(watch,'catalogue',lambda *a:([event],{}));monkeypatch.setattr(watch,'arrivals',lambda *a:[w])
    monkeypatch.setattr(watch,'stations',lambda *a:([dict(network='XX',station='TEST',location='00',channel='EHZ',distance_km=1)],{}))
    calls=[]
    monkeypatch.setattr(watch,'waveform',lambda *a:(calls.append(1) or b'raw',b'response',[]))
    t=pd.date_range(pd.Timestamp(w['start']-600,unit='s',tz='UTC').floor('min'),pd.Timestamp(w['end']+600,unit='s',tz='UTC').ceil('min'),freq='min')
    station=pd.DataFrame(dict(velocity_rms_um_s=np.ones(len(t))),index=t)
    monkeypatch.setattr(comparison,'station_minutes',lambda *a,**k:(station,dict(band_hz=[.5,2])))
    def unavailable(*args):raise ValueError('Clock history temporarily unavailable')
    first=refresh(s,object(),None,unavailable,now=now)
    assert first['events'][0]['station_minutes'] and len(calls)==1
    ct=pd.date_range(t[0]-pd.Timedelta(hours=3),t[-1],freq='min')
    clock=pd.DataFrame(dict(period_rms_us=np.ones(len(ct)),run='one',n=30),index=ct)
    assert 'station_minutes' not in s.read('snapshot.json')['events'][0]
    second=refresh(s,object(),None,lambda *a:(clock,'Synthetic clock'),now=now+10,working=first)
    assert second['events'][0]['status']=='no clear clock response' and len(calls)==1
    assert second['retention']['raw_waveforms'] is False
    # A restart can reuse the saved outcome, but never claim to have a trace.
    third=refresh(s,object(),None,lambda *a:pytest.fail('Recomputed without samples'),now=now+20)
    assert third['events'][0]['status']=='no clear clock response'
    assert third['events'][0]['trace_unavailable'] and len(calls)==1
    assert 'station_minutes' not in third['events'][0]


def test_legacy_samples_are_removed_and_current_result_has_a_small_budget(tmp_path):
    from pendulum_analysis.seismic.watch import _trim
    s=Store(tmp_path)
    for i in range(10):
        s.write(f'http/{i}.json',dict(url='https://example.invalid/metadata',bytes=200000))
        (s.root/'http'/f'{i}.body').write_bytes(b'x'*200000)
    events=[]
    for i in range(40):
        eid=f'synthetic{i}'
        events.append(dict(id=eid,origin_epoch=i,chart=['x'*40000]))
        s.write(f'derived/{i}.json',dict(event_id=eid,summary='y'*20000))
        s.write(f'evidence/{eid}.json',dict(witness='z'*10000))
    result=dict(events=events);_trim(s,result)
    assert len(result['events'])<=30 and result['events'][0]['id']=='synthetic39'
    assert len(json.dumps(result).encode())+sum(p.stat().st_size for d in ['derived','evidence'] for p in (s.root/d).glob('*'))<=1024**2
    assert sum(p.stat().st_size for p in (s.root/'http').glob('*'))<=1024**2
    assert not list((s.root/'http').glob('*.body'))
    assert not list((s.root/'derived').glob('*'))


def test_prune_removes_orphaned_legacy_response_without_metadata(tmp_path):
    s=Store(tmp_path);(s.root/'http').mkdir();orphan=s.root/'http/orphan.body';orphan.write_bytes(b'legacy samples')
    s.prune();assert not orphan.exists()


def test_current_context_is_shared_in_ram_and_saved_result_has_no_sample_series(tmp_path):
    from pendulum_analysis.seismic.transient import MemoryContext,read_current,result_record
    context=dict(schema='pendulum-earthquake-watch.v1',events=[dict(id='synthetic',status='no clear clock response',
        station_minutes=[dict(utc='Synthetic',velocity_rms_um_s=1)],chart=[dict(station_um_s=1,clock_us=2)])])
    server=MemoryContext(tmp_path/'current.sock').start()
    try:
        server.publish(context)
        assert read_current(server.path)==read_current(server.path)==context
        assert server.path.is_socket()
        saved=result_record(context)
        assert saved['events'][0]['status']=='no clear clock response'
        assert 'station_minutes' not in saved['events'][0] and 'chart' not in saved['events'][0]
        assert context['events'][0]['station_minutes']  # Sanitizing a result does not alter active RAM data.
    finally:server.close()
    assert not server.path.exists()
