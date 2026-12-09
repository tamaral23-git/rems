import sqlite3
import pytest
from rems.device_management import DeviceManager
from test_dm_completion import manager, probe, inventory


def test_address_only_never_enrolls(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]; d.pop('hardware_identity')
    probe(m,d['host'])
    with pytest.raises(ValueError): m.collection_target(d)
    assert inventory(m)['devices'][0]['enrollment_status'].startswith('awaiting')


def test_explicit_identity_at_new_address(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]
    m.adapter.identity='shelly-other'; probe(m,d['host'])
    with pytest.raises(ValueError): m.collection_target(d)
    m.adapter.identity='shelly-test'; probe(m,'192.168.1.5')
    assert m.collection_target(d)['host']=='192.168.1.5'


def test_duplicate_hint_blocks(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]
    m.config['devices'].append(dict(d,id='duplicate'))
    probe(m,d['host'])
    with pytest.raises(ValueError): m.collection_target(d)


def test_legacy_binding_preserved_and_replacement_blocked(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]
    probe(m,d['host']); d.pop('hardware_identity')
    m=DeviceManager(m.config,m.raw_path,m.adapter)
    assert m.collection_target(d)['expected_identity']=='shelly-test'
    d['hardware_identity']='shelly-other'; m.adapter.identity='shelly-other'; probe(m,d['host'])
    with pytest.raises(ValueError): m.collection_target(d)
    with sqlite3.connect(m.path) as db:
        assert db.execute('SELECT identity FROM dm_binding').fetchall()==[('shelly-test',)]


def test_read_only_registration_not_promoted(tmp_path):
    m=manager(tmp_path); d=m.config['devices'][0]; d.pop('hardware_identity')
    probe(m,'192.168.1.5'); m.register('shelly-test','sensor')
    d['hardware_identity']='shelly-test'; probe(m,'192.168.1.5')
    with pytest.raises(ValueError): m.collection_target(d)
