from rems.derived_benchmark import benchmark as generate
from rems.derived_concurrency import benchmark as concurrent
from rems.derived_recovery import benchmark


def test_derived_recovery(tmp_path):
    source=tmp_path/'source'; generate(source,1,mix=[('power_w','W',1,15)])
    work=tmp_path/'concurrent'; concurrent(source/'synthetic.db',work)
    path=work/'concurrent.db'; before=path.read_bytes()
    result=benchmark(path,tmp_path/'recovery')
    assert result['status']=='passed'
    assert result['counts']=={'5m':576,'1h':48,'1d':2}
    assert path.read_bytes()==before
