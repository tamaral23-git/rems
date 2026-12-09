"""E1.5.4a offline benchmark. Synthetic replay is not environmental evidence."""
import argparse
import hashlib
import json
import platform
import shutil
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from . import measurement_repository as legacy, compact_repository as compact
from .compact_schema import encode_timestamp, decode_timestamp
from .compact_migration import migrate


def verify_optimized(db):
    indexes = {r[1] for r in db.execute('PRAGMA index_list(observations)')}
    required = {'observations_stream_time', 'observations_stream_id', 'observations_stream_reception'}
    if not required <= indexes or not hasattr(compact, '_latest_receptions'):
        raise RuntimeError('Optimized repository/schema missing; verify overlay installation')
    return {r[0]: r[1] for r in db.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='observations'")}


def timed(fn, repeats):
    times, digest, count = [], None, None
    for _ in range(repeats):
        start = time.perf_counter()
        rows = fn()
        times.append(round((time.perf_counter()-start)*1000, 3))
        payload = repr(rows).encode()
        current = hashlib.sha256(payload).hexdigest()
        if digest is not None and current != digest:
            raise ValueError('unstable query result')
        digest, count = current, len(rows) if isinstance(rows,list) else int(rows is not None)
    return dict(first_ms=times[0], median_ms=statistics.median(times), max_ms=max(times), trials_ms=times, digest=digest, rows=count)


def benchmark(source, workdir, targets, repeats=3):
    source, workdir = Path(source).resolve(), Path(workdir).resolve()
    if not source.is_file() or not workdir.is_dir():
        raise ValueError('source file and work directory must exist')
    if repeats < 1 or any(n < 1 for n in targets):
        raise ValueError('positive targets and repeats required')
    with tempfile.TemporaryDirectory(prefix='rems-bench-',dir=workdir) as tmp:
        old,new=Path(tmp)/'legacy.db',Path(tmp)/'compact.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(old)) as dst:
            src.backup(dst)
        migration=migrate(old,new)
        base=migration['measurements']
        if not base: raise ValueError('empty snapshot')
        targets=sorted(set([base]+[n for n in targets if n>=base]))
        # Conservative estimate includes both copies and transient journal space.
        needed=int((old.stat().st_size+new.stat().st_size)*targets[-1]/base*2.5)
        if shutil.disk_usage(workdir).free < needed:
            raise ValueError(f'insufficient free space: estimated {needed} bytes required')
        with closing(sqlite3.connect(old)) as a, closing(sqlite3.connect(new)) as b:
            index_definitions=verify_optimized(b)
            for db in (a,b):
                db.execute('PRAGMA journal_mode=WAL'); db.execute('PRAGMA synchronous=FULL')
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            lo,hi=a.execute('SELECT MIN(observed_at),MAX(observed_at) FROM samples').fetchone()
            first,last=encode_timestamp(lo),encode_timestamp(hi)
            span=last-first+86400000
            a.create_function('shift_stamp',2,lambda s,offset:decode_timestamp(encode_timestamp(s)+offset),deterministic=True)
            maxid=a.execute('SELECT MAX(id) FROM samples').fetchone()[0]
            streams=a.execute('SELECT device_id,metric,COUNT(*) FROM samples GROUP BY device_id,metric ORDER BY COUNT(*) DESC,device_id,metric').fetchall()
            selected=[(d,m) for d,m,_ in streams[:2]]
            for metric in ('temperature_c','relative_humidity_pct','energy_wh_counter','power_w'):
                match=next(((d,m) for d,m,_ in streams if m==metric),None)
                if match and match not in selected: selected.append(match)
            results=[]; count=base; cycle=1; pos=0; last_id=maxid
            for target in targets:
                growth_start=time.perf_counter()
                while count<target:
                    limit=min(50000,base-pos,target-count)
                    ids=a.execute('SELECT id FROM samples WHERE id>? AND id<=? ORDER BY id LIMIT ?',(last_id if pos else 0,maxid,limit)).fetchall()
                    # Original IDs may have gaps; use actual range and append in insertion order.
                    low=last_id if pos else 0; high=ids[-1][0]; offset=cycle*span
                    with a:
                        a.execute('''INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality)
                        SELECT device_id,room,metric,value,unit,shift_stamp(observed_at,?),shift_stamp(received_at,?),source,quality FROM samples WHERE id>? AND id<=? ORDER BY id''',(offset,offset,low,high))
                    with b:
                        b.execute('''INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id)
                        SELECT stream_id,observed_at_ms+?,received_at_ms+?,value,quality_id FROM observations WHERE observation_id>? AND observation_id<=? ORDER BY observation_id''',(offset,offset,low,high))
                    count+=len(ids); pos+=len(ids); last_id=high
                    if pos==base: cycle+=1; pos=0
                growth_seconds=time.perf_counter()-growth_start
                end=a.execute('SELECT MAX(observed_at) FROM samples').fetchone()[0]
                endms=encode_timestamp(end)
                calls=[('latest_by_stream',()),('latest_reception_by_device',())]
                for d,m in selected:
                    calls.append(('latest_environment_observation',(d,m)))
                    for hours in (1,24,168):
                        cutoff=decode_timestamp(endms-hours*3600000)
                        calls.extend([('history',(d,m,cutoff)),('environment_history',(d,m,cutoff,end))])
                    if m=='energy_wh_counter': calls.append(('energy_counter_history',(d,decode_timestamp(endms-31*86400000),end)))
                stage={'measurements':count,'synthetic_rows':count-base,'growth_seconds_both':growth_seconds,'end':end,'storage':{},'queries':[],'insert':{}}
                for label,db,repo,table,path in [('legacy',a,legacy,'samples',old),('compact',b,compact,'observations',new)]:
                    if db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]!=count: raise ValueError('count mismatch')
                    db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                    stage['storage'][label]={'file_bytes':path.stat().st_size,'page_size':db.execute('PRAGMA page_size').fetchone()[0],'pages':db.execute('PRAGMA page_count').fetchone()[0],'free_pages':db.execute('PRAGMA freelist_count').fetchone()[0]}
                    try:
                        stage['storage'][label]['index_bytes']=db.execute("SELECT COALESCE(SUM(pgsize),0) FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE type='index')").fetchone()[0]
                    except sqlite3.OperationalError: pass
                    rows=a.execute('SELECT device_id,room,metric,value,unit,observed_at,received_at,source,quality FROM samples ORDER BY id LIMIT 1000').fetchall()
                    start=time.perf_counter()
                    try:
                        db.execute('BEGIN'); repo.insert_many(db,rows)
                        elapsed=time.perf_counter()-start
                    finally: db.rollback()
                    stage['insert'][label]={'rows':len(rows),'seconds_excluding_commit':elapsed,'rows_per_second':len(rows)/max(elapsed,1e-9)}
                for name,args in calls:
                    x=timed(lambda:getattr(legacy,name)(a,*args),repeats)
                    y=timed(lambda:getattr(compact,name)(b,*args),repeats)
                    stage['queries'].append(dict(query=name,args=args,legacy=x,compact=y,equal=x['digest']==y['digest']))
                results.append(stage)
                print(f'Completed {count:,} rows',file=__import__('sys').stderr,flush=True)
                if not all(q['equal'] for q in stage['queries']): break
        return dict(index_definitions=index_definitions, source_fingerprints={str(p.name):hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(compact.__file__),Path(compact.__file__).with_name('compact_schema.py'),Path(__file__))}, repository_path=str(compact.__file__), status='passed' if all(q['equal'] for s in results for q in s['queries']) else 'failed',baseline_rows=base,requested_targets=targets,platform=platform.platform(),sqlite=sqlite3.sqlite_version,repeats=repeats,stages=results,limitations=['Synthetic repeated snapshot with shifted timestamps; counter resets at replay boundaries','Repository reads only; first trial is not a cold OS cache','Insert timings exclude commit; no concurrent load','Operational tables are not grown'])


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('source'); p.add_argument('--workdir',default='.'); p.add_argument('--targets',type=int,nargs='+',default=[8030000,24090000]); p.add_argument('--repeats',type=int,default=3); args=p.parse_args()
    result=benchmark(args.source,args.workdir,args.targets,args.repeats)
    print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')

if __name__=='__main__': main()
