"""Portable saved context and offline report integration; no network calls here."""
from pathlib import Path
from html import escape
import hashlib
import json
import shutil
from .transient import result_record


def render(context, out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    shutil.copy2(Path(__file__).parent/'assets/raspberryshake.svg',out/'raspberryshake.svg')
    body=['<h1>Earthquake watch</h1><p>'+escape(context.get('message',''))+'</p>',
          '<p>Delayed event comparisons through '+escape(str(context.get('data_through_utc') or 'unknown'))+'. Location source: '+escape(context.get('location_source','unavailable'))+'.</p>',
          '<p>Measured vertical ground-motion envelopes and clock timing context. Coincidence does not establish earthquake detection. Gaps and receiver sessions remain separate.</p>']
    for i,event in enumerate(context.get('events',[])):
        body.append('<h2>M'+str(event['magnitude'])+' · '+escape(event['place'])+'</h2><p>'+escape(event['origin_utc'])+' · '+escape(event['status'])+'</p>')
        if event.get('message'):body.append('<p>'+escape(event['message'])+'</p>')
        if event.get('recomparison'):body.append('<p>'+escape(event['recomparison'])+'</p>')
        station=event.get('station')
        if station:
            body.append('<p>Station '+escape('.'.join(station[k] for k in ('network','station','location','channel')))+f' · {station["distance_km"]:.1f} km away · '+escape(str(event.get('coverage',{}).get('band_hz')))+' Hz. Clock: '+escape(event.get('clock_metric',''))+'.</p>')
        if event.get('chart'):
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            import pandas as pd
            f=pd.DataFrame(event['chart']);f['utc']=pd.to_datetime(f.utc,utc=True)
            fig,axes=plt.subplots(2,1,figsize=(11,5),sharex=True,layout='constrained')
            axes[0].plot(f.utc,f.station_um_s,color='#087f8c');axes[0].set_ylabel('Vertical RMS\nµm/s')
            for _,g in f.groupby('run',dropna=True,sort=False):axes[1].plot(g.utc,g.clock_us,color='#a23e60')
            axes[1].set_ylabel('Clock metric\nµs');axes[1].set_xlabel('UTC · receipt labels for clock')
            for ax in axes:
                ax.grid(alpha=.2)
                for w in event.get('windows',[]):
                    ax.axvspan(pd.Timestamp(w['start'],unit='s',tz='UTC'),pd.Timestamp(w['end'],unit='s',tz='UTC'),alpha=.05,color='gray')
            name=f'event-{i:03d}.png';fig.savefig(out/name,dpi=120);plt.close(fig)
            body.append('<img src="'+name+'" alt="Separate ground-motion and clock comparison traces">')
        body.append('<p>'+escape(event.get('limits',''))+'</p>')
        # Links are built from validated catalogue IDs rather than remote markup.
        from urllib.parse import quote
        body.append('<p><a href="https://earthquake.usgs.gov/earthquakes/eventpage/'+quote(event['id'],safe='')+'">USGS event details</a></p>')
    body.append('<p><img src="raspberryshake.svg" alt="Raspberry Shake" width="150"></p>')
    body.append('<p>Data powered by Raspberry Shake, S.A., a citizen-science project. Please visit <a href="https://raspberryshake.org">raspberryshake.org</a> and join the Citizen Science Community today! DOI: <a href="https://doi.org/10.7914/SN/AM">10.7914/SN/AM</a>. BGS context, when selected: Contains British Geological Survey materials © UKRI. Geocoding: Photon / © OpenStreetMap contributors.</p>')
    body.append('<p><a href="context.json">Saved context, populations and provenance</a></p>')
    (out/'context.json').write_text(json.dumps(result_record(context),indent=2,allow_nan=False)+'\n')
    (out/'report.html').write_text('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Earthquake watch</title><style>body{font:16px/1.6 system-ui;max-width:1100px;margin:2em auto;padding:1em}img{max-width:100%}a{color:#087787}</style>'+''.join(body)+'</html>')


def attach(report, context_path):
    """Compare current working samples with independent period exports, or show a saved outcome."""
    from .compare import clock_minutes,compare
    import pandas as pd
    report=Path(report)
    if isinstance(context_path,dict):
        context=json.loads(json.dumps(context_path));source_bytes=json.dumps(context_path,sort_keys=True).encode()
    else:
        source=Path(context_path)
        if source.is_dir():source=source/'snapshot.json'
        source_bytes=source.read_bytes();context=json.loads(source_bytes)
    if context.get('schema')!='pendulum-earthquake-watch.v1':raise ValueError('Unsupported earthquake context')
    clock,provenance=clock_minutes(report)
    for event in context.get('events',[]):
        if not event.get('station_minutes'):
            event['recomparison']='Working seismic samples are unavailable; saved clock-side result only.'
            continue
        station=pd.DataFrame(event['station_minutes']);station['utc']=pd.to_datetime(station.utc,utc=True);station=station.set_index('utc')
        event.update(compare(clock,station,event['windows']))
    context['clock_provenance']=provenance
    context['implementation_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(__file__).parent.glob('*.py')}
    context['context_source_sha256']=hashlib.sha256(source_bytes).hexdigest()
    render(context,report/'seismic')
    index=report/'report.html';text=index.read_text();link='<p><a href="seismic/report.html">Earthquake watch · event comparisons</a></p>'
    position=text.find('</h1>')+5
    index.write_text(text[:position]+link+text[position:])
    summary_path=report/'summary.json';summary=json.loads(summary_path.read_text())
    summary['earthquake_watch']=dict(path='seismic/context.json',source_sha256=context['context_source_sha256'],network_access=False)
    summary_path.write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')
    return context
