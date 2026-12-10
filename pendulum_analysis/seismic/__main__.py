"""Explicit fetches and reproducible offline comparisons from a shared cache."""
import argparse
from pathlib import Path
import json
from .store import Store,Archive,validate_config
from .sources import geocode


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    lookup=sub.add_parser('locate');lookup.add_argument('--address',required=True);lookup.add_argument('--cache',type=Path,required=True)
    config=sub.add_parser('configure');config.add_argument('--cache',type=Path,required=True);config.add_argument('--latitude',type=float,required=True);config.add_argument('--longitude',type=float,required=True);config.add_argument('--provider',choices=['raspberryshake','bgs'],default='raspberryshake');config.add_argument('--station',default='')
    fetch=sub.add_parser('update');fetch.add_argument('--cache',type=Path,required=True);fetch.add_argument('--clock-report',type=Path,required=True)
    render=sub.add_parser('report');inputs=render.add_mutually_exclusive_group(required=True);inputs.add_argument('--context',type=Path);inputs.add_argument('--context-url');render.add_argument('--clock-report',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        if args.action=='report':
            from .report import attach
            context=args.context
            if args.context_url:
                from urllib.request import urlopen
                from urllib.parse import urlsplit
                if urlsplit(args.context_url).scheme not in ('http','https'):raise ValueError('Use an HTTP saved-context endpoint')
                with urlopen(args.context_url,timeout=10) as response:data=response.read(1024**2+1)
                if len(data)>1024**2:raise ValueError('Current context exceeds its working-memory allowance')
                context=json.loads(data)
            attach(args.clock_report,context)
        else:
            store=Store(args.cache)
            with store.lock():
                if args.action=='locate':print(json.dumps(geocode(args.address,Archive(store)),indent=2))
                elif args.action=='configure':
                    store.save_config(dict(enabled=True,location_mode='coordinates',location=dict(latitude=args.latitude,longitude=args.longitude,label='Configured site',source='coordinates'),provider=args.provider,station=args.station))
                else:
                    from .watch import refresh
                    from .compare import clock_minutes
                    clock,provenance=clock_minutes(args.clock_report)
                    result=refresh(store,Archive(store),None,lambda a,b:(clock,'Phase-corrected individual period RMS'))
                    from .report import attach
                    attach(args.clock_report,result)
                    print(result['state'],result.get('message',''))
    except (ValueError,OSError,KeyError,ImportError) as error:parser.exit(2,str(error)+'\n')


if __name__=='__main__':main()
