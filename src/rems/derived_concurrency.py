"""Concurrent incremental processing on a disposable copy of a synthetic benchmark."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import resource
import sqlite3
import threading
import time
from .derived_benchmark import DAY, START, STEP, MIX
from .derived_repository import Repository
from .metric_aggregation import aggregate
from .processing_windows import Observation, Window


def stats(values):
    ordered = sorted(values)
    return dict(count=len(values), mean_ms=sum(values)/len(values),
                p95_ms=ordered[(95*len(values)+99)//100-1], max_ms=ordered[-1])


def benchmark(source, directory):
    source = Path(source).resolve(); directory = Path(directory).resolve()
    if source.name != 'synthetic.db' or not source.is_file():
        raise ValueError('requires existing synthetic.db')
    report = json.loads(source.with_name('report.json').read_text())
    if report['status'] != 'passed' or source.stat().st_size != report['database_bytes']:
        raise ValueError('source must match completed benchmark report')
    days = report['days']; start = START + days*DAY; end = start+DAY
    directory.mkdir(parents=True, exist_ok=False)
    path = directory/'concurrent.db'
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True) as src, sqlite3.connect(path) as dst:
        streams = src.execute('SELECT id,origin,identity,metric,unit FROM derived_streams ORDER BY id').fetchall()
        policies = src.execute('SELECT id,policy_json FROM derived_policies').fetchall()
        before = dict(src.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        if any(x[1]!='synthetic' for x in streams) or len(streams)!=report['streams'] or before!=report['actual'] or len(policies)!=1 or json.loads(policies[0][1])!={'max_gap_ms':120000}:
            raise ValueError('unexpected synthetic source')
        if src.execute('SELECT count(*) FROM derived_jobs').fetchone()[0]:
            raise ValueError('unexpected source jobs')
        src.backup(dst)
    src.close(); dst.close()
    p = policies[0][0]; values = {m:v for m,u,n,v in MIX}
    barrier = threading.Barrier(3, timeout=30); done = threading.Event(); first = threading.Event(); snapshot = threading.Event()
    peak_wal = 0
    def connect():
        return sqlite3.connect(path, timeout=30)
    def writer():
        nonlocal peak_wal
        c=connect(); timings={k:[] for k in ('aggregate','write_5m','publish_1h','publish_1d')}; counts=dict.fromkeys(('5m','1h','1d'),0)
        try:
            r=Repository(c)
            if c.execute("PRAGMA journal_mode").fetchone()[0]!="wal": raise RuntimeError("WAL required")
            barrier.wait()
            if not snapshot.wait(30): raise RuntimeError('reader snapshot not established')
            for a in range(start,end,STEP):
                t=time.perf_counter(); rows=[]
                for s,_,_,m,u in streams:
                    obs=[Observation(x,x,values[m]+(x-START)/60000 if m=='energy_wh_counter' else values[m]) for x in range(a,a+STEP+1,60000)]
                    rows.append((s,p,'5m',aggregate(m,u,obs,Window(a,a+STEP),max_gap_ms=120000),{'snapshot':'synthetic-v1'},2))
                timings['aggregate'].append((time.perf_counter()-t)*1000)
                t=time.perf_counter(); counts['5m']+=r.put_batch(rows); timings['write_5m'].append((time.perf_counter()-t)*1000); first.set()
                if (a+STEP-start)%3600000==0:
                    t=time.perf_counter()
                    for s,*_ in streams: counts['1h']+=r.publish_rollup(s,p,'1h',a+STEP-3600000,2)
                    timings['publish_1h'].append((time.perf_counter()-t)*1000)
                peak_wal=max(peak_wal,Path(str(path)+'-wal').stat().st_size)
            t=time.perf_counter()
            for s,*_ in streams: counts['1d']+=r.publish_rollup(s,p,'1d',start,2)
            timings['publish_1d'].append((time.perf_counter()-t)*1000)
            peak_wal=max(peak_wal,Path(str(path)+'-wal').stat().st_size)
            return counts,{k:stats(v) for k,v in timings.items()}
        finally: done.set(); c.close()
    def reader(index):
        c=connect(); samples=[]; isolation=None
        try:
            r=Repository(c); c.execute('PRAGMA query_only=ON'); s=streams[index%len(streams)][0]; barrier.wait()
            if index==0:
                q=lambda: list(r.query(s,p,'5m',start,start+STEP))
                c.execute('BEGIN')
                if q(): raise RuntimeError('unexpected existing append window')
                snapshot.set()
                if not first.wait(30): raise RuntimeError('writer did not commit')
                if q(): raise RuntimeError('snapshot changed during concurrent commit')
                c.commit()
                if len(q())!=1: raise RuntimeError('committed window not visible')
                isolation=True
            while not done.is_set() or not samples:
                t=time.perf_counter()
                for res,span,n in [('5m',1,288),('1h',min(days,30),24),('1d',days,1)]:
                    rows=list(r.query(s,p,res,start-span*DAY,start))
                    if len(rows)!=span*n: raise RuntimeError('historical query count changed')
                samples.append((time.perf_counter()-t)*1000)
                done.wait(.01)
            return dict(timing=stats(samples),snapshot_isolation=isolation)
        finally: c.close()
    started=time.perf_counter()
    with ThreadPoolExecutor(max_workers=3) as pool:
        w=pool.submit(writer); readers=[pool.submit(reader,i) for i in range(2)]
        counts,timing=w.result(); reads=[f.result() for f in readers]
    # Overlapping read snapshot and a historical correction on the disposable copy.
    # Both parents must disappear atomically, then be republished from corrected children.
    wc=connect(); rc=connect()
    try:
        wr=Repository(wc); rr=Repository(rc); rc.execute('PRAGMA query_only=ON')
        s,_,_,m,u=streams[0]
        def parents(repo):
            return [list(repo.query(s,p,res,start,end)) for res in ('1h','1d')]
        rc.execute('BEGIN'); old=parents(rr)
        if [len(x) for x in old]!=[24,1]: raise RuntimeError('missing parents before correction')
        obs=[Observation(x,x,values[m]+(x-START)/60000 if m=='energy_wh_counter' else values[m]) for x in range(start,start+STEP+1,60000)]
        result=aggregate(m,u,obs,Window(start,start+STEP),max_gap_ms=120000)
        if wr.put_batch([(s,p,'5m',result,{'snapshot':'synthetic-v1','correction_probe':True},3)],replace=True)!=1:
            raise RuntimeError('correction not written')
        if parents(rr)!=old or [len(x) for x in parents(wr)]!=[23,0]: raise RuntimeError('parent invalidation isolation failed')
        rc.commit()
        if [len(x) for x in parents(rr)]!=[23,0]: raise RuntimeError('invalidation not visible')
        wr.publish_rollup(s,p,'1h',start,3); wr.publish_rollup(s,p,'1d',start,3)
        if [len(x) for x in parents(rr)]!=[24,1]: raise RuntimeError('republication failed')
        invalidation=True
    finally: rc.close(); wc.close()
    with connect() as c:
        actual=dict(c.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        expected={k:before[k]+len(streams)*n for k,n in [('5m',288),('1h',24),('1d',1)]}
        integrity=c.execute('PRAGMA integrity_check').fetchall()==[('ok',)]
        fk=not c.execute('PRAGMA foreign_key_check').fetchall(); checkpoint=list(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone())
    c.close()
    passed=actual==expected and all(counts[k]==expected[k]-before[k] for k in counts) and integrity and fk and checkpoint==[0,0,0] and reads[0]['snapshot_isolation'] and invalidation
    result=dict(status='passed' if passed else 'failed',days=days,streams=len(streams),before=before,expected=expected,actual=actual,added=counts,timing=timing,readers=reads,parent_invalidation_isolation=invalidation,integrity=integrity,foreign_keys=fk,checkpoint=checkpoint,sampled_peak_wal_bytes=peak_wal,peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,elapsed_seconds=time.perf_counter()-started)
    with (directory/'report.json').open('x') as f: json.dump(result,f,indent=2)
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('source'); parser.add_argument('directory'); args=parser.parse_args()
    result=benchmark(args.source,args.directory); print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')
