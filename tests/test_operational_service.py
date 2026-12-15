import sqlite3
from unittest.mock import Mock
import pytest
from rems.operational_service import OperationalService, now
from rems.operational_contract import Action, ActionRequest, Outcome
from rems.operational_handlers import OperationalHandlers, OperationalHandler
from rems.device_identity import VerifiedTarget, IdentityError

@pytest.fixture
def setup(tmp_path):
    path=tmp_path/'db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE command_audit(id INTEGER PRIMARY KEY, at TEXT, device_id TEXT, action TEXT, outcome TEXT, detail TEXT)')
    target=VerifiedTarget('fan','test','physical','192.168.1.2')
    identity=Mock(); identity.verify.return_value=target
    send=Mock(return_value=True); read=Mock(return_value=[('switch_output',0,'bool')])
    policy=Mock(return_value=True)
    service=OperationalService(path,{'fan':{'enabled':True,'type':'test'}},identity,policy,handlers=OperationalHandlers([OperationalHandler('test','test',Action.SET_RELAY,send)]),read=read)
    request=ActionRequest('r','fan',Action.SET_RELAY,now(),'scheduler','test',relay_on=False)
    return service,request,identity,send,read,policy,target

def test_denied(setup):
    s,r,i,d,read,p,t=setup;p.return_value=False
    assert s.execute(r).outcome is Outcome.BLOCKED
    i.verify.assert_not_called();d.assert_not_called()

def test_verified_and_cooldown(setup):
    s,r,i,d,read,p,t=setup
    assert s.execute(r).outcome is Outcome.VERIFIED
    assert s.execute(r).outcome is Outcome.BLOCKED
    d.assert_called_once();read.assert_called_once()
    with sqlite3.connect(s.path) as db:
        assert db.execute('SELECT outcome FROM command_audit ORDER BY id').fetchall()==[('verified',),('blocked_before_dispatch',)]

def test_identity_change(setup):
    s,r,i,d,read,p,t=setup;i.verify.side_effect=[t,VerifiedTarget('fan','test','other',t.endpoint)]
    assert s.execute(r).outcome is Outcome.BLOCKED;d.assert_not_called()

def test_uncertain_verified(setup):
    s,r,i,d,read,p,t=setup;d.side_effect=TimeoutError
    assert s.execute(r).outcome is Outcome.VERIFIED;d.assert_called_once()

def test_readback_mismatch(setup):
    s,r,i,d,read,p,t=setup;read.return_value=[('switch_output',1,'bool')]
    assert s.execute(r).outcome is Outcome.FAILED

def test_readback_missing(setup):
    s,r,i,d,read,p,t=setup;read.return_value=[]
    assert s.execute(r).outcome is Outcome.UNVERIFIED

def test_revoked(setup):
    s,r,i,d,read,p,t=setup;p.side_effect=[True,False]
    assert s.execute(r).outcome is Outcome.BLOCKED;d.assert_not_called()
