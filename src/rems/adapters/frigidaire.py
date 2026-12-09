"""Read-only Frigidaire cloud telemetry adapter. Never issues appliance commands."""
import json
import math
import re
from pathlib import Path

FIELDS = {
    'sensorHumidity': ('internal_humidity_pct', '%'),
    'targetHumidity': ('target_humidity_pct', '%'),
    'ambientTemperatureC': ('internal_temperature_c', 'C'),
}
STATE_FIELDS = ('applianceState', 'mode', 'fanSpeedSetting', 'waterTankFull', 'filterState', 'upgradeState')


def extract_telemetry(appliance):
    reported = appliance.reported
    if not isinstance(reported, dict):
        raise ValueError('Frigidaire reported telemetry is not a dictionary')
    metrics = []
    for field, (metric, unit) in FIELDS.items():
        value = reported.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            metrics.append((metric, float(value), unit))
    states = {field: str(reported[field])[:100] for field in STATE_FIELDS if reported.get(field) is not None}
    return metrics, states


DIAGNOSTIC_KEY = '_filter_diagnostics'

def filter_diagnostics(reported):
    # Only top-level maintenance-related scalar properties; no account metadata,
    # arbitrary nested payloads, credentials or free-form messages.
    result = {}
    for key, value in reported.items():
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', key):
            continue
        if not re.search(r'filter|maintenance|alert|clean|replace', key, re.I) or re.search(r'token|secret|password|credential|account|email|serial|key|url|address', key, re.I):
            continue
        if value is None or type(value) is bool or (type(value) in (int,float) and math.isfinite(value)):
            result[key] = value
        elif isinstance(value,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9 _-]{0,39}',value):
            result[key] = value
        else:
            result[key] = '[non-scalar or redacted]'
        if len(result)>=64: break
    return result


def read_frigidaire(config):
    try:
        from frigidaire import Frigidaire, JsonFileSessionStore
    except ImportError as exc:
        raise RuntimeError('Frigidaire library not installed in REMS environment') from exc
    path = Path(config.get('credentials_file', '~/.config/rems/frigidaire.json')).expanduser()
    if path.stat().st_mode & 0o077:
        raise PermissionError('Frigidaire credentials file must be owner-only (chmod 600)')
    creds = json.loads(path.read_text())
    session_path = Path(config.get('session_file', '~/.config/rems/frigidaire-session.json')).expanduser()
    session_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    client = Frigidaire(creds['username'], creds['password'],
                       country_code=config.get('country_code', 'US'),
                       session_store=JsonFileSessionStore(str(session_path)))
    appliances = client.get_appliances()
    nickname = config.get('nickname')
    matches = [a for a in appliances if getattr(a, 'nickname', None) == nickname]
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one Frigidaire appliance with configured nickname; found {len(matches)}')
    if session_path.exists():
        session_path.chmod(0o600)
    appliance = matches[0]
    if not getattr(appliance, 'is_connected', False):
        raise RuntimeError('Frigidaire cloud reports appliance disconnected')
    metrics, states = extract_telemetry(appliance)
    states[DIAGNOSTIC_KEY] = json.dumps(filter_diagnostics(appliance.reported), allow_nan=False, sort_keys=True)
    return metrics, states
