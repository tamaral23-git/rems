import sqlite3
import pytest
from rems.compact_migration import migrate

def fixture_db(path, timestamp='2026-11-27T06:20:48+00:00'):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,room TEXT,metric TEXT,value REAL,unit TEXT,observed_at TEXT,received_at TEXT,source TEXT,quality TEXT)')
        db.execute('INSERT INTO samples VALUES (9,?,?,?,?,?,?,?,?,?)',('d','r','power',4.5,'W',timestamp,timestamp,'rpc','ok'))
        db.execute('CREATE TABLE audit(id INTEGER PRIMARY KEY,note TEXT)')
        db.execute("INSERT INTO audit VALUES (3,'keep')")

def test_migration_preserves_source_and_operational_data(tmp_path):
    src,dst=tmp_path/'old.db',tmp_path/'new.db'
    fixture_db(src); before=src.read_bytes()
    result=migrate(src,dst)
    assert result['measurements']==1 and src.read_bytes()==before
    with sqlite3.connect(dst) as db:
        assert db.execute('SELECT observation_id,value FROM observations').fetchall()==[(9,4.5)]
        assert db.execute('SELECT * FROM audit').fetchall()==[(3,'keep')]
    assert (tmp_path/'new.db.migration.json').exists()
    with pytest.raises(FileExistsError): migrate(src,dst)
    with pytest.raises(FileExistsError): migrate(src,src)

def test_migration_rejects_bad_timestamp(tmp_path):
    src,dst=tmp_path/'old.db',tmp_path/'new.db'
    fixture_db(src,'2026-11-27T06:20:48Z')
    with pytest.raises(ValueError): migrate(src,dst)
    assert not dst.exists() and not (tmp_path/'new.db.migration.json').exists()

def test_migration_captures_committed_wal(tmp_path):
    src,dst=tmp_path/'old.db',tmp_path/'new.db'
    fixture_db(src)
    with sqlite3.connect(src) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute("INSERT INTO audit VALUES (4,'wal')"); db.commit()
        migrate(src,dst)
        with sqlite3.connect(dst) as new:
            assert new.execute('SELECT count(*) FROM audit').fetchone()==(2,)
