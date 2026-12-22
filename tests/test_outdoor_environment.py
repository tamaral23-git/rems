from datetime import datetime,timezone
import sqlite3
import pytest
from rems.compact_schema import initialize
from rems.outdoor_environment import normalize,store,history,collect
NOW=datetime(2026,12,18,0,tzinfo=timezone.utc)
R={'icaoId':'PGSN','obsTime':NOW.timestamp()-3600,'temp':28,'dewp':24,'altim':1010,'wspd':10,'wdir':90}
def test_normalize():
    at,v=normalize(R,NOW); assert 78<v['relative_humidity_pct']<80; assert v['wind_speed_mps']==pytest.approx(5.14444)
    assert normalize(dict(R,icaoId='PGUM'),NOW) is None
    assert 'relative_humidity_pct' not in normalize(dict(R,dewp=30),NOW)[1]
@pytest.mark.parametrize("compact",[False,True])
def test_store(tmp_path,compact):
    p=tmp_path/'db'
    with sqlite3.connect(p) as db:
        if compact: initialize(db)
        else: db.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,room TEXT,metric TEXT,value REAL,unit TEXT,observed_at TEXT,received_at TEXT,source TEXT,quality TEXT)")
        db.execute("CREATE TABLE device_health(device_id TEXT PRIMARY KEY,last_attempt TEXT,last_success TEXT,error TEXT)")
    assert store(p,[R],NOW)==7;assert store(p,[R],NOW)==0
    h=history(p,24,NOW);assert h['state']=='ok';assert len(h['samples'])==1
    class Bad:
        def fetch(self):raise RuntimeError('offline')
    assert collect(p,Bad(),NOW)==0;assert history(p,24,NOW)['state']=='degraded'

@pytest.mark.parametrize("compact",[False,True])
def test_history_partial_health_schema(tmp_path,compact):
    p=tmp_path/'db'
    with sqlite3.connect(p) as db:
        if compact: initialize(db)
        else: db.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,room TEXT,metric TEXT,value REAL,unit TEXT,observed_at TEXT,received_at TEXT,source TEXT,quality TEXT)")
        db.execute("CREATE TABLE device_health(device_id TEXT)")
    assert store(p,[R],NOW)==7
    h=history(p,24,NOW)
    assert len(h['samples'])==1
    assert h['last_attempt'] is None and h['last_success'] is None and h['error'] is None
