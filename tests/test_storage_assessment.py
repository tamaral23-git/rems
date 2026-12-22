import sqlite3
import pytest
from rems.storage_assessment import assess, compare
from rems.production_cutover import cutover
from test_production_cutover import setup

@pytest.fixture(autouse=True)
def isolate_storage_environment(monkeypatch):
    # Assessment fixtures must never resolve an inherited production DB path.
    monkeypatch.delenv("REMS_DB_PATH", raising=False)
    monkeypatch.delenv("REMS_REPOSITORY", raising=False)

@pytest.mark.parametrize('repo',['legacy','compact'])
def test_assessment(tmp_path,repo):
    setup(tmp_path)
    path=tmp_path/'data/rems.sqlite3'
    if repo=='compact': path=__import__('pathlib').Path(cutover(tmp_path,'activate',True)['database'])
    before=path.read_bytes()
    q=assess(tmp_path); d=assess(tmp_path,'detailed'); i=assess(tmp_path,'integrity')
    assert q['repository']==repo and q['observations']==1
    assert d['streams'][0]['count']==1 and d['operational_tables']=={'audit':1}
    assert i['integrity']['passed'] and path.read_bytes()==before
    assert compare(q,d)['delta']['observations']==0

def test_live_wal_and_comparison(tmp_path):
    setup(tmp_path); path=cutover(tmp_path,'activate',True)['database']
    a=assess(tmp_path,'detailed')
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id) SELECT stream_id,observed_at_ms+1000,received_at_ms+1000,value,quality_id FROM observations'); db.commit()
        b=assess(tmp_path,'detailed')
        assert b['wal_bytes']>0
    c=compare(a,b); assert c['delta']['observations']==1 and c['streams'][0]['count_delta']==1 and c['streams'][0]['reception_advanced']
    with pytest.raises(ValueError): compare(b,a)
    (tmp_path/'config/storage.env').unlink()
    with pytest.raises(ValueError): assess(tmp_path)

def test_report_output(tmp_path, monkeypatch, capsys):
    from rems.storage_assessment import main
    setup(tmp_path)
    output=tmp_path/'reports'/'nested'/'baseline.json'
    monkeypatch.setattr('sys.argv',['assessment','quick','--root',str(tmp_path),'--output',str(output)])
    main()
    before=output.read_bytes()
    with pytest.raises(SystemExit) as exc: main()
    assert exc.value.code==2 and output.read_bytes()==before
    assert 'Cannot write assessment report' in capsys.readouterr().err
