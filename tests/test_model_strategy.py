"""E5.2b tests exercise conditional comparison without device control or live data."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from rems import model_strategy as s, model_response as r, strategy_service as svc
from rems import response_service as rs, model_forecast as f, model_multivariable as m
from rems import environmental_objectives as o
from rems.app import create_app
from test_model_response import cohorts, BASE, T,H,case
from test_model_multivariable import meter,pairs
from test_frigidaire_analysis import MIN


def fixture(effect=True):
    train,cal,test=cohorts(effect)
    result=r.evaluate(train,cal,test,BASE,.5)
    evidence={role:{'training':train,'calibration':cal,'validation':test} for role in m.ROOMS}
    report={'rooms':{role:deepcopy(result) for role in m.ROOMS},'baseline':BASE,'rate_usd_per_kwh':.5}
    prior={}
    q={**test[0],'issue_ms':test[-1]['issue_ms']+H}
    for i,role in enumerate(r.ROLES):
        p,d=q['exposure'][i*2:i*2+2]
        prior[role]={'values':[p,d],'evidence':{'active_minutes':60,'active_mean_w':p,
              'relay_off_mean_w':None,'relay_off_minutes':0,'ambiguous_minutes':0}}
    live={'prior':prior,'rooms':{role:q for role in m.ROOMS}}
    return report,evidence,live,q['issue_ms']


def test_supported_nominal_candidates_conditional_only():
    report,evidence,live,issue=fixture()
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert z['recommendation'] is None
    assert z['counts']['recent_candidates']==16
    assert z['counts']['candidates']==32 # historical alternative duty bin
    assert z['counts']['conditional_estimates_both']>0
    assert z['reference']['exposure']==r._flat(live['prior'])
    for v in z['candidates']:
        assert v['fan_minutes']['living_room'] in s.MINUTES
        assert all(5<=n<=55 for n in v['fan_minutes'].values())
        scenario=next(x for x in z['scenarios'] if x['id']==v['scenario_id'])
        assert v['exposure'][4:]==scenario['exposure']
        assert v['conditional_kwh']==pytest.approx(sum(v['exposure'][::2])/1000)
        assert v['conditional_cost_usd']==pytest.approx(.5*v['conditional_kwh'])
        for room in v['rooms'].values():
            if room['state']=='conditional_estimate':
                assert len(room['marginal_intervals'])==2
                assert room['support']['neighbor_count']>=r.MIN_ANALOGS
                assert room['support']['distinct_utc_days']>=r.MIN_DAYS
                assert all(clock<issue for clock in room['support']['neighbor_clocks_ms'])
            else:assert room['prediction'] is None and room['distance'] is None
    x=next(v for v in z['candidates'] if v['fan_minutes']==dict(living_room=55,bedroom=55) and v['scenario_id']=='recent')
    assert x['exposure'][:4]==pytest.approx([10*55/60,100*55/60,8*55/60,100*55/60])


def test_no_skill_keeps_support_but_withholds_predictions():
    report,evidence,live,issue=fixture(False)
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert z['counts']['local_support_both']>0
    assert z['counts']['conditional_estimates_both']==0
    assert all(v['prediction'] is None and v['marginal_intervals'] is None for q in [z['reference'],*z['candidates']] for v in q['rooms'].values())
    assert any(v['reason']=='model_skill_gate_not_met' for q in z['candidates'] for v in q['rooms'].values())


def test_one_room_gate_and_missing_uncertainty():
    report,evidence,live,issue=fixture()
    report=deepcopy(report)
    report['rooms']['bedroom']['status']='no_incremental_evidence'
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert z['counts']['conditional_estimates_both']==0
    assert any(v['rooms']['living_room']['prediction'] is not None for v in z['candidates'])
    assert all(v['rooms']['bedroom']['prediction'] is None for v in z['candidates'])
    report['rooms']['living_room']['metrics']['temperature_c']['interval_radius']=None
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert all(v['rooms']['living_room']['prediction'] is None for v in z['candidates'])


def test_no_schedule_or_running_power_no_candidates():
    report,evidence,live,issue=fixture()
    z=s.compare(report,evidence,live,issue,schedule_supported=False)
    assert not z['candidates'] and z['candidate_generation_reason']=='fan_schedule_mapping_unavailable'
    live['prior']['bedroom']['evidence']['active_minutes']=4
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert not z['candidates'] and z['candidate_generation_reason']=='recent_fan_running_power_unavailable'
    assert z['reference'] is not None


def test_historical_frig_sensitivity_does_not_use_future_or_actual_outcomes():
    report,evidence,live,issue=fixture()
    ref=r._flat(live['prior'])
    before=s.frig_scenarios(ref,evidence,issue)
    for x in evidence['living_room']['training']:x['actual']=[999,999]
    assert s.frig_scenarios(ref,evidence,issue)==before
    for x in evidence['living_room']['training']:x['target_label_cutoff_ms']=issue+1
    assert len(s.frig_scenarios(ref,evidence,issue))==1


def test_recent_meter_components_and_common_asof():
    ts=list(range(T-H,T+H+MIN,MIN))
    watts=[(t,t,10. if t<T else 0.) for t in ts]
    relays=[(t,t,1. if t<T else 0.) for t in ts]
    mtr=meter(watts,relays)
    a=mtr.summarize_interval(T-H//2,T+H//2,T+H//2,power_components=True)
    assert a['evidence']['active_mean_w']==10.
    assert a['evidence']['relay_off_mean_w']==0.
    assert a['evidence']['last_received_ms']<=T+H//2
    # Legacy receipt shape unchanged by default.
    b=mtr.summarize_interval(T-H//2,T+H//2,T+H//2)
    assert 'active_mean_w' not in b['evidence']
    assert b['values']==a['values']
    room=pairs(ts); met={k:mtr for k in r.ROLES}
    live,why=s.current_context({k:room for k in m.ROOMS},room,met,T+H//2)
    assert why is None
    for x in live['rooms'].values():
        assert x['issue_ms']==T+H//2
        assert x['initial_pair']['available']<=x['issue_ms']
    assert all(v['evidence']['last_received_ms']<=T+H//2 for v in live['prior'].values())
    assert s.current_context({k:room for k in m.ROOMS},room,met,T+3*H)[0] is None


def test_source_build_readonly_and_missing_context(case):
    p,cfg,root,_=case
    o.write(p,cfg)
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    model={**report,'trained_ms':T+7*H};model={'id':f.digest(model),**model}
    before=sha256(p.read_bytes()).digest()
    out=s.build(p,cfg,model,evidence,T+7*H)
    assert out['state']=='awaiting_context'
    assert out['reference'] is None and out['recommendation'] is None
    assert out['ranking']['state']=='pending'
    assert sha256(p.read_bytes()).digest()==before
    with pytest.raises(ValueError,match='mismatch'):s.build(p,cfg,model,evidence,T+6*H)


def test_ledger_restart_integrity_and_response_binding(case):
    p,cfg,root,_=case; identity=f.path_identity(p)
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    response_path=root.parent/'response-test.sqlite3'
    with closing(rs.open_ledger(response_path,identity)) as db:
        model=rs.publish(db,response_path,report,evidence,T+7*H)
    assert svc.load_evidence(response_path,identity,model)==evidence
    with pytest.raises(ValueError,match='identity'):svc.load_evidence(response_path,'wrong',model)
    result=s.build(p,cfg,model,evidence,T+7*H)
    path=root.parent/'strategy-test.sqlite3'
    with closing(svc.open_ledger(path,identity)) as db:
        saved=svc.publish(db,path,result)
        assert svc.latest(db)==saved
        with pytest.raises(sqlite3.IntegrityError):svc.publish(db,path,result)
        with pytest.raises(sqlite3.IntegrityError,match='append-only'):db.execute('DELETE FROM evaluation')
        with pytest.raises(ValueError):svc.publish(db,path,{**result,'recommendation':'run'})
        with pytest.raises(ValueError):svc.publish(db,path,{**result,'ranking':{**result['ranking'],'recommendation':'run'}})
    with closing(svc.open_ledger(path,identity)) as db:assert svc.latest(db)==saved
    with pytest.raises(ValueError,match='identity'):svc.open_ledger(path,'wrong')


def test_worker_api_lifecycle_and_stale_revision(case,monkeypatch):
    p,cfg,root,_=case
    o.write(p,cfg)
    report,evidence=r.build(p,cfg,T+6*H,hours=24)
    identity=f.path_identity(p);now=T+7*H
    app=create_app(cfg,p);client=app.test_client()
    assert client.get('/api/operating-strategies').json['state']=='not_started'
    assert client.post('/api/operating-strategies').status_code==405
    assert client.post('/api/operating-strategies-status').status_code==405
    response_path=root.parent/rs.LEDGER;response_path.parent.mkdir(parents=True,exist_ok=True)
    with closing(rs.open_ledger(response_path,identity)) as db:
        model=rs.publish(db,response_path,report,evidence,now)
    class Response:
        reason=None
        def snapshot(self):
            return {'state':'ready','report':self.model}
    upstream=Response();upstream.model=model
    monkeypatch.setattr(f,'utc_ms',lambda:now)
    stop=threading.Event()
    worker=svc.StrategyWorker(root.parent,p,cfg,stop,upstream,poll=.02)
    app.extensions['strategy_worker']=worker
    try:
        assert worker.start() and not worker.start()
        for _ in range(150):
            out=client.get('/api/operating-strategies').json
            if out['state']=='ready':break
            time.sleep(.02)
        assert out['state']=='ready' and out['report']['recommendation'] is None
        assert out['report']['model_revision_id']==model['id']
        health=client.get('/api/operating-strategies-status').json
        assert 'context' not in health['report'] and 'candidates' not in health['report']
        assert health['report']['ranking']['recent_eligible_count']==0
        assert 'groups' not in health['report']['ranking']
        saved=out['report']['id']
        stop.set();assert worker.join()
        stop=threading.Event()
        worker=svc.StrategyWorker(root.parent,p,cfg,stop,upstream,poll=.02)
        app.extensions['strategy_worker']=worker;assert worker.start()
        for _ in range(150):
            out=client.get('/api/operating-strategies').json
            if out['state']=='ready':break
            time.sleep(.02)
        assert out['report']['id']==saved
        upstream.model={**model,'id':'changed'}
        assert client.get('/api/operating-strategies').json['report'] is None
    finally:stop.set();assert worker.join()


def test_strategy_ui_contract():
    static=Path(__file__).resolve().parents[1]/'src/rems/static'
    from test_analysis_ui_layout import DashboardLayout
    layout=DashboardLayout();layout.feed((static/'index.html').read_text())
    for x in ('strategy-card','strategy-drawer','strategy-open'):assert layout.ids[x]=='tab-analysis'
    js=(static/'js/views/operating-strategies.js').read_text()
    assert js.count('/api/')==1 and "fetch('/api/operating-strategies'" in js
    assert 'POST' not in js and 'No recommendations or equipment changes' in js


def test_live_fan_power_ambiguity_kept_not_used_as_active_or_off():
    """Numerical reproduction of the Jan 1 live profile; synthetic response
    evidence, not a replay of the operator's unavailable raw samples."""
    report,evidence,live,issue=fixture(False)
    live['prior']['living_room']={'values':[10.869305672216555,84.68579528479628],
        'evidence':{'active_minutes':50.125,'active_mean_w':12.834862842892768,
                    'relay_off_minutes':3.9477166666666665,'relay_off_mean_w':0.,
                    'ambiguous_minutes':5.116666666666666}}
    live['prior']['bedroom']={'values':[6.662607396822904,70.8401703316919],
        'evidence':{'active_minutes':41.94166666666667,'active_mean_w':9.405126167295847,
                    'relay_off_minutes':17.264383333333335,'relay_off_mean_w':0.,
                    'ambiguous_minutes':0.}}
    live['prior']['frigidaire']['values']=[120.13512687945446,31.396396256873768]
    z=s.compare(report,evidence,live,issue,schedule_supported=True)
    assert z['candidate_generation_reason'] is None
    assert z['counts']['recent_candidates']==16
    assert z['counts']['conditional_estimates_both']==0
    profile=z['fan_profiles']['living_room']
    assert profile['ambiguous_minutes']==pytest.approx(5.116666666666666)
    assert profile['on_w']==pytest.approx(12.834862842892768)
    assert profile['off_w']==0
    assert not profile['relay_duty_guaranteed']
    assert z['reference']['exposure']==r._flat(live['prior'])
    v=next(x for x in z['candidates'] if x['id']=='recent-30-30')
    assert v['exposure']==pytest.approx([12.834862842892768/2,50,9.405126167295847/2,50,120.13512687945446,31.396396256873768])
    assert z['recommendation'] is None
    assert all(room['prediction'] is None for x in z['candidates'] for room in x['rooms'].values())
    # Ambiguity must never be substituted for verified active time.
    live['prior']['living_room']['evidence']['active_minutes']=4
    assert s.compare(report,evidence,live,issue,schedule_supported=True)['counts']['candidates']==0


def test_retry_missing_power_and_invalidate_previous_strategy_version():
    active={'id':'r','spec_id':'s'}
    record={'version':s.VERSION,'model_revision_id':'r','spec_id':'s',
            'issued_ms':T,'state':'evaluated','candidate_generation_reason':'recent_fan_running_power_unavailable'}
    assert svc.reusable(record,active,T+4*MIN)
    assert not svc.reusable(record,active,T+5*MIN)
    record['candidate_generation_reason']=None
    assert svc.reusable(record,active,T+59*MIN)
    assert not svc.reusable(record,active,T+60*MIN)
    assert not svc.reusable({**record,'version':'operating-strategy-v1'},active,T+MIN)
    assert not svc.reusable(record,{**active,'spec_id':'other'},T+MIN)
    assert not svc.reusable(record,active,T-1)
