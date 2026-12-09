from test_compact_migration import fixture_db
from rems.compact_migration import migrate
from rems.retention_benchmark import benchmark

def test_retention_cycles(tmp_path):
    old=tmp_path/'old.db'; candidate=tmp_path/'candidate.db'
    fixture_db(old); migrate(old,candidate); before=candidate.read_bytes()
    result=benchmark(candidate,tmp_path,target=12,cycles=3,expire_days=2,batch=1)
    assert result['status']=='passed'
    assert all(c['deleted']==c['inserted']==2 for c in result['cycles'])
    assert result['operational_tables_preserved']
    assert candidate.read_bytes()==before
    assert not list(tmp_path.glob('rems-retention-*'))
