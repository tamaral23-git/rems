"""Interpret a single Shelly status response; never authorize recovery."""
import math
import time


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def assess(status, received_epoch=None, tolerance=120):
    received = time.time() if received_epoch is None else received_epoch
    def mapping(value):
        return value if isinstance(value, dict) else {}
    sw = mapping(status.get('switch:0'))
    sys = mapping(status.get('sys'))
    energy = mapping(sw.get('aenergy'))
    clock = sys.get('unixtime')
    issues = []
    missing = [name for name, value in [('power', sw.get('apower')), ('energy', energy.get('total'))] if not number(value)]
    if type(sw.get('output')) is not bool:
        missing.append('relay')
    if missing:
        issues.append('required_measurements_missing')
    if number(clock) and clock > 0:
        if abs(clock-received) > tolerance:
            issues.append('clock_offset')
        for name, value in [('sync',sys.get('last_sync_ts')), ('energy',energy.get('minute_ts')), ('timer',sw.get('timer_started_at'))]:
            if number(value) and value > clock+tolerance:
                issues.append(name+'_timestamp_ahead')
    else:
        clock = None
    zero = sw.get('output') is True and all(number(sw.get(k)) and sw[k] == 0 for k in ('apower','current'))
    timing_fault = any(x == 'clock_offset' or x.endswith('_timestamp_ahead') for x in issues)
    if zero and timing_fault:
        issues.append('zero_meter_with_time_fault')
    return {'state':'warning' if issues else 'unknown' if clock is None else 'no_anomaly_detected',
            'issues':issues, 'missing_measurements':missing, 'received_epoch':received,
            'clock_offset_seconds':clock-received if clock is not None else None,
            'zero_meter_with_relay_on':zero, 'recovery_authorized':False}
