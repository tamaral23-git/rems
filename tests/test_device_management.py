import sqlite3
from unittest.mock import patch
import pytest
from rems.device_management import DeviceManager, ShellyAdapter

class Response:
    status_code=200
    def __init__(self,data): self.data=data
    def json(self): return self.data

def test_inspect_allowlist():
    replies=[Response({'id':'shellyplug-test','mac':'ABC','model':'plug','ver':'1'}),Response({'wifi':{'rssi':-65},'switch:0':{'output':False,'apower':0}}),Response({'wifi':{'password':'secret'},'switch:0':{'auto_off':True,'secret':'secret'}})]
    with patch('rems.device_management.requests.get',side_effect=replies) as get:
        result=ShellyAdapter().inspect('192.168.1.5')
    assert result['capabilities']==['power_w','switch_output']
    assert result['configuration']=={'auto_off':True}
    assert result['rssi']==-65
    assert all(c.kwargs['allow_redirects'] is False for c in get.call_args_list)

@pytest.mark.parametrize('host',['127.0.0.1','169.254.169.254','8.8.8.8','192.168.1.5/path'])
def test_reject_address(host):
    with pytest.raises(ValueError): ShellyAdapter().inspect(host)

def test_inventory_and_persistence(tmp_path):
    raw=tmp_path/'raw.db'
    config={'devices':[{'id':'plug','host':'192.168.1.4','type':'shelly_plug_gen4'}]}
    class Adapter:
        def inspect(self,host): return {'identity':'shelly-test','host':host}
    m=DeviceManager(config,raw,Adapter())
    with pytest.raises(ValueError): m.probe('192.168.2.4')
    m.probe('192.168.1.5')
    with pytest.raises(ValueError): m.probe('192.168.1.6')
    with patch('rems.device_management.reporting_health',return_value={'generated_at':'now','devices':[{'device_id':'plug','type':'shelly_plug_gen4','state':'reporting'}]}):
        result=DeviceManager(config,raw,Adapter()).inventory()
    assert result['discoveries'][0]['identity']=='shelly-test'
    assert result['devices'][0]['registration']=='configured'
    assert not raw.exists()
