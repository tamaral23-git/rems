"""Offline compact workload on a disposable SQLite backup; never write to source."""
import argparse
import json
import sqlite3
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from . import compact_repository as repo
from .compact_schema import decode_timestamp
from .storage_benchmark import verify_optimized


def benchmark(source, workdir, target=8030000, rounds=30, batch=20):
    if min(target, rounds, batch) < 1:
        raise ValueError('positive target, rounds and batch required')
    source = Path(source).resolve()
    with tempfile.TemporaryDirectory(prefix='rems-concurrent-', dir=workdir) as tmp:
        path = Path(tmp)/'candidate.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as src, closing(sqlite3.connect(path)) as db:
            src.backup(db)
            # Upgrade indexes on the disposable copy only; older candidates lack them.
            from .compact_schema import DDL
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone():
                raise ValueError('compact candidate required')
            with db:
                for sql in DDL:
                    if sql.startswith('CREATE INDEX'):
                        db.execute(sql)
            verify_optimized(db)
            db.execute('PRAGMA journal_mode=WAL')
            base, lo, hi = db.execute('SELECT count(*),min(observed_at_ms),max(observed_at_ms) FROM observations').fetchone()
            if not base:
                raise ValueError('empty candidate')
            if shutil.disk_usage(tmp).free < path.stat().st_size * max(1, target/base) * 2:
                raise ValueError('insufficient free disk space for benchmark')
            maxid = db.execute('SELECT max(observation_id) FROM observations').fetchone()[0]
            count, cycle = base, 1
            while count < target:
                with db:
                    cur = db.execute('''INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id)
                    SELECT stream_id,observed_at_ms+?,received_at_ms+?,value,quality_id FROM observations
                    WHERE observation_id<=? ORDER BY observation_id LIMIT ?''', (cycle*(hi-lo+86400000),)*2+(maxid,min(base,target-count)))
                count += cur.rowcount
                cycle += 1
                print(f'Prepared {count:,} rows', flush=True, file=__import__('sys').stderr)
            end = db.execute('SELECT max(observed_at_ms) FROM observations').fetchone()[0]
            rows = db.execute('''SELECT device_id,room,metric,value,unit,source,label FROM observations JOIN measurement_streams USING(stream_id) JOIN observation_quality USING(quality_id) ORDER BY observation_id LIMIT ?''',(batch,)).fetchall()
            device, _, metric, *_ = rows[0]
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        from threading import Barrier
        barrier = Barrier(3, timeout=30)
        def worker(kind):
            timings, errors, wal = [], [], 0
            with closing(sqlite3.connect(path, timeout=5)) as db:
                db.execute('PRAGMA synchronous=FULL')
                db.execute('PRAGMA foreign_keys=ON')
                barrier.wait()
                for i in range(rounds):
                    start = time.perf_counter()
                    try:
                        if kind == 'writer':
                            stamp = decode_timestamp(end+(i+1)*1000)
                            with db:
                                repo.insert_many(db, [(d,r,m,v,u,stamp,stamp,s,q) for d,r,m,v,u,s,q in rows])
                        elif kind == 'status':
                            repo.latest_by_stream(db); repo.latest_reception_by_device(db)
                        else:
                            repo.environment_history(db,device,metric,decode_timestamp(end-86400000),decode_timestamp(end+rounds*1000))
                    except Exception as exc:
                        errors.append(str(exc)); db.rollback()
                    else:
                        timings.append((time.perf_counter()-start)*1000)
                    walpath = Path(str(path)+'-wal')
                    try: wal=max(wal,walpath.stat().st_size)
                    except FileNotFoundError: pass
                    time.sleep(.05)
            ordered=sorted(timings)
            return dict(kind=kind,successes=len(timings),errors=errors,p95_ms=ordered[max(0,(__import__('math').ceil(.95*len(ordered)))-1)] if ordered else None,max_ms=max(timings,default=None),sampled_wal_bytes=wal)
        with ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(worker, ('writer','status','history')))
        with closing(sqlite3.connect(path)) as db:
            final=db.execute('SELECT count(*) FROM observations').fetchone()[0]
            integrity=db.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            foreign_keys=db.execute('PRAGMA foreign_key_check').fetchone() is None
            checkpoint=db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        expected=count+rounds*len(rows)
        passed=all(not r['errors'] and r['successes']==rounds for r in results) and final==expected and integrity and foreign_keys and checkpoint[0]==0
        return dict(status='passed' if passed else 'failed',initial_rows=count,final_rows=final,expected_rows=expected,rounds=rounds,batch=len(rows),workers=results,quick_check=integrity,foreign_keys=foreign_keys,checkpoint=checkpoint,limitations=['Accelerated synthetic workload; one writer and two readers','Sampled WAL peak, not continuous maximum','Repository operations only; not full dashboard or collector execution','Latency acceptance requires review'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source'); p.add_argument('--workdir',default='.')
    p.add_argument('--target',type=int,default=8030000); p.add_argument('--rounds',type=int,default=30); p.add_argument('--batch',type=int,default=20)
    a=p.parse_args(); result=benchmark(a.source,a.workdir,a.target,a.rounds,a.batch)
    print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')

if __name__=='__main__': main()
