import sqlite3
from rems.network_health import init_network_db, check_once, recent_network_status, validate_network_config

CFG = {'network_monitoring': {'enabled': True, 'router_host': '192.168.1.1',
       'interval_seconds': 60, 'failure_threshold': 5,
       'targets': ['https://a.example/test', 'https://b.example/test', 'https://c.example/test']}}

def test_wan_outage_and_recovery(tmp_path):
    db = tmp_path / 'test.sqlite'
    init_network_db(db)
    validate_network_config(CFG)
    for n in range(4):
        result = check_once(CFG, db, router_probe=lambda _: True, wan_probe=lambda _: False, now=f't{n}')
        assert result['state'] == 'wan_unreachable'
    assert recent_network_status(db)['incidents'] == []
    check_once(CFG, db, router_probe=lambda _: True, wan_probe=lambda _: False, now='t4')
    assert len(recent_network_status(db)['incidents']) == 1
    check_once(CFG, db, router_probe=lambda _: True, wan_probe=lambda _: False, now='t5')
    assert len(recent_network_status(db)['incidents']) == 1
    check_once(CFG, db, router_probe=lambda _: True, wan_probe=lambda _: True, now='t6')
    assert recent_network_status(db)['incidents'][0]['recovered_at'] == 't6'

def test_router_unreachable_never_confirms_wan_outage(tmp_path):
    db = tmp_path / 'test.sqlite'
    init_network_db(db)
    for n in range(6):
        result = check_once(CFG, db, router_probe=lambda _: False, wan_probe=lambda _: False, now=f't{n}')
        assert result['state'] == 'router_unreachable'
    assert recent_network_status(db)['incidents'] == []

def test_partial_wan_is_degraded(tmp_path):
    db = tmp_path / 'test.sqlite'
    init_network_db(db)
    result = check_once(CFG, db, router_probe=lambda _: True,
                        wan_probe=lambda url: 'a.example' in url)
    assert result['state'] == 'degraded'
    assert result['automatic_recovery_enabled'] is False
