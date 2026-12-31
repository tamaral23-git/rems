"""Application-owned E4.5a observation-only forecast worker.

The worker shares the REMS process and lifecycle; its SQLite ledger is
separate from the observations and the HTTP endpoint serves memory only.
"""
from contextlib import closing
from copy import deepcopy
import logging
from pathlib import Path
import resource
import sqlite3
import threading
import time

from . import model_forecast as forecast
from . import model_multivariable as m
from . import environmental_objectives as objectives

LOG = logging.getLogger(__name__)
POLL_SECONDS = 60
INITIAL_DELAY = 90
TELEMETRY_HOURS = 168
MAX_TELEMETRY = 10080  # 7 days at one sample/minute, also a hard row limit
SHUTDOWN_SECONDS = 30


def eligibility(config, repository, scientific_enabled):
    if repository != 'compact':
        return 'compact_repository_required'
    if not scientific_enabled:
        return 'scientific_processing_disabled'
    # Canonical name; retain a prior explicit disable if present.
    opts=config.get('forecast',config.get('shadow_forecast',{}))
    if 'forecast' in config and 'shadow_forecast' in config and config['forecast']!=config['shadow_forecast']:
        return 'invalid_forecast_config'
    if not isinstance(opts,dict) or type(opts.get('enabled',True)) is not bool:
        return 'invalid_forecast_config'
    if not opts.get('enabled',True):
        return 'forecasting_disabled'
    return None


