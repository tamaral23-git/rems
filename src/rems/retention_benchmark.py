"""Offline rolling retention experiment; source opened read-only, all writes disposable."""
import argparse
import hashlib
import json
import sqlite3
import tempfile
import time
import sys
import shutil
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from .compact_schema import DDL
from .storage_benchmark import verify_optimized
from . import compact_repository as repo


def snapshot(db):
    return dict(rows=db.execute('SELECT count(*) FROM observations').fetchone()[0],
                pages=db.execute('PRAGMA page_count').fetchone()[0],
                free_pages=db.execute('PRAGMA freelist_count').fetchone()[0],
                page_size=db.execute('PRAGMA page_size').fetchone()[0])


def operational_digest(db):
    h=hashlib.sha256()
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='observations' ORDER BY name"):
        quoted='"'+name.replace('"','""')+'"'
        h.update(name.encode())
        for row in db.execute('SELECT * FROM '+quoted+' ORDER BY rowid'):
            h.update(repr(row).encode())
    return h.hexdigest()


def benchmark(source, workdir, target=24090000, cycles=3, expire_days=30, batch=10000, vacuum=True):
    if min(target,cycles,expire_days,batch)<1: raise ValueError('positive arguments required')
    source=Path(source).resolve()
    with tempfile.TemporaryDirectory(prefix='rems-retention-',dir=workdir) as tmp:
        path=Path(tmp)/'candidate.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(path)) as db:
            if not src.execute("SELECT 1 FROM sqlite_master WHERE name='compact_schema_version'").fetchone(): raise ValueError('compact candidate required')
            src.backup(db)
            with db:
                for sql in DDL:
                    if sql.startswith('CREATE INDEX'): db.execute(sql)
            verify_optimized(db)
            db.execute('PRAGMA journal_mode=WAL'); db.execute('PRAGMA synchronous=FULL'); db.execute('PRAGMA foreign_keys=ON')
            base,lo,hi,maxid=db.execute('SELECT count(*),min(observed_at_ms),max(observed_at_ms),max(observation_id) FROM observations').fetchone()
            if not base or target<base: raise ValueError('target must be at least source count')
            if shutil.disk_usage(tmp).free < path.stat().st_size*target/base*3: raise ValueError('insufficient disk space')
            count=base; shift=hi-lo+86400000; i=1
            while count<target:
                with db:
                    cur=db.execute('INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id) SELECT stream_id,observed_at_ms+?,received_at_ms+?,value,quality_id FROM observations WHERE observation_id<=? ORDER BY observation_id LIMIT ?', (i*shift,i*shift,maxid,min(base,target-count)))
                count+=cur.rowcount; i+=1
                print(f'Prepared {count:,} rows',file=sys.stderr,flush=True)
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            baseline=snapshot(db); digest=operational_digest(db); results=[]
            for cycle in range(cycles):
                lo,hi=db.execute('SELECT min(observed_at_ms),max(observed_at_ms) FROM observations').fetchone()
                cutoff=min(lo+expire_days*86400000,hi)
                # Per-stream indexed timestamp ranges; no permanent extra index.
                streams=[r[0] for r in db.execute('SELECT stream_id FROM measurement_streams')]
                expected=sum(db.execute('SELECT count(*) FROM observations WHERE stream_id=? AND observed_at_ms<?',(s,cutoff)).fetchone()[0] for s in streams)
                if not expected: raise ValueError('no expiring rows; choose a longer period or denser fixture')
                # Stage exact expired rows outside the main database for replay.
                stage=Path(tmp)/'expired.db'; db.execute('ATTACH DATABASE ? AS replay',(str(stage),))
                with db:
                    db.execute('CREATE TABLE replay.rows AS SELECT * FROM observations WHERE observed_at_ms<?',(cutoff,))
                stop=Event(); started=Event()
                def reader():
                    timings=[]
                    with closing(sqlite3.connect(path,timeout=5)) as r:
                        while True:
                            t=time.perf_counter(); repo.latest_by_stream(r); repo.latest_reception_by_device(r)
                            timings.append((time.perf_counter()-t)*1000); started.set()
                            if stop.wait(.05): break
                    return timings
                deleted=0; inserted=0; write_ms=[]; delete_ms=[]; wal=0
                def sample_wal():
                    p=Path(str(path)+'-wal'); return p.stat().st_size if p.exists() else 0
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future=pool.submit(reader); started.wait(10)
                    try:
                        for s in streams:
                            while True:
                                t=time.perf_counter()
                                with db:
                                    n=db.execute('DELETE FROM observations WHERE observation_id IN (SELECT observation_id FROM observations WHERE stream_id=? AND observed_at_ms<? LIMIT ?)',(s,cutoff,batch)).rowcount
                                if not n: break
                                deleted+=n; delete_ms.append((time.perf_counter()-t)*1000); wal=max(wal,sample_wal())
                        after_delete=snapshot(db)
                        offset=hi-lo+1
                        last=0
                        while True:
                            rows=db.execute('SELECT rowid,stream_id,observed_at_ms,received_at_ms,value,quality_id FROM replay.rows WHERE rowid>? ORDER BY rowid LIMIT ?',(last,batch)).fetchall()
                            if not rows: break
                            t=time.perf_counter()
                            with db:
                                db.executemany('INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id) VALUES (?,?,?,?,?)',[(s,o+offset,r+offset,v,q) for _,s,o,r,v,q in rows])
                            inserted+=len(rows); last=rows[-1][0]; write_ms.append((time.perf_counter()-t)*1000); wal=max(wal,sample_wal())
                    finally: stop.set()
                    reads=future.result()
                db.execute('DETACH DATABASE replay'); stage.unlink()
                checkpoint=db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                after=snapshot(db)
                remaining=db.execute('SELECT count(*) FROM observations WHERE observed_at_ms<?',(cutoff,)).fetchone()[0]
                ok=deleted==inserted==expected and remaining==0 and after['rows']==target and checkpoint[0]==0 and bool(reads)
                results.append(dict(cycle=cycle+1,cutoff_ms=cutoff,expected_expired=expected,deleted=deleted,inserted=inserted,remaining_expired=remaining,after_delete=after_delete,after_replacement=after,checkpoint=checkpoint,reader_operations=len(reads),reader_max_ms=max(reads,default=None),delete_max_ms=max(delete_ms,default=None),write_max_ms=max(write_ms,default=None),sampled_wal_bytes=wal,passed=ok))
                print(f'Cycle {cycle+1}: deleted {deleted:,}, replaced {inserted:,}',file=sys.stderr,flush=True)
            integrity=db.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            fk=db.execute('PRAGMA foreign_key_check').fetchone() is None
            preserved=operational_digest(db)==digest
            before_vacuum=snapshot(db); comparison=None
            if vacuum:
                t=time.perf_counter(); db.execute('VACUUM'); db.execute('PRAGMA wal_checkpoint(TRUNCATE)'); comparison=dict(seconds=time.perf_counter()-t,after=snapshot(db))
                integrity=integrity and db.execute('PRAGMA quick_check').fetchall()==[('ok',)]
                preserved=preserved and operational_digest(db)==digest
            passed=integrity and fk and preserved and all(r['passed'] for r in results)
            return dict(status='passed' if passed else 'failed',baseline=baseline,cycles=results,before_vacuum=before_vacuum,vacuum=comparison,quick_check=integrity,foreign_keys=fk,operational_tables_preserved=preserved,limitations=['Synthetic timestamp replay; duration depends on source coverage','Replacement writer runs after deletion, not a separate simultaneous collector','Concurrent status reader only; no full application soak','Physical growth and latency require review; sampled WAL only'])


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('source'); p.add_argument('--workdir',default='.'); p.add_argument('--target',type=int,default=24090000); p.add_argument('--cycles',type=int,default=3); p.add_argument('--expire-days',type=int,default=30); p.add_argument('--batch',type=int,default=10000); p.add_argument('--no-vacuum',action='store_true'); a=p.parse_args()
    result=benchmark(a.source,a.workdir,a.target,a.cycles,a.expire_days,a.batch,not a.no_vacuum); print(json.dumps(result,indent=2)); raise SystemExit(result['status']!='passed')

if __name__=='__main__': main()
