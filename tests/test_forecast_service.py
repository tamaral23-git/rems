"""Integrated application lifecycle, telemetry, and non-controlling status."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import signal
import sqlite3
import sys
import threading
import time

import pytest

from rems import app, model_forecast as shadow, forecast_service as service
from rems import model_multivariable as m
from test_model_forecast import case
from test_frigidaire_analysis import START, MIN, obs

NOW=START+6*MIN


def until(predicate,timeout=7):
    deadline=time.monotonic()+timeout
    while not predicate():
        if time.monotonic()>deadline:
            raise AssertionError('worker did not reach expected state')
        time.sleep(.01)


def use_clock(monkeypatch, gate=None):
    # Only this test uses a synthetic wall clock. Actual application process
    # always uses utc_ms and cannot backfill an historical forecast.
    real=shadow.tick
    monkeypatch.setattr(shadow,'utc_ms',lambda:NOW)
    def tick(db,source,config,**kwargs):
        if gate:gate()
        return real(db,source,config,clock=lambda:NOW,**kwargs)
    monkeypatch.setattr(shadow,'tick',tick)


def test_eligibility_and_disabled_worker_no_io(case):
    p,cfg,ledger,_=case
    for repo,science,settings,reason in (
        ('legacy',True,{},'compact_repository_required'),
        ('compact',False,{},'scientific_processing_disabled'),
        ('compact',True,{'enabled':False},'forecasting_disabled'),
        ('compact',True,None,'invalid_forecast_config'),
    ):
        worker=service.ForecastWorker(ledger.parent,p,{**cfg,'forecast':settings},
                                      threading.Event(),repository=repo,scientific_enabled=science)
        assert worker.snapshot()['reason']==reason
        assert worker.snapshot()['state']=='disabled'
        assert worker.start() is False
        assert worker.join()
        assert not worker.ledger.exists()
    assert service.eligibility({**cfg,'shadow_forecast':{'enabled':False}},'compact',True)=='forecasting_disabled'
    assert service.eligibility({**cfg,'forecast':{'enabled':True},'shadow_forecast':{'enabled':False}},'compact',True)=='invalid_forecast_config'


def test_factory_is_passive_and_health_is_memory_only(case,monkeypatch):
    p,cfg,ledger,_=case
    flask=app.create_app(cfg,p)
    monkeypatch.setattr(shadow,'read_source',lambda *a,**k:pytest.fail('HTTP triggered a source scan'))
    client=flask.test_client()
    assert client.get('/api/forecast-status').json['state']=='not_started'
    assert client.post('/api/forecast-status').status_code==405
    assert not (ledger.parent/shadow.DEFAULT_LEDGER).exists()


def test_integrated_worker_http_and_collection_continue_during_tick(case,monkeypatch):
    p,cfg,ledger,_=case
    stop=threading.Event()
    entered=threading.Event()
    release=threading.Event()
    def gate():
        entered.set()
        if not release.wait(5):raise RuntimeError('test tick not released')
    use_clock(monkeypatch,gate)
    flask=app.create_app(cfg,p)
    worker=service.ForecastWorker(ledger.parent,p,cfg,stop,repository='compact',
                                  scientific_enabled=True,initial_delay=0,poll=.03)
    flask.extensions['forecast_worker']=worker
    try:
        assert worker.start()
        assert not worker.start()
        assert entered.wait(5)
        # The forecast tick is deliberately held while the actual app handles
        # a request and the production repository accepts a synthetic sample.
        client=flask.test_client()
        status=client.get('/api/forecast-status').json
        assert status['thread_alive'] and status['in_tick']
        assert client.get('/api/storage-status').json['repository']=='compact'
        with sqlite3.connect(p) as db:
            obs(db,'meter','power_w',315.,'W',NOW,'shelly_plug_gen4')
        before=sha256(p.read_bytes()).digest()
        release.set()
        until(lambda:(worker.snapshot()['counts'] or {}).get('issued_total')==8)
        until(lambda:worker.snapshot()['resources']['interval_seconds'] is not None)
        status=client.get('/api/forecast-status').json
        assert status['authority']=='observation_only'
        assert status['counts']['issued_total']==8
        assert status['counts']['verification_due']==0
        assert status['model_status']=='ready'
        assert status['resources']['worker_cpu_seconds']>=0
        assert status['resources']['process_cpu_pct_one_core']>=0
        assert status['revision']['training_elapsed_seconds']>=0
        assert sha256(p.read_bytes()).digest()==before
    finally:
        release.set();stop.set();assert worker.join(5)
    assert worker.snapshot()['state']=='stopped'
    assert not worker.snapshot()['thread_alive']
    # CLI remains able to read the integrated ledger, including older
    # ledgers that were upgraded only with the operational telemetry table.
    with closing(shadow.open_ledger(worker.ledger,shadow.path_identity(p),readonly=True)) as db:
        assert shadow.summary(db,24,lambda:NOW)['issued_room_horizons']==8
        assert db.execute('SELECT COUNT(*) FROM worker_sample').fetchone()[0]>=2
        assert db.execute('SELECT COUNT(*) FROM issue').fetchone()[0]==2
    # Restart the normal application worker using the same ledger. No duplicate.
    stop2=threading.Event()
    worker2=service.ForecastWorker(ledger.parent,p,cfg,stop2,repository='compact',
                                  scientific_enabled=True,initial_delay=0,poll=.03)
    try:
        assert worker2.start()
        until(lambda:worker2.snapshot()['last_success_ms'] is not None)
        assert worker2.snapshot()['counts']['issued_total']==8
        assert not worker2.snapshot()['last_tick']['trained']
    finally:
        stop2.set();assert worker2.join(5)


def test_lock_contention_is_visible_and_deferred(case,monkeypatch):
    p,cfg,ledger,_=case
    use_clock(monkeypatch)
    stop=threading.Event()
    worker=service.ForecastWorker(ledger.parent,p,cfg,stop,repository='compact',
                                  scientific_enabled=True,initial_delay=0,poll=.03)
    worker.ledger.parent.mkdir(parents=True)
    try:
        with m.writer_lock(worker.ledger):
            assert worker.start()
            until(lambda:worker.snapshot()['state']=='waiting_for_lock')
            assert worker.snapshot()['reason']=='ledger_locked'
            assert not worker.ledger.exists()
        until(lambda:worker.snapshot()['last_success_ms'] is not None)
        assert worker.snapshot()['counts']['issued_total']==8
    finally:
        stop.set();assert worker.join(5)


def test_failure_recovers_and_failed_tick_is_recorded(case,monkeypatch):
    p,cfg,ledger,_=case
    use_clock(monkeypatch)
    real=shadow.tick
    tried=threading.Event(); retry=threading.Event()
    calls=0
    def tick(*args,**kwargs):
        nonlocal calls
        calls+=1
        if calls==1:
            tried.set()
            raise RuntimeError('synthetic model failure')
        if not retry.wait(5):
            raise RuntimeError('retry gate timeout')
        return real(*args,**kwargs)
    monkeypatch.setattr(shadow,'tick',tick)
    monkeypatch.setattr(shadow,'RETRY',0)
    stop=threading.Event()
    worker=service.ForecastWorker(ledger.parent,p,cfg,stop,repository='compact',
                                  scientific_enabled=True,initial_delay=0,poll=.10)
    try:
        worker.start()
        assert tried.wait(3)
        until(lambda:worker.snapshot()['last_error']=='RuntimeError')
        assert worker.snapshot()['last_success_ms'] is None
        retry.set()
        until(lambda:worker.snapshot()['last_success_ms'] is not None)
        assert worker.snapshot()['last_error'] is None
        assert worker.snapshot()['consecutive_failures']==0
    finally:
        retry.set();stop.set();assert worker.join(5)
    with closing(shadow.open_ledger(worker.ledger,shadow.path_identity(p),readonly=True)) as db:
        states=[json.loads(x[0])['status'] for x in db.execute('SELECT detail FROM worker_sample')]
        assert states[0]=='failed' and 'completed' in states


def test_telemetry_is_bounded_not_evidence(case,monkeypatch):
    p,cfg,ledger,db=case
    from test_model_forecast import seed_revision
    rev=seed_revision(p,cfg,db)
    assert shadow.issue(db,p,cfg,rev,lambda:NOW)==8
    service.telemetry_init(db)
    monkeypatch.setattr(service,'MAX_TELEMETRY',3)
    service.record_sample(db,NOW-8*24*m.HOUR,{'status':'old'})
    for i in range(5):
        service.record_sample(db,NOW+i,{'sequence':i})
    records=db.execute('SELECT detail FROM worker_sample ORDER BY id').fetchall()
    assert [json.loads(r[0])['sequence'] for r in records]==[2,3,4]
    assert db.execute('SELECT COUNT(*) FROM forecast').fetchone()[0]==8
    with pytest.raises(sqlite3.IntegrityError):
        db.execute('DELETE FROM forecast')
    db.rollback()


def test_actual_process_metric_denominators():
    before={'monotonic':10.,'process_cpu_seconds':5.,'process_peak_rss_kib':100,
            'process_read_bytes':1000,'process_write_bytes':1000}
    after={'monotonic':12.,'process_cpu_seconds':8.,'process_peak_rss_kib':200,'process_rss_kib':150,
           'process_read_bytes':3000,'process_write_bytes':4000}
    result=service.measure(before,after,before,1.5)
    assert result['process_cpu_pct_one_core']==150.
    assert result['process_cpu_seconds_during_tick']==3
    assert result['worker_cpu_seconds']==1.5
    assert result['process_read_bytes']==2000 and result['process_write_bytes']==3000
    absent=service.measure(before,after,None,1.5)
    assert absent['process_cpu_pct_one_core'] is None
    assert absent['process_read_bytes'] is None


def test_cooperative_stop_before_forecast(case):
    p,cfg,ledger,db=case
    stop=threading.Event();stop.set()
    with pytest.raises(shadow.Cancelled):
        shadow.tick(db,p,cfg,clock=lambda:NOW,stop=stop)
    assert db.execute('SELECT COUNT(*) FROM forecast').fetchone()[0]==0
    assert db.execute('SELECT COUNT(*) FROM revision').fetchone()[0]==0


def test_main_owns_worker_start_and_shutdown(case,monkeypatch):
    p,cfg,ledger,_=case
    root=ledger.parent
    cfg['poll_seconds']=30
    config=root/'config.json'
    config.write_text(json.dumps(cfg))
    monkeypatch.setattr(sys,'argv',['rems.app','--config',str(config),'--db',str(p),'--repository','compact'])
    monkeypatch.setattr(app,'BASE',root)
    monkeypatch.setenv('REMS_SCIENTIFIC_ENABLED','true')
    monkeypatch.setattr(app,'collect_once',lambda *a,**k:None)
    monkeypatch.setattr(app,'collect_frigidaire_once',lambda *a,**k:None)
    monkeypatch.setattr(app.MQTTCollector,'start',lambda self:None)
    from rems import scientific_service, frigidaire_analysis_service, joint_analysis_service, device_management
    monkeypatch.setattr(scientific_service,'serve',lambda root,source,stop:stop.wait())
    monkeypatch.setattr(frigidaire_analysis_service,'serve',lambda db,cfg,stop:stop.wait())
    monkeypatch.setattr(joint_analysis_service,'serve',lambda db,cfg,stop:stop.wait())
    monkeypatch.setattr(device_management.DeviceManager,'refresh_known',lambda self,stop:stop.wait())
    use_clock(monkeypatch)
    worker_cls=service.ForecastWorker
    def immediate(*args,**kwargs):
        return worker_cls(*args,**kwargs,initial_delay=0,poll=.03)
    monkeypatch.setattr(service,'ForecastWorker',immediate)
    seen=[]
    def fake_server(flask,**kwargs):
        w=flask.extensions['forecast_worker']
        seen.append(w)
        assert kwargs['use_reloader'] is False
        until(lambda:w.snapshot()['last_success_ms'] is not None)
        assert flask.test_client().get('/api/forecast-status').json['counts']['issued_total']==8
    monkeypatch.setattr(app.Flask,'run',fake_server)
    previous=signal.getsignal(signal.SIGTERM)
    app.main()
    assert len(seen)==1
    assert seen[0].stop.is_set()
    assert seen[0].snapshot()['state']=='stopped'
    assert not seen[0].snapshot()['thread_alive']
    assert signal.getsignal(signal.SIGTERM)==previous


def test_status_card_is_system_only():
    from test_analysis_ui_layout import DashboardLayout
    root=Path(__file__).resolve().parents[1]/'src/rems/static'
    layout=DashboardLayout()
    layout.feed((root/'index.html').read_text())
    for name in ('forecast-health','forecast-status','forecast-resources','forecast-training'):
        assert layout.ids[name]=='tab-system'
    js=(root/'js/views/system.js').read_text()
    assert "getOptionalJson('/api/forecast-status')" in js
    assert 'whole process CPU' in js


def test_renamed_default_preserves_existing_ledger_and_refuses_ambiguity(case):
    p,cfg,ledger,_=case
    root=ledger.parent
    current=root/shadow.DEFAULT_LEDGER
    legacy=root/shadow.LEGACY_LEDGER
    assert shadow.default_ledger(root)==current
    legacy.parent.mkdir(parents=True)
    with closing(shadow.open_ledger(legacy,shadow.path_identity(p))) as db:
        db.execute("SELECT COUNT(*) FROM forecast")
    assert shadow.default_ledger(root)==legacy
    with closing(shadow.open_ledger(current,shadow.path_identity(p))) as db:
        db.execute("SELECT COUNT(*) FROM forecast")
    with pytest.raises(ValueError,match='Both previous and current'):
        shadow.default_ledger(root)
