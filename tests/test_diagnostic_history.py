import sqlite3
from rems.diagnostic_history import record, history
from rems.adapters.shelly_diagnostics import telemetry

def test_telemetry_allowlist():
    d=telemetry({'sys':{'unixtime':1000,'last_sync_ts':1100,'reset_reason':5},'wifi':{'ssid':'secret','rssi':-60}},5295)
    assert abs(d['rollover_ratio']-1)<.001
    assert d['sync_age_seconds']==-100
    assert 'ssid' not in d and 'unconfirmed' in d['reset_interpretation']

def test_restart_and_counter(tmp_path):
    p=tmp_path/'diag.db'; raw=tmp_path/'raw.db'
    record(p,raw,'a','physical',1000,'http',{'uptime':900,'relay':True,'energy_wh':50})
    record(p,raw,'a','physical',1060,'http',{'uptime':10,'relay':False,'energy_wh':1,'reset_reason':5})
    record(p,raw,'a','physical',1060,'http',{'uptime':10})
    rows=history(p,'a'); assert len(rows)==2
    events={e['kind']:e['detail'] for e in rows[0]['events']}
    assert events['restart']['estimated_boot_epoch']==1050
    assert events['restart']['classification']=='unexplained'
    assert 'energy_wh_decreased' in events and 'relay_transition' in events

def test_identity_and_passive_separation(tmp_path):
    p=tmp_path/'diag.db'; raw=tmp_path/'raw.db'
    record(p,raw,'a','one',1000,'http',{'uptime':900})
    record(p,raw,'a','two',1060,'http',{'uptime':1})
    record(p,raw,'a','two',1100,'mqtt',{'uptime':1})
    record(p,raw,'a','two',1200,'mqtt',{'uptime':0})
    assert all(not r['events'] for r in history(p,'a'))

def test_audit_candidate(tmp_path):
    p=tmp_path/'diag.db'; raw=tmp_path/'raw.db'
    with sqlite3.connect(raw) as db:
        db.execute('CREATE TABLE meter_recovery(id INTEGER,device_id TEXT,attempted_at TEXT,outcome TEXT)')
        db.execute("INSERT INTO meter_recovery VALUES(1,'a','1970-01-01T00:17:30+00:00','recovered')")
    record(p,raw,'a','one',1000,'http',{'uptime':900})
    record(p,raw,'a','one',1060,'http',{'uptime':10})
    assert history(p,'a')[0]['events'][0]['detail']['classification']=='audit_candidate'
