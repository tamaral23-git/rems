"""Offline read/analytics comparison on a single consistent snapshot. No device commands."""
import argparse
import json
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timedelta
from contextlib import closing
from unittest.mock import patch
from . import measurement_repository as legacy, compact_repository as compact
from . import energy, environmental_analytics, environmental_history, environmental_response, meter_health, reporting_health
from .compact_migration import migrate


def compare(source, config):
    results = []
    def check(name, a, b):
        results.append({'check': name, 'equal': a == b})
    with tempfile.TemporaryDirectory(prefix='rems-equivalence-') as tmp:
        old, new = Path(tmp)/'legacy.db', Path(tmp)/'compact.db'
        with closing(sqlite3.connect(Path(source).resolve().as_uri()+'?mode=ro', uri=True)) as src, closing(sqlite3.connect(old)) as dst:
            src.backup(dst)
        migration = migrate(old,new)
        with closing(sqlite3.connect(old)) as a, closing(sqlite3.connect(new)) as b:
            stamp = a.execute('SELECT MAX(observed_at) FROM samples').fetchone()[0]
            if not stamp: raise ValueError('empty snapshot')
            now = datetime.fromisoformat(stamp)
            end = now.isoformat(timespec='seconds')
            start = (now-timedelta(hours=24)).isoformat(timespec='seconds')
            streams = a.execute('SELECT DISTINCT device_id,metric FROM samples').fetchall()
            calls = [('latest_by_stream',()),('latest_reception_by_device',())]
            for d,m in streams:
                calls.extend([('history',(d,m,start)),('latest_environment_observation',(d,m)),('environment_history',(d,m,start,end))])
            for d in sorted({d for d,m in streams}):
                calls.extend((n,args) for n,args in [('energy_counter_history',(d,start,end)),('meter_observations',(d,start)),('relay_history',(d,start)),('latest_relay',(d,)),('recovery_counter_values',(d,start,end)),('latest_meter_reception',(d,))])
            a.row_factory=b.row_factory=sqlite3.Row
            for name,args in calls:
                check(name+repr(args),getattr(legacy,name)(a,*args),getattr(compact,name)(b,*args))
        devices=config['devices']
        analytics=[(energy,energy.energy_report,(devices,None)),(environmental_analytics,environmental_analytics.latest_environment,(config,)),(environmental_history,environmental_history.historical_environment,(config,)),(environmental_response,environmental_response.environmental_response,(config,)),(meter_health,meter_health.detect_frozen_meters,(devices,config.get('meter_monitoring',{}))),(reporting_health,reporting_health.reporting_health,(config,))]
        for module,fn,args in analytics:
            expected=fn(old,*args,now=now)
            with patch.object(module,'measurements_repo',compact,create=True), patch.object(environmental_history,'measurements_repo',compact):
                actual=fn(new,*args,now=now)
            check(fn.__name__,expected,actual)
    return {'status':'passed' if all(r['equal'] for r in results) else 'failed','evaluation_time':stamp,'measurements':migration['measurements'],'checks':results}


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('source'); p.add_argument('config'); args=p.parse_args()
    result=compare(args.source,json.loads(Path(args.config).read_text()))
    print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')

if __name__=='__main__': main()
