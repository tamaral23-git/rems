from rems.relationship_history import record, history
from test_resource_relationships import spec, edge
from test_managed_resources import build
import pytest

T1='2026-12-12T00:00:00+00:00'
T2='2026-12-12T01:00:00+00:00'
T3='2026-12-12T02:00:00+00:00'

def test_revision_restart_and_reassignment(tmp_path):
    p=tmp_path/'dm.db'
    a=build(spec(edge('plug','fan','supplies',effective_from=T1)))
    b=build(spec(edge('plug','router','supplies')))
    assert record(p,a,observed_at=T1)==1
    assert record(p,a,observed_at=T2)==1
    assert record(p,b,observed_at=T2)==2
    assert record(p,a,observed_at=T3)==3
    rows=history(p)
    assert [r['revision'] for r in rows]==[3,2,1]
    assert rows[1]['relationships'][0]['target']=='router'
    assert rows[2]['relationships'][0]['effective_from']==T1
    assert history(p,before=3,limit=1)==rows[1:2]

def test_order_independent(tmp_path):
    p=tmp_path/'dm.db'
    a=edge('plug','fan','supplies'); b=edge('wan','router')
    assert record(p,build(spec(a,b)),observed_at=T1)==record(p,build(spec(b,a)),observed_at=T2)

def test_removal_and_clock_guard(tmp_path):
    p=tmp_path/'dm.db'
    record(p,build(spec(edge('plug','fan','supplies'))),observed_at=T2)
    with pytest.raises(ValueError): record(p,build(),observed_at=T1)
    assert len(history(p))==1
    record(p,build(),observed_at=T3)
    assert history(p)[0]['relationships']==[]
    assert history(p)[1]['relationships'][0]['target']=='fan'


def test_explicit_manager_startup(tmp_path):
    from test_dm_completion import manager
    m=manager(tmp_path)
    assert not m.path.exists()
    assert m.relationship_revision is None
    assert m.initialize_relationship_history()==1
    assert m.path.exists()
    n=manager(tmp_path)
    assert n.initialize_relationship_history()==1
    assert len(history(n.path))==1
