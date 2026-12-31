"""Scientific objective revision lifecycle; no real devices or data."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3

import pytest

from rems import environmental_objectives as o, joint_analysis as j, joint_analysis_service as cache
from rems import model_forecast as f, model_conditions as c
from rems.app import create_app, init_db
from test_model_forecast import case, seed_revision
from test_frigidaire_analysis import START, END, MIN, source
from test_joint_analysis import LV, BR, fan_ticks


NEW={'temperature_c':[27.2,28.3],'relative_humidity_pct':[59,63]}


@pytest.fixture
def objective_dir():
    root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E5'
    root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='test-objectives-',dir=root) as p:
        yield Path(p)


def test_bootstrap_restart_and_append_only(objective_dir):
    p=objective_dir/'measurements.db'
    p.touch()
    cfg={'joint_analysis':{'baseline':{'temperature_c':[27.4,28.1]}}}
    initial=o.status(p,cfg)
    assert not initial['persisted'] and not o.path(p).exists()
    r=o.write(p,cfg)
    assert r==initial['current'] and r['effective_ms'] is None
    assert r['baseline']=={'temperature_c':[27.4,28.1],'relative_humidity_pct':[60,62]}
    edited=o.write(p,cfg,expected=r['id'],baseline=NEW,clock=lambda:START)
    assert edited['number']==2 and edited['parent_id']==r['id'] and edited['effective_ms']==START
    assert o.current(p,{})==edited
    assert o.status(p,{})['history']==[edited,r]
    assert o.write(p,{},expected=edited['id'],baseline=NEW)==edited
    with sqlite3.connect(o.path(p)) as db:
        with pytest.raises(sqlite3.IntegrityError,match='append-only'):
            db.execute('DELETE FROM objective_revision')
        with pytest.raises(sqlite3.IntegrityError,match='append-only'):
            db.execute('UPDATE objective_revision SET payload=payload')


@pytest.mark.parametrize('bad',[
    None,[],{}, {'temperature_c':[28,27],'relative_humidity_pct':[60,62]},
    {'temperature_c':[True,28],'relative_humidity_pct':[60,62]},
    {'temperature_c':[27,float('inf')],'relative_humidity_pct':[60,62]},
    {'temperature_c':[27,28],'relative_humidity_pct':[0,62]},
    {'temperature_c':[27,28],'relative_humidity_pct':[60,101]},
    {'temperature_c':[27,28],'relative_humidity_pct':[60,62],'device':'meter'},
])
def test_validation(bad):
    with pytest.raises(ValueError):o.validate(bad)


def test_concurrent_cas_and_clock_rollback(objective_dir):
    p=objective_dir/'data.db';p.touch();r=o.write(p,{})
    def update(v):
        try:return o.write(p,{},expected=r['id'],baseline={**NEW,'temperature_c':[v,28.3]},clock=lambda:START)
        except o.Conflict:return None
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(update,[27.1,27.2]))
    assert sum(x is not None for x in results)==1
    active=o.current(p,{})
    with pytest.raises(ValueError,match='clock'):
        o.write(p,{},expected=active['id'],baseline=r['baseline'],clock=lambda:START-1)
    assert len(o.status(p,{})['history'])==2


def test_api_authority_validation_and_no_source_mutation(case):
    p,cfg,_,_=case
    init_db(p,'compact')
    cfg['commands_enabled']=False
    app=create_app(cfg,p); client=app.test_client()
    original=deepcopy(cfg); before=sha256(p.read_bytes()).digest()
    url='/api/environmental-objectives'
    r=client.get(url).get_json()
    assert r['can_edit'] and not o.path(p).exists()
    payload={'expected_revision':r['current']['id'],'baseline':NEW}
    assert client.post(url,json=payload).status_code==403
    assert client.post(url,json=payload,headers={'Origin':'https://other.test'}).status_code==403
    assert client.post(url,json=payload,headers={'Origin':'http://localhost'},environ_base={'REMOTE_ADDR':'192.0.2.1'}).status_code==403
    assert not client.get(url,environ_base={'REMOTE_ADDR':'192.0.2.1'}).get_json()['can_edit']
    assert client.post(url,json={**payload,'baseline':{}},headers={'Origin':'http://localhost'}).status_code==400
    assert not o.path(p).exists()
    result=client.post(url,json=payload,headers={'Origin':'http://localhost'})
    assert result.status_code==200 and result.get_json()['current']['baseline']==NEW
    assert client.post(url,json=payload,headers={'Origin':'http://localhost'}).status_code==409
    assert client.get(url).get_json()['current']==result.get_json()['current']
    assert sha256(p.read_bytes()).digest()==before and cfg==original


def test_joint_cache_revisions_and_retrospective_policy(case):
    p,cfg,_,_=case
    with sqlite3.connect(p) as db:
        fan_ticks(db,LV,[0,12,12,12,0,0,12,12,0])
        fan_ticks(db,BR,[8,8,0,0,8,8,0,0,8])
    first=o.write(p,cfg)
    old=j.analyze(p,cfg,24,end_ms=END)
    assert old['policy']['objective_revision']==first
    key=cache.source_key(p,cfg)
    cache.publish(cache.cache_path(p),key,old)
    assert cache.cached(p,cfg)['status']=='observed'
    pinned=o.snapshot_config(p,cfg)
    active=o.write(p,cfg,expected=first['id'],baseline=NEW,clock=lambda:START)
    assert cache.source_key(p,cfg)!=key
    pending=cache.cached(p,cfg)
    assert pending['status']=='pending' and pending['policy']['objective_revision']==active
    assert j.policy(pinned)['objective_revision']==first
    new=j.analyze(p,cfg,24,end_ms=END)
    assert new['policy']['objective_revision']==active and new['policy']['baseline']==NEW
    assert old['combined']['total']['energy_kwh']==new['combined']['total']['energy_kwh']
    cache.publish(cache.cache_path(p),cache.source_key(p,cfg),new)
    assert cache.cached(p,cfg)['policy']['objective_revision']==active


def test_forecasts_freeze_revision_and_preserve_outcomes(case):
    p,cfg,_,db=case
    first=o.write(p,cfg)
    pinned=o.snapshot_config(p,cfg)
    rev=seed_revision(p,pinned,db)
    t=START+6*MIN
    assert f.issue(db,p,cfg,rev,lambda:t)==8
    old=[(r['id'],r['evidence']) for r in db.execute('SELECT * FROM issue')]
    assert all(f.unpack(e)['objective_revision']==first for _,e in old)
    updated=o.write(p,cfg,expected=first['id'],baseline=NEW,clock=lambda:START+30*MIN)
    now=START+f.m.HOUR+MIN
    assert f.issue(db,p,cfg,rev,lambda:now)==0
    # A previously pinned config cannot publish after a change either.
    assert f.issue(db,p,pinned,rev,lambda:now)==0
    results=f.tick(db,p,cfg,lambda:now,train=True)
    assert results['trained'] and results['issued']==8
    latest=f.latest_revision(db)
    assert f.unpack(latest['payload'])['objective_revision']==updated
    assert [tuple(r) for r in db.execute('SELECT id,evidence FROM issue WHERE issued_ms=?',(t,))]==old
    current=db.execute('SELECT * FROM issue WHERE issued_ms=?',(now,)).fetchall()
    assert all(f.unpack(r['evidence'])['objective_revision']==updated for r in current)
    assert db.execute('SELECT COUNT(*) FROM outcome').fetchone()[0]>0


def test_invalid_store_not_silently_replaced(case):
    p,cfg,_,_=case
    o.path(p).write_bytes(b'not a database')
    with pytest.raises(sqlite3.Error):o.current(p,cfg)
    assert cache.cached(p,cfg)['status']=='unavailable'
    assert o.path(p).read_bytes()==b'not a database'


def test_required_store_cannot_silently_fall_back(objective_dir):
    p=objective_dir/'source.db';p.touch()
    first=o.write(p,{})
    cfg={'_environmental_objective_store_required':True}
    o.path(p).unlink()
    with pytest.raises(ValueError,match='missing'):o.snapshot_config(p,cfg)
    with pytest.raises(ValueError,match='missing'):o.status(p,cfg)
    with pytest.raises(ValueError,match='missing'):o.write(p,cfg,expected=first['id'],baseline=NEW)
    assert not o.path(p).exists()


def test_joint_worker_resets_refresh_timing_on_edit(case,monkeypatch):
    p,cfg,_,_=case
    first=o.write(p,cfg)
    calls=[]
    class Stop:
        n=0
        def wait(self,seconds):self.n+=1;return self.n>=4
        def is_set(self):return self.n>=4
    def refresh(source,config,hours):
        calls.append(hours)
        if len(calls)==1:
            o.write(p,cfg,expected=first['id'],baseline=NEW,clock=lambda:START)
    monkeypatch.setattr(cache,'cached',lambda *a,**k:{'last_attempt_ms':None})
    monkeypatch.setattr(cache,'refresh',refresh)
    cache.serve(p,cfg,Stop(),initial_delay=0,tick=0)
    assert calls==[24,24,168]
