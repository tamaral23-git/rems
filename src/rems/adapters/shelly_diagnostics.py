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


def recovery_candidate(evidence):
    """Corroborated internal time contradiction, not idle or offset alone."""
    issues = set((evidence or {}).get('issues', []))
    return 'clock_offset' in issues and len(issues & {
        'sync_timestamp_ahead', 'energy_timestamp_ahead', 'timer_timestamp_ahead'}) >= 2


def telemetry(status, received):
    """Allowlisted scalar observations; missing fields remain missing."""
    out={}
    def take(section, fields):
        obj=status.get(section) or {}
        if not isinstance(obj,dict): return
        for key,name in fields.items():
            v=obj.get(key)
            if number(v) or type(v) is bool or (type(v) is str and len(v)<=128): out[name]=v
    take('sys',{k:k for k in ('unixtime','last_sync_ts','uptime','reset_reason','ram_size','ram_free','ram_min_free','fs_size','fs_free','cfg_rev','schedule_rev','restart_required','utc_offset')})
    take('switch:0',{'output':'relay','source':'relay_source','apower':'power_w','current':'current_a','voltage':'voltage_v','freq':'frequency_hz','timer_started_at':'timer_started_at','timer_duration':'timer_duration'})
    take('wifi',{'rssi':'rssi'}); take('cloud',{'connected':'cloud_connected'}); take('matter',{'commissionable':'matter_commissionable','num_fabrics':'matter_fabrics'})
    sw=status.get('switch:0') or {}
    for section,key,name in [('aenergy','total','energy_wh'),('aenergy','minute_ts','energy_timestamp'),('temperature','tC','internal_temperature_c')]:
        v=(sw.get(section) or {}).get(key)
        if number(v): out[name]=v
    if number(out.get('unixtime')) and out['unixtime']>0:
        offset=out['unixtime']-received
        out['clock_offset_seconds']=offset
        out['rollover_ratio']=abs(offset)/4294.967296
        if number(out.get('last_sync_ts')): out['sync_age_seconds']=out['unixtime']-out['last_sync_ts']
        if number(out.get('timer_started_at')) and number(out.get('timer_duration')): out['timer_remaining_seconds']=out['timer_started_at']+out['timer_duration']-out['unixtime']
    if out.get('reset_reason')==5: out['reset_interpretation']='possible ESP interrupt watchdog; vendor mapping unconfirmed'
    return out
