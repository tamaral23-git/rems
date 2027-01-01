"""Application-owned, non-actuating E5.2a response-model worker."""
from contextlib import closing
from copy import deepcopy
import fcntl
import logging
import json
from pathlib import Path
import sqlite3
import threading
import time

from . import environmental_objectives as objectives
from . import model_forecast as forecast, model_multivariable as m, model_response as model
from .forecast_service import proc_sample, measure, bytes_on_disk
from .joint_analysis import policy

LOG=logging.getLogger(__name__)
LEDGER='data/investigations/E5/environmental_response.sqlite3'
MARKER='rems-conditional-response-v1'
REFRESH=24*m.HOUR
MAX_AGE=26*m.HOUR
RETRY=15*m.MINUTE
POLL=60
INITIAL_DELAY=180
MAX_REVISION_BYTES=8*1024*1024
MAX_LEDGER_BYTES=512*1024*1024


def eligibility(config,repository,scientific_enabled):
    if repository!='compact': return 'compact_repository_required'
    if not scientific_enabled: return 'scientific_processing_disabled'
    opts=config.get('response_model',{})
    if not isinstance(opts,dict) or type(opts.get('enabled',True)) is not bool:
        return 'invalid_response_config'
    if not opts.get('enabled',True):return 'response_model_disabled'
    return None


def open_ledger(path,identity):
    existed=Path(path).exists()
    db=sqlite3.connect(path,timeout=3)
    try:
        db.execute('PRAGMA busy_timeout=3000')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            if existed:raise ValueError("Existing response ledger is empty; review required")
            db.executescript("""BEGIN IMMEDIATE;
                CREATE TABLE metadata(marker TEXT PRIMARY KEY, source_identity TEXT NOT NULL);
                CREATE TABLE revision(id TEXT PRIMARY KEY, cutoff_ms INTEGER NOT NULL,
                    trained_ms INTEGER NOT NULL, spec_id TEXT NOT NULL, report BLOB NOT NULL, evidence BLOB NOT NULL);
                CREATE INDEX revision_time ON revision(trained_ms);
                """)
            db.execute('INSERT INTO metadata VALUES (?,?)',(MARKER,identity))
            for name in ('metadata','revision'):
                for op in ('UPDATE','DELETE'):
                    db.execute(f"""CREATE TRIGGER protect_{name}_{op.lower()} BEFORE {op} ON {name}
                         BEGIN SELECT RAISE(ABORT,'append-only response evidence'); END""")
            db.commit()
        if {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}!={'metadata','revision'}:
            raise ValueError('Unsupported response ledger')
        if db.execute('SELECT * FROM metadata').fetchall()!=[(MARKER,identity)]:
            raise ValueError('Response ledger source identity mismatch')
        return db
    except Exception:
        db.close();raise


def latest(db):
    row=db.execute('SELECT id,cutoff_ms,trained_ms,spec_id,report FROM revision ORDER BY trained_ms DESC,rowid DESC LIMIT 1').fetchone()
    if row is None:return None
    ident,cutoff,trained,spec,payload=row
    if len(payload)>MAX_REVISION_BYTES:raise ValueError('Response ledger report size exceeded')
    report=forecast.unpack(payload)
    if forecast.digest(report)!=ident or report['cutoff_ms']!=cutoff or report['trained_ms']!=trained or report['spec_id']!=spec:
        raise ValueError('Invalid response revision')
    return {'id':ident,**report}


def publish(db,path,report,evidence,trained):
    report=json.loads(forecast.encode({**report,'trained_ms':trained}))
    ident=forecast.digest(report)
    if set(evidence)!=set(report['rooms']) or any(forecast.digest(evidence[r])!=v['evidence_sha256'] for r,v in report['rooms'].items()):
        raise ValueError('Response evidence integrity mismatch')
    rp,ep=forecast.pack(report),forecast.pack(evidence)
    if len(rp)+len(ep)>MAX_REVISION_BYTES or bytes_on_disk(path)+len(rp)+len(ep)>MAX_LEDGER_BYTES:
        raise ValueError('Response evidence storage budget exceeded')
    with db:
        db.execute('INSERT INTO revision VALUES (?,?,?,?,?,?)',
                   (ident,report['cutoff_ms'],trained,report['spec_id'],rp,ep))
    return {'id':ident,**report}


