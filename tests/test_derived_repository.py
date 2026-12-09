import sqlite3
import pytest
from rems.derived_repository import Repository
from rems.metric_aggregation import aggregate
from rems.processing_windows import Observation, Window

@pytest.fixture
def setup():
    c=sqlite3.connect(':memory:'); r=Repository(c)
    s=r.register_stream('raw','1','power_w','W',{'device':'fan'})
    p=r.register_policy({'max_gap_ms':300000})
    a=aggregate('power_w','W',[Observation(0,0,10),Observation(300000,300000,10)],Window(0,300000),max_gap_ms=300000)
    yield c,r,s,p,a
    c.close()

def test_identity(setup):
    c,r,s,p,a=setup
    assert r.register_stream('raw','1','power_w','W',{'device':'fan'})==s
    assert r.register_policy({'max_gap_ms':300000})==p
    with pytest.raises(ValueError): r.register_stream('raw','1','power_w','W',{})

def test_write_read_retry(setup):
    c,r,s,p,a=setup
    row=(s,p,'5m',a,{'snapshot':'x'},1)
    assert r.put_batch([row])==1
    assert r.put_batch([row])==0
    assert list(r.query(s,p,'5m',0,300000))[0]['statistics']==a['statistics']
    assert not list(r.query(s,p,'5m',300000,600000))

def test_atomic_batch(setup):
    c,r,s,p,a=setup
    with pytest.raises(ValueError): r.put_batch([(s,p,'5m',a,{},1),(s,p,'5m',dict(a,unit='bad'),{},1)])
    assert not list(r.query(s,p,'5m',0,300000))

def test_replace(setup):
    c,r,s,p,a=setup
    r.put_batch([(s,p,'5m',a,{'revision':1},1)])
    with pytest.raises(ValueError): r.put_batch([(s,p,'5m',a,{'revision':2},2)])
    assert r.put_batch([(s,p,'5m',a,{'revision':2},2)],replace=True)==1
    with pytest.raises(ValueError): r.put_batch([(s,p,'5m',a,{'revision':1},1)],replace=True)

def test_validation(setup):
    c,r,s,p,a=setup
    for bad in (dict(a,max_gap_ms=1),dict(a,covered_ms=-1),dict(a,statistics=dict(a['statistics'],mean=float('nan')))):
        with pytest.raises(ValueError): r.put_batch([(s,p,'5m',bad,{},1)])

def test_job(setup):
    c,r,s,p,a=setup
    j=r.job(s,p,'5m',0,300000,1)
    assert r.job(s,p,'5m',0,300000,2)==j
    r.transition(j,'pending','running',2)
    with pytest.raises(ValueError): r.transition(j,'pending','running',3)
    r.transition(j,'running','stale',3)
    r.transition(j,'stale','pending',4)

def test_transaction_guard(setup):
    c,r,s,p,a=setup
    c.execute('BEGIN')
    with pytest.raises(ValueError): r.put_batch([])
    assert c.in_transaction
    c.rollback()
