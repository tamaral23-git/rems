from test_compact_migration import fixture_db
from rems.compact_migration import migrate
from rems.concurrency_benchmark import benchmark


def test_concurrent_workload(tmp_path):
    old=tmp_path/'old.db'; candidate=tmp_path/'candidate.db'
    fixture_db(old); migrate(old,candidate)
    before=candidate.read_bytes()
    result=benchmark(candidate,tmp_path,target=10,rounds=3,batch=1)
    assert result['status']=='passed'
    assert result['final_rows']==13
    assert candidate.read_bytes()==before
    assert not list(tmp_path.glob('rems-concurrent-*'))
