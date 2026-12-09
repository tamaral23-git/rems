import pytest
from rems.metric_aggregation import aggregate
from rems.processing_windows import Observation, Window

def run(name,unit,values,start=0,end=3600000,gap=3600000):
    return aggregate(name,unit,(Observation(t,t,v) for t,v in values),Window(start,end),max_gap_ms=gap)

def test_power():
    r=run('power_w','W',[(0,0),(3600000,100)])
    assert r['coverage']==1 and r['statistics']['integrated_wh']==50
    assert r['statistics']['peak']==100

def test_clipped_power():
    r=run('power_w','W',[(0,0),(3600000,100)],900000,2700000)
    assert r['statistics']['integrated_wh']==25

def test_gap():
    r=run('power_w','W',[(0,0),(3600000,100)],gap=1000)
    assert r['coverage']==0 and r['statistics']['integrated_wh'] is None

def test_temperature():
    r=run('temperature_c','C',[(0,20),(1800000,30),(3600000,40)])['statistics']
    assert r['mean']==25 and r['variance']==25 and r['time_weighted_mean']==30 and r['trend_per_hour']==20

def test_counter():
    r=run('energy_wh_counter','Wh',[(0,100),(1800000,120),(3600000,140)])
    assert r['statistics']['increment_wh']==40

def test_counter_reset():
    r=run('energy_wh_counter','Wh',[(0,100),(1200000,0),(2400000,10),(3600000,5)])
    assert r['statistics']['increment_wh']==10 and r['statistics']['reset_candidates']==1
    assert r['covered_ms']==1200000

def test_counter_boundary():
    r=run('energy_wh_counter','Wh',[(0,100),(1800000,0),(3600000,10)],1800000)
    assert r['statistics']['reset_candidates']==1 and r['statistics']['increment_wh']==10

def test_state():
    r=run('switch_output','bool',[(0,0),(1800000,1),(3600000,0)])['statistics']
    assert r['duty_cycle']==.5 and r['transitions']==1

def test_state_boundary():
    r=run('switch_output','bool',[(0,0),(1800000,1),(3600000,0)],1800000)['statistics']
    assert r['duty_cycle']==1 and r['transitions']==1

def test_setpoint():
    r=run('target_humidity_pct','%',[(0,50),(1800000,55),(3600000,55)])['statistics']
    assert r['duration_by_value_ms']=={'50.0':1800000,'55.0':1800000}

def test_empty():
    r=run('temperature_c','C',[])
    assert r['statistics']['mean'] is None and r['coverage']==0

def test_future_rejected():
    with pytest.raises(ValueError): run('wind_direction_deg','deg',[])
