import pytest
from rems.managed_resources import ManagedResources
from rems.dm_interfaces import ConfiguredInventory
from rems.dm_registry import DEFAULT_REGISTRY

def build(spec=None):
    c={'devices':[{'id':'plug','type':'shelly_plug_gen4','host':'192.168.1.4'}], 'managed_resources':spec or {}}
    return ManagedResources(c,ConfiguredInventory(c),DEFAULT_REGISTRY)

def test_legacy_projection():
    s=build().snapshot()
    assert s['resources'][0]['id']=='plug'
    assert 'host' not in s['resources'][0]
    assert s['relationships']==[]
    assert 'grants no' in s['authority']

def test_separate_appliance():
    s=build({'resources':[{'id':'fan','category':'appliance'}], 'relationships':[{'source':'plug','target':'fan','kind':'supplies'}]}).snapshot()
    assert len(s['resources'])==2
    assert s['relationships']==[{'source':'plug','target':'fan','kind':'supplies'}]
    assert not s['resources'][1]['adapter_descriptor']['implemented_operations']

@pytest.mark.parametrize('spec',[{'resources':[{'id':'plug','category':'appliance'}]}, {'relationships':[{'source':'plug','target':'missing','kind':'supplies'}]}, {'relationships':[{'source':'plug','target':'plug','kind':'supplies'}]}])
def test_invalid_spec(spec):
    with pytest.raises(ValueError): build(spec)

def test_responsibilities_explicit():
    s=build({'responsibilities':{'plug':['observe','maintain']}}).snapshot()
    assert s['resources'][0]['responsibilities']==['observe','maintain']
    assert s['resources'][0]['authorization']=='not evaluated; no authority granted'

@pytest.mark.parametrize('roles',[{'missing':['observe']},{'plug':['control']},{'plug':['observe','observe']},{'plug':'observe'}])
def test_invalid_responsibilities(roles):
    with pytest.raises(ValueError): build({'responsibilities':roles})

def test_retained_identity_and_conflict():
    m=build()
    row={'device_id':'plug','inspection':{'identity':'shelly-test','host':'private'},'state':'stale','identity_evidence':'persistent RPC binding','adapter_descriptor':DEFAULT_REGISTRY.describe('shelly_plug_gen4',['power_w'])}
    s=m.snapshot({'devices':[row]})['resources'][0]
    assert s['identity']['status']=='retained_evidence' and not s['identity']['fresh_verification']
    assert s['availability']['reporting_state']=='stale'
    assert s['adapter_descriptor']['observed_capabilities']==['power_w']
    assert 'private' not in str(s)
    row['enrollment_status']='configured hardware identity conflicts with persistent binding'
    assert m.snapshot({'devices':[row]})['resources'][0]['identity']['status']=='conflict'

def test_manager_evidence_projection(tmp_path):
    from test_dm_completion import manager, probe, inventory
    m=manager(tmp_path)
    probe(m,'192.168.1.4')
    s=m.resources.snapshot(inventory(m))['resources'][0]
    assert s['identity']['vendor_id']=='shelly-test'
    assert s['availability']['reporting_state']=='reporting'
    assert s['identity']['status']=='retained_evidence'
