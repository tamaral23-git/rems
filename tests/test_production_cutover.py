import sqlite3
import pytest
from rems.production_cutover import cutover, startup
from test_compact_migration import fixture_db


def setup(root):
    (root/'data').mkdir(); (root/'config').mkdir()
    fixture_db(root/'data/rems.sqlite3')


def test_activate_and_rollback(tmp_path):
    setup(tmp_path); startup(tmp_path)
    old=tmp_path/'data/rems.sqlite3'; before=old.read_bytes()
    a=cutover(tmp_path,'activate',True); startup(tmp_path)
    assert a['repository']=='compact' and old.read_bytes()==before
    with sqlite3.connect(a['database']) as db:
        db.execute('INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id) SELECT stream_id,observed_at_ms,received_at_ms,value,quality_id FROM observations')
        db.execute("UPDATE audit SET note='post-cutover'")
    b=cutover(tmp_path,'rollback',True); startup(tmp_path)
    with sqlite3.connect(b['database']) as db:
        assert db.execute('SELECT count(*) FROM samples').fetchone()==(2,)
        assert db.execute('SELECT note FROM audit').fetchone()==('post-cutover',)
    assert old.read_bytes()==before


def test_cutover_guards(tmp_path):
    setup(tmp_path)
    with pytest.raises(ValueError): cutover(tmp_path,'activate')
    with pytest.raises(ValueError): cutover(tmp_path,'rollback',True)
    cutover(tmp_path,'activate',True)
    with pytest.raises(ValueError): cutover(tmp_path,'activate',True)
    (tmp_path/'config/storage.env').unlink()
    with pytest.raises(ValueError): startup(tmp_path)
