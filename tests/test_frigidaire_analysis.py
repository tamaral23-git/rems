"""Scientific observation, cache publication and HTTP safety regression tests."""
import copy
from datetime import datetime, timezone
from hashlib import sha256
import sqlite3

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from rems.compact_schema import initialize
from rems.compact_repository import insert_many
from rems.frigidaire_analysis import analyze, millis, stamp, HOUR, policy
from rems import frigidaire_analysis_service as service

START=millis(datetime(2026,12,25,4,tzinfo=timezone.utc))
END=START+HOUR
MIN=60000
CFG={
    'devices':[
        {'id':'meter','type':'shelly_plug_gen4','room':'Living Room','label':'Meter','enabled':True},
        {'id':'lv','type':'shelly_ht_gen3','room':'Living Room','label':'LV','mqtt_topic':'lv'},
        {'id':'br','type':'shelly_ht_gen3','room':'Bedroom','label':'BR','mqtt_topic':'br'},
    ],
    'frigidaire':{'id':'frig','type':'frigidaire_cloud','room':'Living Room','label':'Frigidaire','enabled':True},
    'managed_resources':{'relationships':[{'source':'meter','target':'frig','kind':'supplies'}]},
    'electricity':{'usd_per_kwh':0.5},'timezone':'Pacific/Saipan',
}


def make_source(tmp_path):
    p=tmp_path/'compact.db'
    with sqlite3.connect(p) as db:initialize(db)
    # Match the production transition tables without importing Flask; core
    # scientific tests can run on a headless standard-library-only machine.
    with sqlite3.connect(p) as db:
        db.execute('''CREATE TABLE frigidaire_state_transitions (
          id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, state_key TEXT NOT NULL,
          previous_value TEXT, new_value TEXT NOT NULL, observed_at TEXT NOT NULL,
          previous_observed_at TEXT, event_kind TEXT NOT NULL,
          CHECK(event_kind IN ('baseline','change')))''')
        db.execute('CREATE INDEX frigidaire_transitions_lookup ON frigidaire_state_transitions(device_id,state_key,observed_at)')
        db.execute('''CREATE TABLE device_states (
          device_id TEXT NOT NULL,state_key TEXT NOT NULL,state_value TEXT NOT NULL,
          observed_at TEXT NOT NULL, PRIMARY KEY(device_id,state_key))''')
    return p


def obs(db,dev,metric,value,unit,at,source,quality='ok'):
    room='Bedroom' if dev=='br' else 'Outdoor' if dev=='outdoor-metar-pgsn' else 'Living Room'
    s=stamp(at)
    insert_many(db,[(dev,room,metric,value,unit,s,s,source,quality)])


def ticks(db,powers,minutes=None,counters=None):
    minutes=list(range(5,5+len(powers))) if minutes is None else minutes
    counter=100.
    for i,(m,w) in enumerate(zip(minutes,powers)):
        t=START+m*MIN
        if i:counter+=(powers[i-1]+w)/2*(m-minutes[i-1])/60
        c=counters[i] if counters is not None else counter
        obs(db,'meter','power_w',w,'W',t,'shelly_plug_gen4')
        obs(db,'meter','energy_wh_counter',c,'Wh',t,'shelly_plug_gen4')
        obs(db,'meter','switch_output',1,'bool',t,'shelly_plug_gen4')


def transition(db,key,value,t,previous=None):
    db.execute('''INSERT INTO frigidaire_state_transitions(device_id,state_key,new_value,observed_at,previous_observed_at,event_kind)
       VALUES ('frig',?,?,?,?,?)''',(key,value,stamp(t),stamp(previous) if previous is not None else None,'change' if previous is not None else 'baseline'))


def environment(db,minutes=range(3,17),baseline=True):
    if baseline:
        transition(db,'mode','dry',START-10*MIN)
        transition(db,'fanSpeedSetting','low',START-10*MIN)
        transition(db,'applianceState','on',START-10*MIN)
    for m in minutes:
        at=START+m*MIN
        for metric,value,unit in [('internal_temperature_c',28,'C'),('internal_humidity_pct',58,'%' ),('target_humidity_pct',55,'%')]:
            obs(db,'frig',metric,value,unit,at,'frigidaire_cloud')
        for dev in ('lv','br'):
            obs(db,dev,'temperature_c',28,'C',at,'mqtt')
            obs(db,dev,'relative_humidity_pct',61,'%',at,'mqtt')
    for m in (0,15):
        t=START+m*MIN
        dev='outdoor-metar-pgsn'
        obs(db,dev,'temperature_c',30,'C',t,'metar')
        obs(db,dev,'relative_humidity_pct',70,'%',t,'metar-derived')
        obs(db,dev,'absolute_humidity_g_m3',21,'g/m3',t,'metar-derived')


