"""Local scientific worker, read-only assessments and conservative cleanup inventory."""
import argparse
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from .scientific_backfill import run, readonly, VERIFIED
from .scientific_engine import writer_lock
from .storage_assessment import assess, active

LOG=logging.getLogger(__name__)

def atomic(path, value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.tmp')
    with temp.open('w') as f:
        json.dump(value,f,indent=2); f.flush(); os.fsync(f.fileno())
    os.replace(temp,path)


def assessment(root, integrity=False):
    root=Path(root); raw=assess(root,'integrity' if integrity else 'detailed')
    dest=root/'data/scientific.db'
    with closing(readonly(dest)) as db:
        db.execute('BEGIN')
        counts=dict(db.execute('SELECT resolution,count(*) FROM derived_windows GROUP BY resolution'))
        jobs=dict(db.execute('SELECT status,count(*) FROM derived_jobs GROUP BY status'))
        receipts=db.execute("SELECT count(*) FROM derived_jobs WHERE status='complete' AND detail LIKE ?",(VERIFIED+'%',)).fetchone()[0]
        result=dict(counts=counts,jobs=jobs,verified_receipts=receipts,database_bytes=dest.stat().st_size,wal_bytes=Path(str(dest)+'-wal').stat().st_size if Path(str(dest)+'-wal').exists() else 0)
        if integrity:
            result['integrity']=db.execute('PRAGMA integrity_check').fetchall()==[('ok',)] and not db.execute('PRAGMA foreign_key_check').fetchall()
    return dict(raw=raw,scientific=result,retention=dict(enabled=False,authorized=False,reason='Raw deletion disabled; receipts are not deletion authorization'))


def cycle(root,source,reconcile):
    root=Path(root)
    actual,repo=active(root)
    if repo!='compact' or actual!=Path(source).resolve(): raise ValueError('active compact source changed')
    gaps={int(k):v for k,v in json.loads((root/'config/scientific-gaps.json').read_text()).items()}
    return run(source,root/'data/scientific.db',origin='rems-compact-v1',gaps=gaps,max_units=20,pause=.1,reconcile=reconcile,fingerprint=True)


def serve(root,source,stop,interval=900,reconcile_interval=3600):
    root=Path(root); state=root/'data/scientific-health.json'
    last_reconcile=0; last_assessment=0; last_success=None
    try:
        with writer_lock(root/'data/scientific-service'):
            while not stop.is_set():
                now=time.time(); reconcile=now-last_reconcile>=reconcile_interval
                try:
                    report=cycle(root,source,reconcile)
                    if report['status']=='passed':
                        last_success=time.time()
                        if reconcile: last_reconcile=now
                    atomic(state,dict(updated=time.time(),last_success=last_success,reconciliation=reconcile,report=report))
                    if report['status']=='passed' and now-last_assessment>=86400:
                        atomic(root/'data/scientific-assessment.json',assessment(root)); last_assessment=now
                except Exception as exc:
                    LOG.exception('Scientific processing failed; collection independent')
                    atomic(state,dict(updated=time.time(),last_success=last_success,report=dict(status='attention',error=type(exc).__name__)))
                stop.wait(interval)
    except Exception:
        LOG.exception('Scientific service stopped; collection independent')


def health(root):
    try:
        r=json.loads((Path(root)/'data/scientific-health.json').read_text())
        r['stale']=time.time()-r['updated']>1800
        return r
    except (OSError,ValueError,KeyError): return dict(stale=True,report=dict(status='unknown'))


def cleanup_inventory(root):
    # No deletion API: explicit operator review of exact benchmark paths only.
    root=Path(root).resolve(); base=root/'data/derived-benchmarks'; items=[]
    if base.is_symlink(): raise ValueError('benchmark directory is symlink')
    for folder,name in [('30d','synthetic.db'),('1y','synthetic.db'),('concurrency-1y','concurrent.db'),('recovery-1y','recovery.db')]:
        directory=base/folder; p=directory/name
        if directory.is_symlink() or p.is_symlink() or not p.is_file(): continue
        if p.stat().st_nlink!=1 or not (directory/'report.json').is_file(): continue
        items.append(dict(path=str(p),bytes=p.stat().st_size,report=str(directory/'report.json'),sidecars=[str(q) for q in (Path(str(p)+'-wal'),Path(str(p)+'-shm')) if q.exists()]))
    return dict(candidates=items,total_bytes=sum(x['bytes'] for x in items),deleted=0,requires_manual_review=True)


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['assessment','integrity','cleanup-inventory','health']); p.add_argument('--root',default='.'); a=p.parse_args()
    result=health(a.root) if a.action=='health' else cleanup_inventory(a.root) if a.action=='cleanup-inventory' else assessment(a.root,a.action=='integrity')
    print(json.dumps(result,indent=2))
    if a.action=='integrity' and not (result['raw']['integrity']['passed'] and result['scientific']['integrity']): raise SystemExit(1)

if __name__=='__main__': main()
