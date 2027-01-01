"""Hourly app-owned E5.2c evaluation, separate source-bound append-only ledger."""
from contextlib import closing
from copy import deepcopy
import fcntl
import logging
from pathlib import Path
import sqlite3
import threading
import time
from . import model_strategy as model, model_forecast as f, model_multivariable as m
from . import response_service as response, environmental_objectives as objectives
from .forecast_service import bytes_on_disk, proc_sample, measure

LOG=logging.getLogger(__name__)
LEDGER='data/investigations/E5/operating_strategies.sqlite3'
MARKER='rems-operating-strategy-v1'
MAX_RECORD=2*1024*1024
MAX_LEDGER=512*1024*1024
MAX_AGE=m.HOUR
RETRY=5*m.MINUTE
POLL=60


def open_ledger(path,identity):
    existed=Path(path).exists()
    db=sqlite3.connect(path,timeout=3)
    try:
        names={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not names and not existed:
            db.executescript("""BEGIN IMMEDIATE;
                CREATE TABLE metadata(marker TEXT PRIMARY KEY,source_identity TEXT NOT NULL);
                CREATE TABLE evaluation(id TEXT PRIMARY KEY,issued_ms INTEGER NOT NULL,model_id TEXT NOT NULL,
                    payload BLOB NOT NULL,UNIQUE(issued_ms,model_id));
                CREATE INDEX evaluation_time ON evaluation(issued_ms);
                """)
            db.execute('INSERT INTO metadata VALUES (?,?)',(MARKER,identity))
            for table in ('metadata','evaluation'):
                for op in ('UPDATE','DELETE'):
                    db.execute(f"""CREATE TRIGGER protect_{table}_{op.lower()} BEFORE {op} ON {table}
                        BEGIN SELECT RAISE(ABORT,'append-only strategy evidence'); END""")
            db.commit()
        if {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}!={'metadata','evaluation'} or db.execute('SELECT * FROM metadata').fetchall()!=[(MARKER,identity)]:
            raise ValueError('Strategy ledger source identity or schema mismatch')
        return db
    except Exception:
        db.close();raise


def latest(db):
    row=db.execute('SELECT id,issued_ms,model_id,payload FROM evaluation ORDER BY issued_ms DESC,rowid DESC LIMIT 1').fetchone()
    if not row:return None
    ident,issued,model_id,payload=row
    if len(payload)>MAX_RECORD:raise ValueError('Strategy record too large')
    report=f.unpack(payload)
    if f.digest(report)!=ident or report['issued_ms']!=issued or report['model_revision_id']!=model_id:
        raise ValueError('Strategy record integrity mismatch')
    return {'id':ident,**report}


def publish(db,path,report):
    if report['authority']!='observation_only' or report['recommendation'] is not None or (report.get('ranking') or {}).get('recommendation') is not None:
        raise ValueError('Unexpected strategy authority')
    ident=f.digest(report);payload=f.pack(report)
    if len(payload)>MAX_RECORD or bytes_on_disk(path)+len(payload)>MAX_LEDGER:
        raise ValueError('Strategy evidence storage budget exceeded')
    with db:db.execute('INSERT INTO evaluation VALUES (?,?,?,?)',(ident,report['issued_ms'],report['model_revision_id'],payload))
    return {'id':ident,**report}


def load_evidence(path,identity,report):
    """Read immutable evidence for exactly the current E5.2a revision."""
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        if db.execute('SELECT * FROM metadata').fetchall()!=[(response.MARKER,identity)]:
            raise ValueError('Response source identity mismatch')
        row=db.execute('SELECT report,evidence FROM revision WHERE id=?',(report['id'],)).fetchone()
        if not row or sum(map(len,row))>response.MAX_REVISION_BYTES:
            raise ValueError('Response evidence unavailable')
        saved=f.unpack(row[0]);evidence=f.unpack(row[1])
        if f.digest(saved)!=report['id'] or saved!={k:v for k,v in report.items() if k!='id'}:
            raise ValueError('Response report integrity mismatch')
        if set(evidence)!=set(report['rooms']) or any(f.digest(evidence[k])!=v['evidence_sha256'] for k,v in report['rooms'].items()):
            raise ValueError('Response evidence integrity mismatch')
        return evidence


def refresh_interval(report):
    # Missing context or sufficiently measured running power is transient.
    # Retry at the existing bounded cadence, not the full evaluation period.
    return (RETRY if report['state']=='awaiting_context' or
            report.get('candidate_generation_reason')=='recent_fan_running_power_unavailable' else m.HOUR)


def reusable(report,active,now):
    return (report is not None and report.get('version')==model.VERSION and
            report['model_revision_id']==active['id'] and
            report['spec_id']==active['spec_id'] and
            0<=now-report['issued_ms']<refresh_interval(report))


class StrategyWorker:
    def __init__(self,root,source,config,stop,response_worker,*,poll=POLL):
        self.root=Path(root);self.source=Path(source);self.config=config;self.stop=stop
        self.response=response_worker;self.poll=poll;self.lock=threading.Lock();self.thread=None
        opts=config.get('operating_strategies',{})
        reason=response_worker.reason
        if not isinstance(opts,dict) or type(opts.get('enabled',True)) is not bool:
            reason='invalid_strategy_config'
        elif not opts.get('enabled',True):reason='strategy_disabled'
        self.reason=reason
        self.state={'authority':'observation_only','enabled':not reason,'state':'disabled' if reason else 'not_started',
                    'reason':reason,'report':None,'last_error':None,'consecutive_failures':0,'resources':None,
                    'updated_ms':f.utc_ms()}
    def update(self,**kw):
        with self.lock:self.state.update(**kw,updated_ms=f.utc_ms())
    def snapshot(self):
        with self.lock:
            out=deepcopy(self.state);out['thread_alive']=bool(self.thread and self.thread.is_alive())
        report=out['report']
        if not out['enabled']:return out
        upstream=self.response.snapshot()
        active=upstream.get('report')
        if out['state']=='attention' or (out['state'] not in ('not_started','stopped') and not out['thread_alive']):
            out.update(state='attention',report=None)
        elif not active or upstream['state']!='ready':
            out.update(state='pending',reason='awaiting_current_response_model',report=None)
        elif report is not None:
            if report.get('version')!=model.VERSION:
                out.update(state='pending',reason='strategy_version_changed',report=None)
            elif report['model_revision_id']!=active['id'] or report['spec_id']!=active['spec_id']:
                out.update(state='pending',reason='response_revision_changed',report=None)
            elif not 0<=f.utc_ms()-report['issued_ms']<MAX_AGE:
                out.update(state='pending',reason='strategy_snapshot_stale',report=None)
        return out
    def start(self):
        with self.lock:
            if self.reason or self.thread is not None or self.stop.is_set():return False
            self.state.update(state='starting')
            self.thread=threading.Thread(target=self.serve,daemon=True,name='operating-strategies')
            self.thread.start()
        return True
    def join(self,timeout=30):
        if self.thread:self.thread.join(timeout)
        return not self.thread or not self.thread.is_alive()
    def fail(self,exc):
        with self.lock:n=self.state['consecutive_failures']+1
        self.update(state='attention',reason='strategy_evaluation_error',last_error=type(exc).__name__,consecutive_failures=n)
        if n==1 or n%15==0:LOG.exception('Operating strategy evaluation failed; response model and device control independent')
    def serve(self):
        try:
            source,path=f.verify_paths(self.source,self.root/LEDGER)
            identity=f.path_identity(source)
            path.parent.mkdir(parents=True,exist_ok=True)
            with open(str(path)+'.worker.lock','a') as own:
                fcntl.flock(own,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with closing(open_ledger(path,identity)) as db:
                    self.run(db,path,source,identity)
        except f.Cancelled:pass
        except Exception as exc:
            if not self.stop.is_set():self.fail(exc);return
        self.update(state='stopped',report=None)
    def run(self,db,path,source,identity):
        old=latest(db);retry=0
        self.update(state='pending',report=old)
        while not self.stop.is_set():
            now=f.utc_ms()
            try:
                if f.path_identity(source)!=identity:raise ValueError('Strategy source identity changed')
                upstream=self.response.snapshot()
                active=upstream.get('report') if upstream['state']=='ready' else None
                if old and now<old['issued_ms']:raise ValueError('Clock moved backward')
                if not active:
                    self.update(state='pending',reason='awaiting_current_response_model')
                elif reusable(old,active,now):
                    self.update(state='ready',reason=old['reason'] or old.get('candidate_generation_reason'),report=old,last_error=None,consecutive_failures=0)
                elif now>=retry:
                    self.update(state='evaluating',reason=None)
                    before=proc_sample();cpu=time.thread_time()
                    try:
                        with m.writer_lock(m.cache_path(source)):
                            evidence=load_evidence(self.root/response.LEDGER,identity,active)
                            # Clock captured after obtaining shared lock; no
                            # future context/target/outcome enters this report.
                            issue=f.utc_ms()
                            report=model.build(source,self.config,active,evidence,issue,stop=self.stop)
                    except BlockingIOError:
                        self.update(state='pending',reason='scientific_worker_busy')
                    else:
                        f.check_stop(self.stop)
                        # Check upstream revision before objective guard (its
                        # snapshot itself consults the objective store).
                        current=self.response.snapshot()
                        if current['state']!='ready' or (current.get('report') or {}).get('id')!=active['id']:
                            self.update(state='pending',reason='response_revision_changed');self.stop.wait(self.poll);continue
                        with objectives.publication_guard(source,(active.get('objective_revision') or {}).get('id')) as valid:
                            if valid:old=publish(db,path,report)
                        if not valid:
                            self.update(state='pending',reason='objective_changed_during_evaluation');self.stop.wait(self.poll);continue
                        resources=measure(before,proc_sample(),None,time.thread_time()-cpu)
                        resources['ledger_bytes']=bytes_on_disk(path)
                        self.update(state='ready',reason=old['reason'] or old.get('candidate_generation_reason'),report=old,resources=resources,last_error=None,consecutive_failures=0)
            except f.Cancelled:break
            except Exception as exc:
                if self.stop.is_set():break
                db.rollback();self.fail(exc);retry=now+RETRY
            self.stop.wait(self.poll)
