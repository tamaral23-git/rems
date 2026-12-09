import sqlite3
import pytest
from rems.compact_schema import initialize, encode_timestamp, decode_timestamp

def test_compact_schema():
    db=sqlite3.connect(':memory:')
    initialize(db); initialize(db)
    db.execute("INSERT INTO measurement_streams VALUES (1,'d','room','power','W','s',NULL,NULL)")
    db.execute("INSERT INTO observation_quality VALUES (1,'ok')")
    db.execute('INSERT INTO observations VALUES (1,1,1000,2000,4.5,1)')
    with pytest.raises(sqlite3.IntegrityError):
        db.execute('INSERT INTO observations VALUES (2,99,1000,2000,4.5,1)')
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO measurement_streams VALUES (2,'d','room','power','W','s',NULL,NULL)")
    db.execute("INSERT INTO measurement_streams VALUES (3,'d','other','power','W','s',3000,NULL)")
    assert db.execute('PRAGMA foreign_key_check').fetchall()==[]

def test_timestamp_roundtrip():
    for s in ('2026-11-27T06:20:48+00:00','2026-11-27T06:20:48.123+00:00','1969-12-31T23:59:59.999+00:00'):
        assert decode_timestamp(encode_timestamp(s))==s
    for s in ('2026-11-27T06:20:48Z','2026-11-27T06:20:48.123456+00:00','2026-11-27T06:20:48'):
        with pytest.raises(ValueError): encode_timestamp(s)

def test_legacy_refused():
    db=sqlite3.connect(':memory:'); db.execute('CREATE TABLE samples(id INTEGER)')
    with pytest.raises(ValueError): initialize(db)
