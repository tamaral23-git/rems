"""Explicit single-writer, day/stream scientific processing. No live scheduler."""
import bisect
import fcntl
import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from .derived_repository import Repository, encode
from .production_repository import validate
from .processing_windows import Observation, Window
from .metric_aggregation import aggregate
from .summary_rollups import rollup

DAY = 86400000
STEP = 300000
MARKER = 'scientific-engine-v1'

@contextmanager
def writer_lock(path):
    with open(str(path)+'.engine.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def extract(raw, stream, start, limit):
    """One consistent read transaction; include all rows at boundary timestamps."""
    end = start + DAY
    raw.execute('BEGIN')
    try:
        validate(raw, 'compact')
        meta = raw.execute('SELECT device_id,room,metric,unit,source,valid_from_ms,valid_to_ms FROM measurement_streams WHERE stream_id=?', (stream,)).fetchone()
        if meta is None:
            raise ValueError('unknown raw stream')
        lo, hi = meta[-2:]
        bounds = (lo if lo is not None else -2**63, hi if hi is not None else 2**63-1)
        before = raw.execute('SELECT MAX(observed_at_ms) FROM observations WHERE stream_id=? AND observed_at_ms<? AND observed_at_ms>=? AND observed_at_ms<?', (stream,start,*bounds)).fetchone()[0]
        after = raw.execute('SELECT MIN(observed_at_ms) FROM observations WHERE stream_id=? AND observed_at_ms>=? AND observed_at_ms>=? AND observed_at_ms<?', (stream,end,*bounds)).fetchone()[0]
        rows = raw.execute('''SELECT observation_id,observed_at_ms,received_at_ms,value,label FROM observations LEFT JOIN observation_quality USING(quality_id) WHERE stream_id=? AND observed_at_ms BETWEEN ? AND ? ORDER BY observed_at_ms,observation_id LIMIT ?''', (stream,before if before is not None else start,after if after is not None else end-1,limit+1)).fetchall()
        if any(r[-1] is None for r in rows):
            raise ValueError("missing observation quality")
        if len(rows)>limit:
            raise ValueError('raw row budget exceeded; no truncated publication')
        digest = hashlib.sha256(encode(dict(stream=stream,metadata=list(meta),start=start,rows=rows)).encode()).hexdigest()
        return meta, rows, digest
    finally:
        raw.rollback()


def calculate(meta, rows, start, gap):
    metric,unit=meta[2:4]; lo,hi=meta[-2:]
    obs=[Observation(*r[1:]) for r in rows]
    times=[r.observed_ms for r in obs]
    valid_times=sorted({t for t in times if (lo is None or t>=lo) and (hi is None or t<hi)})
    base=[]
    for a in range(start,start+DAY,STEP):
        b=a+STEP
        i=bisect.bisect_left(valid_times,a); j=bisect.bisect_left(valid_times,b)
        left=valid_times[i-1] if i else a
        right=valid_times[j] if j<len(valid_times) else b-1
        subset=obs[bisect.bisect_left(times,min(a,left)):bisect.bisect_right(times,max(b-1,right))]
        base.append(aggregate(metric,unit,subset,Window(a,b),max_gap_ms=gap,valid_from_ms=lo,valid_to_ms=hi))
    hours=[rollup(base[i:i+12],'1h') for i in range(0,288,12)]
    return base,hours,rollup(hours,'1d')


def process_day(source, destination, *, origin, stream, start, max_gap_ms, row_limit=100000):
    """One stream/day atomic publication; rerun explicitly to detect late data.

    All engine writers must use this entry point and its advisory lock.
    Origin is an operator-assigned stable raw database identity.
    """
    if type(start) is not int or start<0 or (start+36000000)%DAY or type(row_limit) is not int or not 1<=row_limit<=1000000 or type(max_gap_ms) is not int or max_gap_ms<=0 or not isinstance(origin,str) or not origin.strip():
        raise ValueError('invalid day, origin or resource policy')
    source=Path(source).resolve(strict=True); destination=Path(destination).resolve()
    if source==destination or (destination.exists() and source.samefile(destination)):
        raise ValueError('raw and derived stores must differ')
    with writer_lock(destination), closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as raw, closing(sqlite3.connect(destination)) as db:
        meta,rows,digest=extract(raw,stream,start,row_limit)
        r=Repository(db)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        # Stable identity excludes mutable validity bounds; those are in snapshot provenance.
        sid=r.register_stream(origin,str(stream),meta[2],meta[3],dict(device=meta[0],room=meta[1],source=meta[4]))
        pid=r.register_policy(dict(max_gap_ms=max_gap_ms,engine=MARKER))
        now=max(time.time_ns()//1000000,db.execute('SELECT COALESCE(MAX(updated_ms),0)+1 FROM derived_jobs').fetchone()[0],db.execute('SELECT COALESCE(MAX(computed_ms),0)+1 FROM derived_windows').fetchone()[0])
        # Exclusive engine ownership permits recovery of its abandoned running jobs.
        recovered=r._write(lambda: db.execute("UPDATE derived_jobs SET status='pending',updated_ms=?,detail=? WHERE status='running' AND detail=?",(now,MARKER,MARKER)).rowcount)
        job=r.job(sid,pid,'1d',start,start+DAY,now)
        status=db.execute('SELECT status FROM derived_jobs WHERE id=?',(job,)).fetchone()[0]
        if status=='complete': r.transition(job,'complete','stale',now,MARKER); status='stale'
        if status in ('stale','failed'): r.transition(job,status,'pending',now,MARKER)
        r.transition(job,'pending','running',now,MARKER)
        try:
            base,hours,daily=calculate(meta,rows,start,max_gap_ms)
            def publish():
                changed=0
                prov=dict(snapshot=digest,engine=MARKER,raw_rows=len(rows))
                for resolution,results in [('5m',base),('1h',hours),('1d',[daily])]:
                    for result in results:
                        p=dict(prov)
                        if resolution!='5m':
                            child='5m' if resolution=='1h' else '1h'
                            records=list(r.query(sid,pid,child,result['start_ms'],result['end_ms']))
                            p.update(child_resolution=child,child_fingerprints=[hashlib.sha256(encode(x).encode()).hexdigest() for x in records])
                        changed+=r._put(sid,pid,resolution,result,p,now,True)
                # Child writes may mark this daily job stale within this transaction.
                cur=db.execute("UPDATE derived_jobs SET status='complete',updated_ms=?,detail=? WHERE id=? AND status IN ('running','stale')",(now,MARKER,job))
                if cur.rowcount!=1: raise ValueError('job publication conflict')
                return changed
            changed=r._write(publish)
        except BaseException:
            r.transition(job,'running','failed',now,MARKER)
            raise
        return dict(status='passed',snapshot=digest,raw_rows=len(rows),changed=changed,recovered_jobs=recovered,stream_id=sid,policy_id=pid,job_id=job)
