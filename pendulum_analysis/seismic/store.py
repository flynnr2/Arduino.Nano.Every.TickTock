"""Private persistent cache, cross-process budgets, and bounded public archive reads."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
from pathlib import Path
import os
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

USER_AGENT = 'PendulumEarthquakeWatch/1.0 (+https://github.com/flynnr2/Arduino.Pendulum.Timer)'
DEFAULTS = dict(enabled=False, location_mode='auto', location=None, station='', provider='raspberryshake',
                max_events_per_day=3, max_download_mb_per_day=12)


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace('+00:00', 'Z')


def coordinates(latitude, longitude):
    if any(type(v) not in (float, int) or not math.isfinite(v) for v in (latitude, longitude)):
        raise ValueError('Location needs finite latitude and longitude')
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError('Location is outside latitude/longitude bounds')
    return float(latitude), float(longitude)


def validate_config(data):
    if not isinstance(data, dict) or data.keys() - DEFAULTS.keys():
        raise ValueError('Unknown earthquake-watch settings')
    cfg = dict(DEFAULTS, **data)
    if type(cfg['enabled']) is not bool or cfg['location_mode'] not in ('auto', 'address', 'coordinates'):
        raise ValueError('Invalid enabled/location mode')
    if cfg['provider'] not in ('raspberryshake', 'bgs'):
        raise ValueError('Choose raspberryshake or bgs')
    import re
    if not isinstance(cfg['station'], str) or not re.fullmatch(r'[A-Z0-9]{0,8}', cfg['station']):
        raise ValueError('Invalid station code')
    for key, hi in [('max_events_per_day', 5), ('max_download_mb_per_day', 32)]:
        if type(cfg[key]) is not int or not 1 <= cfg[key] <= hi:
            raise ValueError(f'{key} must be between 1 and {hi}')
    loc = cfg['location']
    if loc is not None:
        if not isinstance(loc, dict) or loc.keys() - {'latitude', 'longitude', 'label', 'source'}:
            raise ValueError('Invalid location')
        coordinates(loc.get('latitude'), loc.get('longitude'))
        if any(not isinstance(loc.get(k), str) or len(loc[k]) > 512 or any(ord(c) < 32 for c in loc[k])
               for k in ('label', 'source')):
            raise ValueError('Invalid location label/source')
    if cfg['location_mode'] != 'auto' and loc is None:
        raise ValueError('Choose a confirmed address result or coordinates first')
    return cfg


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    def read(self, name, default=None):
        try:
            return json.loads((self.root/name).read_text())
        except FileNotFoundError:
            return default

    def write(self, name, value):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        import tempfile
        fd, temporary = tempfile.mkstemp(prefix='.watch-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(value, stream, allow_nan=False, sort_keys=True)
                stream.write('\n')
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):os.unlink(temporary)

    @contextmanager
    def lock(self):
        with (self.root/'worker.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def config(self):
        return validate_config(self.read('settings.json', {}))

    def save_config(self, data):
        self.write('settings.json', validate_config(data))

    def prune(self, limit_mb=1):
        root=self.root/'http'
        for p in root.glob('*.body'):p.unlink()
        for p in root.glob('*.json'):
            meta=self.read('http/'+p.name,{})
            if meta.get('bytes',0)>0:p.unlink()
        for p in (self.root/'derived').glob('*.json'):p.unlink()
        groups=[]
        for p in root.glob('*.json'):
            body=p.with_suffix('.body');size=p.stat().st_size+(body.stat().st_size if body.exists() else 0)
            groups.append((p.stat().st_mtime,p,body,size))
        total=sum(g[3] for g in groups)
        for _,meta,body,size in sorted(groups):
            if total<=limit_mb*1024**2:break
            body.unlink(missing_ok=True);meta.unlink(missing_ok=True);total-=size


class Archive:
    """One worker, no immediate retries, exact-response cache and durable daily budgets."""
    def __init__(self, store, *, now=time.time, opener=urlopen, sleep=time.sleep):
        self.store, self.now, self.opener, self.sleep = store, now, opener, sleep
        self.responses = {}

    def get(self, url, *, ttl=3650*86400, maximum=4*1024**2):
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        allowed = {'earthquake.usgs.gov', 'data.raspberryshake.org', 'eida.bgs.ac.uk', 'photon.komoot.io'}
        if parsed.scheme != 'https' or parsed.hostname not in allowed or parsed.username or parsed.port:
            raise ValueError('Unsupported data service')
        key = hashlib.sha256(url.encode()).hexdigest()
        bodypath = self.store.root/'http'/f'{key}.body'
        meta = self.store.read(f'http/{key}.json', {})
        if key in self.responses:meta=self.responses[key][1]
        now = self.now()
        waveform='/fdsnws/dataselect/' in parsed.path
        if meta and 0 <= now-meta['retrieved_epoch'] <= (min(ttl,3600) if meta.get('error') else min(ttl,86400) if meta.get('bytes')==0 else ttl):
            if meta.get('error'):
                raise ValueError(meta['error'])
            if meta.get('bytes')==0:return b'',dict(meta,reused=True)
            if key in self.responses:return self.responses[key][0],dict(meta,reused=True)
            if bodypath.exists():
                data = bodypath.read_bytes()
                if hashlib.sha256(data).hexdigest() == meta['sha256']:
                    bodypath.unlink()
                    if not waveform and len(data)<=256*1024:
                        if sum(len(v[0]) for v in self.responses.values())+len(data)>1024**2:self.responses.clear()
                        self.responses[key]=(data,meta)
                    return data, dict(meta, reused=True)
                bodypath.unlink()
        budget = self.store.read('budget.json', {})
        day = utc(now)[:10]
        if budget.get('day') != day:budget = dict(day=day, bytes=0, requests=0, event_ids=[])
        cfg = self.store.config()
        if budget['requests'] >= 40 or budget['bytes'] >= cfg['max_download_mb_per_day']*1024**2:
            raise ValueError('Daily earthquake-watch download budget reached; retry tomorrow')
        if budget.get('cooldown_until', 0) > now:
            raise ValueError('Archive retry is deferred; cached results remain available')
        remaining = cfg['max_download_mb_per_day']*1024**2-budget['bytes']
        maximum = min(maximum, remaining)
        # Persist the attempt before networking, including failures and restarts.
        wait = max(0, budget.get('last_request_epoch', 0)+5-now)
        if wait:self.sleep(min(wait, 5))
        budget.update(requests=budget['requests']+1,last_request_epoch=self.now())
        self.store.write('budget.json', budget)
        try:
            with self.opener(Request(url, headers={'User-Agent':USER_AGENT}), timeout=25) as response:
                data = response.read(maximum+1)
            # The upper-bound byte is charged even if the request is rejected.
            budget['bytes'] += len(data)
            self.store.write('budget.json', budget)
            if len(data)>maximum:raise ValueError('Archive response exceeded the remaining download allowance')
        except HTTPError as error:
            if error.code in (204,404):
                data=b''
            else:
                try:delay=max(3600,min(86400,int(error.headers.get('Retry-After',3600))))
                except (ValueError,TypeError):delay=3600
                budget['cooldown_until']=self.now()+delay
                self.store.write('budget.json',budget)
                self.store.write(f'http/{key}.json',dict(error='Archive unavailable; retry deferred',retrieved_epoch=self.now()))
                raise ValueError('Archive unavailable; retry deferred') from None
        except Exception as error:
            # Error messages deliberately omit URLs: address queries are private.
            message = 'Archive request unavailable; retry deferred'
            seconds = 3600
            if isinstance(error, HTTPError) and error.code in (429, 502, 503):
                try:seconds = max(seconds, min(86400, int(error.headers.get('Retry-After',3600))))
                except (ValueError, TypeError):pass
            budget['cooldown_until'] = self.now()+seconds
            self.store.write('budget.json', budget)
            self.store.write(f'http/{key}.json',dict(error=message,retrieved_epoch=self.now()))
            raise ValueError(message) from None
        bodypath.parent.mkdir(exist_ok=True,mode=0o700)
        # Response bytes are transient. Only request/hash witnesses are written.
        meta = dict(url=url,sha256=hashlib.sha256(data).hexdigest(),bytes=len(data),retrieved_epoch=self.now(),raw_waveform_retained=False if waveform else None)
        self.store.write(f'http/{key}.json', meta)
        if not waveform and len(data)<=256*1024:
            if sum(len(v[0]) for v in self.responses.values())+len(data)>1024**2:self.responses.clear()
            self.responses[key]=(data,meta)
        return data, dict(meta,reused=False)
