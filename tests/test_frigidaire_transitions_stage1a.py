import sqlite3
from unittest.mock import patch

from rems.app import init_db, collect_frigidaire_once, create_app


def test_existing_current_state_creates_baseline_once_then_changes(tmp_path):
    db_path = tmp_path / 'existing.db'
    init_db(db_path)
    config = {'devices': [], 'frigidaire': {
        'id': 'frigidaire-test', 'room': 'Living Room', 'enabled': True}}
    with sqlite3.connect(db_path) as db:
        db.execute('''INSERT INTO device_states
          (device_id,state_key,state_value,observed_at) VALUES (?,?,?,?)''',
          ('frigidaire-test', 'waterTankFull', 'NO', '2026-11-20T00:00:00+00:00'))

    def poll(value):
        with patch('rems.app.read_frigidaire', return_value=([], {'waterTankFull': value})):
            collect_frigidaire_once(config, db_path)

    poll('NO')
    poll('NO')
    init_db(db_path)  # simulate application restart
    poll('YES')
    poll('YES')
    poll('NO')
    with sqlite3.connect(db_path) as db:
        rows = db.execute('''SELECT previous_value,new_value,observed_at,
          previous_observed_at,event_kind FROM frigidaire_state_transitions
          WHERE state_key='waterTankFull' ORDER BY id''').fetchall()
    assert len(rows) == 3
    assert [(r[0], r[1], r[4]) for r in rows] == [
        (None, 'NO', 'baseline'), ('NO', 'YES', 'change'),
        ('YES', 'NO', 'change')]
    assert rows[0][2] != '2026-11-20T00:00:00+00:00'
    assert rows[0][3] is None
    result = create_app(config, db_path).test_client().get(
        '/api/frigidaire-state-transitions').json
    assert len(result['transitions']) == 3
