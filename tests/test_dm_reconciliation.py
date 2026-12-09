from unittest.mock import patch, Mock
import pytest
from rems.device_management import DeviceManager
from rems.adapters.shelly import read_device, ShellyError
from test_dm_completion import manager, probe, inventory

def test_unbound_blocks_collection(tmp_path):
    m=manager(tmp_path)
    with pytest.raises(ValueError): m.collection_target(m.config['devices'][0])

def test_move_persists_without_mutating_control(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]
    probe(m,d['host']); probe(m,'192.168.1.5'); probe(m,'192.168.1.5')
    restarted=DeviceManager(m.config,m.raw_path,m.adapter)
    assert restarted.collection_target(d)=={**d,'host':'192.168.1.5','expected_identity':'shelly-test'}
    assert d['host']=='192.168.1.4'
    assert len(inventory(restarted)['discoveries'][0]['address_history'])==2

def reply(data):
    r=Mock(status_code=200); r.json.return_value=data; return r

@pytest.mark.parametrize('wrong_at',[0,2])
def test_wrong_identity_rejected(wrong_at):
    d={'host':'192.168.1.5','type':'shelly_plug_gen4','expected_identity':'shelly-test'}
    responses=[reply({'id':'shelly-test','mac':'ABC'}),reply({'switch:0':{'apower':11}}),reply({'id':'shelly-test','mac':'ABC'})]
    responses[wrong_at]=reply({'id':'shelly-other','mac':'DEF'})
    with patch('rems.adapters.shelly.requests.get',side_effect=responses) as get:
        with pytest.raises(ShellyError): read_device(d)
    assert get.call_count==wrong_at+1

def test_verified_read():
    d={'host':'192.168.1.5','type':'shelly_plug_gen4','expected_identity':'shelly-test'}
    with patch('rems.adapters.shelly.requests.get',side_effect=[reply({'id':'shelly-test','mac':'ABC'}),reply({'switch:0':{'apower':11}}),reply({'id':'shelly-test','mac':'ABC'})]) as get:
        assert read_device(d)==[('power_w',11.0,'W')]
    assert all(c.kwargs['allow_redirects'] is False for c in get.call_args_list)

def test_mdns_query_hints_only():
    import socket
    from rems.dm_observations import mdns_hosts
    sock=Mock(); sock.__enter__=Mock(return_value=sock); sock.__exit__=Mock(return_value=False)
    response=b'\x00\x00\x80'+b'\x00'*9
    sock.recvfrom.side_effect=[(response,('192.168.1.5',5353)),(response,('192.168.1.5',5353)),(response,('192.168.1.6',9999)),socket.timeout()]
    with patch('rems.dm_observations.socket.socket',return_value=sock):
        assert mdns_hosts()==['192.168.1.5']
    assert sock.sendto.call_args.args[1]==('224.0.0.251',5353)

def test_cross_subnet_move_rejected(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]
    m.config['devices'].append({'id':'other','type':'shelly_plug_gen4','host':'192.168.2.4'})
    probe(m,d['host']); probe(m,'192.168.2.5')
    with pytest.raises(ValueError): m.collection_target(d)
