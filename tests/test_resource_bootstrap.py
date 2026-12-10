import json
from pathlib import Path
import pytest
from rems.resource_bootstrap import prepare, install
from rems.dm_interfaces import ConfiguredInventory
from rems.managed_resources import ManagedResources
from rems.dm_registry import DEFAULT_REGISTRY

ROOT=Path(__file__).resolve().parents[1]
TEMPLATE=json.loads((ROOT/'config/managed-resources.production.json').read_text())
AT='2026-12-10T19:00:00+10:00'

def config():
    return {'devices':[{'id':k,'type':v} for k,v in TEMPLATE['expected_devices'].items() if v!='frigidaire_cloud'], 'frigidaire':{'enabled':True,'id':'frigidaire-dehum-lv','type':'frigidaire_cloud'}, 'unrelated':{'preserve':True}}

@pytest.mark.parametrize('collision',['device','cloud','blank'])
def test_duplicate_ids(collision):
    c=config()
    if collision=='device': c['devices'].append(c['devices'][0])
    elif collision=='cloud': c['frigidaire']['id']=c['devices'][0]['id']
    else: c['devices'][0]['id']=' '
    with pytest.raises(ValueError): ConfiguredInventory(c)

def test_production_projection():
    c=config(); result=prepare(c,TEMPLATE,AT)
    assert {k:v for k,v in result.items() if k!='managed_resources'}==c
    assert 'managed_resources' not in c
    m=ManagedResources(result,ConfiguredInventory(result),DEFAULT_REGISTRY)
    assert len(m.resources)==14
    assert not m.graph.active('2026-12-10T08:59:59Z')
    assert len(m.graph.active(AT))==8
    assert m.graph.related('frigidaire-cloud',at=AT)==['router','shelly-lr-lamp','wan']

def test_incompatible_inventory():
    c=config(); c['devices'][0]['type']='unknown'
    with pytest.raises(ValueError): prepare(c,TEMPLATE,AT)

def test_existing_spec_refused():
    c=config(); c['managed_resources']={}
    with pytest.raises(ValueError): prepare(c,TEMPLATE,AT)

def test_install_preview_backup(tmp_path):
    p=tmp_path/'config.json'; p.write_text(json.dumps(config())); original=p.read_bytes()
    install(p,TEMPLATE); assert p.read_bytes()==original
    assert not p.with_name('config.json.pre-a41').exists()
    install(p,TEMPLATE,apply=True)
    assert p.with_name('config.json.pre-a41').read_bytes()==original
    assert 'managed_resources' in json.loads(p.read_text())
    with pytest.raises(ValueError): install(p,TEMPLATE,apply=True)
