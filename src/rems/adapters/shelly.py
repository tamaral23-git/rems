"""Shelly Gen2+ RPC read-only adapter; verify endpoints/fields against device firmware."""
import requests
from .shelly_diagnostics import assess

class MeterSamples(list):
    """Backward-compatible samples with separate diagnostic evidence."""
    pass

class ShellyError(Exception):
    pass

def verify_identity(host, expected, timeout=4):
    try:
        response=requests.get(f'http://{host}/rpc/Shelly.GetDeviceInfo',timeout=timeout,allow_redirects=False)
        if response.status_code != 200:
            raise ShellyError('Hardware identity unavailable')
        info=response.json()
        if not isinstance(info,dict) or str(info.get('id','')).lower()!=expected or not info.get('mac'):
            raise ShellyError('Hardware identity mismatch')
    except (requests.RequestException,ValueError) as exc:
        raise ShellyError('Hardware identity verification failed') from exc


def read_device(device, timeout=4):
    host = device['host'].strip()
    if not host or any(c in host for c in '/?#@'):
        raise ShellyError('Invalid device host; use an IP address or hostname only')
    expected=device.get('expected_identity')
    if expected:
        verify_identity(host,expected,timeout)
    try:
        kwargs={'allow_redirects':False} if expected else {}
        response = requests.get(f'http://{host}/rpc/Shelly.GetStatus', timeout=timeout, **kwargs)
        if expected and response.status_code != 200:
            raise ShellyError('Verified device status unavailable')
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ShellyError(str(exc)) from exc
    metrics = MeterSamples()
    dtype = device['type']
    if dtype == 'shelly_ht_gen3':
        for section, key, metric, unit in (
            ('temperature:0', 'tC', 'temperature_c', 'C'),
            ('humidity:0', 'rh', 'relative_humidity_pct', '%'),
        ):
            value = data.get(section, {}).get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                metrics.append((metric, float(value), unit))
    elif dtype == 'shelly_plug_gen4':
        # Shelly Gen4 plug is expected to expose switch:0; confirm with actual response.
        metrics.diagnostics = assess(data)
        # Retain only relevant status sections, not network credentials.
        metrics.diagnostics["status_evidence"] = {k: data[k] for k in ("sys", "switch:0", "matter", "ble", "cloud") if k in data}
        metrics.diagnostics['status_evidence']['wifi'] = {'rssi': (data.get('wifi') or {}).get('rssi')}
        switch = data.get('switch:0', {})
        power = switch.get('apower')
        energy = (switch.get('aenergy') or {}).get('total')
        if isinstance(power, (int, float)) and not isinstance(power, bool):
            metrics.append(('power_w', float(power), 'W'))
        if isinstance(energy, (int, float)) and not isinstance(energy, bool):
            metrics.append(('energy_wh_counter', float(energy), 'Wh'))
        if isinstance(switch.get('output'), bool):
            metrics.append(('switch_output', int(switch['output']), 'bool'))
    else:
        raise ShellyError(f'Unsupported adapter: {dtype}')
    if not metrics:
        raise ShellyError(f'No recognized metrics in status for {dtype}; inspect firmware/schema')
    if expected:
        verify_identity(host,expected,timeout)
    return metrics


def reboot_device(device, timeout=5):
    """Send Shelly.Reboot, never toggle Switch.Set or relay power."""
    host = device.get('host', '').strip()
    if not host or any(c in host for c in '/?#@'):
        raise ShellyError('Invalid device host')
    if device.get('type') != 'shelly_plug_gen4':
        raise ShellyError('Only Shelly Gen4 plugs support this operation')
    try:
        response = requests.get(f'http://{host}/rpc/Shelly.Reboot', timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            raise ShellyError('Reboot RPC not acknowledged')
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ShellyError('Reboot RPC failed or disconnected') from exc
    return True
