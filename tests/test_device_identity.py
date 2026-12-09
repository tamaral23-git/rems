from unittest.mock import patch
import pytest
from rems.device_identity import IdentityService, IdentityError
from rems.device_management import DeviceManager
from rems.adapters.shelly import ShellyError
from test_dm_completion import manager, probe


def test_unbound_no_network(tmp_path):
    m=manager(tmp_path)
    with patch('rems.device_identity.verify_identity') as rpc:
        with pytest.raises(IdentityError): IdentityService(m).verify('plug')
        rpc.assert_not_called()


def test_moved_identity_after_restart(tmp_path):
    m=manager(tmp_path); probe(m,'192.168.1.4'); probe(m,'192.168.1.5')
    m.adapter.identity='shelly-other'; probe(m,'192.168.1.4')
    m=DeviceManager(m.config,m.raw_path,m.adapter)
    with patch('rems.device_identity.verify_identity') as rpc:
        service=IdentityService(m)
        result=service.verify('plug'); service.verify('plug')
        assert (result.logical_id,result.namespace,result.vendor_id,result.endpoint)==('plug','shelly:hardware-id','shelly-test','192.168.1.5')
        assert rpc.call_count==2
        rpc.assert_called_with('192.168.1.5','shelly-test')


@pytest.mark.parametrize('reason',['mismatch','unreachable'])
def test_failed_verification_no_target(tmp_path,reason):
    m=manager(tmp_path); probe(m,'192.168.1.4')
    with patch('rems.device_identity.verify_identity',side_effect=ShellyError(reason)):
        with pytest.raises(IdentityError): IdentityService(m).verify('plug')


def test_explicit_hint_conflict(tmp_path):
    m=manager(tmp_path); probe(m,'192.168.1.4')
    m.config['devices'][0]['hardware_identity']='shelly-other'
    with patch('rems.device_identity.verify_identity') as rpc:
        with pytest.raises(IdentityError): IdentityService(m).verify('plug')
        rpc.assert_not_called()


def test_unsupported_and_unknown(tmp_path):
    m=manager(tmp_path); m.configured.devices['sensor']={'id':'sensor','type':'shelly_ht_gen3'}
    with patch('rems.device_identity.verify_identity') as rpc:
        for key in ('sensor','unknown'):
            with pytest.raises(IdentityError): IdentityService(m).verify(key)
        rpc.assert_not_called()
