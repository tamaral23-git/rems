import pytest
import json
from rems.device_identity import VerifiedTarget, IdentityError
from rems.router_recovery import RouterCommandUncertain

TARGET = VerifiedTarget("router", "shelly:hardware-id", "shelly-test", "192.168.1.146")
class Identity:
    def verify(self, logical_id):
        assert logical_id == "router"
        return TARGET

from rems.network_health import init_network_db, check_once, recent_network_status, validate_network_config
from rems.router_recovery import cycle_router_power


def cfg(enabled=True):
    return {'commands_enabled': True, 'devices': [{'id': 'router', 'type': 'shelly_plug_gen4', 'host': '192.168.1.145', 'enabled': True}],
            'network_monitoring': {'enabled': True, 'router_host': '192.168.1.1',
             'router_plug_device_id': 'router', 'automatic_recovery_enabled': enabled,
             'failure_threshold': 2, 'interval_seconds': 60,
             'targets': ['https://a.example/', 'https://b.example/']}}


def test_one_attempt_per_incident_and_rearm_after_recovery(tmp_path):
    db = tmp_path / 'x.sqlite'
    init_network_db(db)
    calls = []
    def cycle(config):
        calls.append(1)
        return 'sent'
    for i in range(5):
        check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: False,
                   recovery_action=cycle, now=f't{i}')
    assert len(calls) == 1
    assert recent_network_status(db)['recovery_attempts'][0]['outcome'] == 'command_sent'
    check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: True, now='t5')
    for i in range(2):
        check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: False,
                   recovery_action=cycle, now=f'u{i}')
    assert len(calls) == 2


def test_unreachable_router_never_cycles(tmp_path):
    db = tmp_path / 'x.sqlite'
    init_network_db(db)
    calls = []
    for i in range(6):
        check_once(cfg(), db, router_probe=lambda _: False, wan_probe=lambda _: False,
                   recovery_action=lambda _: calls.append(1), now=f't{i}')
    assert calls == []


def test_disabled_never_cycles(tmp_path):
    db = tmp_path / 'x.sqlite'
    init_network_db(db)
    calls = []
    for i in range(3):
        check_once(cfg(False), db, router_probe=lambda _: True, wan_probe=lambda _: False,
                   recovery_action=lambda _: calls.append(1), now=f't{i}')
    assert calls == []


def test_timed_power_cycle_uses_only_switch_set():
    class Response:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {'output': True, 'was_on': True}
    calls = []
    def get(url, **kwargs):
        calls.append(('get', url, kwargs))
        return Response()
    def post(url, **kwargs):
        calls.append(('post', url, kwargs))
        return Response()
    cycle_router_power(cfg(), identity_service=Identity(), get=get, post=post)
    assert len(calls) == 2
    assert calls[1][1] == 'http://192.168.1.146/rpc/Switch.Set'
    assert all(c[2]['allow_redirects'] is False for c in calls)
    assert calls[1][2]['json'] == {'id': 0, 'on': False, 'toggle_after': 15}


def test_invalid_plug_blocks_enabled_recovery():
    config = cfg()
    config['devices'][0]['enabled'] = False
    with pytest.raises(ValueError):
        validate_network_config(config)


def test_identity_missing_or_changed_blocks_dispatch():
    class Response:
        status_code = 200
        def json(self): return {'output': True}
    class Changed(Identity):
        count = 0
        def verify(self, logical_id):
            self.count += 1
            return TARGET if self.count == 1 else VerifiedTarget('router', TARGET.namespace, TARGET.vendor_id, '192.168.1.147')
    def forbidden(*a, **kw): pytest.fail('Unexpected command')
    with pytest.raises(IdentityError):
        cycle_router_power(cfg(), get=forbidden, post=forbidden)
    with pytest.raises(IdentityError):
        cycle_router_power(cfg(), identity_service=Changed(), get=lambda *a, **kw: Response(), post=forbidden)


def test_identity_block_persisted_single_attempt(tmp_path):
    db = tmp_path / 'x.sqlite'
    init_network_db(db)
    for i in range(5):
        check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: False, now=f't{i}')
    attempts = recent_network_status(db)['recovery_attempts']
    assert len(attempts) == 1 and attempts[0]['outcome'] == 'identity_blocked'


def test_uncertain_dispatch_and_later_identity_verification(tmp_path):
    db = tmp_path / 'x.sqlite'
    init_network_db(db)
    detail = json.dumps(dict(logical_id='router', namespace=TARGET.namespace, vendor_id=TARGET.vendor_id, endpoint=TARGET.endpoint))
    calls = []
    def cycle(c):
        calls.append(1)
        raise RouterCommandUncertain(detail)
    for i in range(4):
        check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: False, recovery_action=cycle, now=f't{i}')
    assert len(calls) == 1
    assert recent_network_status(db)['recovery_attempts'][0]['outcome'] == 'command_uncertain'
    check_once(cfg(), db, router_probe=lambda _: True, wan_probe=lambda _: True, identity_service=Identity(), now='t5')
    row = recent_network_status(db)['recovery_attempts'][0]
    assert row['outcome'] == 'identity_and_wan_verified'
    assert json.loads(row['detail'])['dispatch_outcome'] == 'command_uncertain'


def test_redirect_and_uncertain_acknowledgement():
    class Response:
        def __init__(self, code, payload): self.status_code, self.payload = code, payload
        def json(self): return self.payload
    def forbidden(*a, **kw): pytest.fail('Unexpected command')
    with pytest.raises(RuntimeError):
        cycle_router_power(cfg(), identity_service=Identity(), get=lambda *a, **kw: Response(302, {}), post=forbidden)
    with pytest.raises(RouterCommandUncertain):
        cycle_router_power(cfg(), identity_service=Identity(), get=lambda *a, **kw: Response(200, {'output': True}), post=lambda *a, **kw: Response(302, {}))


def test_master_disabled_blocks_router_recovery(tmp_path):
    config = cfg()
    del config['commands_enabled']
    db = tmp_path / 'master.db'
    init_network_db(db)
    calls = []
    for i in range(3):
        result = check_once(config, db, router_probe=lambda _: True, wan_probe=lambda _: False,
                            recovery_action=lambda _: calls.append(1), now=f't{i}')
    assert not calls and not result['automatic_recovery_enabled']
    assert result['state'] == 'wan_unreachable'
    with pytest.raises(RuntimeError, match='disabled'):
        cycle_router_power(config, identity_service=Identity(), get=lambda *a, **k: pytest.fail('unexpected RPC'))
