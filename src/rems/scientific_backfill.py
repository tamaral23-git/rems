"""Bounded, explicit historical processing and periodic reconciliation.

No collector changes, raw writes, retention, or automatic service installation.
"""
import argparse
import json
import math
import sqlite3
import time
import resource
from contextlib import closing
from pathlib import Path
from .scientific_engine import DAY, MARKER, extract, process_day, writer_lock
from .production_repository import validate
from .metric_registry import resolve
from .metric_aggregation import aggregate, VERSION, REGISTRY_VERSION, WINDOW_VERSION
from .processing_windows import Observation, Window
from .derived_repository import Repository, encode


def day_start(ms):
    return ((ms + 36000000)//DAY)*DAY-36000000


def readonly(path):
    return sqlite3.connect(Path(path).resolve(strict=True).as_uri()+'?mode=ro', uri=True)


def inventory(source):
    with closing(readonly(source)) as db:
        db.execute('BEGIN')
        validate(db,'compact')
        result=[]
        for sid,device,room,metric,unit,kind,lo,hi in db.execute('SELECT * FROM measurement_streams ORDER BY stream_id'):
            n,first,last=db.execute('SELECT COUNT(*),MIN(observed_at_ms),MAX(observed_at_ms) FROM observations WHERE stream_id=?',(sid,)).fetchone()
            try:
                resolve(metric,unit); supported=True
            except ValueError:
                supported=False
            result.append(dict(stream=sid,device=device,room=room,metric=metric,unit=unit,source=kind,valid_from_ms=lo,valid_to_ms=hi,count=n,first_ms=first,last_ms=last,supported=supported))
        return result


def equivalent(a,b):
    if isinstance(a,dict) and isinstance(b,dict):
        return a.keys()==b.keys() and all(equivalent(a[k],b[k]) for k in a)
    if isinstance(a,list) and isinstance(b,list):
        return len(a)==len(b) and all(equivalent(x,y) for x,y in zip(a,b))
    if type(a) is int and type(b) is int: return a==b
    if type(a) in (int,float) and type(b) in (int,float):
        return math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-8)
    return a==b


def verify(source,destination,stream,start,gap,result,row_limit):
    with closing(readonly(source)) as raw:
        meta,rows,digest=extract(raw,stream,start,row_limit)
    if digest!=result['snapshot']:
        return 'source_changed'
    obs=[Observation(*r[1:]) for r in rows]
    with closing(readonly(destination)) as db:
        db.execute('BEGIN')
        # Read-only query: repository initialization would take a write lock.
        for resolution,size,count in [('5m',300000,288),('1h',3600000,24),('1d',DAY,1)]:
            stored=db.execute('SELECT start_ms,end_ms,sample_count,adjacency_ms,covered_ms,statistics_json,quality_json,input_provenance_json FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms>=? AND start_ms<? ORDER BY start_ms',(result['stream_id'],result['policy_id'],resolution,start,start+DAY)).fetchall()
            if len(stored)!=count: raise ValueError('incomplete publication')
            # Direct reference for all hourly and daily windows; base rows checked for identity/provenance.
            for i,(a,b,n,adj,cov,stats,quality,prov) in enumerate(stored):
                if a!=start+i*size or b!=a+size or json.loads(prov).get('snapshot')!=digest:
                    raise ValueError('publication boundary or provenance mismatch')
                if resolution=='5m': continue
                direct=aggregate(meta[2],meta[3],obs,Window(a,b),max_gap_ms=gap,valid_from_ms=meta[-2],valid_to_ms=meta[-1])
                if (n,adj,cov)!=(direct['statistics']['count'],direct['adjacency_ms'],direct['covered_ms']) or not equivalent(json.loads(stats),direct['statistics']) or json.loads(quality)!=direct['quality_counts']:
                    raise ValueError(f'scientific mismatch {resolution} {a}')
    return 'passed'


