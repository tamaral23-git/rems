"""E4.4b causal receipt and matched-cohort benchmarks."""
from copy import deepcopy
import hashlib
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from rems import model_multivariable as m
from test_frigidaire_analysis import source, START, END, obs, MIN
from test_joint_analysis import config_with_fans

H=m.HOUR
T=START
def stream(points):
    return m.Stream(m.Sample(t,r,i+1,v) for i,(t,r,v) in enumerate(points))

def pairs(times, delayed=0):
    return m.Pairs(stream([(t,t+delayed,28.) for t in times]),
                   stream([(t,t+delayed,62.) for t in times]))

def test_corrections_and_late_metar():
    t=stream([(T,T,28),(T,T+10*MIN,29)])
    rh=stream([(T,T,64)])
    p=m.Pairs(t,rh)
    assert p.at(T,T)['values'][0]==28
    assert p.at(T,T+10*MIN)['values'][0]==29
    assert p.initial(T)[0]==T
    assert p.initial(T)[1]['values'][0]==28
    weather=pairs([T-10*MIN], delayed=20*MIN)
    assert m.weather_feature(weather,T,p.initial(T)[1]) is None
    assert m.weather_feature(weather,T+10*MIN,p.initial(T)[1]) is not None

def test_initial_requires_timely_receipt():
    assert pairs([T], delayed=6*MIN).initial(T) is None
    assert pairs([T+2*MIN], delayed=3*MIN).initial(T)[0]==T+5*MIN

def meter(powers, relay, bounds=(None,None)):
    return m.Meter(stream(powers),stream(relay),bounds)

def test_prior_meter_no_future_value_or_future_gap():
    times=list(range(T-H,T+1,MIN))
    p=[(t,t,8.) for t in times]
    r=[(t,t,1.) for t in times]
    baseline=meter(p,r).summarize(T)
    assert baseline['values']==pytest.approx([8,100])
    # Later correction, future observation and not-yet-received interstitial
    # sample must not affect prior coverage, value, or evidence digest.
    a=meter(p+[(T,T+MIN,500),(T+MIN,T+MIN,500),(T-30*MIN+100,T+MIN,99)],r)
    assert a.summarize(T)==baseline
    assert baseline['evidence']['last_received_ms']<=T

def test_meter_coverage_bounds_and_invalid():
    times=list(range(T-H,T+1,MIN))
    p=[(t,t,8.) for t in times]
    r=[(t,t,1.) for t in times]
    assert meter(p,r,(T-H+1,None)).summarize(T) is None
    assert meter(p[:40],r[:40]).summarize(T) is None
    assert meter(p,[(t,t,0.) for t in times]).summarize(T) is None

def test_trend_uses_only_causal_history():
    ts=list(range(T-H,T+1,5*MIN))
    p=pairs(ts)
    now=p.at(T,T)
    assert m.trend_feature(p,T,now)['values']==[0,0]
    # Insufficient timely historical span; all received after issue.
    late=pairs(ts[:-1],delayed=2*H)
    assert m.trend_feature(late,T,now) is None

def test_training_labels_must_arrive_before_split():
    split=T+H
    # Last 20 min of training observations is received after split.
    times=list(range(T,T+2*H+1,5*MIN))
    temp=stream([(t,t if t<T+40*MIN or t>=split else split+MIN,28) for t in times])
    rh=stream([(t,t,62) for t in times])
    p=m.Pairs(temp,rh)
    empty=m.Pairs(m.Stream(),m.Stream())
    meters={r:meter([],[]) for r in (*m.ROOMS,'frigidaire')}
    rows,rejected=m.qualified_rows(p,empty,meters,empty,T,T+2*H,split)
    assert len(rows)==1 and rows[0]['clock_start_ms']==split
    assert rejected['unqualified_target']==1
    assert max(r[2] for r in rows[0]['initial_receipts'])<=rows[0]['issue_ms']

def test_matched_models_and_fallback():
    rows=[]
    for i in range(120):
        a=T+i*H
        x=float(i%5-2)
        f={g:None for g in m.GROUPS}
        if i!=119:
            f['trend']=m.feature([x,0],{})
        rows.append({'clock_start_ms':a,'start_ms':a,'issue_ms':a,
                     'end_ms':a+H-MIN,'initial':[28.,16.],
                     'actual':[28.+x*.1,16.-x*.2],'features':f})
    split=T+90*H
    result=m.evaluate(deepcopy(rows),T,T+120*H,split)
    c=result['candidates']['indoor_trend']
    assert c['status']=='benchmark_ready'
    assert c['train_complete_windows']==90
    assert c['supported_validation_windows']==29 and c['fallback_windows']==1
    assert c['mae_skill_vs_matched_indoor']['temperature_c']>.8
    for method in ('candidate','matched_indoor','persistence'):
        assert c['matched_validation_metrics'][method]['windows']==29
    assert result['validation_rows'][-1]['predictions']['indoor_trend']==[28,16]
    assert result['candidates']['indoor_weather']['status']=='insufficient_training'
    assert result['candidates']['indoor_weather']['fallback_windows']==30
    for r in rows[90:]:
        r['actual']=[35.,25.]
    changed=m.evaluate(rows,T,T+120*H,split)
    assert [r['predictions'] for r in result['validation_rows']]==[r['predictions'] for r in changed['validation_rows']]
    assert c['model']==changed['candidates']['indoor_trend']['model']

def test_read_only_compact_fixture_and_row_limit():
    root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
    root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='test-multivar-',dir=root) as d:
        db,cfg=source(Path(d))
        cfg=config_with_fans(cfg)
        # Extend the fixture to one qualified hour, with an explicit late weather record.
        with sqlite3.connect(db) as conn:
            for t in range(START+20*MIN,END+1,5*MIN):
                for dev in ('lv','br'):
                    obs(conn,dev,'temperature_c',28,'C',t,'mqtt')
                    obs(conn,dev,'relative_humidity_pct',62,'%',t,'mqtt')
        before=hashlib.sha256(db.read_bytes()).hexdigest()
        out=m.build(db,cfg,24,end_ms=END)
        assert out['status']=='insufficient_evidence'
        assert out['source']['source_rows']>0
        assert out['authority']=='offline_observation_only'
        assert hashlib.sha256(db.read_bytes()).hexdigest()==before
        assert json.dumps(out,allow_nan=False)
        with pytest.raises(ValueError,match='row budget'):
            m.build(db,cfg,24,end_ms=END,row_limit=1)
        assert hashlib.sha256(db.read_bytes()).hexdigest()==before
