"""E4.2b evidence, common coverage, historical phase, and cache regressions."""
import copy
import sqlite3
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from test_frigidaire_analysis import START, END, MIN, source, obs
from rems.joint_analysis import (
    analyze, policy, Segment, overlap, schedule_segments, schedule_comparison,
    schedule_path, environmental_change
)
from rems import joint_analysis_service as service
from rems.frigidaire_analysis_service import cache_path as frig_cache_path

LV='shelly-vornado-lv'
BR='shelly-vornado-br'


def config_with_fans(cfg):
    cfg=copy.deepcopy(cfg)
    for key,dev,target,room in [('living_room',LV,'vornado-lv','Living Room'),
                                ('bedroom',BR,'vornado-br','Bedroom')]:
        cfg['devices'].append({'id':dev,'type':'shelly_plug_gen4','room':room,'label':target,'enabled':True})
        cfg['managed_resources']['relationships'].append({'source':dev,'target':target,'kind':'supplies'})
    cfg['managed_resources']['resources']=[
        {'id':'vornado-lv','category':'appliance','label':'LV Vornado'},
        {'id':'vornado-br','category':'appliance','label':'BR Vornado'}]
    return cfg


def fan_ticks(db,dev,powers,minutes=None,relays=None,counters=True):
    minutes=list(range(5,5+len(powers))) if minutes is None else minutes
    counter=100.
    for i,(m,w) in enumerate(zip(minutes,powers)):
        t=START+m*MIN
        if i:counter+=(powers[i-1]+w)/2*(m-minutes[i-1])/60
        obs(db,dev,'power_w',w,'W',t,'shelly_plug_gen4')
        obs(db,dev,'switch_output',int(w>0) if relays is None else relays[i],'bool',t,'shelly_plug_gen4')
        if counters:obs(db,dev,'energy_wh_counter',counter,'Wh',t,'shelly_plug_gen4')


