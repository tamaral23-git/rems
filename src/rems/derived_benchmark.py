"""Isolated synthetic derived-store capacity benchmark; never opens production data."""
import argparse
import json
import os
from pathlib import Path
import resource
import sqlite3
import time
from .derived_repository import Repository
from .metric_aggregation import aggregate
from .processing_windows import Observation, Window

DAY=86400000
START=50400000
STEP=300000
# Current active stream mix, not device identities.
MIX=[('power_w','W',4,15),('energy_wh_counter','Wh',4,100),
     ('switch_output','bool',4,1),('temperature_c','C',2,27),
     ('relative_humidity_pct','%',2,70),('internal_temperature_c','C',1,28),
     ('internal_humidity_pct','%',1,65),('target_humidity_pct','%',1,55)]

def benchmark(directory, days, *, mix=MIX):
    if type(days) is not int or not 1<=days<=1095: raise ValueError('days must be 1..1095')
    directory=Path(directory); directory.mkdir(parents=True,exist_ok=False)
    path=directory/'synthetic.db'; c=sqlite3.connect(path)
    started=time.perf_counter(); timing={k:0.0 for k in ('aggregate','write_5m','publish_1h','publish_1d')}
    counts={'5m':0,'1h':0,'1d':0}; peak_wal=0; queries=[]
    try:
        mode=c.execute('PRAGMA journal_mode=WAL').fetchone()[0]
        if mode!='wal': raise RuntimeError('WAL unavailable')
        r=Repository(c); p=r.register_policy({'max_gap_ms':120000}); streams=[]
        for metric,unit,n,value in mix:
            for i in range(n): streams.append((r.register_stream('synthetic',f'{metric}-{i}',metric,unit,{}),metric,unit,value))
        def wal():
            f=Path(str(path)+'-wal'); return f.stat().st_size if f.exists() else 0
        for day in range(days):
            start=START+day*DAY
            for s,metric,unit,value in streams:
                t=time.perf_counter(); rows=[]
                for a in range(start,start+DAY,STEP):
                    # Six points including right boundary; deterministic continuous counter.
                    obs=[Observation(x,x,value+(x-START)/60000 if metric=='energy_wh_counter' else value) for x in range(a,a+STEP+1,60000)]
                    result=aggregate(metric,unit,obs,Window(a,a+STEP),max_gap_ms=120000)
                    rows.append((s,p,'5m',result,{'snapshot':'synthetic-v1'},1))
                timing['aggregate']+=time.perf_counter()-t
                t=time.perf_counter(); counts['5m']+=r.put_batch(rows); timing['write_5m']+=time.perf_counter()-t; peak_wal=max(peak_wal,wal())
                t=time.perf_counter()
                for a in range(start,start+DAY,3600000):
                    counts['1h']+=r.publish_rollup(s,p,'1h',a,1); peak_wal=max(peak_wal,wal())
                timing['publish_1h']+=time.perf_counter()-t
                t=time.perf_counter(); counts['1d']+=r.publish_rollup(s,p,'1d',start,1); timing['publish_1d']+=time.perf_counter()-t; peak_wal=max(peak_wal,wal())
            if (day+1)%30==0: print(f'{day+1}/{days} days',flush=True)
        expected={k:days*len(streams)*n for k,n in [('5m',288),('1h',24),('1d',1)]}
        actual=dict(c.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        for resolution,span,n in [('5m',1,288),('1h',min(days,30),24),('1d',days,1)]:
            for s,*_ in streams:
                t=time.perf_counter(); rows=list(r.query(s,p,resolution,START+(days-span)*DAY,START+days*DAY)); elapsed=time.perf_counter()-t
                if len(rows)!=span*n: raise RuntimeError('query count mismatch')
                queries.append(dict(resolution=resolution,rows=len(rows),seconds=elapsed))
        checkpoint=list(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone())
        integrity=c.execute('PRAGMA integrity_check').fetchall()==[('ok',)]
        fk=not c.execute('PRAGMA foreign_key_check').fetchall()
        report=dict(status='passed' if actual==expected==counts and integrity and fk and checkpoint==[0,0,0] else 'failed',days=days,streams=len(streams),expected=expected,actual=actual,timing_seconds=timing,queries=queries,database_bytes=path.stat().st_size,sampled_peak_wal_bytes=peak_wal,checkpoint=checkpoint,integrity=integrity,foreign_keys=fk,peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,elapsed_seconds=time.perf_counter()-started)
    finally: c.close()
    with (directory/'report.json').open('x') as f: json.dump(report,f,indent=2)
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('directory'); parser.add_argument('--days',type=int,required=True); args=parser.parse_args()
    report=benchmark(args.directory,args.days); print(json.dumps({k:v for k,v in report.items() if k!='queries'},indent=2)); raise SystemExit(report['status']!='passed')
