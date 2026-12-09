import sqlite3
import pytest
from rems.compact_schema import initialize
from rems.scientific_engine import process_day, DAY, STEP, MARKER, extract, calculate, writer_lock
from rems.metric_aggregation import aggregate
from rems.processing_windows import Observation, Window
from rems.derived_repository import Repository

START=50400000

@pytest.fixture
def stores(tmp_path):
    raw=tmp_path/'raw.db'; dest=tmp_path/'derived.db'
    with sqlite3.connect(raw) as db:
        initialize(db)
        db.execute("INSERT INTO measurement_streams VALUES (1,'plug','room','power_w','W','rpc',NULL,NULL)")
        db.execute("INSERT INTO observation_quality VALUES (1,'ok')")
        db.executemany('INSERT INTO observations VALUES (?,1,?,?,60,1)',[(i+1,t,t) for i,t in enumerate(range(START-STEP,START+DAY+STEP,STEP))])
    return raw,dest

def run(stores,**kwargs):
    return process_day(*stores,origin='fixture',stream=1,start=START,max_gap_ms=STEP,**kwargs)

def test_publish_retry_correction(stores):
    first=run(stores); assert first['changed']==313
    assert run(stores)['changed']==0
    with sqlite3.connect(stores[0]) as db:
        db.execute('UPDATE observations SET value=120 WHERE observed_at_ms=?',(START+STEP,))
    second=run(stores); assert second['snapshot']!=first['snapshot']
    with sqlite3.connect(stores[1]) as db:
        r=Repository(db); row=list(r.query(first['stream_id'],first['policy_id'],'1d',START,START+DAY))[0]
        assert row['statistics']['integrated_wh']==pytest.approx(1445)
        assert db.execute('SELECT status FROM derived_jobs').fetchone()==('complete',)
        assert db.execute('SELECT COUNT(*) FROM derived_windows').fetchone()==(313,)
    assert run(stores)['changed']==0

def test_recover(stores):
    run(stores)
    with sqlite3.connect(stores[1]) as db:
        db.execute("UPDATE derived_jobs SET status='running',detail=?",(MARKER,))
    assert run(stores)['recovered_jobs']==1

def test_atomic_failure(stores,monkeypatch):
    original=Repository._put
    def fail(self,*args):
        if args[2]=='1h': raise RuntimeError('injected')
        return original(self,*args)
    monkeypatch.setattr(Repository,'_put',fail)
    with pytest.raises(RuntimeError): run(stores)
    with sqlite3.connect(stores[1]) as db:
        assert db.execute('SELECT COUNT(*) FROM derived_windows').fetchone()==(0,)
        assert db.execute('SELECT status FROM derived_jobs').fetchone()==('failed',)
    monkeypatch.setattr(Repository,'_put',original)
    assert run(stores)['changed']==313

def test_budget(stores):
    with pytest.raises(ValueError,match='budget'): run(stores,row_limit=5)

def test_lock(stores):
    with writer_lock(stores[1]):
        with pytest.raises(BlockingIOError): run(stores)

def test_boundary_equivalence(stores):
    with sqlite3.connect(stores[0]) as db:
        db.execute('DELETE FROM observations WHERE observed_at_ms BETWEEN ? AND ?',(START+STEP,START+10*STEP))
        db.execute('UPDATE measurement_streams SET valid_from_ms=?',(START+STEP,))
    with sqlite3.connect(stores[0]) as db:
        meta,rows,_=extract(db,1,START,10000)
    _,_,daily=calculate(meta,rows,START,STEP)
    direct=aggregate('power_w','W',[Observation(*x[1:]) for x in rows],Window(START,START+DAY),max_gap_ms=STEP,valid_from_ms=meta[-2])
    assert daily['quality_counts']==direct['quality_counts']
    assert daily['covered_ms']==direct['covered_ms']
    assert daily['statistics']['integrated_wh']==pytest.approx(direct['statistics']['integrated_wh'])

def test_killed_publication(stores):
    import subprocess, sys, signal
    script = '''
import os, signal, sys
from rems.scientific_engine import process_day
from rems.derived_repository import Repository
original=Repository._put
def kill(self,*args):
    result=original(self,*args)
    if args[2]=='1h': os.kill(os.getpid(),signal.SIGKILL)
    return result
Repository._put=kill
process_day(sys.argv[1],sys.argv[2],origin='fixture',stream=1,start=50400000,max_gap_ms=300000)
'''
    result=subprocess.run([sys.executable,'-c',script,*map(str,stores)],timeout=30)
    assert result.returncode==-signal.SIGKILL
    with sqlite3.connect(stores[1]) as db:
        assert db.execute('SELECT COUNT(*) FROM derived_windows').fetchone()==(0,)
        assert db.execute('SELECT status FROM derived_jobs').fetchone()==('running',)
    result=run(stores)
    assert result['recovered_jobs']==1 and result['changed']==313

def test_refuse_source(stores):
    with pytest.raises(ValueError,match='differ'):
        process_day(stores[0],stores[0],origin='fixture',stream=1,start=START,max_gap_ms=STEP)
