import sqlite3
from concurrent.futures import ThreadPoolExecutor
import pytest
from rems import compact_repository as compact
from rems.compact_schema import initialize

T = '2026-11-27T00:00:00+00:00'
ROW = ('d','room','power_w',4.5,'W',T,T,'poll','ok')

def test_write_reuse_and_order(tmp_path):
    db = sqlite3.connect(tmp_path/'c.db')
    initialize(db)
    db.execute("INSERT INTO measurement_streams(device_id,room,metric,unit,source) VALUES ('d','room','power_w','W','poll')")
    db.execute("INSERT INTO observation_quality(label) VALUES ('ok')")
    db.execute('INSERT INTO observations VALUES (100,1,0,0,1,1)')
    db.commit()
    compact.insert_many(db, iter([ROW, ROW, (*ROW[:-1], 'suspect')]))
    assert db.in_transaction
    assert db.execute('SELECT observation_id FROM observations ORDER BY observation_id').fetchall()==[(100,),(101,),(102,),(103,)]
    assert db.execute('SELECT count(*) FROM measurement_streams').fetchone()[0]==1
    assert compact.latest_by_stream(db)[0][1:]==(*ROW[:3],ROW[3],*ROW[4:-1],'suspect')
    db.commit(); db.close()

def test_write_rollback(tmp_path):
    db=sqlite3.connect(tmp_path/'c.db'); initialize(db)
    with pytest.raises(sqlite3.IntegrityError):
        with db:
            compact.insert_many(db,[ROW,('new',*ROW[1:3],None,*ROW[4:])])
    for table in ('observations','measurement_streams','observation_quality'):
        assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
    with pytest.raises(ValueError):
        with db:
            compact.insert_many(db,[ROW,(*ROW[:5],'invalid',*ROW[6:])])
    assert not db.execute('SELECT * FROM observations').fetchall()
    db.close()

def test_concurrent_registry(tmp_path):
    path=tmp_path/'c.db'; db=sqlite3.connect(path); initialize(db); db.close()
    def writer(_):
        conn=sqlite3.connect(path,timeout=10)
        try:
            with conn: compact.insert_many(conn,[ROW]*10)
        finally: conn.close()
    with ThreadPoolExecutor(max_workers=4) as pool: list(pool.map(writer,range(4)))
    db=sqlite3.connect(path)
    assert db.execute('SELECT count(*) FROM observations').fetchone()[0]==40
    assert db.execute('SELECT count(*) FROM measurement_streams').fetchone()[0]==1
    assert db.execute('SELECT count(*) FROM observation_quality').fetchone()[0]==1
    assert not db.execute('PRAGMA foreign_key_check').fetchall(); db.close()

def test_autocommit_guard(tmp_path):
    db=sqlite3.connect(tmp_path/'c.db',isolation_level=None); initialize(db)
    with pytest.raises(ValueError): compact.insert_many(db,[ROW])
    db.execute('BEGIN'); compact.insert_many(db,[ROW]); db.rollback()
    assert not db.execute('SELECT * FROM observations').fetchall(); db.close()
