from types import SimpleNamespace
from rems.authoritative_schedule import Schedule
from rems.operational_contract import Outcome

class Service:
    def __init__(self):
        self.calls=[]
        self.result=Outcome.VERIFIED
    def execute(self, request):
        self.calls.append(request)
        return SimpleNamespace(outcome=self.result)
    def observe_relay(self, device):
        return True

def test_phase_restart_and_no_catchup(tmp_path):
    t=[10000]; service=Service(); path=tmp_path/'db'
    s=Schedule(path,service,lambda:t[0]); s.tick(); assert not service.calls
    s.resume(); s.tick(); s.tick(); assert len(service.calls)==1 and service.calls[0].relay_on
    t[0]+=3*3600
    s=Schedule(path,service,lambda:t[0]); s.tick(); assert len(service.calls)==2 and not service.calls[-1].relay_on

def test_suspend_and_resume(tmp_path):
    t=[10000]; service=Service(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); s.suspend(); t[0]+=3600; s.tick(); assert len(service.calls)==1
    s.resume(); s.tick(); assert len(service.calls)==2

def test_failure_suspends(tmp_path):
    t=[10000]; service=Service(); service.result=Outcome.UNVERIFIED
    s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); t[0]+=3600; s.tick(); assert len(service.calls)==1 and s.status()[1]

def test_pending_restart_readonly(tmp_path):
    service=Service(); s=Schedule(tmp_path/'db',service,lambda:10000); s.resume()
    with s.connect() as db:
        db.execute("INSERT INTO attempts VALUES(0,'old',1,'pending')")
        db.execute('UPDATE schedule SET last_phase=0')
    s.tick(); assert not service.calls and s.status()[1] and s.status()[3]=='restart_observed_compliant'

def test_clock_regression(tmp_path):
    t=[10000]; service=Service(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); t[0]-=3600; s.tick(); assert s.status()[1] and len(service.calls)==1

class RecoveryService(Service):
    def __init__(self):
        super().__init__(); self.observed=False; self.detail='Physical device five-minute cooldown active'
    def execute(self, request):
        self.calls.append(request)
        if self.result is Outcome.VERIFIED:
            self.observed=request.relay_on
        return SimpleNamespace(outcome=self.result,detail=self.detail)
    def observe_relay(self, device):
        return self.observed

def test_cooldown_recovery_preserves_anchor_and_history(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume()
    service.result=Outcome.BLOCKED; s.tick(); assert s.status()==(10000,0,0,'deferred_arbitration')
    t[0]+=207; service.result=Outcome.VERIFIED; s.tick(); assert s.status()==(10000,0,0,'verified')
    with s.connect() as db:
        assert db.execute('SELECT outcome FROM attempts').fetchone()[0]=='blocked_before_dispatch'
        assert db.execute('SELECT outcome FROM recovery_attempts').fetchone()[0]=='verified'
    t[0]=13600; s.tick(); assert not service.calls[-1].relay_on

def test_manual_recover_legacy_block(tmp_path):
    service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:10000); s.resume()
    with s.connect() as db:
        db.execute("UPDATE schedule SET suspended=1,last_phase=0,outcome='blocked_before_dispatch'")
    assert s.recover(); s.tick(); assert s.status()==(10000,0,0,'verified')
    s.suspend(); assert not s.recover()

def test_non_arbitration_block_suspends(tmp_path):
    service=RecoveryService(); service.result=Outcome.BLOCKED; service.detail='Action not authorized'
    s=Schedule(tmp_path/'db',service,lambda:10000); s.resume(); s.tick(); assert s.status()[1]

def test_recovery_recalculates_phase(tmp_path):
    t=[10000]; service=RecoveryService(); service.result=Outcome.BLOCKED
    s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); t[0]+=3600
    s.tick(); assert s.status()==(10000,0,1,'recovery_observed_compliant'); assert len(service.calls)==1

