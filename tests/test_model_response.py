"""E5.2a isolated response evidence, no device dispatch."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import threading
import time

import pytest
from rems import model_response as r, response_service as service, model_forecast as f
from rems import environmental_objectives as o, model_multivariable as m
from rems.joint_analysis import policy
from rems.app import create_app
from test_model_forecast import case
from test_model_multivariable import meter, pairs, stream
from test_frigidaire_analysis import START, MIN

H=m.HOUR
T=START//H*H
BASE={'temperature_c':[27.5,28.0],'relative_humidity_pct':[60,64]}


def row(i, *, effect=True, cutoff=None, high=None):
    at=T+i*4*H
    high=i%2 if high is None else high
    exposure=[10.,100.,8.,100.,250. if high else 10.,80. if high else 0.]
    initial=[28.,18.]
    rates=[.3,-.8] if high else [-.3,.8]
    if not effect:rates=[.1,-.2]
    return {'clock_start_ms':at,'issue_ms':at,'start_ms':at,'end_ms':at+H,
            'target_label_cutoff_ms':at+H if cutoff is None else cutoff,
            'initial':initial,'actual':[a+b for a,b in zip(initial,rates)],
            'duration_hours':1.,'rates':rates,'context':[28.,18.,-1.,3.,0.,0.,10.,100.,8.,100.,50.,20.],
            'exposure':exposure,'operation_bin':r.operation_bin(exposure),
            'meter_observed_kwh':{'living_room':.01,'bedroom':.008,'frigidaire':exposure[4]/1000}}


def cohorts(effect=True):
    return [[row(i,effect=effect) for i in range(a,b)] for a,b in ((0,96),(96,144),(144,192))]


def test_equipment_association_with_matched_comparators_and_calibration():
    train,cal,test=cohorts()
    result=r.evaluate(train,cal,test,BASE,.5)
    assert result['status']=='incremental_evidence'
    assert result['matched_calibration']==len(cal) and result['matched_validation']==len(test)
    assert {tuple(x['median_observed_rates']) for x in result['regimes']}=={(.3,-.8),(-.3,.8)}
    for x in result['metrics'].values():
        assert x['mae']['equipment']<1e-9
        assert x['mae']['context']>0
        assert x['mae']['persistence']>0
        assert x['incremental_evidence']
        assert 0<=x['empirical_coverage_pct']<=100
    for x in result['validation_predictions']:
        assert x['equipment']['distinct_utc_days']>=3
        assert all(t<x['issue_ms'] for t in x['equipment']['neighbor_clocks_ms'])


def test_no_incremental_skill_and_insufficient_evidence():
    train,cal,test=cohorts(False)
    out=r.evaluate(train,cal,test,BASE,.5)
    assert out['status']=='no_incremental_evidence'
    out=r.evaluate(train[:20],cal,test,BASE,.5)
    assert out['status']=='insufficient_evidence'
    assert out['matched_validation']==0
    assert out['metrics']['temperature_c']['mae']['equipment'] is None


def test_exposure_support_and_no_future_label():
    train,_,test=cohorts()
    q=deepcopy(test[0]);q['exposure'][0]=60.
    assert r.estimate(train,q,equipment=True) is None
    assert r.estimate(train,q,equipment=False) is not None
    bad=[{**x,'target_label_cutoff_ms':q['issue_ms']} for x in train]
    assert r.estimate(bad,q,equipment=False) is None
    assert r.estimate(train[:6],q,equipment=False) is None


def test_context_shift_blocks_both_models():
    train,_,test=cohorts()
    q=deepcopy(test[0]);q['context'][2]+=15
    assert r.estimate(train,q,equipment=False) is None
    assert r.estimate(train,q,equipment=True) is None


def test_calibration_is_not_test_and_chronological():
    train,cal,test=cohorts()
    result=r.evaluate(train,cal,test,BASE,.5)
    modified=[{**x,'actual':[x['actual'][0]+.9,x['actual'][1]+2]} for x in test]
    other=r.evaluate(train,cal,modified,BASE,.5)
    for k in m.FIELDS:
        assert result['metrics'][k]['interval_radius']==other['metrics'][k]['interval_radius']
        assert other['metrics'][k]['mae']['equipment']>result['metrics'][k]['mae']['equipment']


def test_measured_exposure_receipts_and_endpoint():
    ts=list(range(T,T+H+MIN,MIN))
    ps=[(t,t,8.) for t in ts];rs=[(t,t,1.) for t in ts]
    expected=meter(ps,rs).summarize_interval(T,T+H,T+2*H)
    assert expected['values']==pytest.approx([8,100])
    # No observation after the target, even if already received at replay.
    assert meter(ps+[(T+H+MIN,T+H+MIN,999)],rs).summarize_interval(T,T+H,T+2*H)==expected
    mtr=meter(ps+[(T+30*MIN,T+2*H+1,999)],rs)
    assert mtr.summarize_interval(T,T+H,T+2*H)==expected
    assert expected['evidence']['last_observed_ms']<=T+H
    assert meter(ps[:40],rs[:40]).summarize_interval(T,T+H,T+2*H) is None
    assert meter(ps,rs,(T+MIN,None)).summarize_interval(T,T+H,T+2*H) is None


def test_collected_windows_use_only_prior_context_and_bounded_exposure():
    ts=list(range(T-H,T+8*H+MIN,MIN))
    s=pairs(ts)
    weather=pairs(ts)
    ms={k:meter([(t,t,10.) for t in ts],[(t,t,1.) for t in ts]) for k in r.ROLES}
    rows,receipt=r.collect(s,weather,ms,T,T+8*H)
    assert len(rows)>=6
    assert receipt['qualified']+sum(receipt['rejected'].values())==receipt['clock_windows']
    for x in rows:
        assert x['initial_pair']['available']<=x['issue_ms']
        assert x['target_label_cutoff_ms']<receipt['end_ms']
        assert x['target_pair']['available']<=x['target_label_cutoff_ms']
        for evidence in x['exposure_receipts'].values():
            e=evidence['evidence']
            assert e['last_observed_ms']<=x['end_ms']
            assert e['last_received_ms']<=x['target_label_cutoff_ms']
        for evidence in x['context_receipts']['prior'].values():
            assert evidence['evidence']['last_received_ms']<=x['issue_ms']
    assert all(a['end_ms']<=b['start_ms'] for a,b in zip(rows,rows[1:]))


def test_build_source_read_only_and_objective(case):
    p,cfg,_,_=case
    objective=o.write(p,cfg)
    before=sha256(p.read_bytes()).digest()
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    assert sha256(p.read_bytes()).digest()==before
    assert report['objective_revision']==objective
    assert report['authority']=='observation_only'
    assert set(report['rooms'])==set(m.ROOMS)
    assert all(x['evidence_sha256']==f.digest(evidence[k]) for k,x in report['rooms'].items())


def test_append_only_response_ledger(case):
    p,cfg,root,_=case
    path=root.parent/'response.sqlite3'
    ident=f.path_identity(p)
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    with closing(service.open_ledger(path,ident)) as db:
        saved=service.publish(db,path,report,evidence,T+7*H)
        assert service.latest(db)==saved
        with pytest.raises(sqlite3.IntegrityError,match='append-only'):db.execute('DELETE FROM revision')
        with pytest.raises(ValueError,match='integrity'):
            service.publish(db,path,report,{},T+8*H)
    with closing(service.open_ledger(path,ident)) as db:assert service.latest(db)==saved
    with pytest.raises(ValueError,match='identity'):service.open_ledger(path,'different')


def test_worker_api_and_objective_invalidation(case,monkeypatch):
    p,cfg,root,_=case
    stop=threading.Event()
    original=o.write(p,cfg)
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    now=T+7*H
    monkeypatch.setattr(f,'utc_ms',lambda:now)
    monkeypatch.setattr(r,'build',lambda *args,**kw:(report,evidence))
    flask=create_app(cfg,p);client=flask.test_client()
    assert client.get('/api/response-model').json['state']=='not_started'
    assert client.post('/api/response-model').status_code==405
    assert client.post('/api/response-model-status').status_code==405
    worker=service.ResponseWorker(root.parent,p,cfg,stop,repository='compact',scientific_enabled=True,
                                  initial_delay=0,poll=.02)
    flask.extensions['response_worker']=worker
    try:
        assert worker.start()
        assert not worker.start()
        for i in range(150):
            result=client.get('/api/response-model').json
            if result['state']=='ready':break
            time.sleep(.02)
        assert result['state']=='ready' and result['report']['objective_revision']==original
        assert 'training' not in result['report']
        assert set(client.get('/api/response-model-status').json['report'])=={'trained_ms','elapsed_seconds','source_rows','objective_revision'}
        new=o.write(p,cfg,expected=original['id'],baseline=BASE,clock=lambda:now)
        assert new['number']==2
        result=client.get('/api/response-model').json
        assert result['report'] is None
        assert result['authority']=='observation_only'
    finally:
        stop.set();assert worker.join()


def test_response_ui_read_only_contract():
    static=Path(__file__).resolve().parents[1]/'src/rems/static'
    html=(static/'index.html').read_text()
    from test_analysis_ui_layout import DashboardLayout
    layout=DashboardLayout();layout.feed(html)
    for name in ('response-model-card','response-model-drawer','response-model-open'):
        assert layout.ids[name]=='tab-analysis'
    script=(static/'js/views/response-model.js').read_text()
    assert script.count('/api/')==1 and "fetch('/api/response-model'" in script
    assert 'POST' not in script and 'not issued forecasts' in script
    js=(static/'js/views/scientific-analysis.js').read_text()
    assert 'bindResponseModel()' in js and 'loadResponseModel({automatic,force})' in js
