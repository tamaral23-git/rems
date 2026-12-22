"""C.2 transport registry. Internal only; callers must authorize and reserve before dispatch.
No production caller is enabled until C.3. Registration grants no authority.
"""
from dataclasses import dataclass
from types import MappingProxyType
from datetime import datetime, timezone
import ipaddress
import requests
from .operational_contract import Action, ActionRequest, ActionEvidence, Outcome
from .device_identity import VerifiedTarget

@dataclass(frozen=True)
class OperationalHandler:
    kind: str
    namespace: str
    action: Action
    dispatch: object

class TransportBlocked(RuntimeError):
    """Preflight refused before any mutation."""


class OperationalHandlers:
    def __init__(self, handlers):
        entries = {}
        for h in handlers:
            if not isinstance(h, OperationalHandler) or not h.kind or not h.namespace or not isinstance(h.action, Action) or not callable(h.dispatch):
                raise ValueError('Invalid operational handler')
            key = (h.kind, h.action)
            if key in entries:
                raise ValueError('Duplicate operational handler')
            entries[key] = h
        self.entries = MappingProxyType(entries)

    def dispatch(self, kind, request, target, *, clock=lambda: datetime.now(timezone.utc).isoformat()):
        if not isinstance(request, ActionRequest):
            raise ValueError('Invalid request')
        h = self.entries.get((kind, request.action))
        if h is None or not isinstance(target, VerifiedTarget) or target.logical_id != request.target_id or target.namespace != h.namespace or not target.vendor_id:
            return ActionEvidence(request, Outcome.BLOCKED, clock(), 'Unsupported action or mismatched target')
        try:
            acknowledged = h.dispatch(request, target) is True
        except TransportBlocked as exc:
            return ActionEvidence(request, Outcome.BLOCKED, clock(), str(exc))
        except Exception:
            acknowledged = False  # transport may have acted; never retry here
        return ActionEvidence(request, Outcome.ACKNOWLEDGED if acknowledged else Outcome.UNCERTAIN,
                              clock(), 'Transport acknowledged' if acknowledged else 'Dispatch not confirmed', target.namespace, target.vendor_id)


def shelly_handlers(*, get=None, post=None, reboot=None):
    get = get or requests.get
    post = post or requests.post
    def send(request, target):
        address = ipaddress.IPv4Address(target.endpoint)
        if not any(address in ipaddress.IPv4Network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise TransportBlocked('Nonlocal endpoint')
        base = f'http://{address}/rpc/'
        opts = dict(timeout=5, allow_redirects=False)
        if request.action is Action.REBOOT:
            if reboot is not None:
                return reboot(target) is not False
            return get(base+'Shelly.Reboot', **opts).status_code == 200
        payload = {'id': 0, 'on': request.relay_on}
        if request.action is Action.TIMED_CYCLE:
            try:
                status = get(base+'Switch.GetStatus', params={'id': 0}, **opts)
                if status.status_code != 200 or status.json().get('output') is not True:
                    raise ValueError('Relay not ON')
            except Exception as exc:
                raise TransportBlocked('Router plug relay ON not verified; refusing power cycle') from exc
            payload = {'id': 0, 'on': False, 'toggle_after': request.restore_after_seconds}
        response = post(base+'Switch.Set', json=payload, **opts)
        return response.status_code == 200 and isinstance(response.json().get('was_on'), bool)
    return tuple(OperationalHandler('shelly_plug_gen4', 'shelly:hardware-id', a, send) for a in Action)
