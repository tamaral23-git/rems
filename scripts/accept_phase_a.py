#!/usr/bin/env python3
"""Read-only live API evidence. No equipment actions or configuration writes."""
import argparse, json, sys
from datetime import datetime, timezone
from urllib.request import urlopen


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', default='http://localhost:5080')
    args=p.parse_args()
    results={}; checks={}; errors={}
    def get(path):
        try:
            with urlopen(args.base.rstrip('/')+path, timeout=15) as r:
                return json.load(r)
        except Exception as exc:
            errors[path]=str(exc); return {}
    g=get('/api/managed-resources'); rev=get('/api/managed-resources/revisions'); inv=get('/api/device-management')
    resources=g.get('resources',[]); ids=[r['id'] for r in resources]; edges=g.get('relationships',[])
    checks['inventory_nonempty_unique']=bool(ids) and len(ids)==len(set(ids))
    checks['relationship_endpoints']=bool(edges) and all(e['source'] in ids and e['target'] in ids for e in edges)
    checks['revision_matches']=bool(rev.get('revisions')) and g.get('relationship_revision')==rev['revisions'][0]['revision']
    checks['descriptive_authority']='grants no' in g.get('authority','')
    results['resource_count']=len(ids); results['relationship_count']=len(edges); results['revision']=g.get('relationship_revision')
    results['diagnostics']={}
    for d in inv.get('devices',[]):
        did=d['device_id']
        if not str(d.get('type','')).startswith('shelly'): continue
        from urllib.parse import urlencode
        rows=get('/api/device-diagnostics/history?'+urlencode({'device_id':did,'limit':10})).get('samples',[])
        results['diagnostics'][did]={'count':len(rows),'latest_epoch':rows[0]['received_epoch'] if rows else None,'ordered':all(a['received_epoch']>=b['received_epoch'] for a,b in zip(rows,rows[1:]))}
    checks['diagnostic_history_present']=bool(results['diagnostics']) and all(v['count'] and v['ordered'] for v in results['diagnostics'].values())
    meters=get('/api/meter-health'); reports=get('/api/reporting-health')
    results['meters']=[{'device_id':m['device_id'],'reason':m.get('reason'),'suspected_frozen':m.get('suspected_frozen'),'diagnostic_state':(m.get('device_diagnostics') or {}).get('state')} for m in meters.get('devices',[])]
    results['reporting']=[{'device_id':r['device_id'],'state':r.get('state')} for r in reports.get('devices',[])]
    print(json.dumps({'observed_at':datetime.now(timezone.utc).isoformat(),'checks':checks,'evidence':results,'errors':errors},indent=2))
    return 0 if all(checks.values()) and not errors else 1

if __name__=='__main__': sys.exit(main())
#!/usr/bin/env python3
"""Read-only live API evidence. No equipment actions or configuration writes."""
import argparse, json, sys
from datetime import datetime, timezone
from urllib.request import urlopen


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', default='http://localhost:5080')
    args=p.parse_args()
    results={}; checks={}; errors={}
    def get(path):
        try:
            with urlopen(args.base.rstrip('/')+path, timeout=15) as r:
                return json.load(r)
        except Exception as exc:
            errors[path]=str(exc); return {}
    g=get('/api/managed-resources'); rev=get('/api/managed-resources/revisions'); inv=get('/api/device-management')
    resources=g.get('resources',[]); ids=[r['id'] for r in resources]; edges=g.get('relationships',[])
    checks['inventory_nonempty_unique']=bool(ids) and len(ids)==len(set(ids))
    checks['relationship_endpoints']=bool(edges) and all(e['source'] in ids and e['target'] in ids for e in edges)
    checks['revision_matches']=bool(rev.get('revisions')) and g.get('relationship_revision')==rev['revisions'][0]['revision']
    checks['descriptive_authority']='grants no' in g.get('authority','')
    results['resource_count']=len(ids); results['relationship_count']=len(edges); results['revision']=g.get('relationship_revision')
    results['diagnostics']={}
    for d in inv.get('devices',[]):
        did=d['device_id']
        if not str(d.get('type','')).startswith('shelly'): continue
        from urllib.parse import urlencode
        rows=get('/api/device-diagnostics/history?'+urlencode({'device_id':did,'limit':10})).get('samples',[])
        results['diagnostics'][did]={'count':len(rows),'latest_epoch':rows[0]['received_epoch'] if rows else None,'ordered':all(a['received_epoch']>=b['received_epoch'] for a,b in zip(rows,rows[1:]))}
    checks['diagnostic_history_present']=bool(results['diagnostics']) and all(v['count'] and v['ordered'] for v in results['diagnostics'].values())
    meters=get('/api/meter-health'); reports=get('/api/reporting-health')
    results['meters']=[{'device_id':m['device_id'],'reason':m.get('reason'),'suspected_frozen':m.get('suspected_frozen'),'diagnostic_state':(m.get('device_diagnostics') or {}).get('state')} for m in meters.get('devices',[])]
    results['reporting']=[{'device_id':r['device_id'],'state':r.get('state')} for r in reports.get('devices',[])]
    print(json.dumps({'observed_at':datetime.now(timezone.utc).isoformat(),'checks':checks,'evidence':results,'errors':errors},indent=2))
    return 0 if all(checks.values()) and not errors else 1

if __name__=='__main__': sys.exit(main())