class TestJointAnalysis(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[1]/'data'/'investigations'/'E4'
        root.mkdir(parents=True,exist_ok=True)
        tmp=tempfile.TemporaryDirectory(prefix='test-joint-',dir=root)
        self.addCleanup(tmp.cleanup)
        self.p,cfg=source(Path(tmp.name));self.cfg=config_with_fans(cfg)
        with sqlite3.connect(self.p) as db:
            fan_ticks(db,LV,[0,12,12,12,0,0,12,12,0])
            fan_ticks(db,BR,[8,8,0,0,8,8,0,0,8])

    def result(self):
        return analyze(self.p,self.cfg,1,end_ms=END)

    def test_independent_meter_energy_and_common_reconciliation(self):
        before=sha256(self.p.read_bytes()).digest()
        r=self.result()
        assert sha256(self.p.read_bytes()).digest()==before
        assert r['status']=='observed'
        assert r['environmental_response']['version']=='environmental-response-v1'
        assert 'living_room' in r['response_detail']
        lv,br,fr=(r['meters'][k] for k in ('living_room','bedroom','frigidaire'))
        self.assertAlmostEqual(lv['energy_kwh'],.001)
        self.assertAlmostEqual(lv['active_hours'],5/60)
        self.assertAlmostEqual(br['energy_kwh'],8*4/60/1000)
        self.assertAlmostEqual(br['active_hours'],4/60)
        assert lv['median_running_sample_power_w']==12 and br['median_running_sample_power_w']==8
        assert lv['runs']['complete_runs']==2
        assert fr['runs']['complete_runs']==2
        total=r['combined']['total']
        self.assertAlmostEqual(r['coverage']['observed_hours'],8/60)
        self.assertAlmostEqual(total['energy_kwh'],lv['energy_kwh']+br['energy_kwh']+fr['energy_kwh'])
        for category in ('by_operating_state','by_fan_pattern','by_setting','by_setting_and_fans','by_frigidaire_cloud_state','by_setting_and_cloud_state','daily','by_local_time_block'):
            self.assertAlmostEqual(sum(x['energy_kwh'] for x in r['combined'][category]),total['energy_kwh'])
            self.assertAlmostEqual(sum(x['observed_hours'] for x in r['combined'][category]),total['observed_hours'])
        self.assertAlmostEqual(total['cost_usd'],total['energy_kwh']*.5)
        self.assertAlmostEqual(total['both_rooms_in_baseline_pct'],100)
        assert total['environment']['living_room']['mean_absolute_humidity_g_m3']>16
        run=next(x for x in r['runs'] if x['role']=='living_room')
        self.assertAlmostEqual(run['duration_minutes'],3)
        assert run['start_bracket_ms']==(START+5*MIN,START+6*MIN)

    def test_compressor_and_full_cycle_overlap(self):
        r=self.result()
        c=[x for x in r['runs'] if x['role']=='frigidaire']
        assert len(c)==2
        assert c[0]['complete'] and c[0]['joint']['eligible_for_comparison']
        self.assertAlmostEqual(c[0]['joint']['coverage_pct'],100)
        self.assertAlmostEqual(c[0]['joint']['energy_wh_by_device']['frigidaire'],c[0]['energy_wh'])
        cycle=c[0]['full_cycle_joint']
        self.assertAlmostEqual(cycle['duration_minutes'],4)
        self.assertAlmostEqual(cycle['coverage_pct'],100)
        assert cycle['same_stable_setting'] and cycle['eligible_for_comparison']
        assert cycle['energy_wh_by_device']['frigidaire']>c[0]['energy_wh']
        assert r['combined']['full_cycle_summary']['full_cycles']==1
        assert sum(x['cycles'] for x in r['combined']['full_cycle_comparison'])==1
        assert 'full_cycle_joint' not in c[1]

    def test_missing_meter_gap_not_off_or_imputed(self):
        with sqlite3.connect(self.p) as db:
            db.execute('DELETE FROM observations WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE device_id=?) AND observed_at_ms BETWEEN ? AND ?',(BR,START+7*MIN,START+10*MIN))
        r=self.result()
        self.assertAlmostEqual(r['coverage']['observed_hours'],3/60)
        assert r['meters']['bedroom']['gap_count']==1
        self.assertAlmostEqual(r['meters']['living_room']['observed_hours'],8/60)
        assert r['combined']['total']['energy_kwh']<sum(x['energy_kwh'] for x in r['meters'].values())
        c=next(x for x in r['runs'] if x['role']=='frigidaire')
        assert not c['joint']['eligible_for_comparison']
        assert not c['full_cycle_joint']['eligible_for_comparison']
        assert c['full_cycle_joint']['coverage_pct']<95
        # Missing entire meter: preserve individual evidence but no joint claims.
        with sqlite3.connect(self.p) as db:
            db.execute('DELETE FROM observations WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE device_id=?)',(BR,))
        r=self.result()
        assert r['status']=='insufficient_data' and r['coverage']['observed_hours']==0
        assert r['combined']['total']['both_rooms_in_baseline_pct'] is None
        assert r['meters']['living_room']['energy_kwh']>0

    def test_counter_reset_does_not_erase_fan_power_and_bad_duplicate_breaks(self):
        with sqlite3.connect(self.p) as db:
            obs(db,LV,'energy_wh_counter',0,'Wh',START+7*MIN,'shelly_plug_gen4')
            db.execute('DELETE FROM observations WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE device_id=? AND metric=?)',(BR,'energy_wh_counter'))
        r=self.result()
        assert r['meters']['living_room']['counter']['negative_changes']==1
        assert r['meters']['bedroom']['counter']['valid_samples']==0
        self.assertAlmostEqual(r['meters']['living_room']['energy_kwh'],.001)
        self.assertAlmostEqual(r['coverage']['observed_hours'],8/60)
        with sqlite3.connect(self.p) as db:
            obs(db,LV,'power_w',12,'W',START+7*MIN,'shelly_plug_gen4','suspect')
        r=self.result()
        assert r['meters']['living_room']['invalid_or_unpaired_timestamps']==1
        assert r['meters']['living_room']['gap_count']==1
        self.assertAlmostEqual(r['coverage']['observed_hours'],6/60)

    def test_relay_on_low_power_not_running_and_contradictions_excluded(self):
        with sqlite3.connect(self.p) as db:
            obs(db,LV,'switch_output',1,'bool',START+5*MIN,'shelly_plug_gen4')
            obs(db,LV,'switch_output',0,'bool',START+7*MIN,'shelly_plug_gen4')
        r=self.result()
        lv=r['meters']['living_room']
        assert lv['relay_power_inconsistencies']==1
        assert lv['states']['powered_idle']['observed_hours']>0
        assert any(x['living_room_state']=='powered_idle' for x in r['combined']['by_operating_state'])

    def test_environment_asof_expiry_and_configurable_baseline(self):
        with sqlite3.connect(self.p) as db:
            db.execute("DELETE FROM observations WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE device_id='br') AND observed_at_ms<?",(START+12*MIN,))
        r=self.result()
        self.assertAlmostEqual(r['combined']['total']['environment']['bedroom']['observed_hours'],1/60)
        self.assertAlmostEqual(r['combined']['total']['both_rooms_observed_hours'],1/60)
        self.cfg['joint_analysis']={'baseline':{'temperature_c':[26,27],'relative_humidity_pct':[57,59]}}
        r=self.result()
        assert r['policy']['baseline_origin']=='configured'
        assert r['combined']['total']['both_rooms_in_baseline_pct']==0
        assert r['combined']['total']['environment']['living_room']['absolute_humidity_deviation_g_m3_hours']>0
        assert environmental_change({'living_room':{'at_ms':10}}, {'living_room':{'at_ms':10}})=={}

    def test_cloud_appliance_state_separate_from_power_regime(self):
        from test_frigidaire_analysis import transition
        with sqlite3.connect(self.p) as db:
            transition(db,'applianceState','off',START+7*MIN,START+6*MIN)
        r=self.result()
        records={x['cloud_appliance_state']:x for x in r['combined']['by_frigidaire_cloud_state']}
        assert 'unknown' in records and 'reported_off' in records
        assert r['meters']['frigidaire']['runs']['complete_runs']==2
        assert r['combined']['total']['environment']['living_room']['temperature_in_band_pct']==100
        assert r['combined']['total']['environment']['living_room']['absolute_humidity_in_band_pct']==100

    def test_historical_schedule_and_known_override_exclusion(self):
        p=schedule_path(self.p,LV)
        with sqlite3.connect(p) as db:
            db.execute('CREATE TABLE schedule_configs(revision INTEGER PRIMARY KEY,effective_at REAL,anchor INTEGER,phase_base INTEGER,on_seconds INTEGER,off_seconds INTEGER)')
            db.execute('INSERT INTO schedule_configs VALUES(1,NULL,?,0,300,300)',((START+5*MIN)//1000,))
            db.execute('CREATE TABLE override_history(at REAL,event TEXT,outcome TEXT)')
            db.execute('INSERT INTO override_history VALUES(?,?,?)',((START+7*MIN)/1000,'override','requested'))
            db.execute('INSERT INTO override_history VALUES(?,?,?)',((START+9*MIN)/1000,'resume','verified'))
            db.execute('CREATE TABLE recovery_events(at REAL,event TEXT)')
        before=sha256(p.read_bytes()).digest()
        r=self.result();s=r['meters']['living_room']['schedule']
        assert sha256(p.read_bytes()).digest()==before
        assert s['status']=='observed' and s['revision_count']==1
        self.assertAlmostEqual(s['known_override_or_recovery_excluded_hours'],2/60)
        self.assertAlmostEqual(s['comparable_hours'],6/60)
        self.assertAlmostEqual(s['nominal_on_hours_on_comparable_intervals'],3/60)
        assert r['meters']['bedroom']['schedule']['status']=='unavailable'
        assert not schedule_path(self.p,BR).exists()
        # New phase anchor can be backdated; revision itself cannot.
        cfg=[(0,1,0,0,300000,300000),(360000,2,60000,4,600000,300000)]
        segs,_=schedule_segments(cfg,[],300000,480000)
        assert [(x.a,x.b,x.state) for x in segs]==[(300000,360000,'off'),(360000,480000,'on')]

    def test_policy_mapping_budget_and_predeclaration_flag(self):
        self.cfg['managed_resources']['relationships'][1]['effective_from']='2026-12-25T04:08:00+00:00'
        r=self.result()
        self.assertAlmostEqual(r['coverage']['outside_declared_mapping_hours'],3/60)
        assert next(x for x in r['runs'] if x['role']=='living_room')['outside_declared_meter_mapping_period']
        with self.assertRaisesRegex(ValueError,'row budget'):
            analyze(self.p,self.cfg,1,end_ms=END,row_limit=1)
        with self.assertRaises(ValueError):
            analyze(self.p,self.cfg,673,end_ms=END)
        bad=copy.deepcopy(self.cfg);bad['managed_resources']['relationships'].pop()
        with self.assertRaises(ValueError):policy(bad)
        bad=copy.deepcopy(self.cfg);bad['joint_analysis']={'baseline':{'relative_humidity_pct':[62,60]}}
        with self.assertRaises(ValueError):policy(bad)

    def test_overlap_exact_boundary(self):
        series=[[Segment(0,10,'on',10),Segment(10,15,'off',0)],
                [Segment(2,8,'on',6),Segment(12,20,'on',8)],
                [Segment(0,20,'compressor',20)]]
        slices=list(overlap(series))
        assert [(a,b) for a,b,_ in slices]==[(2,8),(12,15)]
        self.assertAlmostEqual(sum(s[0].energy(a,b) for a,b,s in slices),6)

    def test_cache_publication_pagination_rollback_and_shared_lock(self):
        assert service.cached(self.p,self.cfg)['status']=='pending'
        r=analyze(self.p,self.cfg,24,end_ms=END)
        key=service.source_key(self.p,self.cfg);p=service.cache_path(self.p)
        rev=service.publish(p,key,r)
        summary=service.cached(self.p,self.cfg)
        assert summary['cache_status']=='ready' and 'runs' not in summary
        assert summary['environmental_response']['version']=='environmental-response-v1' and 'response_detail' not in summary
        page=service.cached(self.p,self.cfg,offset=0,limit=1,revision=rev)
        assert page['next_offset']==1 and page['revision']==rev and len(page['runs'])==1
        broken=copy.deepcopy(r);broken['runs'][1]['energy_wh']=float('nan')
        with self.assertRaises(ValueError):service.publish(p,key,broken)
        assert service.cached(self.p,self.cfg)['revision']==rev
        with service.writer_lock(frig_cache_path(self.p)):
            with self.assertRaises(BlockingIOError):service.refresh(self.p,self.cfg,24)
        service.failure(p,key,24,RuntimeError('private'))
        assert service.cached(self.p,self.cfg)['cache_status']=='attention'
        assert service.cached(self.p,self.cfg)['revision']==rev
        new=service.publish(p,key,r)
        assert new!=rev and service.cached(self.p,self.cfg,offset=0,revision=rev)['status']=='revision_changed'
        self.cfg['joint_analysis']={'baseline':{'temperature_c':[27,28]}}
        assert service.cached(self.p,self.cfg)['status']=='pending'
        self.cfg['joint_analysis']={'enabled':False}
        assert service.cached(self.p,self.cfg)['status']=='disabled'

    def test_worker_one_window_and_disabled(self):
        called=[]
        class Stop:
            n=0
            def wait(self,seconds):self.n+=1;return self.n>=4
            def is_set(self):return self.n>=4
        with patch.object(service,'cached',lambda *a,**k:{'last_attempt_ms':None}),patch.object(service,'refresh',lambda p,c,h:called.append(h)):
            service.serve(self.p,self.cfg,Stop(),initial_delay=0,tick=0)
            assert called==[24,168,672]
            self.cfg['joint_analysis']={'enabled':False}
            service.serve(self.p,self.cfg,Stop(),initial_delay=0,tick=0)
            assert called==[24,168,672]

    def test_api_reads_cache_only(self):
        try:from rems.app import create_app,init_db
        except ModuleNotFoundError as exc:self.skipTest(f'Application dependency unavailable: {exc.name}')
        init_db(self.p,'compact')
        r=analyze(self.p,self.cfg,24,end_ms=END)
        rev=service.publish(service.cache_path(self.p),service.source_key(self.p,self.cfg),r)
        client=create_app(self.cfg,self.p).test_client()
        with patch.object(service,'analyze',side_effect=AssertionError('raw analysis invoked by HTTP')):
            assert client.get('/api/joint-analysis?hours=24').get_json()['run_count']==len(r['runs'])
            assert client.get('/api/joint-analysis?hours=1').status_code==400
            assert client.get('/api/joint-analysis/runs?limit=201').status_code==400
            assert client.get('/api/joint-analysis/runs?revision=old').status_code==409
            assert client.get('/api/joint-analysis/runs?limit=1&revision='+rev).get_json()['next_offset']==1


if __name__=='__main__':unittest.main()
