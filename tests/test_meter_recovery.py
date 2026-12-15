from datetime import datetime, timezone, timedelta
import sqlite3
from types import SimpleNamespace
from rems.device_identity import VerifiedTarget, IdentityError

def identity():
    return SimpleNamespace(verify=lambda did: VerifiedTarget(did, "shelly:hardware-id", "shelly-test", "192.168.1.5"))
from rems.meter_recovery import check_meter_recovery, history

def test_recovery(tmp_path):
    path=tmp_path/'test.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,metric TEXT,value REAL,observed_at TEXT)')
    config={'commands_enabled':True,'meter_recovery':{'enabled':True,'confirmation_seconds':300,'device_ids':['p']},'devices':[{'id':'p','enabled':True,'type':'shelly_plug_gen4'}]}
    start=datetime.now(timezone.utc).replace(microsecond=0)
    calls=[]
    def tick(minutes, online=True):
        now=start+timedelta(minutes=minutes)
        check_meter_recovery(config,path,{'state':'online' if online else 'wan_unreachable','router_reachable':True,'wan_successes':3,'wan_attempts':3,'checked_at':now.isoformat()},identity_service=identity(),now=now,detect=lambda *a:[{'device_id':'p','suspected_frozen':True,'energy_wh':10}],read=lambda d:[('switch_output',1,'bool'),('power_w',4,'W'),('energy_wh_counter',10,'Wh')],reboot=lambda d:calls.append(d['id']))
    for m in range(6): tick(m)
    assert calls==['p']
    for m in range(6,80): tick(m)
    assert calls==['p'] and history(path)[0]['outcome']=='unverified'
    with sqlite3.connect(path) as db:
        for m,v in [(80,10),(81,11)]: db.execute('INSERT INTO samples(device_id,metric,value,observed_at) VALUES(?,?,?,?)',('p','energy_wh_counter',v,(start+timedelta(minutes=m)).isoformat()))
    tick(81)
    assert history(path)[0]['outcome']=='recovered'
    for m in range(82,90): tick(m,False)
    assert calls==['p']

def test_immediate_recovery(tmp_path):
    path=tmp_path/'test.db'
    now=datetime.now(timezone.utc).replace(microsecond=0)
    cfg={'commands_enabled':True,'meter_recovery':{'enabled':True,'device_ids':['p']},'devices':[{'id':'p','enabled':True,'type':'shelly_plug_gen4'}]}
    calls=[]
    check_meter_recovery(cfg,path,{'state':'online','router_reachable':True,'wan_successes':3,'wan_attempts':3,'checked_at':now.isoformat()},identity_service=identity(),now=now,detect=lambda *a:[{'device_id':'p','suspected_frozen':True,'energy_wh':10}],read=lambda d:[('switch_output',1,'bool'),('power_w',4,'W'),('energy_wh_counter',10,'Wh')],reboot=lambda d:calls.append(d['id']))
    assert calls==['p']


def test_identity_dispatch_guards(tmp_path):
    now=datetime.now(timezone.utc).replace(microsecond=0)
    cfg={'commands_enabled':True,'meter_recovery':{'enabled':True,'device_ids':['p']},'devices':[{'id':'p','enabled':True,'type':'shelly_plug_gen4','host':'192.168.1.4'}]}
    network={'state':'online','router_reachable':True,'wan_successes':3,'wan_attempts':3,'checked_at':now.isoformat()}
    for mode in ('missing','mismatch','moved','valid'):
        reads=[]; calls=[]; checks=[]
        def verify(did):
            checks.append(did)
            if mode=='mismatch': raise IdentityError('mismatch')
            return VerifiedTarget(did,'shelly:hardware-id','shelly-test','192.168.1.6' if mode=='moved' and len(checks)>1 else '192.168.1.5')
        def read(d):
            reads.append(d)
            return [('switch_output',1,'bool'),('power_w',4,'W'),('energy_wh_counter',10,'Wh')]
        path=tmp_path/(mode+'.db')
        check_meter_recovery(cfg,path,network,identity_service=None if mode=='missing' else SimpleNamespace(verify=verify),now=now,detect=lambda *a:[{'device_id':'p','suspected_frozen':True,'energy_wh':10}],read=read,reboot=calls.append)
        row=history(path)[0]
        if mode=='valid':
            assert len(calls)==1 and calls[0]['host']=='192.168.1.5' and calls[0]['expected_identity']=='shelly-test'
            assert row['outcome']=='command_sent' and len(checks)==2
        else:
            assert not calls and row['outcome']=='identity_blocked' and row['attempted_at'] is None
            assert len(reads)==(1 if mode=='moved' else 0)


def test_master_disabled_blocks_meter_recovery(tmp_path):
    path = tmp_path/'master.db'
    now = datetime.now(timezone.utc)
    config = {'meter_recovery':{'enabled':True,'device_ids':['p']},'devices':[{'id':'p','enabled':True,'type':'shelly_plug_gen4'}]}
    calls = []
    check_meter_recovery(config,path,{'state':'online','router_reachable':True,'wan_successes':3,'wan_attempts':3,'checked_at':now.isoformat()},identity_service=identity(),now=now,detect=lambda *a:[{'device_id':'p','suspected_frozen':True,'energy_wh':10}],read=lambda d:calls.append('read'),reboot=lambda d:calls.append('reboot'))
    assert not calls
    assert history(path)[0]['attempted_at'] is None
