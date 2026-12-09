"""Offline synthetic crash/retry validation; no production recovery automation."""
import argparse
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from .derived_repository import Repository
from .derived_benchmark import DAY, START, STEP, MIX
from .metric_aggregation import aggregate
from .processing_windows import Observation, Window


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def correction(repo, s, p, start, computed):
    metric, unit = repo.conn.execute('SELECT metric,unit FROM derived_streams WHERE id=?',(s,)).fetchone()
    value = next(v for m,u,n,v in MIX if m==metric)
    # Change provenance, not scientific values; retain common snapshot.
    obs=[Observation(x,x,value+(x-START)/60000 if metric=='energy_wh_counter' else value) for x in range(start,start+STEP+1,60000)]
    result=aggregate(metric,unit,obs,Window(start,start+STEP),max_gap_ms=120000)
    return (s,p,'5m',result,{'snapshot':'synthetic-v1','recovery_probe':True},computed)


def child(path, stage, s, p, start, computed):
    c=sqlite3.connect(path); r=Repository(c)
    c.execute('PRAGMA wal_autocheckpoint=0')
    row=correction(r,s,p,start,computed)
    if stage=='uncommitted':
        c.execute('BEGIN IMMEDIATE')
        require(r._put(*row,True),'expected correction')
        require(c.in_transaction,'transaction missing')
    elif stage=='committed':
        require(r.put_batch([row],replace=True)==1,'expected correction')
    else:
        raise ValueError('unknown stage')
    print('READY',flush=True)
    # Parent kills this process after observing the exact transaction boundary.
    signal.pause()


def crash(path, stage, s, p, start, computed):
    proc=subprocess.Popen([sys.executable,'-m','rems.derived_recovery','--child',str(path),stage,str(s),str(p),str(start),str(computed)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    # Child announces readiness then blocks. select bounds the wait on Linux.
    import select
    try:
        require(bool(select.select([proc.stdout],[],[],30)[0]),'child readiness timeout')
        require(proc.stdout.readline().strip()=='READY','child failed before boundary')
        proc.kill(); proc.communicate(timeout=10)
        require(proc.returncode==-signal.SIGKILL,'expected SIGKILL')
    finally:
        if proc.poll() is None:
            proc.kill(); proc.communicate()


def benchmark(source, directory):
    source=Path(source).resolve(); directory=Path(directory).resolve()
    require(source.name=='concurrent.db' and source.is_file(),'requires completed synthetic concurrency database')
    report=json.loads(source.with_name('report.json').read_text())
    require(report['status']=='passed','source benchmark not passed')
    directory.mkdir(parents=True,exist_ok=False); path=directory/'recovery.db'
    src=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True); dst=sqlite3.connect(path)
    try:
        streams=src.execute('SELECT id,origin FROM derived_streams ORDER BY id').fetchall()
        policies=src.execute('SELECT id,policy_json FROM derived_policies').fetchall()
        counts=dict(src.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        require(len(streams)==report['streams'] and all(o=='synthetic' for _,o in streams) and counts==report['actual'] and len(policies)==1 and json.loads(policies[0][1])=={'max_gap_ms':120000},'unexpected synthetic source')
        require(src.execute('SELECT count(*) FROM derived_jobs').fetchone()[0]==0,'unexpected jobs')
        src.backup(dst)
    finally: src.close(); dst.close()
    s=streams[0][0]; p=policies[0][0]; start=START+report['days']*DAY
    def open_db():
        c=sqlite3.connect(path); require(c.execute('PRAGMA journal_mode').fetchone()[0]=='wal','WAL required'); return c,Repository(c)
    def records(r):
        return [list(r.query(s,p,res,start,start+span)) for res,span in [('5m',STEP),('1h',3600000),('1d',DAY)]]
    c,r=open_db(); old=records(r); require(all(len(x)==1 for x in old),'missing baseline windows')
    computed=max(x[0]['computed_ms'] for x in old)+1
    job=r.job(s,p,'5m',start,start+STEP,computed); r.transition(job,'pending','running',computed); c.close()
    c,r=open_db(); require(records(r)==old,'normal reopen mismatch'); c.close()
    crash(path,'uncommitted',s,p,start,computed)
    c,r=open_db(); require(records(r)==old,'uncommitted correction survived'); require(c.execute('SELECT status FROM derived_jobs WHERE id=?',(job,)).fetchone()==('running',),'job not preserved'); c.close()
    crash(path,'committed',s,p,start,computed)
    c,r=open_db(); after=records(r); require(len(after[0])==1 and after[0]!=old[0] and after[1:]==[[],[]],'committed correction or invalidation lost')
    require(after[0][0]['input_provenance']['recovery_probe'] is True,'wrong committed payload')
    # Explicit offline recovery, with exclusive ownership established by the harness.
    r.transition(job,'running','failed',computed+1,'interrupted worker'); r.transition(job,'failed','pending',computed+2); r.transition(job,'pending','running',computed+3)
    require(r.put_batch([correction(r,s,p,start,computed)],replace=True)==0,'retry not idempotent')
    require(r.publish_rollup(s,p,'1h',start,computed+4),'hourly recovery failed'); require(r.publish_rollup(s,p,'1d',start,computed+4),'daily recovery failed')
    r.transition(job,'running','complete',computed+5); final=records(r); c.close()
    c,r=open_db()
    try:
        require(records(r)==final and all(len(x)==1 for x in final),'republication not persistent')
        require(c.execute('SELECT status FROM derived_jobs WHERE id=?',(job,)).fetchone()==('complete',),'job completion not persistent')
        actual=dict(c.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        integrity=c.execute('PRAGMA integrity_check').fetchall()==[('ok',)]; fk=not c.execute('PRAGMA foreign_key_check').fetchall(); checkpoint=list(c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone())
        require(actual==counts and integrity and fk and checkpoint==[0,0,0],'final validation failed')
    finally: c.close()
    result=dict(status='passed',normal_reopen=True,uncommitted_rollback=True,committed_persistence=True,parent_invalidation=True,explicit_job_recovery=True,idempotent_retry=True,parent_republication=True,final_reopen=True,counts=actual,integrity=integrity,foreign_keys=fk,checkpoint=checkpoint)
    with (directory/'report.json').open('x') as f: json.dump(result,f,indent=2)
    return result

if __name__=='__main__':
    if sys.argv[1:2]==['--child']:
        path,stage,s,p,start,computed=sys.argv[2:]; child(path,stage,*map(int,(s,p,start,computed)))
    else:
        parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('source'); parser.add_argument('directory'); args=parser.parse_args(); print(json.dumps(benchmark(args.source,args.directory),indent=2))
