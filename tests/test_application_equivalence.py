import sqlite3
from rems import app, measurement_repository
from rems.application_equivalence import compare


def test_application_equivalence(tmp_path):
    path = tmp_path / 'legacy.db'
    for init in (app.init_db, app.init_health_events, app.init_network_db,
                 app.init_notifications, app.init_delivery):
        init(path)
    stamp = '2026-11-27T10:00:00+00:00'
    with sqlite3.connect(path) as db:
        measurement_repository.insert_many(db, [
            ('d','bedroom','temperature_c',28,'C',stamp,stamp,'test','ok'),
            ('d','bedroom','humidity_pct',65,'%',stamp,stamp,'test','ok')])
    config = {'devices':[{'id':'d','room':'bedroom','label':'Sensor','type':'shelly_ht_gen3','enabled':True}]}
    result = compare(path,config)
    assert result['status'] == 'passed', result
    assert len(result['checks']) >= 30
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 2
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='observations'").fetchone()
