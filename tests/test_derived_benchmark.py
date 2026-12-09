import pytest
from rems.derived_benchmark import benchmark

def test_derived_benchmark(tmp_path):
    dest=tmp_path/'bench'; report=benchmark(dest,1,mix=[('power_w','W',1,15)])
    assert report['status']=='passed'
    assert report['actual']=={'5m':288,'1h':24,'1d':1}
    assert report['database_bytes']>0
    assert (dest/'report.json').exists()
    with pytest.raises(FileExistsError): benchmark(dest,1)
