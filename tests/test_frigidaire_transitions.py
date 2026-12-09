import sqlite3
from unittest.mock import patch

from rems.app import init_db, collect_frigidaire_once, create_app


def test_transition_baseline_change_no_duplicate_and_persistence(tmp_path):
    db = tmp_path / 'rems.db'
    init_db(db)
    device = {'id': 'frigidaire-test', 'label': 'Dehumidifier', 'room': 'Living Room',
              'type': 'frigidaire_cloud', 'enabled': True}
    config = {'devices': [], 'frigidaire': device}
    def poll(states):
        with patch('rems.app.read_frigidaire', return_value=([], states)):
            collect_frigidaire_once(config, db)
    poll({'waterTankFull': 'NO', 'applianceState': 'running'})
    poll({'waterTankFull': 'NO', 'applianceState': 'running'})
    poll({'waterTankFull': 'YES', 'applianceState': 'stopped'})
    poll({'applianceState': 'stopped'})  # missing field must not become a transition
    with patch('rems.app.read_frigidaire', side_effect=RuntimeError('offline')):
        collect_frigidaire_once(config, db)
    poll({'waterTankFull': 'NO', 'applianceState': 'running'})
    init_db(db)  # restart does not reset history
    client = create_app(config, db).test_client()
    data = client.get('/api/frigidaire-state-transitions').json
    assert [x['new_value'] for x in data['transitions']] == ['NO', 'YES', 'NO']
    assert [x['event_kind'] for x in data['transitions']] == ['baseline', 'change', 'change']
    assert data['transitions'][1]['previous_value'] == 'NO'
    assert data['transitions'][2]['previous_value'] == 'YES'
    assert client.get('/api/frigidaire-state-transitions?state_key=bad').status_code == 400
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT state_value FROM device_states WHERE state_key='waterTankFull'").fetchone()[0] == 'NO'


def test_transition_write_rolls_back_on_failed_transaction(tmp_path):
    db = tmp_path / 'rems.db'
    init_db(db)
    config = {'devices': [], 'frigidaire': {'id':'f','room':'Living Room','enabled':True}}
    with patch('rems.app.read_frigidaire', return_value=([], {'waterTankFull':'NO'})):
        collect_frigidaire_once(config, db)
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM frigidaire_state_transitions').fetchone()[0] == 1
