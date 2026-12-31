"""E4.5c: bounded, receipt-aware room observation matching and transition."""
import json
import sqlite3
from datetime import datetime, timezone, timedelta
from rems import observation_pairing as p, model_multivariable as m
from rems import model_forecast as f, forecast_analysis as view, model_conditions as c
from rems.environmental_history import _pair
from rems.frigidaire_analysis import paired
from test_model_forecast import case, seed_revision
from test_frigidaire_analysis import START, MIN
from test_model_multivariable import stream

T=START

def test_exact_boundary_ambiguity_and_no_reuse():
    assert list(p.PairIndex([0,360000,720000],[15000,375001,720000],15000).matches())==[(15000,0,15000),(720000,720000,720000)]
    # Two candidates either side: no guessing or multiple use.
    assert list(p.PairIndex([0,10000],[5000],15000).matches())==[]
    assert list(p.PairIndex([5000],[0,10000],15000).matches())==[]
    assert p.tolerance('mqtt')==15000 and p.tolerance('mqtt',p.LEGACY)==0
    assert p.tolerance('frigidaire_cloud')==0 and p.tolerance('metar')==0

def test_receipts_later_timestamp_and_future_candidates():
    temp=stream([(T+7000,T+8000,28),(T+7000,T+MIN,29)])
    humidity=stream([(T,T,62),(T+5000,T+2*MIN,63)])
    pair=m.Pairs(temp,humidity,tolerance_ms=15000)
    assert pair.at(T+7000,T+7000) is None
    first=pair.at(T+7000,T+8000)
    assert first['at']==T+7000 and first['available']==T+8000
    assert first['values'][0]==28 and first['rh']==62
    assert first['receipts'][0][1:]==[T+7000,T+8000]
    assert first['receipts'][1][1:]==[T,T]
    assert pair.initial(T)==(T+8000,first)
    assert pair.at(T+7000,T+MIN)['values'][0]==29
    # Future-arriving alternate counterpart cannot hide the initial pair.
    assert pair.at(T+7000,T+2*MIN) is None
    assert pair.at(T+7000,T+8000)==first

def test_bad_quality_not_backfilled_and_true_gap_rejected():
    temp=stream([(T,T,28),(T,T+1000,None),(T+6*MIN,T+6*MIN,28)])
    hum=stream([(T+500,T+500,62),(T+6*MIN,T+6*MIN,62)])
    pair=m.Pairs(temp,hum,tolerance_ms=15000)
    assert pair.at(T+500,T+500)
    assert pair.at(T+500,T+2000) is None
    tt=[T,T+6*MIN,T+30*MIN]
    pair=m.Pairs(stream([(x+7000,x+7000,28) for x in tt]),stream([(x,x,62) for x in tt]),tolerance_ms=15000)
    assert c.label(pair,{'issue_ms':T+7000,'start_ms':T+7000},30,T+50*MIN)==(None,'gap')

def test_retrospective_and_receipt_aware_use_same_pairs():
    class Extract:
        def metric(self,device,metric,unit,source,pad=None):
            return ({T+7000:(28,1),T+6*MIN:(28.1,3)} if metric=='temperature_c'
                    else {T:(62,2),T+6*MIN:(63,4)})
    points=paired(Extract(),'room','mqtt','temperature_c','relative_humidity_pct')
    assert points.times==[T+7000,T+6*MIN]
    assert points.items[0][1]['temperature_observation_id']==1
    assert points.items[0][1]['humidity_at_ms']==T
    assert paired(Extract(),'room','shelly_ht_gen3','temperature_c','relative_humidity_pct').times==[T+6*MIN]
    live=m.Pairs(stream([(T+7000,T+7000,28),(T+6*MIN,T+6*MIN,28.1)]),
                 stream([(T,T,62),(T+6*MIN,T+6*MIN,63)]),tolerance_ms=15000)
    assert [live.at(t,T+MIN*10)['values'][1] for t in live.times]==[x[1]['absolute_humidity_g_m3'] for x in points.items]

