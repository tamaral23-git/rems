import sqlite3
import pytest
from rems.scientific_backfill import inventory,run,day_start,DAY
from rems.compact_schema import initialize

START=50400000
@pytest.fixture
def stores(tmp_path):
    raw=tmp_path/'raw.db'; dest=tmp_path/'derived.db'
    with sqlite3.connect(raw) as db:
        initialize(db)
        db.execute("INSERT INTO measurement_streams VALUES (1,'plug','room','power_w','W','rpc',NULL,NULL)")
        db.execute("INSERT INTO observation_quality VALUES (1,'ok')")
        db.executemany('INSERT INTO observations VALUES (?,1,?,?,60,1)',[(i+1,t,t) for i,t in enumerate(range(START,START+2*DAY+1,300000))])
    return raw,dest

def go(stores,**kw):
    return run(*stores,origin='test',gaps={1:300000},now_ms=START+2*DAY,pause=0,**kw)

def test_inventory_and_resume(stores):
    assert inventory(stores[0])[0]['count']==577
    a=go(stores,max_units=1); assert a['planned']==2 and a['missing_or_unfinished']==2 and a['results'][0]['changed']==313
    b=go(stores,max_units=1); assert b['missing_or_unfinished']==1 and b['results'][0]['start_ms']==START+DAY
    c=go(stores,max_units=2); assert c['missing_or_unfinished']==0 and all(x['changed']==0 for x in c['results'])
    with sqlite3.connect(stores[1]) as db: assert db.execute('SELECT COUNT(*) FROM derived_windows').fetchone()==(626,)

def test_late_boundary(stores):
    go(stores,max_units=2)
    with sqlite3.connect(stores[0]) as db:
        db.execute('UPDATE observations SET value=120 WHERE observed_at_ms=?',(START+DAY,))
    r=go(stores,max_units=2)
    assert r['status']=='passed' and all(x['changed']>0 for x in r['results'])
    with sqlite3.connect(stores[1]) as db:
        import json
        assert [json.loads(x[0])['integrated_wh'] for x in db.execute("SELECT statistics_json FROM derived_windows WHERE resolution='1d' ORDER BY start_ms")]==pytest.approx([1442.5,1442.5])

def test_new_day(stores):
    go(stores,max_units=2)
    r=run(*stores,origin='test',gaps={1:300000},now_ms=START+3*DAY,pause=0,max_units=1)
    assert r['results'][0]['start_ms']==START+2*DAY

def test_missing_policy(stores):
    with pytest.raises(ValueError,match='gap policy'): run(*stores,origin='test',gaps={})
    assert not stores[1].exists()

def test_budget(stores):
    r=go(stores,max_units=2,row_limit=1)
    assert r['status']=='attention' and r['attempted']==1

def test_refuse_raw(stores):
    with pytest.raises(ValueError,match='differ'): run(stores[0],stores[0],origin='test',gaps={1:1})

def test_verification_failure(stores,monkeypatch):
    import rems.scientific_backfill as b
    def fail(*args): raise ValueError('injected verification failure')
    monkeypatch.setattr(b,'verify',fail)
    r=go(stores,max_units=1)
    assert r['status']=='attention'
    with sqlite3.connect(stores[1]) as db:
        assert db.execute('SELECT status FROM derived_jobs').fetchone()==('stale',)
