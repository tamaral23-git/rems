"""Authorized dispatch boundary; no scheduling or implicit retries."""
from datetime import datetime, timezone
import sqlite3
from contextlib import contextmanager, nullcontext
from .command_arbitration import reserve, ArbitrationBlocked
from .device_identity import IdentityError
from .operational_contract import Action, ActionEvidence, Outcome
from .operational_handlers import OperationalHandlers, shelly_handlers
from .adapters.shelly import read_device


def now():
    return datetime.now(timezone.utc).isoformat()


class AuthorizationBlocked(RuntimeError):
    pass


@contextmanager
def authorized_dispatch(path, identity, target, logical_id, authorize):
    """Shared physical dispatch boundary; callers retain incident evidence."""
    with reserve(path, target) if path is not None else nullcontext():
        if target.logical_id != logical_id or identity.verify(logical_id) != target:
            raise IdentityError('Identity changed before dispatch')
        if not authorize():
            raise AuthorizationBlocked('Authorization withdrawn')
        yield


class OperationalService:
    def __init__(self, path, devices, identity, authorize, *, handlers=None, read=read_device):
        self.path, self.devices, self.identity = path, devices, identity
        self.authorize, self.read = authorize, read
        self.handlers = handlers if handlers is not None else OperationalHandlers(shelly_handlers())

    def observe_relay(self, device_id):
        device = self.devices[device_id]
        target = self.identity.verify(device_id)
        metrics = self.read({**device, 'host':target.endpoint, 'expected_identity':target.vendor_id})
        values = [v for k,v,u in metrics if k == 'switch_output' and u == 'bool']
        if len(values) != 1 or values[0] not in (0,1) or self.identity.verify(device_id) != target:
            raise ValueError('Relay observation unavailable')
        return bool(values[0])

    def execute(self, request):
        """Caller supplies trusted policy, not a requester string as credentials."""
        device = self.devices.get(request.target_id)
        def blocked(detail, retry_at=None):
            return ActionEvidence(request, Outcome.BLOCKED, now(), detail, retry_at=retry_at)
        if not device or not device.get('enabled') or not self.authorize(request, device):
            return blocked('Action not authorized')
        # Existing audit schema; persist intent before any possible dispatch.
        with sqlite3.connect(self.path, timeout=15) as db:
            audit_id = db.execute('INSERT INTO command_audit(at,device_id,action,outcome,detail) VALUES(?,?,?,?,?)',
                (now(), request.target_id, request.action.value, 'verifying', 'Request '+request.request_id+'; dispatch pending')).lastrowid
        def finish(evidence):
            with sqlite3.connect(self.path, timeout=15) as db:
                db.execute('UPDATE command_audit SET outcome=?,detail=? WHERE id=?',
                    (evidence.outcome.value, f'{request.request_id}; {evidence.physical_id or "unverified"}; {evidence.detail}; {evidence.verification_reference or ""}', audit_id))
            return evidence
        try:
            target = self.identity.verify(request.target_id)
            with authorized_dispatch(self.path, self.identity, target, request.target_id,
                                     lambda: device.get('enabled') and self.authorize(request, device)):
                evidence = self.handlers.dispatch(device['type'], request, target)
                finish(evidence)
                if request.action is not Action.SET_RELAY or evidence.outcome is Outcome.BLOCKED:
                    return finish(evidence)
                # Separate fresh status RPC, never infer relay state from acknowledgement.
                try:
                    if self.identity.verify(request.target_id) != target:
                        raise IdentityError('Identity changed after dispatch')
                    metrics = self.read({**device, 'host':target.endpoint, 'expected_identity':target.vendor_id})
                    values = [v for k,v,u in metrics if k == 'switch_output' and u == 'bool']
                    if len(values) != 1 or values[0] not in (0,1):
                        raise ValueError('Relay observation unavailable')
                    if self.identity.verify(request.target_id) != target:
                        raise IdentityError('Identity changed during readback')
                except Exception:
                    return finish(ActionEvidence(request, Outcome.UNVERIFIED, now(), 'Fresh relay readback unavailable; no retry', target.namespace, target.vendor_id))
                stamp = now()
                return finish(ActionEvidence(request, Outcome.VERIFIED if bool(values[0]) == request.relay_on else Outcome.FAILED,
                    stamp, f'Observed relay={values[0]} (state compliance, not causal proof); requested={request.relay_on}; transport={evidence.outcome.value}', target.namespace, target.vendor_id, f'command_audit:{audit_id}:direct-relay:{stamp}'))
        except (IdentityError, ArbitrationBlocked, AuthorizationBlocked) as exc:
            return finish(blocked(str(exc), getattr(exc, "retry_at", None)))


def dispatch_reboot(device, target, request_id, requester, reboot):
    """Registry transport for already-authorized incident callers."""
    from .operational_contract import ActionRequest
    request = ActionRequest(str(request_id), target.logical_id, Action.REBOOT, now(), requester, 'Device recovery')
    handlers = OperationalHandlers(shelly_handlers(reboot=lambda verified: reboot({**device, 'host':verified.endpoint, 'expected_identity':verified.vendor_id})))
    return handlers.dispatch(device['type'], request, target)
