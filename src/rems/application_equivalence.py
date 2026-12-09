"""Offline Flask GET equivalence; never starts workers or contacts devices."""
import argparse
import json
import sqlite3
import tempfile
from contextlib import closing, ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from . import app, compact_repository, measurement_repository
from . import energy, environmental_analytics, environmental_history, environmental_response, meter_health, reporting_health, meter_recovery
from .compact_migration import migrate

MODULES = (app, energy, environmental_analytics, environmental_history, meter_health, reporting_health, meter_recovery)
CLOCK_MODULES = MODULES + (environmental_response,)

def compare(source, config, *, production_dispatch=False):
    with tempfile.TemporaryDirectory(prefix='rems-api-equivalence-') as tmp:
        old, new = Path(tmp)/'legacy.db', Path(tmp)/'compact.db'
        with closing(sqlite3.connect(Path(source).resolve().as_uri()+'?mode=ro', uri=True)) as src, closing(sqlite3.connect(old)) as dst:
            src.backup(dst)
        migration = migrate(old, new)
        with closing(sqlite3.connect(old)) as db:
            stamp = db.execute('SELECT MAX(received_at) FROM samples').fetchone()[0]
            streams = db.execute('SELECT DISTINCT device_id,metric FROM samples ORDER BY 1,2').fetchall()
        if not stamp:
            raise ValueError('empty snapshot')
        now = datetime.fromisoformat(stamp).astimezone(timezone.utc)
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.replace(tzinfo=None)
        paths = [('/api/'+p, 200) for p in ('status','environmental-analytics','reporting-health','meter-health','meter-recovery','annotations','health-events','notification-decisions','telegram-deliveries','network-health','command-audit','health')]
        for hours in (1,24,168):
            paths += [(f'/api/environmental-history?hours={hours}&aggregation_minutes={a}',200) for a in (0,15)]
            paths.append((f'/api/environmental-response?hours={hours}',200))
        paths += [(f'/api/energy?days={d}',200) for d in (1,7,31)]
        ids = {d['id'] for d in config['devices']}
        if config.get('frigidaire',{}).get('enabled'):
            ids.add(config['frigidaire']['id'])
        for device, metric in streams:
            if device in ids:
                for hours in (1,24,168):
                    paths.append(('/api/history?'+urlencode(dict(device_id=device,metric=metric,hours=hours)),200))
        paths += [(f'/api/frigidaire-state-transitions?state_key={k}',200) for k in ('waterTankFull','applianceState','mode','fanSpeedSetting','filterState','upgradeState')]
        paths += [('/api/history',400),('/api/energy?days=x',400),('/api/environmental-history?hours=0',400),('/api/environmental-response?hours=169',400)]
        def run(path, repo):
            with ExitStack() as stack:
                if not production_dispatch:
                    for module in MODULES:
                        stack.enter_context(patch.object(module,'measurements_repo',repo))
                for module in CLOCK_MODULES:
                    stack.enter_context(patch.object(module,'datetime',FrozenDatetime))
                stack.enter_context(patch.object(app.time,'time',return_value=now.timestamp()))
                client = app.create_app(config,path).test_client()
                output = []
                for url, expected in paths:
                    response = client.get(url)
                    output.append((response.status_code,response.get_json(silent=True)))
                return output
        if production_dispatch:
            app.init_db(old, 'legacy')
            app.init_db(new, 'compact')
            for path in (old, new):
                for init in (app.init_health_events, app.init_network_db, app.init_notifications, app.init_delivery):
                    init(path)
                expected = 'legacy' if path == old else 'compact'
                assert app.create_app(config,path).test_client().get('/api/storage-status').json['repository'] == expected
        a = run(old,measurement_repository)
        b = run(new,compact_repository)
        checks = [dict(path=url, expected_status=expected, legacy_status=x[0], compact_status=y[0], equal=x==y and x[0]==expected and x[1] is not None) for (url,expected),x,y in zip(paths,a,b)]
        return dict(production_dispatch=production_dispatch,status='passed' if all(c['equal'] for c in checks) else 'failed',evaluation_time=now.isoformat(),measurements=migration['measurements'],checks=checks)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source'); p.add_argument('config'); p.add_argument('--production-dispatch', action='store_true'); args=p.parse_args()
    result=compare(args.source,json.loads(Path(args.config).read_text()), production_dispatch=args.production_dispatch)
    print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')

if __name__=='__main__': main()
