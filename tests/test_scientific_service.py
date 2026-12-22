import json
import sqlite3
import threading
from pathlib import Path
from test_scientific_backfill import stores, go, START, DAY
from rems.scientific_backfill import run
from rems import scientific_service as service


def test_fingerprint_skip_and_late_change(stores):
    go(stores,max_units=2)
    a=go(stores,max_units=2,fingerprint=True)
    assert all(x['fingerprint_skip'] for x in a['results'])
    with sqlite3.connect(stores[0]) as db:
        db.execute('UPDATE observations SET value=120 WHERE observed_at_ms=?',(START+DAY,))
    b=go(stores,max_units=2,fingerprint=True)
    assert all(x['changed']==313 and not x.get('fingerprint_skip') for x in b['results'])


def test_unverified_complete_not_skipped(stores):
    go(stores,max_units=2)
    with sqlite3.connect(stores[1]) as db:
        db.execute("UPDATE derived_jobs SET detail='scientific-engine-v1'")
    a=go(stores,max_units=2,fingerprint=True)
    assert all(not x.get('fingerprint_skip') and x['changed']==0 for x in a['results'])


def test_new_only(stores):
    go(stores,max_units=2)
    assert go(stores,max_units=20,reconcile=False)['attempted']==0
    a=run(*stores,origin='test',gaps={1:300000},now_ms=START+3*DAY,pause=0,max_units=20,reconcile=False)
    assert a['attempted']==1 and a['results'][0]['start_ms']==START+2*DAY


def test_missing_summary_repaired(stores):
    go(stores,max_units=2)
    with sqlite3.connect(stores[1]) as db:
        db.execute("DELETE FROM derived_windows WHERE resolution='5m' AND start_ms=?",(START,))
    a=go(stores,max_units=2,fingerprint=True)
    assert a['status']=='passed' and a['results'][0]['changed']>0


def test_service_health_and_assessment(tmp_path,monkeypatch):
    stop=threading.Event(); calls=[]
    def cycle(*args):
        calls.append(args[-1]); stop.set(); return dict(status='passed',attempted=0)
    monkeypatch.setattr(service,'cycle',cycle)
    monkeypatch.setattr(service,'assessment',lambda root:dict(ok=True))
    (tmp_path/'data').mkdir()
    service.serve(tmp_path,tmp_path/'raw.db',stop)
    assert calls==[True] and service.health(tmp_path)['report']['status']=='passed'
    assert json.loads((tmp_path/'data/scientific-assessment.json').read_text())=={'ok':True}


def test_cleanup_only_known_files(tmp_path):
    d=tmp_path/'data/derived-benchmarks/1y'; d.mkdir(parents=True)
    (d/'synthetic.db').write_bytes(b'123'); (d/'report.json').write_text('{}')
    (tmp_path/'data/scientific.db').write_bytes(b'keep')
    a=service.cleanup_inventory(tmp_path)
    assert a['total_bytes']==3 and a['deleted']==0 and (d/'synthetic.db').exists()
    (d/'synthetic.db').unlink(); (d/'synthetic.db').symlink_to(tmp_path/'data/scientific.db')
    assert service.cleanup_inventory(tmp_path)['candidates']==[]


def test_metar_gap_policy(tmp_path, monkeypatch):
    from datetime import datetime, timezone, timedelta
    from rems.compact_schema import initialize
    from rems.outdoor_environment import store
    p=tmp_path/'raw.db'
    with sqlite3.connect(p) as db: initialize(db)
    now=datetime.now(timezone.utc)
    store(p,[dict(icaoId='PGSN',obsTime=(now-timedelta(days=2)).timestamp(),temp=28,dewp=24,altim=1010,wspd=10,wdir=90,wgst=15)],now)
    streams=service.inventory(p)
    expected={s['stream'] for s in streams if s['supported']}
    gaps=service.provider_gaps(p,{999:120000})
    assert len(expected)==7
    assert gaps=={999:120000,**{sid:5400000 for sid in expected}}
    sid=min(expected)
    assert service.provider_gaps(p,{sid:7200000})[sid]==7200000
    result=run(p,tmp_path/'derived.db',origin='test',gaps=gaps,max_units=20,pause=0)
    assert result['status']=='passed' and result['attempted']==7
    monkeypatch.setattr(service,'inventory',lambda _: [dict(stream=123,device='other',room='outdoor',supported=True,metric='temperature_c',unit='C',source='metar')])
    assert service.provider_gaps(p,{})=={}
