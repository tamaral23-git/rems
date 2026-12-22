import pytest
from rems.operational_contract import Action, ActionRequest, Outcome
from rems.operational_handlers import OperationalHandler, OperationalHandlers, shelly_handlers
from rems.device_identity import VerifiedTarget

STAMP='2026-12-15T00:00:00+00:00'
TARGET=VerifiedTarget('fan','shelly:hardware-id','physical','192.168.1.2')
def req(action=Action.REBOOT, **kwargs):
    return ActionRequest('1','fan',action,STAMP,'test','test',**kwargs)
def dispatch(reg, request, target=TARGET, kind='shelly_plug_gen4'):
    return reg.dispatch(kind,request,target,clock=lambda:STAMP)
class Response:
    status_code=200
    def json(self): return {'was_on':True,'output':True}

@pytest.mark.parametrize('action,kwargs,expected',[(Action.REBOOT,{},None),(Action.SET_RELAY,{'relay_on':False},{'id':0,'on':False}),(Action.SET_RELAY,{'relay_on':True},{'id':0,'on':True}),(Action.TIMED_CYCLE,{'restore_after_seconds':15},{'id':0,'on':False,'toggle_after':15})])
def test_transport(action,kwargs,expected):
    calls=[]
    def rpc(url,**kw):
        calls.append((url,kw)); return Response()
    result=dispatch(OperationalHandlers(shelly_handlers(get=rpc,post=rpc)),req(action,**kwargs))
    assert result.outcome is Outcome.ACKNOWLEDGED
    assert calls[-1][0].endswith('Shelly.Reboot' if expected is None else 'Switch.Set')
    assert calls[-1][1].get('json')==expected
    assert all(c[1]['allow_redirects'] is False for c in calls)
    assert len(calls)==(2 if action is Action.TIMED_CYCLE else 1)

def test_duplicate():
    h=shelly_handlers()[0]
    with pytest.raises(ValueError): OperationalHandlers([h,h])

@pytest.mark.parametrize('kind,target',[('unknown',TARGET),('shelly_plug_gen4',VerifiedTarget('other',TARGET.namespace,'physical',TARGET.endpoint)),('shelly_plug_gen4',VerifiedTarget('fan','wrong','physical',TARGET.endpoint))])
def test_blocked(kind,target):
    def forbidden(*a,**kw): pytest.fail('Unexpected dispatch')
    assert dispatch(OperationalHandlers(shelly_handlers(get=forbidden,post=forbidden)),req(),target,kind).outcome is Outcome.BLOCKED

def test_uncertain_no_retry():
    calls=[]
    def rpc(*a,**kw): calls.append(1); raise TimeoutError()
    assert dispatch(OperationalHandlers(shelly_handlers(get=rpc)),req()).outcome is Outcome.UNCERTAIN
    assert calls==[1]

def test_simulated():
    h=OperationalHandler('sim','sim:id',Action.REBOOT,lambda r,t:True)
    assert dispatch(OperationalHandlers([h]),req(),VerifiedTarget('fan','sim:id','x','sim'),'sim').outcome is Outcome.ACKNOWLEDGED


def test_router_preflight_blocks_without_mutation():
    class Off(Response):
        def json(self): return {'output':False}
    def forbidden(*a, **kw): pytest.fail('Unexpected mutation')
    result=dispatch(OperationalHandlers(shelly_handlers(get=lambda *a,**kw:Off(),post=forbidden)),req(Action.TIMED_CYCLE,restore_after_seconds=15))
    assert result.outcome is Outcome.BLOCKED


def test_reboot_registry_adapter():
    from rems.operational_service import dispatch_reboot
    calls=[]
    result=dispatch_reboot({'type':'shelly_plug_gen4','host':'old'},TARGET,1,'test',lambda device:calls.append(device))
    assert result.outcome is Outcome.ACKNOWLEDGED
    assert calls == [{'type':'shelly_plug_gen4','host':TARGET.endpoint,'expected_identity':TARGET.vendor_id}]
