"""Independent analytical fixtures and adversarial hierarchical comparisons."""
import math
import random
import sqlite3
import pytest
from rems.metric_aggregation import aggregate
from rems.processing_windows import Observation, Window
from rems.summary_rollups import rollup
from rems.derived_repository import Repository

START=50_400_000
STEP=300_000
END=START+86_400_000
METRICS=[('temperature_c','C',20,30),('internal_temperature_c','C',20,30),('relative_humidity_pct','%',40,80),('internal_humidity_pct','%',40,80),('power_w','W',10,50),('energy_wh_counter','Wh',100,340),('switch_output','bool',0,1),('target_humidity_pct','%',50,60)]

def compare(a,b,path='root'):
    if isinstance(b,dict):
        assert a.keys()==b.keys(),path
        for k in b: compare(a[k],b[k],path+'.'+k)
    elif isinstance(b,float):
        assert isinstance(a,(int,float)) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-8), (path,a,b)
    else: assert a==b,(path,a,b)

def calculate(metric,unit,obs,**kw):
    def agg(a,b): return aggregate(metric,unit,obs,Window(a,b),**kw)
    hours=[]
    for h in range(START,END,3_600_000):
        children=[agg(t,t+STEP) for t in range(h,h+3_600_000,STEP)]
        hour=rollup(children,'1h'); compare(hour,agg(h,h+3_600_000)); hours.append(hour)
    day=rollup(hours,'1d'); compare(day,agg(START,END)); return day

@pytest.mark.parametrize('metric,unit,lo,hi',METRICS)
def test_analytical(metric,unit,lo,hi):
    # 24 hourly segments, exact right endpoint, no extrapolation.
    vals=[lo+(hi-lo)*i/24 for i in range(25)]
    if metric in ('switch_output','target_humidity_pct'): vals=[lo if i<12 else hi for i in range(25)]
    obs=[Observation(START+i*3_600_000,START+i*3_600_000,v) for i,v in enumerate(vals)]
    day=calculate(metric,unit,obs,max_gap_ms=3_600_000); s=day['statistics']
    assert day['covered_ms']==86_400_000 and s['count']==24
    if metric=='energy_wh_counter': compare(s['increment_wh'],hi-lo)
    elif metric in ('switch_output','target_humidity_pct'):
        assert s['duration_by_value_ms']=={str(float(lo)):43_200_000,str(float(hi)):43_200_000}
        assert s['transitions']==1
        if metric=='switch_output': compare(s['duty_cycle'],.5)
    else:
        compare(s['mean'],lo+(hi-lo)*23/48)
        compare(s['variance'],(hi-lo)**2*(24**2-1)/(12*24**2))
        compare(s['time_weighted_mean'],(lo+hi)/2)
        compare(s['trend_per_hour'],(hi-lo)/24)
        compare(s['supported_minimum'],lo); compare(s['supported_maximum'],hi)
        if metric=='power_w': compare(s['integrated_wh'],24*(lo+hi)/2)

@pytest.mark.parametrize('metric,unit,lo,hi',METRICS)
def test_irregular(metric,unit,lo,hi):
    rng=random.Random(20261201); obs=[]; t=START-120_000; i=0
    while t<=END+600_000:
        v=rng.uniform(lo,hi) if metric!='switch_output' else i%2
        if metric=='energy_wh_counter': v=0 if i%17==0 else lo+i%17*2
        obs.append(Observation(t,t+1,v))
        if i%11==0: obs.append(Observation(t,t+2,v))
        if i%13==0: obs.append(Observation(t,t+3,v,'bad'))
        if i%19==0: obs.append(Observation(t,t+4,hi if v!=hi else lo))
        t+=rng.choice([60_000,170_000,300_000,720_000,4_000_000]); i+=1
    rng.shuffle(obs)
    calculate(metric,unit,obs,max_gap_ms=900_000,valid_from_ms=START+90_000,valid_to_ms=END-90_000)


def test_counter_reference():
    # Four supported adjacencies: +20, reset, +30, reversal; final +10.
    obs=[Observation(START+i*STEP,START+i*STEP,v) for i,v in enumerate([100,120,0,30,20,30])]
    d=calculate('energy_wh_counter','Wh',obs,max_gap_ms=STEP); s=d['statistics']
    assert d['adjacency_ms']==5*STEP and d['covered_ms']==3*STEP
    assert s['increment_wh']==60 and s['reset_candidates']==1 and s['reversals']==1 and s['excluded_counter_ms']==2*STEP


def test_quality_reference():
    obs=[Observation(START+i*STEP,START+i*STEP,v,q) for i,v,q in [(0,10,'ok'),(0,10,'ok'),(1,20,'ok'),(2,30,'ok'),(2,31,'ok'),(3,40,'bad'),(3,40,'ok'),(4,50,'ok'),(10,60,'ok')]]
    d=calculate('power_w','W',obs,max_gap_ms=STEP)
    assert d['quality_counts']==dict(accepted=4,duplicate=1,conflict=2,invalid=1,blocked_valid=1,excessive_gap=1)
    assert d['covered_ms']==STEP
    compare(d['statistics']['integrated_wh'],1.25)


def test_numeric_correction():
    c=sqlite3.connect(':memory:'); r=Repository(c); s=r.register_stream('raw','test','power_w','W',{}); p=r.register_policy({'max_gap_ms':STEP})
    def obs(v): return [Observation(t,t,v if t==START+STEP else 60) for t in range(START,END+1,STEP)]
    def rows(v,rev,stamp): return [(s,p,'5m',aggregate('power_w','W',obs(v),Window(t,t+STEP),max_gap_ms=STEP),{'snapshot':rev},stamp) for t in range(START,END,STEP)]
    def publish(stamp):
        for h in range(START,END,3_600_000): r.publish_rollup(s,p,'1h',h,stamp)
        r.publish_rollup(s,p,'1d',START,stamp)
    r.put_batch(rows(60,'a',1)); publish(2)
    compare(list(r.query(s,p,'1d',START,END))[0]['statistics']['integrated_wh'],1440.)
    # Recompute the entire partition under a common new revision.
    r.put_batch(rows(120,'b',3),replace=True)
    assert not list(r.query(s,p,'1d',START,END)) and not list(r.query(s,p,'1h',START,END))
    publish(4)
    result=list(r.query(s,p,'1d',START,END))[0]
    compare(result['statistics']['integrated_wh'],1445.)
    compare(result['statistics'],aggregate('power_w','W',obs(120),Window(START,END),max_gap_ms=STEP)['statistics'])
    assert result['input_provenance']['snapshot']=='b' and len(result['input_provenance']['child_fingerprints'])==24
    c.close()
