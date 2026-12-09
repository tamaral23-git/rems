from unittest.mock import patch
import pytest
from rems.device_management import DeviceManager
from rems.dm_observations import mqtt_hint, changes

class Adapter:
    identity='shelly-test'
    setting=1
    def inspect(self,host):
        return dict(identity=self.identity,host=host,configuration_available=True,configuration={'delay':self.setting})

def manager(tmp_path):
    return DeviceManager({'devices':[{'id':'plug','type':'shelly_plug_gen4','host':'192.168.1.4','hardware_identity':'shelly-test'}]},tmp_path/'raw.db',Adapter())

def probe(m,host,**kwargs):
    m.last_probe=0
    return m.probe(host,**kwargs)

def inventory(m):
    with patch('rems.device_management.reporting_health',return_value={'generated_at':'now','devices':[{'device_id':'plug','type':'shelly_plug_gen4','state':'reporting'}]}):
        return m.inventory()

def test_address_move_and_conflict(tmp_path):
    m=manager(tmp_path)
    probe(m,'192.168.1.4')
    probe(m,'192.168.1.5')
    assert inventory(m)['devices'][0]['address_changed']
    m.adapter.identity='shelly-other'
    probe(m,'192.168.1.4')
    row=inventory(m)['devices'][0]
    assert row['identity_conflict'] and row['inspection']['identity']=='shelly-test'
    assert m.config['devices'][0]['host']=='192.168.1.4'

def test_snapshot_changes(tmp_path):
    m=manager(tmp_path)
    probe(m,'192.168.1.4'); probe(m,'192.168.1.4')
    m.adapter.setting=2; probe(m,'192.168.1.4')
    d=inventory(m)['discoveries'][0]
    assert len(d['history'])==2
    assert d['configuration_changes']==[{'path':'/configuration/delay','before':1,'after':2,'kind':'changed'}]

def test_mqtt_hint_validation(tmp_path):
    m=manager(tmp_path)
    m.observe_mqtt('Shelly/announce',b'{"id":"shelly-test","ip":"192.168.1.5"}')
    assert m.hints=={'192.168.1.5':'shelly-test'}
    assert mqtt_hint('Shelly/status',b'{}') is None
    assert mqtt_hint('Shelly/announce',b'{"id":"bad","ip":"192.168.1.5"}') is None
    with pytest.raises(ValueError): probe(m,'192.168.1.5',expected_identity='shelly-other')
    assert not m.path.exists()

def test_diff():
    assert changes({'a':1,'b':2},{'a':1,'c':3})==[{'path':'/b','before':2,'kind':'removed'},{'path':'/c','after':3,'kind':'added'}]
