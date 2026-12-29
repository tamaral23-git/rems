"""Local cached E4.2a analysis. Dashboard requests never scan raw observations.

One bounded window per worker turn; atomic sidecar publication and pagination.
Larger windows refresh less often. No command authority or new dependencies.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import time
import uuid

from .frigidaire_analysis import analyze, policy, VERSION, MAX_RUNS, millis
from .scientific_engine import writer_lock

LOG=logging.getLogger(__name__)
PRESETS={24:900, 168:10800, 672:43200}
MAX_PAGE=200


def enabled(config):
    return config.get('frigidaire_analysis', {}).get('enabled', True) is True


def cache_path(db_path):
    return Path(str(Path(db_path).resolve())+'.frigidaire-analysis.sqlite3')


def source_key(db_path,config):
    p=Path(db_path).resolve(strict=True); st=p.stat()
    # A cutover or replaced file/config must not serve obsolete results.
    info={'path':str(p),'dev':st.st_dev,'inode':st.st_ino,'policy':policy(config)}
    return hashlib.sha256(json.dumps(info,sort_keys=True,allow_nan=False).encode()).hexdigest()


# Sidecar schema is separate from raw and scientific derived storage.
def initialize(db):
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('''CREATE TABLE IF NOT EXISTS reports(
        hours INTEGER PRIMARY KEY, source_key TEXT NOT NULL, revision TEXT NOT NULL,
        generated_ms INTEGER NOT NULL, payload TEXT NOT NULL, run_count INTEGER NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS runs(
        hours INTEGER NOT NULL REFERENCES reports(hours) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(hours,ordinal))''')
    db.execute('''CREATE TABLE IF NOT EXISTS attempts(
        hours INTEGER PRIMARY KEY, source_key TEXT NOT NULL, attempted_ms INTEGER NOT NULL,
        error TEXT)''')


def enc(value):
    return json.dumps(value,allow_nan=False,separators=(',',':'))


def publish(path, key, result):
    """Atomically replace exactly one preset snapshot including its run details."""
    hours=result['hours']
    if hours not in PRESETS:raise ValueError('unsupported cache preset')
    revision=uuid.uuid4().hex
    summary={k:v for k,v in result.items() if k not in ('runs','response_detail')}
    # Gaps are diagnostic records but summary response remains bounded.
    gaps=summary['coverage']['gaps']
    summary['coverage']={**summary['coverage'],'gaps':gaps[:100],'gaps_truncated':len(gaps)>100}
    runs=result['runs']
    if len(runs)>MAX_RUNS:raise ValueError('run budget exceeded')
    with closing(sqlite3.connect(path,timeout=5)) as db:
        initialize(db)
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM reports WHERE hours=?',(hours,))
            db.execute('INSERT INTO reports VALUES (?,?,?,?,?,?)',(hours,key,revision,result['generated_at_ms'],enc(summary),len(runs)))
            db.executemany('INSERT INTO runs VALUES (?,?,?)',((hours,i,enc(r)) for i,r in enumerate(runs)))
            db.execute('INSERT INTO attempts VALUES (?,?,?,NULL) ON CONFLICT(hours) DO UPDATE SET source_key=excluded.source_key,attempted_ms=excluded.attempted_ms,error=NULL',
                       (hours,key,millis(datetime.now(timezone.utc))))
    return revision


def failure(path,key,hours,exc):
    # Preserve last complete snapshot. Do not expose credentials/path/SQL details.
    with closing(sqlite3.connect(path,timeout=5)) as db:
        initialize(db)
        with db:
            db.execute('INSERT INTO attempts VALUES (?,?,?,?) ON CONFLICT(hours) DO UPDATE SET source_key=excluded.source_key,attempted_ms=excluded.attempted_ms,error=excluded.error',
                (hours,key,millis(datetime.now(timezone.utc)),type(exc).__name__))


def open_cache(path):
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    db.execute('PRAGMA query_only=ON')
    return db


def cached(db_path,config,hours=24,*,offset=None,limit=100,revision=None,now_ms=None):
    if type(hours) is not int or hours not in PRESETS:
        raise ValueError('hours must be 24, 168 or 672')
    if offset is not None and (type(offset) is not int or not 0<=offset<=MAX_RUNS or type(limit) is not int or not 1<=limit<=MAX_PAGE):
        raise ValueError('invalid page')
    base={'hours':hours,'version':VERSION,'authority':'read_only_observational','refresh_seconds':PRESETS[hours]}
    if not enabled(config):
        return {**base,'status':'disabled'}
    try:
        key=source_key(db_path,config)
    except (ValueError,OSError):
        return {**base,'status':'unavailable','reason':'Frigidaire/meter mapping or source unavailable'}
    return read_snapshot(cache_path(db_path),key,base,hours,offset=offset,limit=limit,revision=revision,now_ms=now_ms)


def read_snapshot(path,key,base,hours,*,offset=None,limit=100,revision=None,now_ms=None):
    """Read one source-scoped, atomically published analysis snapshot."""
    if not path.is_file():
        return {**base,'status':'pending','reason':'Analysis cache not built'}
    now=millis(datetime.now(timezone.utc)) if now_ms is None else now_ms
    try:
        with closing(open_cache(path)) as db:
            db.execute('BEGIN')
            # Same read snapshot for revision check and paginated data.
            a=db.execute('SELECT attempted_ms,error FROM attempts WHERE hours=? AND source_key=?',(hours,key)).fetchone()
            row=db.execute('SELECT revision,generated_ms,run_count,'+('payload' if offset is None else 'NULL')+' FROM reports WHERE hours=? AND source_key=?',(hours,key)).fetchone()
            if row is None:
                return {**base,'status':'attention' if a and a[1] else 'pending',
                        'last_attempt_ms':a[0] if a else None,'last_error':a[1] if a else None}
            rev,generated,n,payload=row
            result={**base,'revision':rev,'generated_at_ms':generated,'run_count':n,
                    'stale':now-generated>2*PRESETS[hours]*1000 or now<generated,
                    'last_attempt_ms':a[0] if a else None,'last_error':a[1] if a else None}
            if offset is None:
                return {**json.loads(payload),**result,'cache_status':'attention' if a and a[1] else 'ready'}
            if revision is not None and revision!=rev:
                return {**result,'status':'revision_changed','runs':[]}
            rs=db.execute('SELECT payload FROM runs WHERE hours=? AND ordinal>=? ORDER BY ordinal LIMIT ?',(hours,offset,limit))
            items=[json.loads(x[0]) for x in rs]
            return {**result,'status':'ready','offset':offset,'limit':limit,'runs':items,'next_offset':offset+len(items) if offset+len(items)<n else None}
    except (sqlite3.Error,ValueError,OSError):
        return {**base,'status':'attention','reason':'Analysis cache temporarily unavailable'}


def refresh(db_path,config,hours):
    if hours not in PRESETS:raise ValueError('unsupported cache preset')
    if not enabled(config):raise ValueError('analysis disabled')
    key=source_key(db_path,config); path=cache_path(db_path)
    # One writer/analysis at a time across worker and explicit CLI.
    with writer_lock(path):
        try:
            result=analyze(db_path,config,hours)
            if key!=source_key(db_path,config):
                raise ValueError('source changed during analysis')
            rev=publish(path,key,result)
            LOG.info('Frigidaire analysis %sh: %s, %s cycles, %.3fs',hours,result['status'],
                     result['cycles']['runs'],result['provenance']['elapsed_seconds'])
            return rev
        except Exception as exc:
            failure(path,key,hours,exc)
            raise


def serve(db_path,config,stop,*,initial_delay=45,tick=60):
    """Incremental scheduling of time-bounded report jobs, not raw-table polling.

    At most one preset each tick; long windows are not recomputed on every
    update. Each preset is rebuilt from bounded indexed evidence to reconcile
    late observations; full per-day incremental materialization is future work.
    """
    if not enabled(config) or stop.wait(initial_delay):return
    try:
        source_key(db_path,config)
    except (OSError,ValueError):
        LOG.info('Frigidaire analysis unavailable: configure a unique meter mapping')
        return
    last={}
    while not stop.is_set():
        now=time.time()
        try:
            # After restart honor persisted attempt timestamps too.
            for hours,interval in PRESETS.items():
                snap=cached(db_path,config,hours,offset=0,limit=1)
                ts=max(last.get(hours,0),(snap.get('last_attempt_ms') or 0)/1000)
                if ts==0 or now-ts>=interval or now<ts:
                    try:
                        refresh(db_path,config,hours)
                    except BlockingIOError:
                        raise
                    except Exception:
                        last[hours]=now
                        raise
                    last[hours]=now
                    break
        except BlockingIOError:
            LOG.info('Frigidaire analysis already running; deferred')
        except Exception:
            LOG.exception('Frigidaire analysis failed; collection/control independent')
        stop.wait(tick)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=24)
    p.add_argument('--end',help='ISO timestamp with timezone, offline analysis only')
    p.add_argument('--output',help='New JSON report including run details; use data/investigations/E4/')
    p.add_argument('--refresh',action='store_true',help='Publish a current preset snapshot (24,168,672)')
    p.add_argument('--status',action='store_true',help='Read cache only')
    args=p.parse_args()
    config=json.loads(Path(args.config).read_text())
    if args.status:
        if args.refresh or args.end or args.output:p.error('--status is cache-only')
        print(json.dumps(cached(args.db,config,args.hours),indent=2,allow_nan=False))
        return
    if args.refresh:
        if args.end or args.output:p.error('--refresh only publishes current cached preset')
        print(json.dumps({'revision':refresh(args.db,config,args.hours),'hours':args.hours},indent=2))
        return
    end=millis(datetime.fromisoformat(args.end.replace('Z','+00:00'))) if args.end else None
    result=analyze(args.db,config,args.hours,end_ms=end)
    if args.output:
        dest=Path(args.output);dest.parent.mkdir(parents=True,exist_ok=True)
        # Exclusive new output; never overwrite source, prior evidence or config.
        with dest.open('x') as f:json.dump(result,f,indent=2,allow_nan=False)
    print(json.dumps({k:v for k,v in result.items() if k!='runs'},indent=2,allow_nan=False))


if __name__=='__main__':main()
