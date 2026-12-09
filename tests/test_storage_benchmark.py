from test_compact_migration import fixture_db
from rems.storage_benchmark import benchmark
import sqlite3


def test_storage_benchmark(tmp_path):
    source=tmp_path/'source.db'
    fixture_db(source)
    with sqlite3.connect(source) as db:
        db.execute('INSERT INTO samples SELECT 15,device_id,room,metric,value,unit,observed_at,received_at,source,quality FROM samples')
    before=source.read_bytes()
    result=benchmark(source,tmp_path,[3,5,9],2)
    assert result['status']=='passed'
    assert 'observations_stream_reception' in result['index_definitions']
    assert 'compact_repository.py' in result['source_fingerprints']
    assert [s['measurements'] for s in result['stages']]==[2,3,5,9]
    assert all(q['equal'] for s in result['stages'] for q in s['queries'])
    assert source.read_bytes()==before
    assert not list(tmp_path.glob('rems-bench-*'))
