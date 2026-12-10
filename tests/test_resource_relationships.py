import pytest
from test_managed_resources import build

START='2026-12-10T00:00:00+10:00'
END='2026-12-11T00:00:00+10:00'

def spec(*relationships):
    return {'resources':[{'id':'fan','category':'appliance'}, {'id':'router','category':'appliance'}, {'id':'wan','category':'service'}], 'relationships':list(relationships)}

def edge(a,b,kind='depends_on',**period):
    return dict(source=a,target=b,kind=kind,**period)

def test_historical_reassignment():
    m=build(spec(edge('plug','fan','supplies',effective_from=START,effective_until=END),edge('plug','router','supplies',effective_from=END)))
    assert m.snapshot(at=START)['relationships'][0]['target']=='fan'
    assert m.snapshot(at=END)['relationships'][0]['target']=='router'
    assert len(m.snapshot(at=END)['relationship_history'])==2
    assert m.graph.related('plug',downstream=True,at=START)==['fan']
    assert m.graph.related('plug',downstream=True,at=END)==['router']

def test_transitive_dependencies():
    m=build(spec(edge('plug','router','supplies'),edge('wan','router')))
    assert m.graph.related('wan')==['plug','router']
    assert m.graph.related('plug',downstream=True)==['router','wan']

def test_mixed_cycle():
    with pytest.raises(ValueError,match='Circular'):
        build(spec(edge('plug','router','supplies'),edge('plug','router')))

def test_nonoverlapping_cycle_allowed():
    build(spec(edge('wan','router',effective_until=END),edge('router','wan',effective_from=END)))

def test_future_cycle_rejected():
    with pytest.raises(ValueError,match='Circular'):
        build(spec(edge('wan','router'),edge('router','wan',effective_from=END)))

def test_overlapping_duplicate_rejected():
    with pytest.raises(ValueError,match='duplicate'):
        build(spec(edge('wan','router'),edge('wan','router',effective_from=START)))

@pytest.mark.parametrize('period',[dict(effective_from=END,effective_until=START),dict(effective_from='2026-12-10T00:00:00'),dict(effective_from=START,effective_until=START)])
def test_invalid_period(period):
    with pytest.raises(ValueError): build(spec(edge('wan','router',**period)))

def test_invalid_capability():
    with pytest.raises(ValueError,match='observation capability'):
        build(spec(edge('wan','fan','observes')))

def test_observation_not_dependency():
    m=build(spec(edge('plug','fan','observes')))
    assert m.graph.related('fan')==[]

def test_unknown_resource():
    with pytest.raises(ValueError,match='Unknown resource'):
        build().graph.related('missing')

def test_supply_capability():
    from rems.managed_resources import ManagedResources
    from rems.dm_interfaces import ConfiguredInventory
    from rems.dm_registry import DEFAULT_REGISTRY
    c={'devices':[{'id':'sensor','type':'shelly_ht_gen3'}], 'managed_resources':spec(edge('sensor','fan','supplies'))}
    with pytest.raises(ValueError,match='supply capability'):
        ManagedResources(c,ConfiguredInventory(c),DEFAULT_REGISTRY)

def test_snapshot_graph():
    m=build(spec(edge('plug','router','supplies'),edge('wan','router')))
    assert m.snapshot(at=START)['dependency_graph']['wan']['upstream']==['plug','router']
    assert m.snapshot(at=START)['relationships_as_of']=='2026-12-09T14:00:00+00:00'
