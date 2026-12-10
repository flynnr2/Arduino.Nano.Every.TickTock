"""Location lookup, catalogue selection and archived station discovery."""
import csv
from io import StringIO
import json
import math
from urllib.parse import urlencode
from .store import coordinates, utc

PROVIDERS = dict(raspberryshake=('https://data.raspberryshake.org','AM','EHZ,SHZ'),
                 bgs=('https://eida.bgs.ac.uk','GB','HHZ,BHZ'))


def distance_km(a, b):
    p, q = math.radians(a['latitude']), math.radians(b['latitude'])
    d = math.radians(b['longitude']-a['longitude'])
    return 6371.0088*2*math.asin(min(1,math.sqrt(math.sin((p-q)/2)**2+math.cos(p)*math.cos(q)*math.sin(d/2)**2)))


def geocode(address, archive):
    if not isinstance(address,str) or not 3 <= len(address.strip()) <= 300 or any(ord(c)<32 for c in address):
        raise ValueError('Enter an address or postcode, up to 300 characters')
    # Explicit user action only, never autocomplete or a scheduled task.
    url='https://photon.komoot.io/api/?'+urlencode(dict(q=address.strip(),limit=5))
    data, provenance=archive.get(url,maximum=256*1024)
    result=[]
    for item in json.loads(data).get('features',[])[:5]:
        lon,lat=item.get('geometry',{}).get('coordinates',[None,None])[:2]
        coordinates(lat,lon)
        p=item.get('properties',{})
        label=', '.join(str(p[k]) for k in ('name','housenumber','street','city','postcode','country') if p.get(k))
        result.append(dict(latitude=lat,longitude=lon,label=label[:512] or 'Address result',source='address'))
    if not result:raise ValueError('No address match. Try a postcode or enter coordinates.')
    return result


def gps_location(report, now):
    if not isinstance(report,dict) or report.get('active')!=1:return None
    for point in report.get('tpv',[]):
        if point.get('mode') not in (2,3):continue
        try:
            from datetime import datetime
            t=datetime.fromisoformat(point['time'].replace('Z','+00:00'))
            if t.tzinfo is None or not -2 <= now-t.timestamp() <= 30:continue
            lat,lon=coordinates(point.get('lat'),point.get('lon'))
            return dict(latitude=lat,longitude=lon,label='GPS location',source='gps')
        except (KeyError,ValueError,TypeError):continue
    return None


def resolve_location(config, gps):
    # GPS is the automatic default, never an override of a saved address/manual choice.
    if config['location_mode']=='auto':return gps
    return config['location']


def catalogue(location, cutoff, archive):
    end=int(cutoff//86400)*86400
    # Stable, overlapping daily catalogue cuts permit refreshes to share a cache.
    url='https://earthquake.usgs.gov/fdsnws/event/1/query?'+urlencode(dict(format='geojson',
        starttime=utc(end-86400),endtime=utc(cutoff),minmagnitude=2.5,limit=1000,orderby='magnitude'))
    raw,provenance=archive.get(url,ttl=86400,maximum=2*1024**2)
    result=[]
    payload=json.loads(raw)
    if len(payload.get('features',[]))>=1000:raise ValueError('Catalogue limit reached; completeness cannot be established')
    for item in payload.get('features',[]):
        import re
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',str(item.get('id',''))):continue
        p=item['properties'];lon,lat,depth=item['geometry']['coordinates'];mag=p.get('mag')
        if type(mag) not in (int,float) or not math.isfinite(mag):continue
        coordinates(lat,lon);d=distance_km(location,dict(latitude=lat,longitude=lon))
        if not (mag>=5.5 or (d<=3500 and mag>=4.5) or (d<=500 and mag>=2.5)):continue
        event=dict(id=str(item['id']),origin_epoch=p['time']/1000,origin_utc=utc(p['time']/1000),
                   magnitude=mag,latitude=lat,longitude=lon,depth_km=max(0,depth or 0),distance_km=d,
                   place=str(p.get('place') or 'Unspecified region')[:200],
                   url='https://earthquake.usgs.gov/earthquakes/eventpage/'+str(item['id']))
        event['priority']=mag-1.5*math.log10(max(d,10))
        result.append(event)
    return sorted(result,key=lambda e:e['priority'],reverse=True),provenance


def arrivals(event, location):
    try:
        from obspy.taup import TauPyModel
    except ImportError:
        raise ValueError('Waveform comparisons need the optional seismic dependencies: install pendulum-analysis[seismic]') from None
    deg=distance_km(location,event)/111.19508
    travel=TauPyModel('iasp91').get_travel_times(event['depth_km'],deg,
        phase_list=['P','p','Pn','Pg','Pdiff','PKP','PKIKP','S','s','Sn','Sg','Sdiff','SKS','SKIKS'])
    windows=[]
    for family,before,after in [('P',90,300),('S',120,480)]:
        choices=[a.time for a in travel if a.name[0].upper()==family]
        if choices:
            t=event['origin_epoch']+min(choices)
            windows.append(dict(family=family,arrival_epoch=t,start=t-before,end=t+after))
    d=distance_km(location,event);o=event['origin_epoch']
    if d>0:windows.append(dict(family='surface',arrival_epoch=o+d/3.75,start=o+d/4.5-120,end=o+d/3+900))
    if not windows:raise ValueError('No arrival windows available')
    return windows


def stations(config, location, start, end, archive):
    base,net,channels=PROVIDERS[config['provider']]
    query=dict(network=net,channel=channels,level='channel',format='text',starttime=utc(start),endtime=utc(end))
    if config['station']:query['station']=config['station']
    else:query.update(latitude=location['latitude'],longitude=location['longitude'],maxradius=2)
    data,provenance=archive.get(base+'/fdsnws/station/1/query?'+urlencode(query),ttl=7*86400,maximum=1024**2)
    result=[]
    for line in data.decode().splitlines():
        if not line or line.startswith('#'):continue
        row=line.split('|')
        if len(row)<16:continue
        lat,lon=coordinates(float(row[4]),float(row[5]));sampling=float(row[14])
        if sampling<25:continue
        station=dict(network=row[0],station=row[1],location=row[2],channel=row[3],latitude=lat,longitude=lon,sample_rate=sampling)
        station['distance_km']=distance_km(location,station);result.append(station)
    result.sort(key=lambda s:(s['distance_km'],s['channel']!='HHZ'))
    return result[:3],provenance


def waveform(station, provider, start, end, archive):
    base=PROVIDERS[provider][0]
    q=dict(network=station['network'],station=station['station'],location=station['location'] or '--',channel=station['channel'],starttime=utc(start),endtime=utc(end),nodata=404)
    raw,meta=archive.get(base+'/fdsnws/dataselect/1/query?'+urlencode(q),maximum=3*1024**2)
    q.update(level='response',format='xml');q.pop('nodata')
    response,rmeta=archive.get(base+'/fdsnws/station/1/query?'+urlencode(q),maximum=1024**2)
    return raw,response,[meta,rmeta]
