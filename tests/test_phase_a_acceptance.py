from rems.relationship_history import history as revisions
from rems.diagnostic_history import record, history
from test_dm_completion import manager, probe, inventory


def test_phase_a_identity_revision_diagnostics_restart(tmp_path):
    m = manager(tmp_path)
    assert m.initialize_relationship_history() == 1
    probe(m, '192.168.1.4')
    probe(m, '192.168.1.5')
    record(m.diagnostic_path, tmp_path/'raw.db', 'plug', 'shelly-test', 1000, 'http', {'uptime':900,'relay':True,'energy_wh':50})
    n = manager(tmp_path)
    assert n.initialize_relationship_history() == 1
    row = n.resources.snapshot(inventory(n))['resources'][0]
    assert row['identity']['vendor_id'] == 'shelly-test'
    assert not row['identity']['fresh_verification']
    assert row['authorization'] == 'not evaluated; no authority granted'
    record(n.diagnostic_path, tmp_path/'raw.db', 'plug', 'shelly-test', 1060, 'http', {'uptime':10,'relay':True,'energy_wh':1})
    samples = history(n.diagnostic_path, 'plug')
    assert len(samples) == 2
    assert {e['kind'] for e in samples[0]['events']} == {'restart','energy_wh_decreased'}
    assert len(revisions(n.path)) == 1
    assert n.config['devices'][0]['host'] == '192.168.1.4'
