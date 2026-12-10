"""The dashboard never makes upstream requests; location persistence is separate from capture."""
from dataclasses import replace
import json
import time
from pathlib import Path
import pytest
from pendulum_pi.config import Settings,save_settings
from pendulum_pi.web import create_app
from pendulum_pi.earthquakes import process_once,watch_store,public_status

TOKEN='synthetic-earthquake-test-administrator'


def setup(tmp_path):
    settings=Settings(data_dir=tmp_path/'data',runtime_dir=tmp_path/'runtime',api_token=TOKEN)
    settings.data_dir.mkdir();settings.runtime_dir.mkdir();path=tmp_path/'config.json';save_settings(path,settings)
    app=create_app(path);app.testing=True
    return settings,app.test_client(),path


def test_earthquake_http_routes_are_absent_and_never_fetch(tmp_path,monkeypatch):
    settings,client,_=setup(tmp_path)
    monkeypatch.setattr('urllib.request.urlopen',lambda *a,**k:pytest.fail('upstream request from HTTP'))
    headers={'Authorization':'Bearer '+TOKEN}
    assert client.get('/api/earthquakes').status_code==404
    for action in ('lookup','config','private'):
        assert client.post('/api/earthquakes/'+action,json={},headers=headers).status_code==404
    assert not (settings.data_dir/'.earthquake-watch').exists()


def test_gps_holdover_survives_missing_fixes_and_new_store(tmp_path):
    settings,_,_=setup(tmp_path);now=981201610
    gps=dict(active=1,tpv=[dict(mode=3,lat=50,lon=2,time='2001-02-03T12:00:00Z')])
    # No scheduled fetch occurs while disabled, but GPS is saved durably.
    process_once(settings,now=now,gps_report=gps)
    assert watch_store(settings).read('gps.json')['state']=='fresh'
    process_once(settings,now=now+86400,gps_report=None)
    held=watch_store(settings).read('gps.json')
    assert held['state']=='held_over' and held['age_seconds']==86400
    assert held['location']['latitude']==50
    process_once(settings,now=now+172800,gps_report=dict(active=1,tpv=[]))
    assert watch_store(settings).read('gps.json')['sampled_epoch']==now


def test_pi_has_no_earthquake_supervisor_or_resident_entry_point():
    from pendulum_pi import earthquakes
    assert not hasattr(earthquakes, 'EarthquakeProcess')
    assert not hasattr(earthquakes, 'main')


def test_first_gps_fix_triggers_discovery_without_waiting_a_day(tmp_path,monkeypatch):
    settings,_,_=setup(tmp_path);watch_store(settings).save_config(dict(enabled=True));seen=[]
    def refresh(store,archive,gps,clock_loader,now,**kwargs):seen.append(gps);return dict(state='waiting',events=[])
    monkeypatch.setattr('pendulum_analysis.seismic.watch.refresh',refresh)
    now=981201600
    process_once(settings,now=now,gps_report=None)
    gps=dict(active=1,tpv=[dict(mode=3,lat=50,lon=2,time='2001-02-03T12:00:00Z')])
    process_once(settings,now=now+10,gps_report=gps)
    assert len(seen)==2 and seen[0] is None and seen[1]['latitude']==50
    process_once(settings,now=now+60,gps_report=None)
    assert len(seen)==2  # Last valid position survives; no repeated discovery/fetch.


def test_private_cache_is_outside_recording_file_routes(tmp_path):
    settings,client,_=setup(tmp_path);store=watch_store(settings)
    store.write('settings.json',dict(location='private synthetic address'))
    assert store.root.name=='.earthquake-watch'
    # Hidden path components cannot be walked by the recording download API.
    assert client.get('/api/files?path=.earthquake-watch').status_code==404
    assert client.get('/api/file/.earthquake-watch/settings.json').status_code==404


def test_saved_history_minutes_keep_time_gaps_and_clock_segments(tmp_path,monkeypatch):
    import math
    from pendulum_pi.earthquakes import history_clock
    settings,_,_=setup(tmp_path);start=981201600
    points=[]
    for i in range(1440):
        if 700<=i<720:continue
        points.append(dict(time=start+i*10,session='synthetic',segment='before' if i<1000 else 'after',
            source='serial',gap_reason=None,quality=dict(window_learning=False),window_period_s=2+math.sin(i/30)*1e-5))
    calls=[]
    def query(root,a,b,**kwargs):
        calls.append((a,b));return dict(reduced=False,points=[p for p in points if a<=p['time']<=b])
    monkeypatch.setattr('pendulum_pi.history.query_history',query)
    frame,kind=history_clock(settings,start,start+14400)
    assert len(calls)==2 and all(b-a<=7200 for a,b in calls)
    assert frame.run.nunique()==3  # Time gap plus distinct recorded continuity segment.
    assert frame.period_rms_us.notna().sum()>180
    assert '300-period' in kind and 'not individual' in kind
    assert frame.index.is_unique


def test_offline_helpers_read_ram_but_durable_snapshot_omits_seismic_series(tmp_path,monkeypatch):
    from pendulum_analysis.seismic.transient import MemoryContext
    settings,client,_=setup(tmp_path);store=watch_store(settings);store.save_config(dict(enabled=True))
    def refresh(*args,**kwargs):
        return dict(schema='pendulum-earthquake-watch.v1',state='ready',events=[dict(id='synthetic',
            status='no clear clock response',station_minutes=[dict(utc='Synthetic',velocity_rms_um_s=1)],
            chart=[dict(clock_us=2,station_um_s=1)])])
    monkeypatch.setattr('pendulum_analysis.seismic.watch.refresh',refresh)
    server=MemoryContext(settings.runtime_dir/'earthquake-context.sock').start()
    try:
        process_once(settings,memory=server)
        assert 'station_minutes' not in store.read('snapshot.json')['events'][0]
        assert 'chart' not in store.read('snapshot.json')['events'][0]
        monkeypatch.setattr('urllib.request.urlopen',lambda *a,**k:pytest.fail('Page fetched external data'))
        assert public_status(settings)['events'][0]['station_minutes']
        assert public_status(settings)['events'][0]['chart']
    finally:server.close()
    fallback=public_status(settings)['events'][0]
    assert fallback['status']=='no clear clock response' and fallback['trace_unavailable']
    assert 'station_minutes' not in fallback and 'chart' not in fallback
