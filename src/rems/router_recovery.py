from .command_policy import commands_enabled
"""Opt-in, single-attempt router WAN recovery using a dedicated local Shelly plug."""
from contextlib import nullcontext
from .command_arbitration import reserve
import ipaddress
import requests
import json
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
    base = f"http://{target.endpoint}/rpc/"
    status = get(base + 'Switch.GetStatus', params={'id': 0}, timeout=5, allow_redirects=False)
    if status.status_code != 200 or status.json().get('output') is not True:
        raise RuntimeError('Router plug relay ON not verified; refusing power cycle')
    with reserve(arbitration_path, target) if arbitration_path is not None else nullcontext():
        if identity_service.verify(plug_id) != target:
            raise IdentityError('Router plug identity or endpoint changed before dispatch')
        if not commands_enabled(config):
            raise RuntimeError('Device commands are disabled')
        # Device-side timer restores power independently of REMS and Wi-Fi.
        detail = {'logical_id': plug_id, 'namespace': target.namespace,
                  'vendor_id': target.vendor_id, 'endpoint': target.endpoint}
        try:
            response = post(base + 'Switch.Set', json={'id': 0, 'on': False,
                           'toggle_after': int(cfg.get('power_off_seconds', 15))},
                            timeout=5, allow_redirects=False)
            if response.status_code != 200 or not isinstance(response.json().get('was_on'), bool):
                raise RuntimeError('Router command acknowledgement not verified')
        except (requests.RequestException, ValueError, RuntimeError, AttributeError) as exc:
            raise RouterCommandUncertain(json.dumps(detail)) from exc
        return json.dumps(detail)



class RouterCommandUncertain(RuntimeError):
    """Dispatch may have occurred; never retry in this incident."""
