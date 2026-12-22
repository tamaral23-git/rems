from .command_policy import commands_enabled
"""Opt-in, single-attempt router WAN recovery using a dedicated local Shelly plug."""
from .operational_service import authorized_dispatch
import ipaddress
import requests
import json
from uuid import uuid4
from .operational_service import now
from .operational_contract import Action, ActionRequest, Outcome
from .operational_handlers import OperationalHandlers, shelly_handlers
from .device_identity import IdentityError


def validate_recovery_config(config):
    cfg = config.get('network_monitoring', {})
    if not cfg.get('automatic_recovery_enabled', False):
        return
    if not cfg.get('enabled', False):
        raise ValueError('Router recovery requires network monitoring')
    plug_id = cfg.get('router_plug_device_id')
    matches = [d for d in config.get('devices', []) if d.get('id') == plug_id]
    if len(matches) != 1 or matches[0].get('type') != 'shelly_plug_gen4' or not matches[0].get('enabled'):
        raise ValueError('Router recovery requires one enabled dedicated Gen4 plug')
    try:
        ipaddress.IPv4Address(matches[0]['host'])
    except (KeyError, ValueError) as exc:
        raise ValueError('Router plug must have a valid IPv4 address') from exc
    if not 5 <= int(cfg.get('power_off_seconds', 15)) <= 30:
        raise ValueError('Router recovery power_off_seconds must be 5..30')


def cycle_router_power(config, *, identity_service=None, arbitration_path=None, get=requests.get, post=requests.post):
    """Only invoke after a confirmed WAN incident is atomically reserved."""
    if not commands_enabled(config):
        raise RuntimeError('Device commands are disabled')
    validate_recovery_config(config)
    cfg = config['network_monitoring']
    if not cfg.get('automatic_recovery_enabled', False):
        raise RuntimeError('Automatic router recovery disabled')
    plug_id = cfg['router_plug_device_id']
    if identity_service is None:
        raise IdentityError('Router identity service unavailable')
    target = identity_service.verify(plug_id)
    if target.logical_id != plug_id or target.namespace != 'shelly:hardware-id':
        raise IdentityError('Unexpected router plug identity')
    with authorized_dispatch(arbitration_path, identity_service, target, plug_id,
                             lambda: commands_enabled(config)):
        # Device-side timer restores power independently of REMS and Wi-Fi.
        detail = {'logical_id': plug_id, 'namespace': target.namespace,
                  'vendor_id': target.vendor_id, 'endpoint': target.endpoint}
        request = ActionRequest(str(uuid4()), plug_id, Action.TIMED_CYCLE, now(), 'router_recovery', 'Confirmed WAN incident', restore_after_seconds=int(cfg.get('power_off_seconds', 15)))
        result = OperationalHandlers(shelly_handlers(get=get, post=post)).dispatch('shelly_plug_gen4', request, target)
        if result.outcome is Outcome.BLOCKED:
            raise RuntimeError(result.detail)
        if result.outcome is not Outcome.ACKNOWLEDGED:
            raise RouterCommandUncertain(json.dumps(detail))
        return json.dumps(detail)



class RouterCommandUncertain(RuntimeError):
    """Dispatch may have occurred; never retry in this incident."""