def test_configure_unequal_and_preserve_history(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick()
    t[0]+=100; assert s.configure(7200,3600,1); s.tick(); assert len(service.calls)==1
    assert s.details()['next_transition']==17200
    t[0]=17200; s.tick(); assert not service.calls[-1].relay_on
    t[0]+=3600; s=Schedule(tmp_path/'db',service,lambda:t[0]); s.tick(); assert service.calls[-1].relay_on
    with s.connect() as db:
        assert db.execute('SELECT count(*) FROM schedule_configs').fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM attempts').fetchone()[0]==3
    assert not s.configure(3600,3600,1)

def test_configure_during_off_preserves_state(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); t[0]+=3600; s.tick()
    assert s.configure(7200,1800,1); s.tick(); assert len(service.calls)==2
    assert s.details()['next_transition']==15400
    s.suspend(); assert not s.configure(3600,3600,2)


import pytest

@pytest.mark.parametrize("running,elapsed,on,off,expected_running,remaining", [
    (True,1200,7200,3600,True,6000),
    (True,1200,1800,3600,True,600),
    (True,1200,600,3600,False,3600),
    (True,1200,1200,3600,False,3600),
    (False,1200,7200,3600,False,2400),
    (False,1200,3600,7200,False,6000),
    (False,1200,3600,1800,False,600),
    (False,1200,3600,600,True,3600),
    (False,1200,3600,1200,True,3600),
])
def test_edit_preserves_elapsed_or_transitions(tmp_path,running,elapsed,on,off,expected_running,remaining):
    t=[10000]; service=RecoveryService(); path=tmp_path/'db'
    s=Schedule(path,service,lambda:t[0]); s.resume(); s.tick()
    if not running:
        t[0]+=3600; s.tick()
    t[0]+=elapsed; count=len(service.calls)
    assert s.configure(on,off,1)
    s=Schedule(path,service,lambda:t[0]); s.tick(); s.tick()
    assert service.observed == expected_running
    assert len(service.calls)==count+int(running!=expected_running)
    assert s.details()['next_transition']==t[0]+remaining
    assert s.details()['revision']==2
    t[0]+=remaining; s.tick(); assert service.observed != expected_running

def test_independent_device_schedules(tmp_path):
    t=[10000]; service=RecoveryService(); path=tmp_path/'db'
    lv=Schedule(path,service,lambda:t[0]); br=Schedule(path,service,lambda:t[0],device_id='shelly-vornado-br')
    lv.resume(); lv.tick(); br.tick(); assert len(service.calls)==1
    assert br.details()['anchor'] is None
    assert br.activate(7200,3600,1); assert not br.activate(7200,3600,1)
    service.observed=False; br.tick(); assert service.calls[-1].target_id=='shelly-vornado-br'
    assert service.calls[0].request_id!=service.calls[-1].request_id
    assert lv.details()['on_seconds']==3600 and br.details()['on_seconds']==7200
    lv.suspend(); t[0]+=7200; br.tick(); assert service.calls[-1].target_id=='shelly-vornado-br' and not service.calls[-1].relay_on
    assert lv.status()[1] and not br.status()[1]
    restarted=Schedule(path,service,lambda:t[0],device_id='shelly-vornado-br'); assert restarted.details()['revision']==2

def test_override_expiry_preserves_phase(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick()
    assert s.override('override',False,15); s.tick(); assert not service.observed
    assert s.details()['override']['outcome']=='verified'
    t[0]+=900; s.tick(); assert service.observed and s.details()['override'] is None
    assert s.details()['anchor']==10000 and s.details()['next_transition']==13600

def test_override_restart_and_resume(tmp_path):
    t=[10000]; service=RecoveryService(); path=tmp_path/'db'; s=Schedule(path,service,lambda:t[0]); s.resume(); s.tick()
    assert s.override('override',False); s.tick(); count=len(service.calls)
    s=Schedule(path,service,lambda:t[0]); s.tick(); assert len(service.calls)==count
    t[0]+=3700; assert s.override('resume'); s.tick(); assert not service.observed and s.details()['phase']==1

def test_override_pending_fails_closed(tmp_path):
    service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:10000); s.resume(); s.tick(); assert s.override('override',False)
    with s.connect() as db: db.execute("UPDATE override_state SET outcome='pending'")
    count=len(service.calls); s.tick(); assert len(service.calls)==count and s.details()['suspended']; assert not s.override('resume'); assert s.recover()

def test_override_suspend_and_cooldown(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick(); assert s.override('override',False,15)
    service.result=Outcome.BLOCKED; s.tick(); assert s.details()['override']['outcome']=='deferred'
    t[0]+=300; service.result=Outcome.VERIFIED; s.tick(); assert not service.observed
    assert s.override('suspend'); t[0]+=7200; s.tick(); assert not service.observed and s.details()['suspended']
    assert s.override('resume'); s.tick(); assert service.observed


def test_resume_records_verification_once_after_restart(tmp_path):
    t=[10000]; service=RecoveryService(); path=tmp_path/'db'
    s=Schedule(path,service,lambda:t[0]); s.resume(); s.tick()
    assert s.override('override',False); s.tick()
    assert s.override('resume')
    assert s.details()['resume_pending']
    s=Schedule(path,service,lambda:t[0]); s.tick(); s.tick()
    d=s.details()
    assert not d['resume_pending'] and d['next_transition']==13600
    assert [(r[1],r[4]) for r in d['override_history']].count(('resume','verified'))==1
    assert not s.override('resume')


def test_override_cooldown_deadline_persists_and_no_repeated_dispatch(tmp_path):
    t=[10000]; service=RecoveryService()
    original=service.execute
    def execute(request):
        evidence=original(request); evidence.retry_at=10300
        return evidence
    service.execute=execute
    path=tmp_path/'db'; s=Schedule(path,service,lambda:t[0]); s.resume(); s.tick()
    assert s.override('override',False)
    service.result=Outcome.BLOCKED; s.tick()
    assert s.details()['retry_at']==10300
    count=len(service.calls)
    t[0]+=100; s=Schedule(path,service,lambda:t[0]); s.tick()
    assert len(service.calls)==count
    assert not s.recover()
    t[0]=10300; service.result=Outcome.VERIFIED; s.tick()
    assert s.details()['override']['outcome']=='verified'
    assert s.details()['retry_at'] is None


def test_expiry_audit_and_separate_device_override(tmp_path):
    class Independent(RecoveryService):
        def __init__(self):
            super().__init__(); self.observed_by={}
        def observe_relay(self,device):
            return self.observed_by.get(device,False)
        def execute(self,request):
            self.calls.append(request); self.observed_by[request.target_id]=request.relay_on
            return SimpleNamespace(outcome=Outcome.VERIFIED)
    t=[10000]; service=Independent(); path=tmp_path/'db'
    lv=Schedule(path,service,lambda:t[0]); br=Schedule(path,service,lambda:t[0],device_id='shelly-vornado-br')
    lv.resume(); br.resume(); lv.tick(); br.tick()
    assert lv.override('override',False,15); lv.tick(); br.tick()
    assert lv.details()['override'] and not br.details()['override']
    t[0]+=900; lv.tick(); br.tick()
    assert lv.details()['next_transition']==br.details()['next_transition']==13600
    assert ('resume','verified') in [(r[1],r[4]) for r in lv.details()['override_history']]
    assert not br.details()['override_history']


def test_long_override_can_reconcile_new_cooldown_and_unavailable_observation(tmp_path):
    t=[10000]; service=RecoveryService(); s=Schedule(tmp_path/'db',service,lambda:t[0]); s.resume(); s.tick()
    assert s.override('override',False); s.tick()
    t[0]+=3600; service.observed=True; service.result=Outcome.BLOCKED; s.tick()
    assert s.details()['override']['outcome']=='deferred'
    t[0]+=300; service.result=Outcome.VERIFIED; s.tick()
    assert s.details()['override']['outcome']=='verified'
    t[0]+=30; service.observed=None; s.tick()
    assert s.details()['override']['outcome']=='unavailable'
    t[0]+=900; s.tick()
    assert s.details()['override']['outcome']=='failed' and s.details()['suspended']
