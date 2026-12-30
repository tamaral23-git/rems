"""E4.4c fixed-horizon, issue-time condition and offline regression tests."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import sqlite3
import pytest

from rems import model_conditions as c
from rems import model_multivariable as m
from test_model_multivariable import stream, pairs, meter, T, H, MIN
from test_frigidaire_analysis import source, START, END, obs
from test_joint_analysis import config_with_fans

BASE={'temperature_c':[27.5,28.0],'relative_humidity_pct':[60.,62.]}


@pytest.mark.parametrize('h',c.HORIZONS)
def test_fixed_horizon_target_and_boundary_purge(h):
    # 4 minute cadence, target differs by <= 2 min, no interpolation.
    ts=list(range(T,T+(h+10)*MIN,4*MIN))
    p=pairs(ts)
    r={'issue_ms':T,'start_ms':T}
    y,err=c.label(p,r,h,T+(h+10)*MIN)
    assert err is None
    assert abs(y['horizon_offset_seconds'])<=120
    assert y['target_due_ms']==T+h*MIN and y['end_ms'] in ts
    # The complete tolerance window, not just chosen point, must be before split.
    assert c.label(p,r,h,T+(h+4)*MIN)==(None,'boundary')


def test_target_tie_break_and_avoid_future_corrections():
    ts=[T,T+10*MIN,T+20*MIN,T+28*MIN,T+32*MIN,T+42*MIN]
    p=m.Pairs(stream([(t,t,28.) for t in ts]+[(T+28*MIN,T+90*MIN,40.)]),
              stream([(t,t,62.) for t in ts]))
    y,err=c.label(p,{'issue_ms':T,'start_ms':T},30,T+60*MIN)
    assert err is None and y['end_ms']==T+28*MIN and y['actual'][0]==28.
    assert all(x[2]<=T+60*MIN for x in y['target_pair']['receipts'])


def test_target_late_and_gap_never_qualified():
    ts=[T,T+5*MIN,T+10*MIN,T+28*MIN]
    assert c.label(pairs(ts),{'issue_ms':T,'start_ms':T},30,T+40*MIN)==(None,'gap')
    p=pairs([T,T+10*MIN,T+20*MIN,T+30*MIN],delayed=H)
    assert c.label(p,{'issue_ms':T,'start_ms':T},30,T+40*MIN)==(None,'no_target')


def test_conditions_unknown_and_prospective_history():
    ts=list(range(T-H,T+1,5*MIN))
    p=m.Pairs(stream([(t,t,28.) for t in ts]+[(T-5*MIN,T+10*MIN,45.)]),
              stream([(t,t,62.) for t in ts]))
    init=p.at(T,T)
    hist=c.history(p,T,init)
    check=c.conditions(init,hist,None,{}, {},BASE)
    assert check['primary']=='stable'
    assert check['tags']['high_outdoor_moisture'] is None
    assert check['tags']['changing_equipment'] is None
    assert hist['rates']==[0,0]
    assert all(receipt[2]<=T for pair in hist['receipts'] for receipt in pair)
    unknown=c.conditions(init,None,None,{}, {},BASE)
    assert unknown['primary']=='history_unavailable' and unknown['tags']['stable'] is None


def test_high_moisture_and_changing_equipment():
    initial={'values':[28.,19.]}
    old={'values':[28.5,20.]}
    hist={'from':old,'range':[.5,1.], 'rates':[-.5,-1.]}
    cur={r:m.feature([8,100],{}) for r in (*m.ROOMS,'frigidaire')}
    prev={r:m.feature([8,100],{}) for r in (*m.ROOMS,'frigidaire')}
    prev['bedroom']=m.feature([0,0],{})
    f=c.conditions(initial,hist,m.feature([1,3],{}),cur,prev,BASE)
    assert f['primary']=='approaching_baseline'
    assert f['tags']['high_outdoor_moisture'] is True
    assert f['tags']['changing_equipment'] is True
    # Missing comparison does not imply stable equipment.
    assert c.conditions(initial,hist,None,cur,{},BASE)['tags']['changing_equipment'] is None


def row(i,regime='stable',missing=False):
    x=float(i%5-2)
    f={g:None for g in m.GROUPS}
    if not missing:
        f['trend']=m.feature([x,x*.1],{})
    tags={k:False for k in c.TAGS}
    tags['stable']=regime=='stable'
    tags['high_outdoor_moisture']=None
    tags['changing_equipment']=None
    return {'initial':[28.,16.],'actual':[28.+(.06 if regime=='stable' else .2)*x,16.+.1*x],
            'clock_start_ms':T+i*H,'issue_ms':T+i*H,'start_ms':T+i*H,
            'conditions':{'primary':regime,'tags':tags},'features':f}


def test_matched_models_fixed_shrink_and_label_independence():
    train=[row(i,'stable' if i%2==0 else 'warming') for i in range(90)]
    test=[row(i,'stable' if i%2==0 else 'warming') for i in range(90,120)]
    test[-1]=row(119,'moistening') # unseen primary
    test[-2]=row(118,missing=True)
    orig=deepcopy(test); result=c.evaluate(train,test)
    x=result['candidates']['condition_trend']
    assert x['status']=='benchmark_ready'
    assert x['train_complete_windows']==90 and x['supported_validation_windows']==28
    assert x['matched_global_metrics']['matched_global']['windows']==28
    assert x['matched_global_metrics']['condition_trend']['windows']==28
    assert test[-1]['supported']['condition_trend'] is False
    assert test[-2]['predictions']['condition_trend']==[28.,16.]
    assert result['candidates']['multivariable']['status']=='insufficient_training'
    assert result['candidates']['condition_trend_half']['model']==x['model']
    for r in test:
        assert r['predictions']['condition_trend_half']==pytest.approx(
            [(a+b)/2 for a,b in zip(r['initial'],r['predictions']['condition_trend'])])
    for r in orig:
        r['actual']=[39,22]
    b=c.evaluate(train,orig)
    assert [r['predictions'] for r in orig]==[r['predictions'] for r in test]
    assert b['candidates']['condition_trend']['model']==x['model']
    assert result['strata']['moistening']['evaluation_adequate'] is False


def test_compact_database_read_only_resource_budget_and_empty_strata():
    root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
    with TemporaryDirectory(prefix='test-conditions-',dir=root) as d:
        db,cfg=source(Path(d))
        cfg=config_with_fans(cfg)
        with sqlite3.connect(db) as conn:
            for t in range(START+20*MIN,END+1,5*MIN):
                for dev in ('lv','br'):
                    obs(conn,dev,'temperature_c',28,'C',t,'mqtt')
                    obs(conn,dev,'relative_humidity_pct',62,'%',t,'mqtt')
        before=hashlib.sha256(db.read_bytes()).hexdigest()
        out=c.build(db,cfg,24,end_ms=END)
        assert out['status']=='insufficient_evidence' and out['source']['source_rows']>0
        assert out['authority']=='offline_observation_only'
        for role in m.ROOMS:
            assert set(out['rooms'][role]['horizons'])=={'30','60','120','240'}
        assert json.dumps(out,allow_nan=False)
        assert json.dumps(c.compact_report(out),allow_nan=False)
        with pytest.raises(ValueError,match='row budget'):
            c.build(db,cfg,24,end_ms=END,row_limit=1)
        assert hashlib.sha256(db.read_bytes()).hexdigest()==before


def test_split_and_label_receipt_integrity_end_to_end():
    start=T
    end=T+12*H
    split=T+9*H
    ts=list(range(start-H,end+1,5*MIN))
    # Corrected value at an eligible training target but correction only after split.
    p=m.Pairs(stream([(t,t,28.) for t in ts]+[(T+30*MIN,split+MIN,35.)]),
              stream([(t,t,62.) for t in ts]))
    empty=m.Pairs(m.Stream(),m.Stream())
    meters={r:meter([],[]) for r in (*m.ROOMS,'frigidaire')}
    report=c.room_benchmark(p,empty,meters,empty,start,end,split,BASE)
    for h,v in report['horizons'].items():
        for r in v['training_rows']:
            assert r['target_due_ms']+c.TOL<split
            assert r['end_ms']<split
            assert r['actual'][0]==28
            assert max(x[2] for x in r['target_pair']['receipts'])<split
        for r in v['validation_rows']:
            assert r['issue_ms']>=split and r['end_ms']<=end
            assert abs(r['horizon_offset_seconds'])<=300