def test_history_does_not_cross_sources_or_reporting_cycles():
    def string(ms): return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat()
    result=_pair({'temperature':[(string(T+7000),28,'ok','mqtt'),
                                 (string(T+MIN),28,'ok','mqtt'),
                                 (string(T+2*MIN),28,'ok','shelly_ht_gen3')],
                  'humidity':[(string(T),62,'ok','mqtt'),
                              (string(T+MIN+20000),62,'ok','mqtt'),
                              (string(T+2*MIN),62,'ok','mqtt')]})
    assert len(result)==1
    assert datetime.fromisoformat(result[0]['at']).timestamp()*1000==T+7000

def test_legacy_pending_and_new_cohorts_stay_separate(case,monkeypatch):
    source,cfg,ledger,db=case
    rev=seed_revision(source,cfg,db)
    # An issue already persisted by E4.5b has no pairing metadata.
    old_time=T+6*MIN
    spec,reader,indoor,weather,meters,cloud=f.read_source(source,cfg,T-m.HOUR,old_time,f.LIVE_ROWS)
    room='living_room'
    row=f.live_row(m.Pairs(*indoor[room].streams),weather,meters,cloud,old_time,spec['baseline'])
    trained=f.unpack(rev['payload'])
    with db:
        ident=db.execute('INSERT INTO issue(room,hour_ms,asof_ms,issued_ms,revision_id,evidence) VALUES(?,?,?,?,?,?)',
                         (room,T,old_time,old_time,rev['id'],f.pack({**row,'sensor':f.room_streams(spec,reader,room)}))).lastrowid
        for h in c.HORIZONS:
            due=old_time+h*MIN
            db.execute('INSERT INTO forecast VALUES(?,?,?,?,?)',(ident,h,due,due+c.TOL+f.GRACE,
                       f.encode(f.produce(row,trained['rooms'][room]['horizons'][str(h)]))))
    old_bytes=db.execute('SELECT evidence FROM issue WHERE id=?',(ident,)).fetchone()[0]
    # Synthetic fixture only: simulate receipt timestamps 7 seconds apart.
    with sqlite3.connect(source) as raw:
        raw.execute("""UPDATE observations SET observed_at_ms=observed_at_ms+7000,
          received_at_ms=received_at_ms+7000 WHERE observed_at_ms>=?
          AND stream_id IN (SELECT stream_id FROM measurement_streams
          WHERE source='mqtt' AND metric='relative_humidity_pct')""",(T+20*MIN,))
    new_time=T+m.HOUR+MIN
    assert f.issue(db,source,cfg,rev,lambda:new_time)==8
    now=new_time+30*MIN+c.TOL+f.GRACE
    f.score(db,source,cfg,lambda:now)
    assert db.execute('SELECT status FROM outcome WHERE issue_id=? AND horizon=30',(ident,)).fetchone()[0]=='unavailable'
    newer=db.execute("""SELECT o.* FROM outcome o JOIN issue i ON i.id=o.issue_id
                      WHERE i.issued_ms=? AND horizon=30""",(new_time,)).fetchall()
    assert len(newer)==2 and all(x['status']=='qualified' for x in newer)
    assert all(json.loads(x['detail'])['target_pair']['receipts'][0][1]!=
               json.loads(x['detail'])['target_pair']['receipts'][1][1] for x in newer)
    assert db.execute('SELECT evidence FROM issue WHERE id=?',(ident,)).fetchone()[0]==old_bytes
    monkeypatch.setattr(f,'default_ledger',lambda root:ledger)
    report=view.read_report(ledger.parent,source,24,clock=lambda:now)
    assert report['active_pairing']==p.METHOD
    assert set(report['cohorts'])=={p.LEGACY,p.METHOD}
    assert report['cohorts'][p.LEGACY]['counts']['qualified']==0
    assert report['cohorts'][p.METHOD]['counts']['qualified']==2
    assert sum(report['counts'].values())==12
    assert report['metrics']==report['cohorts'][p.METHOD]['metrics']
    assert f.summary(db,24,clock=lambda:now)['active_pairing']==p.METHOD
