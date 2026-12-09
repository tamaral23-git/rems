import sqlite3
import pytest
from rems.derived_schema import initialize, TABLES

def test_initialize_restart(tmp_path):
    p=tmp_path/'derived.db'
    with sqlite3.connect(p) as c:
        initialize(c)
        assert TABLES == {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    with sqlite3.connect(p) as c:
        initialize(c)
        assert c.execute('pragma foreign_keys').fetchone()==(1,)
        assert c.execute('pragma integrity_check').fetchone()==('ok',)

def test_refuse_raw():
    c=sqlite3.connect(':memory:'); c.execute('create table observations(id integer)')
    with pytest.raises(ValueError): initialize(c)
    assert c.execute('select name from sqlite_master').fetchall()==[('observations',)]

def test_refuse_drift():
    c=sqlite3.connect(':memory:'); initialize(c)
    c.execute('alter table derived_jobs add column extra text')
    with pytest.raises(ValueError): initialize(c)

def test_transaction_guard():
    c=sqlite3.connect(':memory:'); c.execute('begin')
    with pytest.raises(ValueError): initialize(c)
    assert c.in_transaction

def fixture():
    c=sqlite3.connect(':memory:'); initialize(c)
    c.execute("insert into derived_streams values(1,'origin','stream','power_w','W','{}')")
    c.execute("insert into derived_policies values(1,'hash',1,1,1,'{}')")
    return c

@pytest.mark.parametrize('changes',[{0:2},{1:2},{3:1},{4:299999},{5:-1},{6:300001},{7:300001},{2:'bad'}])
def test_constraints(changes):
    c=fixture(); row=[1,1,'5m',0,300000,2,300000,300000,'{}','{}','{}',1]
    for i,v in changes.items(): row[i]=v
    with pytest.raises(sqlite3.IntegrityError): c.execute('insert into derived_windows values(?,?,?,?,?,?,?,?,?,?,?,?)',row)

def test_window_identity():
    c=fixture(); row=(1,1,'5m',0,300000,2,300000,300000,'{}','{}','{}',1)
    c.execute('insert into derived_windows values(?,?,?,?,?,?,?,?,?,?,?,?)',row)
    with pytest.raises(sqlite3.IntegrityError): c.execute('insert into derived_windows values(?,?,?,?,?,?,?,?,?,?,?,?)',row)