def source(tmp_path):
    p=make_source(tmp_path)
    with sqlite3.connect(p) as db:
        ticks(db,[0,330,330,40,1,330,330,40,1])
        environment(db)
    return p,copy.deepcopy(CFG)


class TestFrigidaireAnalysis(unittest.TestCase):
    def setUp(self):
        # User's project convention: all generated test data under data/.
        root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
        root.mkdir(parents=True,exist_ok=True)
        tmp=tempfile.TemporaryDirectory(prefix='test-frigidaire-',dir=root)
        self.addCleanup(tmp.cleanup)
        self.tmp_path=Path(tmp.name)
        self.source=source(self.tmp_path)

    def test_complete_runs_full_cycle_energy_environment_and_read_only(self):
        source=self.source

        p,cfg=source
        before=sha256(p.read_bytes()).digest()
        r=analyze(p,cfg,1,end_ms=END)
        assert sha256(p.read_bytes()).digest()==before
        assert r['status']=='observed'
        assert r['cycles']['runs']==r['cycles']['complete_runs']==2
        assert r['cycles']['full_cycle_count']==1
        self.assertAlmostEqual(r['cycles']['median_duration_minutes'],2,delta=1e-5)
        self.assertAlmostEqual(r['cycles']['median_energy_wh'],11,delta=1e-5)
        run=r['runs'][0]
        self.assertAlmostEqual(run['start_ms'],START+5.5*MIN,delta=1e-5)
        self.assertAlmostEqual(run['end_ms'],START+7.5*MIN,delta=1e-5)
        self.assertAlmostEqual(run['estimated_cost_usd'],.0055,delta=1e-5)
        self.assertAlmostEqual(run['full_cycle']['duration_minutes'],4,delta=1e-5)
        assert run['full_cycle']['same_stable_setting']
        assert run['setting']=='Low / 55%'
        assert run['environment_start']['living_room']['absolute_humidity_g_m3']>16
        assert run['environment_start']['outdoor']['absolute_humidity_g_m3']==21
        assert run['environment_end']['internal']['relative_humidity_pct']==58
        self.assertAlmostEqual(r['coverage']['observed_hours'],8/60,delta=1e-5)
        e=r['energy']
        self.assertAlmostEqual(e['recorded_nonnegative_counter_increase_kwh'],e['allocated_kwh'],delta=1e-5)
        self.assertAlmostEqual(sum(p['energy_kwh'] for p in e['phases'].values()),e['allocated_kwh'],delta=1e-5)
        self.assertAlmostEqual(sum(d['energy_kwh'] for d in r['daily']),e['allocated_kwh'],delta=1e-5)
        self.assertAlmostEqual(sum(s['energy_kwh'] for s in r['settings'])+r['unknown_or_other_setting']['energy_kwh'],e['allocated_kwh'],delta=1e-5)
        low=r['settings'][1]
        self.assertAlmostEqual(low['complete_runs']==2 and low['observed_hours'],8/60,delta=1e-5)
        self.assertAlmostEqual(low['compressor_duty_pct'],50,delta=1e-5)
        assert len(r['rh_bins'])==1 and r['rh_bins'][0]['rh_above_target_band']=='2_to_4'


    def test_gap_reset_anomaly_and_no_false_full_cycles(self):
        tmp_path=self.tmp_path

        tmp_path=tmp_path/"gap";tmp_path.mkdir();p=make_source(tmp_path)
        with sqlite3.connect(p) as db:
            ticks(db,[0,300,300,0,300,300,0,300,0],
                  minutes=[0,1,6,7,8,9,10,11,12],
                  counters=[100,102.5,127.5,130,132.5,1,3.5,100,102.5])
        r=analyze(p,CFG,1,end_ms=END)
        assert r['coverage']['gap_count']==3
        assert r['coverage']['counter_reset_count']==1
        assert r['coverage']['counter_anomaly_count']==1
        assert {g['reason'] for g in r['coverage']['gaps']}=={'collection_gap','counter_reset','counter_interval_anomaly'}
        assert r['cycles']['complete_runs']==0
        assert r['cycles']['full_cycle_count']==0
        assert r['cycles']['partial_runs']>=4
        e=r['energy']
        self.assertAlmostEqual(e['unallocated_counter_increase_kwh'],.1215,delta=1e-5)
        self.assertAlmostEqual(e['recorded_nonnegative_counter_increase_kwh'],e['allocated_kwh']+e['unallocated_counter_increase_kwh'],delta=1e-5)


    def test_invalid_duplicate_and_missing_pair_break_continuity(self):
        source=self.source

        p,cfg=source
        with sqlite3.connect(p) as db:
            obs(db,'meter','power_w',330,'W',START+6*MIN,'shelly_plug_gen4','suspect')
            obs(db,'meter','power_w',5,'W',START+13*MIN+1000,'shelly_plug_gen4')
            obs(db,'lv','relative_humidity_pct',61,'%',START+5*MIN,'mqtt','suspect')
        r=analyze(p,cfg,1,end_ms=END)
        assert r['coverage']['invalid_or_unpaired_timestamps']==2
        assert r['coverage']['gap_count']==1
        assert r['coverage']['gaps'][0]['reason']=='invalid_or_unpaired_meter_sample'
        assert r['cycles']['complete_runs']==1
        assert r['cycles']['full_cycle_count']==0


    def test_no_state_history_no_guessed_setting_or_future_match(self):
        source=self.source

        p,cfg=source
        with sqlite3.connect(p) as db:
            db.execute('DELETE FROM frigidaire_state_transitions')
            db.execute("INSERT INTO device_states VALUES ('frig','mode','dry',?)",(stamp(END),))
            transition(db,'mode','dry',END+1)
            transition(db,'fanSpeedSetting','middle',END+1)
            # Unpaired outdoor observation cannot be used.
            db.execute("DELETE FROM observations WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE metric='absolute_humidity_g_m3')")
        r=analyze(p,cfg,1,end_ms=END)
        assert all(x['setting'] is None for x in r['runs'])
        assert all(x['environment_start']['outdoor'] is None for x in r['runs'])
        self.assertAlmostEqual(r['unknown_or_other_setting']['observed_hours'],r['coverage']['observed_hours'],delta=1e-5)
        assert not r['rh_bins']


    def test_uncertain_setting_change_excluded(self):
        source=self.source

        p,cfg=source
        with sqlite3.connect(p) as db:
            transition(db,'fanSpeedSetting','middle',START+7*MIN,START+6*MIN)
        r=analyze(p,cfg,1,end_ms=END)
        assert r['runs'][0]['setting'] is None
        assert r['unknown_or_other_setting']['observed_hours']>0
        assert r['settings'][0]['complete_runs']==1


    def test_dated_mapping_marks_historical_attribution(self):
        p,cfg=self.source
        cfg['managed_resources']['relationships'][0]['effective_from']=stamp(START+8*MIN)
        result=analyze(p,cfg,1,end_ms=END)
        self.assertAlmostEqual(result['coverage']['outside_declared_meter_mapping_hours'],3/60)
        assert result['runs'][0]['outside_declared_meter_mapping_period']
        assert not result['runs'][1]['outside_declared_meter_mapping_period']

    def test_empty_bad_mapping_budget_and_missing_source(self):
        tmp_path=self.tmp_path
        source=self.source

        p,cfg=source
        with self.assertRaisesRegex(ValueError,'row budget'):analyze(p,cfg,1,end_ms=END,row_limit=1)
        with self.assertRaisesRegex(ValueError,'hours'):analyze(p,cfg,673,end_ms=END)
        missing=tmp_path/'absent.db'
        with self.assertRaises(FileNotFoundError):analyze(missing,cfg,1,end_ms=END)
        assert not missing.exists()
        bad=copy.deepcopy(cfg);bad['managed_resources']['relationships']=[]
        with self.assertRaisesRegex(ValueError,'mapping'):policy(bad)
        bad['frigidaire_analysis']={'meter_device_id':'meter'}
        assert policy(bad)['meter_device_id']=='meter'
        with self.assertRaisesRegex(ValueError,'differs'):
            bad['devices'].append({'id':'other','type':'shelly_plug_gen4'})
            bad['managed_resources']['relationships']=[{'source':'other','target':'frig','kind':'supplies'}]
            policy(bad)
        empty=tmp_path/'empty';empty.mkdir()
        e=analyze(make_source(empty),cfg,1,end_ms=END)
        assert e['status']=='insufficient_data' and not e['runs']
        assert e['energy']['compressor_duty_pct'] is None
        cfg['electricity']={}
        assert analyze(p,cfg,1,end_ms=END)['runs'][0]['estimated_cost_usd'] is None


    def test_cache_revision_pagination_failure_and_config_scope(self):
        source=self.source

        p,cfg=source
        assert service.cached(p,cfg)['status']=='pending'
        key=service.source_key(p,cfg);cache=service.cache_path(p)
        report=analyze(p,cfg,24,end_ms=END)
        rev=service.publish(cache,key,report)
        summary=service.cached(p,cfg)
        assert summary['cache_status']=='ready'
        assert summary['revision']==rev and summary['run_count']==2 and 'runs' not in summary
        first=service.cached(p,cfg,offset=0,limit=1,revision=rev)
        assert first['next_offset']==1 and first['runs'][0]['run_id']==1
        last=service.cached(p,cfg,offset=1,limit=1,revision=rev)
        assert last['next_offset'] is None and last['runs'][0]['run_id']==2
        service.failure(cache,key,24,RuntimeError('private error detail'))
        summary=service.cached(p,cfg,now_ms=report['generated_at_ms']+2*900000+1)
        assert summary['last_error']=='RuntimeError' and summary['stale']
        assert summary['cache_status']=='attention' and summary['revision']==rev
        rev2=service.publish(cache,key,report)
        assert rev2!=rev and service.cached(p,cfg,offset=0,revision=rev)['status']=='revision_changed'
        cfg['electricity']['usd_per_kwh']=.3
        assert service.cached(p,cfg)['status']=='pending'
        cfg['frigidaire_analysis']={'enabled':False}
        assert service.cached(p,cfg)['status']=='disabled'
        with self.assertRaises(ValueError):service.cached(p,cfg,offset=-1)
        with self.assertRaises(ValueError):service.cached(p,cfg,offset=0,limit=201)


    def test_partial_publish_rolls_back_and_writer_lock(self):
        p,cfg=self.source
        report=analyze(p,cfg,24,end_ms=END)
        cache=service.cache_path(p);key=service.source_key(p,cfg)
        rev=service.publish(cache,key,report)
        broken=copy.deepcopy(report)
        broken['runs'][1]['energy_wh']=float('nan')
        with self.assertRaises(ValueError):
            service.publish(cache,key,broken)
        page=service.cached(p,cfg,offset=0,limit=10,revision=rev)
        assert page['revision']==rev and len(page['runs'])==2
        with service.writer_lock(cache):
            with self.assertRaises(BlockingIOError):
                service.refresh(p,cfg,24)
        assert service.cached(p,cfg)['revision']==rev

    def test_api_caches_only(self):
        source=self.source

        p,cfg=source
        r=analyze(p,cfg,24,end_ms=END)
        rev=service.publish(service.cache_path(p),service.source_key(p,cfg),r)
        def prohibited(*args,**kwargs):raise AssertionError('HTTP tried raw analysis')
        self.addCleanup(patch.stopall)
        patch.object(service,'analyze',prohibited).start()
        try:
            from rems.app import create_app, init_db
        except ModuleNotFoundError as exc:
            self.skipTest(f'Application dependency unavailable: {exc.name}')
        init_db(p,'compact')
        client=create_app(cfg,p).test_client()
        assert client.get('/api/frigidaire-analysis?hours=24').get_json()['run_count']==2
        assert client.get('/api/frigidaire-analysis?hours=1').status_code==400
        assert client.get('/api/frigidaire-analysis/runs?limit=201').status_code==400
        assert client.get('/api/frigidaire-analysis/runs?revision=old').status_code==409
        assert client.get('/api/frigidaire-analysis/runs?limit=1&revision='+rev).get_json()['next_offset']==1


    def test_worker_one_window_per_tick_and_respects_disabled(self):
        source=self.source

        p,cfg=source
        called=[]
        self.addCleanup(patch.stopall)
        patch.object(service,'cached',lambda *args,**kw:{'last_attempt_ms':None}).start()
        patch.object(service,'refresh',lambda path,config,hours:called.append(hours)).start()
        class Stop:
            n=0
            def wait(self,seconds):
                self.n+=1
                return self.n>=4
            def is_set(self):return self.n>=4
        service.serve(p,cfg,Stop(),initial_delay=0,tick=0)
        assert called==[24,168,672]
        cfg['frigidaire_analysis']={'enabled':False}
        service.serve(p,cfg,Stop(),initial_delay=0,tick=0)
        assert called==[24,168,672]
