from rems.derived_benchmark import benchmark as generate
from rems.derived_concurrency import benchmark

def test_derived_concurrency(tmp_path):
    source=tmp_path/'source'; generate(source,1,mix=[('power_w','W',1,15)])
    path=source/'synthetic.db'; before=path.read_bytes()
    result=benchmark(path,tmp_path/'concurrent')
    assert result['status']=='passed'
    assert result['added']=={'5m':288,'1h':24,'1d':1}
    assert result['readers'][0]['snapshot_isolation']
    assert path.read_bytes()==before
