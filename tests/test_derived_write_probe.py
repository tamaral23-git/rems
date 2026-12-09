import sqlite3
import pytest
from rems.derived_repository import Repository, parent_start
from rems.derived_benchmark import benchmark
from rems.derived_write_probe import probe
from rems.metric_aggregation import aggregate
from rems.processing_windows import Window

@pytest.mark.parametrize('start',[0,50100000,50400000,53700000,54000000,136500000,136800000])
def test_parent_boundaries(start):
    for parent,size,offset in [('1h',3600000,0),('1d',86400000,36000000)]:
        candidates=[i*size-offset for i in range(-1,50)]
        assert [a for a in candidates if a<start+300000 and a+size>start]==[parent_start(parent,start)]

def test_probe_and_invalidation(tmp_path):
    directory=tmp_path/'test'; benchmark(directory,2,mix=[('power_w','W',1,15)])
    path=directory/'synthetic.db'; assert probe(path,2)['status']=='passed'
    with sqlite3.connect(path) as c:
        r=Repository(c); s,p=1,1; start=50400000
        job=r.job(s,p,'1d',start-300000,start+300000,2); r.transition(job,'pending','running',2)
        row=(s,p,'5m',aggregate('power_w','W',[],Window(start,start+300000),max_gap_ms=120000),{'snapshot':'changed'},3)
        r.put_batch([row],replace=True)
        assert not list(r.query(s,p,'1h',start,start+3600000))
        assert not list(r.query(s,p,'1d',start,start+86400000))
        assert len(list(r.query(s,p,'1h',start+3600000,start+86400000)))==23
        assert len(list(r.query(s,p,'1d',start+86400000,start+172800000)))==1
        assert c.execute('SELECT status FROM derived_jobs WHERE id=?',(job,)).fetchone()==('stale',)