def mark_unverified(destination, job):
    with writer_lock(destination), closing(sqlite3.connect(destination)) as db:
        r=Repository(db)
        now=max(time.time_ns()//1000000,db.execute('SELECT updated_ms FROM derived_jobs WHERE id=?',(job,)).fetchone()[0])
        r.transition(job,'complete','stale',now,'verification incomplete')


VERIFIED = 'verified-v1:'

def receipt(destination,result):
    # A crash before this commit leaves an unverified complete job, never a skip receipt.
    with writer_lock(destination), closing(sqlite3.connect(destination)) as db, db:
        cur=db.execute("""UPDATE derived_jobs SET detail=?,updated_ms=MAX(updated_ms+1,?) WHERE id=? AND status='complete' AND EXISTS (SELECT 1 FROM derived_windows w WHERE w.stream_id=derived_jobs.stream_id AND w.policy_id=derived_jobs.policy_id AND w.resolution='1d' AND w.start_ms=derived_jobs.start_ms AND json_extract(w.input_provenance_json,'$.snapshot')=?)""",(VERIFIED+result['snapshot'],time.time_ns()//1000000,result['job_id'],result['snapshot']))
        if cur.rowcount!=1: raise ValueError('verification receipt conflict')


def unchanged(source,destination,origin,stream,start,gap,row_limit):
    with closing(readonly(source)) as raw:
        meta,rows,digest=extract(raw,stream,start,row_limit)
    with writer_lock(destination), closing(sqlite3.connect(destination)) as db, db:
        row=db.execute("""SELECT j.id,j.stream_id,j.policy_id FROM derived_jobs j JOIN derived_streams s ON s.id=j.stream_id JOIN derived_policies p ON p.id=j.policy_id WHERE s.origin=? AND s.identity=? AND s.metric=? AND s.unit=? AND p.policy_json=? AND p.registry_version=? AND p.window_version=? AND p.aggregation_version=? AND j.resolution='1d' AND j.start_ms=? AND j.end_ms=? AND j.status='complete' AND j.detail=?""",(origin,str(stream),meta[2],meta[3],encode(dict(max_gap_ms=gap,engine=MARKER)),REGISTRY_VERSION,WINDOW_VERSION,VERSION,start,start+DAY,VERIFIED+digest)).fetchone()
        if row is None: return None
        job,sid,pid=row
        counts=dict(db.execute("SELECT resolution,COUNT(*) FROM derived_windows WHERE stream_id=? AND policy_id=? AND start_ms>=? AND start_ms<? AND json_extract(input_provenance_json,'$.snapshot')=? GROUP BY resolution",(sid,pid,start,start+DAY,digest)))
        if counts!={'5m':288,'1h':24,'1d':1}: return None
        db.execute('UPDATE derived_jobs SET updated_ms=MAX(updated_ms+1,?) WHERE id=?',(time.time_ns()//1000000,job))
        return dict(status='passed',snapshot=digest,raw_rows=len(rows),changed=0,recovered_jobs=0,stream_id=sid,policy_id=pid,job_id=job,fingerprint_skip=True)


def run(source,destination,*,origin,gaps,max_units=10,row_limit=100000,now_ms=None,pause=0.1,max_days=3660,reconcile=True,fingerprint=False):
    source=Path(source).resolve(strict=True); destination=Path(destination).resolve()
    if source==destination or (destination.exists() and source.samefile(destination)):
        raise ValueError('raw and derived stores must differ')
    if not origin.strip() or not 1<=max_units<=1000 or not 1<=max_days<=3660 or not 0<=pause<=60 or not 1<=row_limit<=1000000:
        raise ValueError('invalid resource policy')
    if any(type(k) is not int or type(v) is not int or v<=0 for k,v in gaps.items()): raise ValueError('invalid gap policy')
    cutoff=day_start(time.time_ns()//1000000 if now_ms is None else now_ms)
    streams=inventory(source)
    required={s['stream'] for s in streams if s['supported'] and s['count']}
    if required-set(gaps): raise ValueError(f'missing explicit gap policy for streams {sorted(required-set(gaps))}')
    started=time.monotonic(); candidates=[]; skipped=[]
    # Separate coordinator lock prevents concurrent planners; engine lock remains per publication.
    with writer_lock(str(destination)+'.coordinator'):
        with writer_lock(destination), closing(sqlite3.connect(destination)) as db:
            r=Repository(db)
            for s in streams:
                sid=s['stream']
                if sid not in required:
                    skipped.append(sid); continue
                first=day_start(s['first_ms']); last=min(day_start(s['last_ms']),cutoff-DAY)
                if first<0 or (last-first)//DAY+1>max_days: raise ValueError('history span exceeds policy')
                policy=encode(dict(max_gap_ms=gaps[sid],engine=MARKER))
                jobs=dict((a,(status,updated)) for a,status,updated in db.execute('''SELECT j.start_ms,j.status,j.updated_ms FROM derived_jobs j JOIN derived_streams s ON s.id=j.stream_id JOIN derived_policies p ON p.id=j.policy_id WHERE s.origin=? AND s.identity=? AND s.metric=? AND s.unit=? AND p.policy_json=? AND p.registry_version=? AND p.window_version=? AND p.aggregation_version=? AND j.resolution='1d' AND j.end_ms=j.start_ms+?''',(origin,str(sid),s['metric'],s['unit'],policy,REGISTRY_VERSION,WINDOW_VERSION,VERSION,DAY)))
                for a in range(first,last+1,DAY):
                    status,updated=jobs.get(a,('missing',0))
                    # Missing/unfinished first, then oldest completed job for fair full-history reconciliation.
                    candidates.append((status=='complete',updated,a,sid,status))
        candidates.sort(); results=[]
        for _,_,a,sid,status in [x for x in candidates if reconcile or not x[0]][:max_units]:
            result=None
            try:
                if fingerprint and status=='complete':
                    result=unchanged(source,destination,origin,sid,a,gaps[sid],row_limit)
                    if result is not None:
                        results.append(dict(stream=sid,start_ms=a,previous=status,verification='passed',**result))
                        if pause: time.sleep(pause)
                        continue
                result=process_day(source,destination,origin=origin,stream=sid,start=a,max_gap_ms=gaps[sid],row_limit=row_limit)
                verification=verify(source,destination,sid,a,gaps[sid],result,row_limit)
                if verification=='passed':
                    receipt(destination,result)
                else:
                    mark_unverified(destination,result['job_id'])
                results.append(dict(stream=sid,start_ms=a,previous=status,verification=verification,**result))
                if verification!='passed': break
            except Exception as exc:
                if result is not None:
                    mark_unverified(destination,result['job_id'])
                results.append(dict(stream=sid,start_ms=a,previous=status,status='failed',error=str(exc)))
                break
            if pause: time.sleep(pause)
    return dict(status='passed' if all(x['status']=='passed' and x.get('verification')=='passed' for x in results) else 'attention',cutoff_ms=cutoff,planned=len(candidates),missing_or_unfinished=sum(not x[0] for x in candidates),remaining_backlog=sum(not x[0] for x in candidates)-sum(x['previous']!='complete' and x.get('verification')=='passed' for x in results),attempted=len(results),skipped_streams=skipped,elapsed_seconds=time.monotonic()-started,peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,results=results)


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    inv=sub.add_parser('inventory'); inv.add_argument('source')
    work=sub.add_parser('run'); work.add_argument('source'); work.add_argument('destination'); work.add_argument('--origin',required=True); work.add_argument('--gaps',required=True,help='JSON object mapping stream IDs to gap milliseconds'); work.add_argument('--max-units',type=int,default=10); work.add_argument('--pause',type=float,default=.1); work.add_argument('--row-limit',type=int,default=100000); work.add_argument('--watch-seconds',type=float,default=0)
    args=p.parse_args()
    if args.command=='inventory': print(json.dumps(inventory(args.source),indent=2)); return
    if args.watch_seconds<0: p.error('watch interval must be nonnegative')
    gaps={int(k):v for k,v in json.loads(Path(args.gaps).read_text()).items()}
    while True:
        report=run(args.source,args.destination,origin=args.origin,gaps=gaps,max_units=args.max_units,pause=args.pause,row_limit=args.row_limit)
        print(json.dumps(report),flush=True)
        if report['status']!='passed': raise SystemExit(1)
        if not args.watch_seconds: return
        time.sleep(args.watch_seconds)

if __name__=='__main__': main()
