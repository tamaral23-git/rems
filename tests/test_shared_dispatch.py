from unittest.mock import Mock
import pytest
from rems.operational_service import authorized_dispatch, AuthorizationBlocked
from rems.command_arbitration import ArbitrationBlocked
from rems.device_identity import VerifiedTarget, IdentityError

@pytest.mark.parametrize('mode', ['revoked','changed','cooldown'])
def test_shared_boundary(tmp_path, mode):
    target = VerifiedTarget('fan','shelly:hardware-id','physical','192.168.1.2')
    identity = Mock()
    identity.verify.return_value = target
    path = tmp_path/'db'
    if mode == 'cooldown':
        with authorized_dispatch(path, identity, target, 'fan', lambda: True):
            pass
    if mode == 'changed':
        identity.verify.return_value = VerifiedTarget('fan',target.namespace,'other',target.endpoint)
    expected = {'revoked':AuthorizationBlocked,'changed':IdentityError,'cooldown':ArbitrationBlocked}[mode]
    with pytest.raises(expected):
        with authorized_dispatch(path, identity, target, 'fan', lambda: mode != 'revoked'):
            pytest.fail('Dispatch must be blocked')
