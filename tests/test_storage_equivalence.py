import sqlite3
from rems.storage_equivalence import compare
from rems import measurement_repository as legacy

def test_offline_equivalence(tmp_path):
    p=tmp_path/'legacy.db'
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,room TEXT,metric TEXT,value REAL,unit TEXT,observed_at TEXT,received_at TEXT,source TEXT,quality TEXT)')
        db.execute('CREATE INDEX samples_query ON samples(device_id,metric,observed_at)')
        db.execute('CREATE TABLE device_health(device_id TEXT)')
        db.execute('CREATE TABLE annotations(id INTEGER PRIMARY KEY,created_at TEXT,note TEXT,category TEXT)')
        t='2026-11-26T00:00:00+00:00'
        legacy.insert_many(db,[('d','r','temperature_c',v,'C',t,t,s,'ok') for v,s in [(28,'a'),(29,'b'),(30,'a')]])
    result=compare(p,{'devices':[{'id':'d','room':'r','label':'Sensor','type':'shelly_ht_gen3','enabled':True}]})
    assert result['status']=='passed',result
