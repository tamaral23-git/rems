"""E4.4d historical gate, receipt chronology, calibration and fallback."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import sqlite3

import pytest
from rems import model_adaptive as a
from rems import model_conditions as c
from rems import model_multivariable as m
from test_model_multivariable import stream,T,H,MIN
from test_model_conditions import BASE,row
from test_frigidaire_analysis import source,START,END,obs
from test_joint_analysis import config_with_fans


def historical(regime='stable',temp=.2,ah=.2,trend_result=(.05,.4),
               condition_result=(.4,.05),supported=True):
    """Candidate residuals against known outcome; every unqualified model
    must actually use persistence."""
    r={'initial':[28.,16.],'actual':[28.+temp,16.+ah],
       'conditions':{'primary':regime},'predictions':{'persistence':[28.,16.]},
       'supported':{}}
    for n in c.SPECS:
        r['predictions'][n]=r['initial'][:]
        r['supported'][n]=False
    for n,error in [('trend',trend_result),('condition_trend_half',condition_result)]:
        if supported:
            r['predictions'][n]=[r['actual'][k]+error[k] for k in range(2)]
            r['supported'][n]=True
    return r


def test_selects_per_target_and_conservative_rare_regime():
    folds=[[historical() for _ in range(12)]+[historical('warming')] for _ in range(3)]
    s=a.select(folds)
    for group in ('global','stable'):
        choice=s['global'] if group=='global' else s['conditions'][group]
        assert choice['temperature_c']['selected']=='trend'
        assert choice['absolute_humidity_g_m3']['selected']=='condition_trend_half'
        assert choice['temperature_c']['selected_evidence']['positive_folds']==3
    assert all(x['selected']=='persistence' for x in s['conditions']['warming'].values())
    assert all(x['selected']=='persistence' for x in s['conditions']['history_unavailable'].values())


def test_rejects_pooled_improvement_with_adverse_fold():
    f=[[historical(trend_result=(.01,.4)) for _ in range(12)] for _ in range(2)]
    f.append([historical(trend_result=(.3,.4)) for _ in range(12)])
    x=a.choose(f,0)
    ev=x['candidates']['trend']
    assert ev['skill']>.05 and ev['positive_folds']==2
    assert ev['adverse_folds']==1 and 'adverse_fold' in ev['rejections']
    assert x['selected']=='persistence'


def test_rejects_sparse_support_and_no_positive_folds():
    f=[[historical() for _ in range(4)]+[historical(supported=False) for _ in range(20)] for _ in range(3)]
    x=a.choose(f,0)
    assert x['selected']=='persistence'
    assert 'insufficient_support_fraction' in x['candidates']['trend']['rejections']
    assert 'insufficient_positive_folds' in x['candidates']['trend']['rejections']
    f=[[historical(temp=0) for _ in range(35)] for _ in range(3)]
    assert a.choose(f,0)['selected']=='persistence'


def test_fallback_and_routes_are_independent_of_actual_outcome():
    folds=[[historical() for _ in range(12)] for _ in range(3)]
    s=a.select(folds)
    r=historical()
    # Selected learned T candidate unavailable at issue; no model shopping.
    r['supported']['trend']=False
    r['predictions']['trend']=r['initial'][:]
    a.route(r,s)
    assert r['routes']['adaptive_condition'][0]['effective']=='persistence'
    assert r['routes']['adaptive_condition'][0]['reason']=='selected_model_unavailable'
    assert r['routes']['adaptive_condition'][1]['effective']=='condition_trend_half'
    p=deepcopy(r['predictions'])
    r['actual']=[35,22]
    a.route(r,s)
    assert r['predictions']==p


def test_calibration_separate_effective_models_and_sparse_interval():
    folds=[[historical() for _ in range(12)] for _ in range(3)]
    s=a.select(folds)
    rows=[historical() for _ in range(30)]+[historical(supported=False) for _ in range(10)]
    for r in rows:a.route(r,s)
    cal=a.calibration(rows)
    q=cal['adaptive_condition']['temperature_c']['trend']['pooled']
    assert q['samples']==30 and q['absolute_error_radius']==pytest.approx(.05)
    assert cal['adaptive_condition']['temperature_c']['persistence']['pooled'] is None
    one=historical();a.route(one,s);a.intervals(one,cal)
    assert one['intervals']['adaptive_condition'][0]['scope']=='same_regime_and_effective_model'
    assert one['intervals']['adaptive_condition'][0]['upper']-one['intervals']['adaptive_condition'][0]['lower']==pytest.approx(.10)
    fb=historical(supported=False);a.route(fb,s);a.intervals(fb,cal)
    assert fb['intervals']['adaptive_condition'][0] is None
    mm=a.summarize([one,fb])['adaptive']['adaptive_condition']['temperature_c']
    assert mm['learned_windows']==1 and mm['persistence_windows']==1
    assert mm['uncertainty']['interval_windows']==1


def test_quantile_rank_and_boundary_validation():
    assert a.quantile(list(range(23))) is None
    q=a.quantile(list(range(30)))
    assert q['rank']==28 and q['absolute_error_radius']==27
    b=a.boundaries(T,T+21*24*H)
    assert T<b[0]<b[1]<b[2]<b[3]<T+21*24*H
    with pytest.raises(ValueError,match='too short'):
        a.boundaries(T,T+2*H)


def make_issues(start,end):
    records=[]
    for i,t in enumerate(range(start,end,H)):
        r=row(i)
        r.update(clock_start_ms=t,issue_ms=t,start_ms=t)
        r.pop('actual')
        records.append(r)
    return records


def series(start,end,corrections=(),val_temp=None,split=None):
    times=list(range(start,end+1,5*MIN))
    temp=[(t,t,28. if val_temp is None or t<split else val_temp) for t in times]
    temp+=list(corrections)
    return m.Pairs(stream(temp),stream([(t,t,62.) for t in times]))


def test_fold_receipt_cutoff_and_purge_at_all_boundaries():
    start=T;split=T+120*H;end=T+144*H
    cut=a.boundaries(start,split)
    initial_target=T+30*MIN
    p=series(start,end,[(initial_target,cut[0]+MIN,29.)])
    issues=make_issues(start,end)
    v=a.horizon_benchmark(p,issues,30,start,split,end,cut)
    first=v['selection_folds'][0]['training']['rows'][0]
    second=v['selection_folds'][1]['training']['rows'][0]
    assert first['actual'][0]==28. and second['actual'][0]==29.
    for part in v['selection_folds']:
        for r in part['training']['rows']:
            assert r['target_due_ms']+c.TOL<part['validation_start_ms']
            assert max(x[2] for x in r['target_pair']['receipts'])<part['validation_start_ms']
        for r in part['validation']['rows']:
            assert r['issue_ms']>=part['validation_start_ms']
            assert r['target_due_ms']+c.TOL<part['validation_end_exclusive_ms']
    for r in v['calibration']['training']['rows']:
        assert r['target_due_ms']+c.TOL<cut[-1]
    for r in v['training']['rows']:
        assert r['target_due_ms']+c.TOL<split
    for r in v['validation']['rows']:
        assert r['issue_ms']>=split


def test_outer_targets_cannot_change_selection_calibration_or_predictions():
    start=T;split=T+120*H;end=T+150*H
    cut=a.boundaries(start,split)
    issues=make_issues(start,end)
    x=a.horizon_benchmark(series(start,end),issues,30,start,split,end,cut)
    y=a.horizon_benchmark(series(start,end,val_temp=31.,split=split),issues,30,start,split,end,cut)
    assert x['selection']==y['selection']
    assert x['calibration']['bands']==y['calibration']['bands']
    assert x['training']['fit_bank']==y['training']['fit_bank']
    assert [r['predictions'] for r in x['validation']['rows']]==[r['predictions'] for r in y['validation']['rows']]
    assert x['validation']['metrics']!=y['validation']['metrics']


def test_calibration_outcomes_cannot_select_models():
    start=T;split=T+120*H;end=T+150*H
    cut=a.boundaries(start,split)
    issues=make_issues(start,end)
    x=a.horizon_benchmark(series(start,end),issues,30,start,split,end,cut)
    y=a.horizon_benchmark(series(start,end,val_temp=32.,split=cut[-1]),issues,30,start,split,end,cut)
    assert x['selection']==y['selection']
    assert x['calibration']['bands']!=y['calibration']['bands']


def test_read_only_fixture_budget_and_explicit_split():
    root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
    with TemporaryDirectory(prefix='test-adaptive-',dir=root) as tmp:
        db,cfg=source(Path(tmp));cfg=config_with_fans(cfg)
        with sqlite3.connect(db) as conn:
            for t in range(START+20*MIN,END+1,5*MIN):
                for dev in ('lv','br'):
                    obs(conn,dev,'temperature_c',28,'C',t,'mqtt')
                    obs(conn,dev,'relative_humidity_pct',62,'%',t,'mqtt')
        before=hashlib.sha256(db.read_bytes()).hexdigest()
        out=a.build(db,cfg,24,end_ms=END,validation_start_ms=(END//H-3)*H)
        assert out['status']=='insufficient_evidence'
        assert out['authority']=='offline_observation_only'
        assert out['split']['outer_split']=='explicit whole-hour boundary'
        assert out['source']['source_rows']>0
        for role in m.ROOMS:
            assert set(out['rooms'][role]['horizons'])=={'30','60','120','240'}
        assert json.dumps(out,allow_nan=False)
        assert json.loads(a.display(a.compact_report(out)))['version']==a.VERSION
        with pytest.raises(ValueError,match='whole clock hour'):
            a.build(db,cfg,24,end_ms=END,validation_start_ms=END-1)
        with pytest.raises(ValueError,match='row budget'):
            a.build(db,cfg,24,end_ms=END,row_limit=1)
        assert hashlib.sha256(db.read_bytes()).hexdigest()==before
