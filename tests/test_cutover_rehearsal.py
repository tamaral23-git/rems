import sqlite3
import pytest
from rems.cutover_rehearsal import rehearse, rollback
from rems.compact_migration import migrate
from test_compact_migration import fixture_db


def test_rehearsal(tmp_path):
    source=tmp_path/'source.db'; fixture_db(source)
    before=source.read_bytes()
    result=rehearse(source,tmp_path/'run')
    assert result['status']=='passed' and result['reverse']['measurements']==2
    assert source.read_bytes()==before
    with sqlite3.connect(tmp_path/'run/legacy-restored.db') as db:
        assert db.execute('SELECT id FROM samples ORDER BY id').fetchall()==[(9,),(10,)]
        assert db.execute('SELECT count(*) FROM rehearsal_audit').fetchone()==(1,)


def test_rollback_updated_and_deleted_operational_records(tmp_path):
    old,new,out=[tmp_path/n for n in ('old.db','new.db','out.db')]
    fixture_db(old); migrate(old,new)
    with sqlite3.connect(new) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute("UPDATE audit SET note='changed'"); db.execute("INSERT INTO audit VALUES (4,'new')"); db.commit()
        rollback(new,old,out)
        db.execute('DELETE FROM audit'); db.commit()
        rollback(new,old,tmp_path/'deleted.db')
    with sqlite3.connect(out) as db:
        assert db.execute('SELECT * FROM audit ORDER BY id').fetchall()==[(3,'changed'),(4,'new')]
    with sqlite3.connect(tmp_path/'deleted.db') as db:
        assert db.execute('SELECT * FROM audit').fetchall()==[]
    with pytest.raises(FileExistsError): rollback(new,old,out)


def test_rollback_rejects_missing_index(tmp_path):
    old,new,out=[tmp_path/n for n in ('old.db','new.db','out.db')]
    fixture_db(old); migrate(old,new)
    with sqlite3.connect(new) as db: db.execute('DROP INDEX observations_stream_id')
    with pytest.raises(ValueError): rollback(new,old,out)
    assert not out.exists()
