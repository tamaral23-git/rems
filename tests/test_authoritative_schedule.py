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
