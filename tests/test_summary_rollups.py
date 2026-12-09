import sqlite3
import pytest
from rems.summary_rollups import rollup
from rems.metric_aggregation import aggregate
from rems.processing_windows import Observation, Window
from rems.derived_repository import Repository

@pytest.mark.parametrize('metric,unit,values',[('temperature_c','C',[20,24,30,22]),('relative_humidity_pct','%',[50,60,70,80]),('power_w','W',[0,20,40,10]),('energy_wh_counter','Wh',[100,0,20,10]),('switch_output','bool',[0,1,0,1]),('target_humidity_pct','%',[50,55,50,60])])
def test_equivalence(metric,unit,values):
    obs=[Observation(t,t,v) for t,v in zip([0,300000,900000,3600000],values)]
    def agg(a,b): return aggregate(metric,unit,obs,Window(a,b),max_gap_ms=900000)
    children=[agg(t,t+300000) for t in range(0,3600000,300000)]
    actual=rollup(children,'1h'); expected=agg(0,3600000)
    for k,v in expected.items():
        if k=='statistics':
            for key,val in v.items():
                assert actual[k][key]==(pytest.approx(val) if isinstance(val,float) else val)
        else: assert actual[k]==v
    with pytest.raises(ValueError): rollup(children[:-1],'1h')

def test_daily_gap():
    start=50400000; end=start+86400000
    obs=[Observation(start,start,1),Observation(end,end,2)]
    def agg(a,b): return aggregate('power_w','W',obs,Window(a,b),max_gap_ms=300000)
    hours=[rollup([agg(t,t+300000) for t in range(h,h+3600000,300000)],'1h') for h in range(start,end,3600000)]
    assert rollup(hours,'1d')==agg(start,end)

def test_repository():
    c=sqlite3.connect(':memory:'); r=Repository(c); s=r.register_stream('raw','1','power_w','W',{}); p=r.register_policy({'max_gap_ms':300000})
    rows=[(s,p,'5m',aggregate('power_w','W',[],Window(t,t+300000),max_gap_ms=300000),{'snapshot':'x'},1) for t in range(0,3600000,300000)]
    r.put_batch(rows); assert r.publish_rollup(s,p,'1h',0,2); assert not r.publish_rollup(s,p,'1h',0,2)
    j=r.job(s,p,'1h',0,3600000,2); r.transition(j,'pending','running',2); r.transition(j,'running','complete',2)
    row=rows[0]; r.put_batch([(*row[:4],{'snapshot':'y'},3)],replace=True)
    assert not list(r.query(s,p,'1h',0,3600000)); assert c.execute('select status from derived_jobs where id=?',(j,)).fetchone()==('stale',)
    with pytest.raises(ValueError): r.publish_rollup(s,p,'1h',0,4)