def proc_sample():
    """Whole REMS process counters, not VM-wide counters, on Linux."""
    sample = {'process_cpu_seconds': time.process_time(),
              'monotonic': time.monotonic(),
              'process_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    try:
        with open('/proc/self/status') as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    sample['process_rss_kib'] = int(line.split()[1])
                    break
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open('/proc/self/io') as f:
            for line in f:
                key, value = line.split(':',1)
                if key in ('read_bytes','write_bytes'):
                    sample['process_'+key] = int(value)
    except (OSError, ValueError):
        pass
    return sample


def measure(before, after, previous, thread_seconds):
    result = {
        'tick_wall_seconds': round(max(0,after['monotonic']-before['monotonic']),4),
        'worker_cpu_seconds': round(max(0,thread_seconds),4),
        'process_cpu_seconds_during_tick': round(max(0,after['process_cpu_seconds']-before['process_cpu_seconds']),4),
        'process_rss_kib': after.get('process_rss_kib'),
        'process_peak_rss_kib': after['process_peak_rss_kib'],
        'interval_seconds': None, 'process_cpu_pct_one_core': None,
        'process_read_bytes': None, 'process_write_bytes': None,
    }
    if previous is not None:
        dt = after['monotonic']-previous['monotonic']
        cpu = after['process_cpu_seconds']-previous['process_cpu_seconds']
        if dt>0 and cpu>=0:
            result['interval_seconds']=round(dt,3)
            result['process_cpu_pct_one_core']=round(100*cpu/dt,2)
            for key in ('read_bytes','write_bytes'):
                name='process_'+key
                if name in after and name in previous and after[name]>=previous[name]:
                    result[name]=after[name]-previous[name]
    return result


def ledger_counts(db,now):
    issued=db.execute('SELECT COUNT(*) FROM forecast').fetchone()[0]
    scored=db.execute('SELECT COUNT(*) FROM outcome').fetchone()[0]
    waiting=db.execute("""SELECT COUNT(*) FROM forecast f LEFT JOIN outcome o USING(issue_id,horizon)
                         WHERE f.close_ms>? AND o.issue_id IS NULL""",(now,)).fetchone()[0]
    last=db.execute('SELECT MAX(issued_ms) FROM issue').fetchone()[0]
    recent=dict(db.execute("""SELECT COALESCE(o.status,'pending'),COUNT(*) FROM issue i
                      JOIN forecast f ON i.id=f.issue_id LEFT JOIN outcome o USING(issue_id,horizon)
                      WHERE i.issued_ms BETWEEN ? AND ? GROUP BY COALESCE(o.status,'pending')""",
                      (now-24*m.HOUR,now)).fetchall())
    return {'issued_total':issued,'evaluated_total':scored,'pending_total':issued-scored,
            'verification_due':max(0,issued-scored-waiting),'last_issue_ms':last,'recent_24h':recent}


def telemetry_init(db):
    """Only telemetry is rolling. The evidence tables remain append-only."""
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS worker_sample(
            id INTEGER PRIMARY KEY, sampled_ms INTEGER NOT NULL, detail TEXT NOT NULL)""")
        db.execute('CREATE INDEX IF NOT EXISTS worker_sample_time ON worker_sample(sampled_ms)')


def record_sample(db, now, detail):
    with db:
        db.execute('INSERT INTO worker_sample(sampled_ms,detail) VALUES(?,?)',(now,forecast.encode(detail)))
        db.execute('DELETE FROM worker_sample WHERE sampled_ms<?',(now-TELEMETRY_HOURS*m.HOUR,))
        # Hard cap even with clock rollback or repeated restarts.
        db.execute("""DELETE FROM worker_sample WHERE id <=
                   (SELECT id FROM worker_sample ORDER BY id DESC LIMIT 1 OFFSET ?)""",(MAX_TELEMETRY,))


def bytes_on_disk(path):
    size=0
    for suffix in ('','-wal','-shm','-journal'):
        try:size+=Path(str(path)+suffix).stat().st_size
        except FileNotFoundError:pass
    return size


class ForecastWorker:
    def __init__(self, root, source, config, stop, *, repository, scientific_enabled,
                 initial_delay=INITIAL_DELAY, poll=POLL_SECONDS):
        self.root=Path(root)
        self.ledger=self.root/forecast.DEFAULT_LEDGER
        self.source=Path(source)
        self.config=config
        self.stop=stop
        self.initial_delay=initial_delay
        self.poll=poll
        self._reason=eligibility(config,repository,scientific_enabled)
        self._lock=threading.Lock()
        self._thread=None
        self._state={'authority':'observation_only','enabled':self._reason is None,
                     'state':'disabled' if self._reason else 'not_started',
                     'reason':self._reason,'poll_seconds':poll,
                     'last_success_ms':None,'last_attempt_ms':None,'last_error':None,
                     'consecutive_failures':0,'counts':None,'revision':None,
                     'last_tick':None,'resources':None,'model_status':'unavailable',
                     'in_tick':False,'updated_ms':forecast.utc_ms()}
        self._previous=None

    def update(self,**values):
        with self._lock:
            self._state.update(values,updated_ms=forecast.utc_ms())

    def snapshot(self):
        with self._lock:
            state=deepcopy(self._state)
            thread=self._thread
        state['thread_alive']=bool(thread and thread.is_alive())
        state['stale']=(state['enabled'] and state['state'] not in ('not_started','stopped','stopping')
                        and (not state['thread_alive'] or forecast.utc_ms()-state['updated_ms']>
                             max(180,self.initial_delay+60,3*self.poll)*1000))
        rev=state['revision']
        if rev and forecast.utc_ms()-rev['cutoff_ms']>forecast.MAX_MODEL_AGE:
            state['model_status']='stale'
        return state

    def start(self):
        with self._lock:
            if self._reason or self._thread is not None or self.stop.is_set():
                return False
            self._state.update(state='starting',updated_ms=forecast.utc_ms())
            self._thread=threading.Thread(target=self._serve,daemon=True,name='environmental-forecast')
            self._thread.start()
        return True

    def join(self,timeout=SHUTDOWN_SECONDS):
        if self._thread is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            self.update(state='stopping',reason='shutdown_wait_exceeded')
            return False
        return True

    def _serve(self):
        if self.stop.wait(self.initial_delay):
            self.update(state='stopped')
            return
        LOG.info('Integrated environmental forecasting started (observation only)')
        try:
            source=ledger=identity=None
            # On contention or transient initialization failure, retain honest
            # status and retry without affecting any other REMS worker.
            while not self.stop.is_set():
                try:
                    if identity is None:
                        self.ledger=forecast.default_ledger(self.root)
                        source,ledger=forecast.verify_paths(self.source,self.ledger)
                        identity=forecast.path_identity(source)
                    ledger.parent.mkdir(parents=True,exist_ok=True)
                    if forecast.path_identity(source)!=identity:
                        raise ValueError('Forecast source identity changed; operator review required')
                    with m.writer_lock(ledger),closing(forecast.open_ledger(ledger,identity)) as db:
                        telemetry_init(db)
                        self._run(db,source,ledger,identity)
                except BlockingIOError:
                    self.update(state='waiting_for_lock',reason='ledger_locked')
                    LOG.info('Forecast ledger already owned; integrated worker deferred')
                except Exception as exc:
                    if self.stop.is_set():break
                    self._failure(exc)
                if not self.stop.is_set():
                    self.stop.wait(self.poll)
        except Exception as exc:
            if not self.stop.is_set():self._failure(exc)
        finally:
            if self.stop.is_set():
                self.update(state='stopped',reason=None,in_tick=False)
            elif self.snapshot()['state']!='attention':
                self.update(state='attention',reason='worker_exited')
            LOG.info('Integrated environmental forecasting stopped')

    def _failure(self,exc):
        failures=self.snapshot()['consecutive_failures']+1
        self.update(state='attention',reason='worker_error',last_error=type(exc).__name__,
                    consecutive_failures=failures,in_tick=False)
        # Do not flood logs from a persistent fault.
        if failures==1 or failures%15==0:
            LOG.exception('Environmental forecasting failed; collection/control remain independent')

    def _run(self,db,source,ledger,identity):
        next_training=0
        current_revision=None
        revision_info=None
        attempted_objective=None
        while not self.stop.is_set():
            if forecast.path_identity(source)!=identity:
                raise ValueError('Forecast source identity changed; operator review required')
            now=forecast.utc_ms()
            self.update(state='running',reason=None,last_attempt_ms=now,in_tick=True)
            before=proc_sample(); thread_start=time.thread_time()
            try:
                try:
                    effective=objectives.snapshot_config(source,self.config)
                    objective_id=(effective.get('_environmental_objective_snapshot') or {}).get('id')
                except (OSError,ValueError,sqlite3.Error):
                    # tick verifies the frozen outstanding forecasts first,
                    # then fails closed on new training/issuance if the store
                    # is unavailable. Do not prevent that existing scoring.
                    objective_id=attempted_objective
                attempt=now>=next_training or objective_id!=attempted_objective
                if attempt:
                    attempted_objective=objective_id
                result=forecast.tick(db,source,self.config,train=attempt,stop=self.stop)
                if attempt:
                    # Shared analysis lock busy: retry next tick, not in a spin.
                    next_training=now+(self.poll*1000 if result.get('training_deferred') else forecast.RETRY)
                forecast.check_stop(self.stop)
                counts=ledger_counts(db,forecast.utc_ms())
                rev=forecast.latest_revision(db)
                if rev is not None and rev['id']!=current_revision:
                    payload=forecast.unpack(rev['payload'])
                    current_revision=rev['id']
                    revision_info={'id':rev['id'],'trained_ms':rev['trained_ms'],'cutoff_ms':rev['cutoff_ms'],
                                   'training_elapsed_seconds':payload.get('elapsed_seconds'),
                                   'source_rows':payload.get('source_rows'),'objective_revision':payload.get('objective_revision')}
                after=proc_sample()
                resources=measure(before,after,self._previous,time.thread_time()-thread_start)
                self._previous=after
                resources.update(ledger_bytes=bytes_on_disk(ledger),source_database_bytes=bytes_on_disk(source))
                finished=forecast.utc_ms()
                model_status=('unavailable' if revision_info is None else
                              'stale' if finished-revision_info['cutoff_ms']>forecast.MAX_MODEL_AGE else
                              'awaiting_refit' if rev['spec_hash']!=forecast.spec_hash(forecast.policy(objectives.snapshot_config(source,self.config)))
                              else 'ready')
                record_sample(db,finished,{'status':'completed','resources':resources,'tick':result,'counts':counts,
                                           'model_status':model_status})
                deferred=result.get('training_deferred')
                self.update(state='running',reason=deferred,last_error=None,
                            consecutive_failures=0,last_success_ms=finished,
                            last_tick=result,resources=resources,counts=counts,revision=revision_info,
                            model_status=model_status,in_tick=False)
                if result['trained'] or result['issued'] or result['outcomes']:
                    LOG.info('Environmental forecast: trained=%s issued=%s evaluated=%s pending=%d tick=%.3fs',
                             result['trained'],result['issued'],result['outcomes'],
                             counts['pending_total'],result['elapsed_seconds'])
            except forecast.Cancelled:
                break
            except Exception as exc:
                if self.stop.is_set():break
                if attempt:next_training=now+forecast.RETRY
                self._failure(exc)
                # Retain the full-system resource measurements of failed ticks
                # where the ledger remains writable. Never advance last_success.
                try:
                    db.rollback()
                    after=proc_sample()
                    resources=measure(before,after,self._previous,time.thread_time()-thread_start)
                    self._previous=after
                    resources.update(ledger_bytes=bytes_on_disk(ledger),source_database_bytes=bytes_on_disk(source))
                    self.update(resources=resources)
                    record_sample(db,forecast.utc_ms(),{'status':'failed','error':type(exc).__name__,'resources':resources})
                except Exception:
                    db.rollback()  # diagnostics are best effort when storage itself fails
                # Failed ticks are visible; still allow subsequent verification.
            self.stop.wait(self.poll)