class ResponseWorker:
    def __init__(self,root,source,config,stop,*,repository,scientific_enabled,
                 initial_delay=INITIAL_DELAY,poll=POLL):
        self.root=Path(root);self.source=Path(source);self.config=config;self.stop=stop
        self.initial_delay=initial_delay;self.poll=poll
        self.reason=eligibility(config,repository,scientific_enabled)
        self.lock=threading.Lock();self.thread=None
        self.state={'authority':'observation_only','state':'disabled' if self.reason else 'not_started',
                    'reason':self.reason,'last_error':None,'consecutive_failures':0,'report':None,
                    'updated_ms':forecast.utc_ms(),'resources':None,'last_success_ms':None,
                    'enabled':self.reason is None}

    def update(self,**kw):
        with self.lock:self.state.update(**kw,updated_ms=forecast.utc_ms())

    def snapshot(self):
        with self.lock:
            status=deepcopy(self.state)
            status['thread_alive']=bool(self.thread and self.thread.is_alive())
        report=status['report']
        if report is not None:
            try:
                effective=objectives.snapshot_config(self.source,self.config)
                expected=model.spec_id(policy(effective))
                now=forecast.utc_ms()
                if report['spec_id']!=expected:
                    status.update(state='pending',reason='objective_or_mapping_changed',report=None)
                elif now-report['cutoff_ms']>MAX_AGE or now<report['trained_ms']:
                    status.update(state='stale',reason='model_outside_freshness_limit',report=None)
            except (OSError,ValueError,sqlite3.Error):
                status.update(state='attention',reason='objective_or_mapping_unavailable',report=None)
        if status['enabled'] and status['state'] not in ('not_started','stopped','disabled') and not status['thread_alive']:
            status.update(state='attention',reason='worker_not_running',report=None)
        elif status['state']=='attention':
            status['report']=None
        return status

    def start(self):
        with self.lock:
            if self.reason or self.thread is not None or self.stop.is_set():return False
            self.state.update(state='starting',updated_ms=forecast.utc_ms())
            self.thread=threading.Thread(target=self.serve,daemon=True,name='environmental-response')
            self.thread.start()
        return True

    def join(self,timeout=30):
        if self.thread:self.thread.join(timeout)
        return not self.thread or not self.thread.is_alive()

    def _fail(self,exc):
        with self.lock:n=self.state['consecutive_failures']+1
        self.update(state='attention',reason='response_worker_error',last_error=type(exc).__name__,consecutive_failures=n)
        if n==1 or n%15==0:LOG.exception('Response modeling failed; collection, forecasts and control remain independent')

    def serve(self):
        if self.stop.wait(self.initial_delay):
            self.update(state='stopped');return
        try:
            source,path=forecast.verify_paths(self.source,self.root/LEDGER)
            identity=forecast.path_identity(source)
            path.parent.mkdir(parents=True,exist_ok=True)
            # Own the response ledger through the application lifecycle.
            with open(str(path)+'.worker.lock','a') as owned:
                fcntl.flock(owned,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with closing(open_ledger(path,identity)) as db:
                    self.run(db,path,source,identity)
        except forecast.Cancelled:pass
        except Exception as exc:
            if not self.stop.is_set():
                self._fail(exc);return
        self.update(state='stopped')

    def run(self,db,path,source,identity):
        old=latest(db); next_retry=0
        self.update(state='ready' if old else 'pending',report=old,
                    last_success_ms=old['trained_ms'] if old else None)
        while not self.stop.is_set():
            now=forecast.utc_ms()
            try:
                if forecast.path_identity(source)!=identity:
                    raise ValueError('Response source identity changed')
                cfg=objectives.snapshot_config(source,self.config)
                expected=model.spec_id(policy(cfg))
                due=(old is None or old['spec_id']!=expected or now-old['cutoff_ms']>=REFRESH)
                if old and now<old['trained_ms']:raise ValueError('Clock moved backward')
                if due and now>=next_retry:
                    self.update(state='training',reason=None)
                    before=proc_sample(); cpu=time.thread_time()
                    try:
                        with m.writer_lock(m.cache_path(source)):
                            report,evidence=model.build(source,cfg,now//m.HOUR*m.HOUR,stop=self.stop)
                    except BlockingIOError:
                        self.update(state='deferred',reason='scientific_worker_busy')
                    else:
                        forecast.check_stop(self.stop)
                        trained=forecast.utc_ms()
                        if trained<now:raise ValueError('Clock moved backward during response fit')
                        ident=(cfg.get('_environmental_objective_snapshot') or {}).get('id')
                        with objectives.publication_guard(source,ident) as current:
                            if current and report['spec_id']==expected:
                                old=publish(db,path,report,evidence,trained)
                            else:
                                current=False
                        if not current:
                            self.update(state='pending',reason='objective_changed_during_fit')
                            self.stop.wait(self.poll);continue
                        resources=measure(before,proc_sample(),None,time.thread_time()-cpu)
                        resources['ledger_bytes']=bytes_on_disk(path)
                        resources['source_database_bytes']=bytes_on_disk(source)
                        self.update(state='ready',reason=None,last_error=None,consecutive_failures=0,
                                    last_success_ms=trained,report=old,resources=resources)
                        LOG.info('Environmental response fit: %s rows, %.3fs; %s',old['source_rows'],old['elapsed_seconds'],
                                 {r:v['status'] for r,v in old['rooms'].items()})
                elif not due:
                    self.update(state='ready',reason=None,last_error=None,consecutive_failures=0)
            except forecast.Cancelled:break
            except Exception as exc:
                if self.stop.is_set():break
                db.rollback();self._fail(exc);next_retry=now+RETRY
            self.stop.wait(self.poll)
