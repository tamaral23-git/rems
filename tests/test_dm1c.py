import json, sqlite3
from datetime import datetime, timezone
from rems import ht_status
from test_dm_unified import ht_manager, ht_inventory

def test_shared_power_health_restart(tmp_path):
    m=ht_manager(tmp_path)
    did=next(iter(m.configured.devices))
    report={'device_id':did,'type':'shelly_ht_gen3','state':'reporting'}
    assert m.sensor_power_health([report])[did]['status']=='unverified'
    with sqlite3.connect(m.path) as db:
        ht_status.schema(db)
        db.execute('INSERT INTO ht_status VALUES (?,?)',(did,json.dumps({'full_status_at':datetime.now(timezone.utc).isoformat(),'properties':{'devicepower:0':{'external':{'present':True}}}})))
    restarted=ht_manager(tmp_path)
    assert restarted.sensor_power_health([report])[did]==ht_inventory(restarted)['power_health']
    assert restarted.sensor_power_health([report])[did]['status'].startswith('external power')
