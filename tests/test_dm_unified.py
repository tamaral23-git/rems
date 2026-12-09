from unittest.mock import patch
import pytest
import requests
from rems.device_management import DeviceManager
from test_dm_completion import manager, probe, inventory


def test_associated_registration_blocked(tmp_path):
    m=manager(tmp_path); probe(m,'192.168.1.4')
    d=inventory(m)['discoveries'][0]
    assert d['association_status']=='already monitored' and not d['registration_allowed']
    with pytest.raises(ValueError): m.register(d['identity'],'other')


def test_unassociated_registration_once(tmp_path):
    m=manager(tmp_path); m.config['devices'][0].pop('hardware_identity'); probe(m,'192.168.1.5')
    assert inventory(m)['discoveries'][0]['registration_allowed']
    m.register('shelly-test','sensor')
    assert inventory(m)['discoveries'][0]['association_status']=='registered read-only'
    with pytest.raises(ValueError): m.register('shelly-test','other')


def test_conflicting_address_blocked(tmp_path):
    m=manager(tmp_path); probe(m,'192.168.1.4'); m.adapter.identity='shelly-other'; probe(m,'192.168.1.4')
    d=next(d for d in inventory(m)['discoveries'] if d['identity']=='shelly-other')
    assert d['association_status']=='identity conflict' and not d['registration_allowed']
    with pytest.raises(ValueError): m.register('shelly-other','other')


def ht_manager(tmp_path):
    return DeviceManager({'devices':[{'id':'shellyhtg3-9070695946cc','type':'shelly_ht_gen3','host':'192.168.1.151','mqtt_topic':'Temp','enabled':False}]},tmp_path/'raw.db')


def ht_inventory(m):
    with patch('rems.device_management.reporting_health',return_value={'generated_at':'now','devices':[{'device_id':'shellyhtg3-9070695946cc','type':'shelly_ht_gen3','state':'reporting','last_sample_at':'sample'}]}):
        return m.inventory()['devices'][0]


def test_passive_mqtt_no_rpc(tmp_path):
    m=ht_manager(tmp_path)
    with patch.object(m.adapter,'inspect') as rpc:
        m.observe_mqtt('Temp/status/temperature:0',b'{"tC":28}')
        row=ht_inventory(m)
        assert row['interface_evidence']['mqtt_last_observed']!='sample'
        assert row['identity_evidence']=='configured only; hardware unverified'
        assert row['interface_evidence']['http_reachability']=='not applicable to passive MQTT'
        rpc.assert_not_called()
    assert not m.path.exists()


def test_sleeping_sensor_attempt_persists(tmp_path):
    m=ht_manager(tmp_path)
    with patch.object(m.adapter,'inspect',side_effect=requests.ConnectTimeout):
        with pytest.raises(ValueError,match='unavailable'): m.probe('192.168.1.151')
    row=ht_inventory(ht_manager(tmp_path))
    assert row['state']=='reporting'
    assert row['interface_evidence']['http_reachability']=='not applicable to passive MQTT'
    assert row['interface_evidence']['last_inspection_attempt']
    assert row['interface_evidence']['inspection_error']
    assert row['interface_evidence']['mqtt_last_observed']=='sample'


def test_configured_hint_blocks_registration(tmp_path):
    m=ht_manager(tmp_path)
    from test_dm_completion import Adapter
    m.adapter=Adapter(); m.adapter.identity='shellyhtg3-9070695946cc'
    probe(m,'192.168.1.152')
    with pytest.raises(ValueError): m.register(m.adapter.identity,'sensor')


def test_invalid_mqtt_not_evidence(tmp_path):
    m=ht_manager(tmp_path); m.observe_mqtt('Temp/status/temperature:0',b'{"tC":true}')
    assert not m.mqtt_seen
