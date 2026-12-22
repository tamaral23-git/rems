from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from rems.adapters.shelly import MeterSamples
from rems.adapters.shelly_diagnostics import recovery_candidate
from rems.device_identity import VerifiedTarget
from rems.meter_recovery import check_meter_recovery, history


def test_diagnostic_recovery(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path/'test.db'
    config = {'commands_enabled':True,'meter_recovery':{'enabled':True,'device_ids':['p']},'devices':[{'id':'p','enabled':True,'type':'shelly_plug_gen4'}]}
    bad = {'state':'warning','issues':['clock_offset','sync_timestamp_ahead','energy_timestamp_ahead'],'status_evidence':{'sys':{'uptime':500}}}
    good = {'state':'no_anomaly_detected','issues':[],'status_evidence':{'sys':{'uptime':30}}}
    calls=[]
    def tick(t, evidence, cached=bad):
        samples=MeterSamples([('switch_output',0,'bool'),('power_w',0,'W'),('energy_wh_counter',10,'Wh')]); samples.diagnostics=evidence
        check_meter_recovery(config,path,{'state':'online','router_reachable':True,'wan_successes':3,'wan_attempts':3,'checked_at':t.isoformat()},identity_service=SimpleNamespace(verify=lambda did:VerifiedTarget(did,'shelly:hardware-id','test','192.168.1.5')),now=t,detect=lambda *a:[{'device_id':'p','suspected_frozen':False}],read=lambda d:samples,reboot=lambda d:calls.append(d),diagnostics=lambda did:cached)
    tick(now,good)
    assert not calls
    tick(now,bad)
    assert len(calls)==1 and 'diagnostic:' in history(path)[0]['detail']
    tick(now+timedelta(seconds=60),good)
    assert history(path)[0]['outcome']=='recovered'
    assert 'verified:' in history(path)[0]['detail']
    tick(now+timedelta(seconds=120),bad)
    assert len(calls)==1


def test_offset_alone_not_candidate():
    assert not recovery_candidate({'issues':['clock_offset']})
    assert not recovery_candidate({'issues':['zero_meter_with_time_fault','clock_offset']})
