import sqlite3
import pytest
from rems import compact_schema, production_repository as repo

STAMP = '2026-11-29T00:00:00+00:00'
ROW = ('d','room','temperature_c',28,'C',STAMP,STAMP,'test','ok')


def test_dispatch_and_validation(tmp_path):
    with sqlite3.connect(tmp_path/'compact.db') as db:
        compact_schema.initialize(db)
        repo.validate(db, 'compact')
        with pytest.raises(ValueError):
            repo.validate(db, 'legacy')
        repo.insert_many(db, [ROW])
        assert db.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert repo.latest_by_stream(db)[0][4] == 28
        db.commit()
        db.execute('DROP INDEX observations_stream_id')
        with pytest.raises(ValueError, match='index'):
            repo.validate(db, 'compact')
        db.execute('CREATE TABLE samples(id INTEGER)')
        with pytest.raises(ValueError, match='mixed'):
            repo.architecture(db)


def test_application_startup_and_collectors(tmp_path, monkeypatch):
    from rems import app
    from rems.adapters.mqtt import save_measurements
    from rems.compact_migration import migrate
    legacy, compact = tmp_path/'legacy.db', tmp_path/'compact.db'
    app.init_db(legacy)
    migrate(legacy, compact)
    with pytest.raises(ValueError):
        app.init_db(compact)
    with pytest.raises(ValueError):
        app.init_db(legacy, 'compact')
    app.init_db(compact, 'compact')
    device = dict(id='d', room='room', label='Device', type='shelly_ht_gen3', enabled=True)
    config = {'devices':[device], 'frigidaire':dict(id='f',room='room',label='Frigidaire',type='frigidaire',enabled=True)}
    monkeypatch.setattr(app,'read_device',lambda d:[('temperature_c',28,'C')])
    monkeypatch.setattr(app,'read_frigidaire',lambda d:([('relative_humidity_pct',65,'%')],{'mode':'dry'}))
    app.collect_once(config,compact)
    app.collect_frigidaire_once(config,compact)
    save_measurements(compact,device,[('relative_humidity_pct',70,'%')],STAMP)
    client = app.create_app(config,compact).test_client()
    assert client.get('/api/storage-status').json['repository']=='compact'
    assert client.get('/api/status').status_code==200
    with sqlite3.connect(compact) as db:
        assert db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==3
        assert db.execute('SELECT COUNT(*) FROM frigidaire_state_transitions').fetchone()[0]==1
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone()
