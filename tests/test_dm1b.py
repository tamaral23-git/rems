from datetime import datetime, timezone
from rems.adapters.frigidaire import filter_diagnostics
from rems.frigidaire_status import diagnostic_view
from rems.ht_status import power_health

NOW=datetime(2026,12,5,10,25,tzinfo=timezone.utc)
AT=NOW.isoformat()

def test_filter_diagnostic_selection():
    assert filter_diagnostics({'filterState':'Clean','filterHours':123,'maintenanceAlert':True,'filterToken':'secret','email':'private','alerts':{'secret':'private'}})=={'filterState':'Clean','filterHours':123,'maintenanceAlert':True,'alerts':'[non-scalar or redacted]'}

def test_diagnostic_freshness():
    item={'at':AT,'value':'{"filterState":"Clean"}'}
    assert diagnostic_view(item,{'last_success':AT},now=NOW)['quality']=='reported'
    assert diagnostic_view(item,{'last_success':AT,'error':'failed'},now=NOW)['quality']=='stale'

def test_sensor_power_health():
    s={'full_status_at':AT,'properties':{'devicepower:0':{'external':{'present':True},'battery':{'percent':0}}}}
    assert power_health(s,'reporting',now=NOW)['status'].startswith('external power')
    s['properties']['devicepower:0']['external']['present']=False
    assert power_health(s,'reporting',now=NOW)['status']=='battery replacement recommended'
    assert power_health(s,'stale',now=NOW)['status']=='unverified'
    s['identity_conflict']=True
    assert power_health(s,'reporting',now=NOW)['status']=='unverified'
