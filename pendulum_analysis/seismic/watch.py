"""Daily event comparisons with no retained raw seismic waveforms."""
import hashlib
import json
import time
from . import SCHEMA
from .store import utc
from .transient import result_record
from .sources import arrivals, catalogue, stations, waveform, resolve_location


def context_key(config, location):
    value=dict(location=location,provider=config['provider'],station=config['station'],algorithm=1)
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def _compare_saved(event, ground, loader):
    import pandas as pd
    from .compare import compare
    event.update(ground)
    frame=pd.DataFrame(ground['station_minutes']);frame['utc']=pd.to_datetime(frame.utc,utc=True);frame=frame.set_index('utc')
    clock,kind=loader(ground['analysis_start']-3*3600,ground['analysis_end'])
    event.update(compare(clock,frame,ground['windows'],kind=kind))
    event.pop('message',None)


def _trim(store,result):
    events=sorted(result['events'],key=lambda e:e['origin_epoch'],reverse=True)[:30]
    result['events']=events;files=[]
    for p in (store.root/'evidence').glob('*.json'):files.append((p.stem,p,p.stat().st_size))
    for p in (store.root/'derived').glob('*.json'):
        files.append((store.read('derived/'+p.name,{}).get('event_id'),p,p.stat().st_size))
    while events:
        ids={e['id'] for e in events}
        size=len(json.dumps(result).encode())+sum(n for event_id,p,n in files if event_id in ids)
        if size<=1024**2:break
        events.pop()
    ids={e['id'] for e in events}
    for event_id,p,n in files:
        if event_id not in ids:p.unlink()
    store.prune()


def refresh(store, archive, gps, clock_loader, *, now=None, working=None):
    now=time.time() if now is None else now
    config=store.config();location=resolve_location(config,gps);previous=working or store.read('snapshot.json',{})
    if not config['enabled']:
        result=dict(schema=SCHEMA,state='disabled',events=[],message='Earthquake watch is off.')
        store.write('snapshot.json',result_record(result));return result
    if location is None:
        result=dict(previous,state='waiting',message='Waiting for GPS or a saved location.',gps_available=False)
        store.write('snapshot.json',result_record(result));return result
    key=context_key(config,location);cutoff=int(now//3600)*3600-3600
    result=dict(schema=SCHEMA,state='ready',context_key=key,generated_utc=utc(now),data_through_utc=utc(cutoff),
        location_source=location['source'],gps_available=gps is not None,events=[],
        retention=dict(raw_waveforms=False,persistent_external_series=False,current_working_data='RAM only',max_events=config['max_events_per_day']),
        message='On-the-fly event comparisons. External sample series are held only in RAM; saved results contain outcomes and provenance.')
    old=[e for e in previous.get('events',[]) if previous.get('context_key')==key]
    try:
        events,catalogue_provenance=catalogue(location,cutoff,archive)
        budget=store.read('budget.json',{})
        if budget.get('day')!=utc(now)[:10]:store.write('budget.json',dict(day=utc(now)[:10],bytes=0,requests=0,event_ids=[]))
        for source in events[:config['max_events_per_day']]:
            event=dict(source,status='insufficient data',windows=[]);identity=key+':'+event['id']
            derived='derived/'+hashlib.sha256(identity.encode()).hexdigest()+'.json'
            ground=store.read(derived)
            prior=next((e for e in old if e['id']==event['id']),None)
            if ground is None and prior and prior.get('status') in ('no clear clock response','possible coincidence') and not prior.get('station_minutes'):
                event.update(prior);event['trace_unavailable']=True;result['events'].append(event);continue
            if ground is None and prior and prior.get('station_minutes'):
                # Compatible retained snapshots can supply the same compact summary.
                ground={k:prior[k] for k in ('station','provider','coverage','station_minutes','windows')}
                ground.update(event_id=event['id'],analysis_start=min(w['start'] for w in prior['windows'])-600,
                              analysis_end=max(w['end'] for w in prior['windows'])+600)
            try:
                if ground is None:
                    windows=arrivals(event,location);event['windows']=windows
                    start=int((min(w['start'] for w in windows)-600)//60)*60
                    end=int((max(w['end'] for w in windows)+659)//60)*60
                    if end>cutoff:
                        event['status']='awaiting archived arrival window';result['events'].append(event);continue
                    if end-start>3*3600:raise ValueError('Arrival span exceeds the bounded event-window allowance')
                    budget=store.read('budget.json',{});ids=budget.setdefault('event_ids',[])
                    if identity not in ids:
                        if len(ids)>=config['max_events_per_day']:raise ValueError('Daily event-comparison budget reached')
                        ids.append(identity);store.write('budget.json',budget)
                    elif store.read('attempts.json',{}).get(identity,'')[:10]==utc(now)[:10]:
                        raise ValueError('Event retrieval already attempted today; retry is deferred')
                    attempts=store.read('attempts.json',{});attempts[identity]=utc(now);store.write('attempts.json',dict(list(attempts.items())[-100:]))
                    candidates,metadata_provenance=stations(config,location,start,end,archive)
                    if not candidates:raise ValueError('No suitable station within the discovery radius')
                    from .compare import station_minutes
                    import pandas as pd
                    selected=None
                    for candidate in candidates:
                        raw,response,provenance=waveform(candidate,config['provider'],start-180,end+180,archive)
                        if not raw:continue
                        try:
                            minute,coverage=station_minutes(raw,response,start,end,config['provider'],
                                expected_id='.'.join(candidate[k] for k in ('network','station','location','channel')))
                            selected=candidate;break
                        except ValueError:continue
                    if selected is None:raise ValueError('No candidate supplied verified event-window coverage')
                    ground=dict(event_id=event['id'],windows=windows,analysis_start=start,analysis_end=end,
                        station={k:v for k,v in selected.items() if k not in ('latitude','longitude')},provider=config['provider'],coverage=coverage,
                        station_minutes=[dict(utc=t.isoformat(),velocity_rms_um_s=(float(v) if pd.notna(v) else None)) for t,v in minute.velocity_rms_um_s.items()])
                    # Keep the working summary in RAM, never a persistent seismic dataset.
                    store.write('evidence/'+event['id']+'.json',dict(context_key=key,location=location,
                        catalogue=catalogue_provenance,station_metadata=metadata_provenance,waveforms=provenance))
                event.update(ground)
                _compare_saved(event,ground,clock_loader)
            except (ValueError,ImportError,OSError,KeyError,TypeError) as error:
                event['message']=str(error) if not isinstance(error,ImportError) else 'Install pendulum-analysis[seismic] for waveform comparisons'
            result['events'].append(event)
        # Replace the current selection; do not accumulate a seismic history.
        _trim(store,result)
    except (ValueError,OSError,KeyError,TypeError) as error:
        result.update(state='unavailable',message=str(error),events=old,data_through_utc=previous.get('data_through_utc'))
        _trim(store,result)
    store.write('snapshot.json',result_record(result))
    return result
