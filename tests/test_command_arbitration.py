import pytest
from rems.command_arbitration import reserve, ArbitrationBlocked
from rems.device_identity import VerifiedTarget

def test_physical_exclusion_and_independent_devices(tmp_path):
    path = tmp_path / 'measurements.db'
    a = VerifiedTarget('a','shelly:hardware-id','one','192.168.1.2')
    alias = VerifiedTarget('alias',a.namespace,a.vendor_id,'192.168.1.3')
    b = VerifiedTarget('b',a.namespace,'two','192.168.1.4')
    with reserve(path,a,clock=lambda:1000):
        with pytest.raises(ArbitrationBlocked):
            with reserve(path,alias,clock=lambda:1400):
                pytest.fail('overlap')
        with reserve(path,b,clock=lambda:1000):
            pass

def test_durable_cooldown_after_uncertain_dispatch(tmp_path):
    path = tmp_path / 'measurements.db'
    a = VerifiedTarget('a','shelly:hardware-id','one','192.168.1.2')
    with pytest.raises(OSError):
        with reserve(path,a,clock=lambda:1000):
            raise OSError('uncertain')
    for t in (900,1000,1299):
        with pytest.raises(ArbitrationBlocked):
            with reserve(path,a,clock=lambda:t):
                pytest.fail('cooldown bypass')
    with reserve(path,a,clock=lambda:1300):
        pass
