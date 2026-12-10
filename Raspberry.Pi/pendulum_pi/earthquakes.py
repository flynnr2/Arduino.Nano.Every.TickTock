"""Offline-only earthquake helpers; the Pi has no supervisor or worker entry point."""
import hashlib
import json
import math
import re
import time
import uuid

from pendulum_analysis.seismic.store import Store, Archive, validate_config
from pendulum_analysis.seismic.transient import read_current, result_record
from pendulum_analysis.seismic.sources import geocode, gps_location, distance_km, resolve_location


def watch_store(settings):
    return Store(settings.data_dir/'.earthquake-watch')


def queue_lookup(settings, address):
    if not isinstance(address,str) or not 3 <= len(address.strip()) <= 300 or any(ord(c)<32 for c in address):
        raise ValueError('Enter an address or postcode, up to 300 characters')
    store=watch_store(settings);pending=list((store.root/'jobs').glob('*.json'))
    if len(pending)>=3:raise ValueError('Location lookup queue is busy')
    key=hashlib.sha256(address.strip().encode()).hexdigest()[:24]
    if store.read('lookups/'+key+'.json',{}).get('state')=='ready':return dict(job=key,state='ready')
    store.write('jobs/'+key+'.json',dict(address=address.strip()))
    return dict(job=key,state='queued')


def private_status(settings, job=None):
    store=watch_store(settings)
    result=dict(settings=store.config(),gps=store.read('gps.json'))
    if job:
        if not re.fullmatch(r'[a-f0-9]{24}',job):raise ValueError('Invalid lookup identifier')
        result['lookup']=store.read('lookups/'+job+'.json',dict(state='queued'))
    return result


def public_status(settings):
    store=watch_store(settings);cfg=store.config();snapshot=store.read('snapshot.json',{})
    try:
        current=read_current(settings.runtime_dir/'earthquake-context.sock')
        if current.get('schema')=='pendulum-earthquake-watch.v1':snapshot=current
    except (OSError,ValueError):pass
    # Do not expose the user's address, exact site coordinates or request URLs.
    result=dict(snapshot,enabled=cfg['enabled'],location_mode=cfg['location_mode'])
    result.setdefault('state','waiting' if cfg['enabled'] else 'disabled')
    result.setdefault('events',[])
    gps=store.read('gps.json')
    result['gps_position_state']=gps.get('state') if gps else 'unavailable'
    result['gps_position_age_seconds']=max(0,time.time()-gps['sampled_epoch']) if gps else None
    for e in result['events']:e.pop('priority',None)
    health=store.read('health.json',{})
    result['worker_stale']=not (0<=time.time()-health.get('epoch',0)<120)
    if health.get('state')=='error' and cfg['enabled']:
        result.update(state='unavailable',message=health.get('message','Earthquake worker needs attention'))
    if not cfg['enabled']:result.update(state='disabled',message='Earthquake watch is off.')
    if snapshot.get('settings_hash')!=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest():
        result.update(state='waiting' if cfg['enabled'] else 'disabled',events=[],message='Waiting for the saved earthquake worker.')
    return result


def history_clock(settings,start,end):
    """The dashboard uses its saved 300-period means, explicitly not raw period timing."""
    import numpy as np
    import pandas as pd
    from .history import query_history
    points=[];cursor=start
    while cursor<end:
        stop=min(end,cursor+2*3600)
        result=query_history(settings.data_dir,cursor,stop,series=['window_period_s'],max_points=1200)
        if result['reduced']:
            raise ValueError('Saved history was reduced; use an offline period report for this comparison')
        points.extend(result['points']);cursor=stop
    points=list({(p['time'],p['session'],p['segment']):p for p in points}.values())
    rows=[]
    for p in points:
        if p.get('source')!='serial' or p.get('gap_reason') or p.get('quality',{}).get('window_learning',True):continue
        value=p.get('window_period_s')
        if value is not None:rows.append(dict(utc=pd.Timestamp(p['time'],unit='s',tz='UTC'),value=value*1e6,run=p['segment']))
    if not rows:return pd.DataFrame(columns=['period_rms_us','n','run']), 'Saved 300-period mean; insufficient history'
    f=pd.DataFrame(rows).set_index('utc').sort_index();frames=[]
    for name,g in f.groupby('run',sort=False):
        # An omitted/invalid interval remains a boundary, even inside one segment.
        split=g.index.to_series().diff().gt(pd.Timedelta(seconds=30)).cumsum()
        for sub,z in g.groupby(split,sort=False):
            residual=z.value-z.value.rolling('2h',center=True,min_periods=60).median()
            n=residual.resample('min').count();rms=np.sqrt((residual**2).resample('min').mean()).where(n>=4)
            frames.append(pd.DataFrame(dict(period_rms_us=rms,n=n,run=str(name)+':'+str(sub))))
    f=pd.concat(frames).sort_index();f=f.loc[~f.index.duplicated(keep=False)]
    return f,'Saved 300-period mean residual RMS; approximately ten-minute averaging, not individual periods'


def process_once(settings, *, now=None, archive=None, gps_report=None, memory=None):
    now=time.time() if now is None else now;store=watch_store(settings);archive=archive or Archive(store)
    gps=gps_location(gps_report,now)
    if gps:
        old=store.read('auto-location.json')
        if old and distance_km(old,gps)<1:gps=old
        else:store.write('auto-location.json',gps)
        store.write('last-fix.json',dict(epoch=now,location=gps))
        store.write('gps.json',dict(location=gps,sampled_epoch=now,state='fresh',age_seconds=0))
    else:
        last=store.read('last-fix.json')
        gps=last.get('location') if last else None
        store.write('gps.json',dict(location=gps,sampled_epoch=last['epoch'],state='held_over',age_seconds=max(0,now-last['epoch'])) if last else None)
    jobs=sorted((store.root/'jobs').glob('*.json'))
    for path in jobs[:1]:
        request=store.read('jobs/'+path.name,{})
        try:result=dict(state='ready',candidates=geocode(request.get('address'),archive))
        except (ValueError,OSError,KeyError,TypeError) as error:result=dict(state='unavailable',error=str(error))
        store.write('lookups/'+path.name,result);path.unlink(missing_ok=True)
    # Keep bounded, private lookup results; browsers do not submit repeated network queries.
    lookups=sorted((store.root/'lookups').glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    for path in lookups[10:]:path.unlink(missing_ok=True)
    cfg=store.config();cfg_hash=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest()
    schedule=store.read('schedule.json',{})
    location_hash=hashlib.sha256(json.dumps(resolve_location(cfg,gps),sort_keys=True).encode()).hexdigest()
    if cfg['enabled'] and (schedule.get('settings_hash')!=cfg_hash or schedule.get('location_hash')!=location_hash or now>=schedule.get('next_epoch',0)):
        from pendulum_analysis.seismic.watch import refresh
        # Save schedule before networking, so crashes cannot create a retry storm.
        store.write('schedule.json',dict(settings_hash=cfg_hash,location_hash=location_hash,next_epoch=now+86400))
        result=refresh(store,archive,gps,lambda a,b:history_clock(settings,a,b),now=now,working=memory.read() if memory else None)
        result['settings_hash']=cfg_hash;result['gps_position_state']=(store.read('gps.json') or {}).get('state','unavailable')
        if memory:memory.publish(result)
        store.write('snapshot.json',result_record(result))
    snapshot=store.read('snapshot.json')
    if snapshot:store.write('snapshot.json',result_record(snapshot))
    store.prune()
    store.write('health.json',dict(epoch=now,state='running'))
