import pytest
from rems.dm_registry import AdapterDescriptor, AdapterRegistry, DEFAULT_REGISTRY
from test_dm_completion import manager, probe, inventory

def test_registry_unknown_and_duplicate():
    assert DEFAULT_REGISTRY.describe('unknown')['implemented_operations']==[]
    d=AdapterDescriptor('new','New','local',None,(), 'unsupported')
    with pytest.raises(ValueError): AdapterRegistry((d,d))
    assert AdapterRegistry((d,)).describe('new')['candidate_operations']==[]

def test_registry_separates_capabilities():
    cloud=DEFAULT_REGISTRY.describe('frigidaire_cloud')
    assert 'power' in cloud['candidate_operations'] and not cloud['implemented_operations']
    ht=DEFAULT_REGISTRY.describe('shelly_ht_gen3',passive=True)
    assert ht['interface']=='MQTT' and not ht['implemented_operations']
    plug=DEFAULT_REGISTRY.describe('shelly_plug_gen4',['power_w'])
    assert plug['observed_capabilities']==['power_w']
    assert 'energy_wh_counter' in plug['configured_capabilities']
    assert 'grants none' in plug['authorization']

def test_registry_inventory(tmp_path):
    m=manager(tmp_path); probe(m,'192.168.1.4')
    row=inventory(m)['devices'][0]
    assert row['adapter_descriptor']['configured_capabilities']==row['capabilities']
    assert row['adapter_descriptor']['manufacturer']=='Shelly'
