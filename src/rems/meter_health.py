"""Conservative, read-only detection of potentially frozen Shelly metering."""
from . import production_repository as measurements_repo
import sqlite3
from datetime import datetime, timezone, timedelta


def detect_frozen_meters(db_path, devices, settings, now=None):
    """Separate relay state, idle loads, and plausible frozen energy counters.

    Never infer an off relay from zero power; require a fresh switch_output sample.
    Suspect a freeze only when accumulated power predicts a measurable energy gain.
    """
    now = now or datetime.now(timezone.utc)
    window = int(settings.get('window_minutes', 30))
    min_samples = int(settings.get('min_samples', 10))
    power_tolerance = float(settings.get('power_tolerance_w', 0.05))
    energy_tolerance = float(settings.get('energy_tolerance_wh', 0.001))
    min_active_power = float(settings.get('min_active_power_w', 1.0))
    min_expected_energy = float(settings.get('min_expected_energy_wh', 0.5))
    adaptive = bool(settings.get('adaptive', False))
    minimum_seconds = int(settings.get('minimum_observation_seconds', 300))
    max_gap = int(settings.get('max_sample_gap_seconds', 120))
    cutoff = (now - timedelta(minutes=window)).isoformat(timespec='seconds')
    results = []
    with sqlite3.connect(db_path) as db:
        for device in devices:
            if device.get('type') != 'shelly_plug_gen4' or not device.get('enabled', False):
                continue
            rows = measurements_repo.meter_observations(db, device['id'], cutoff)
            paired = {}
            for metric, value, at in rows:
                paired.setdefault(at, {})[metric] = value
            points = [(at, v['power_w'], v['energy_wh_counter']) for at,v in sorted(paired.items())
                      if 'power_w' in v and 'energy_wh_counter' in v]
            # Positive evidence uses the latest contiguous ON pair, independently
            # of the unchanged suffix used for freeze detection.
            advancing = False
            if adaptive and len(points) >= 2:
                a, b = points[-2:]
                switches = dict(measurements_repo.relay_history(db, device['id'], cutoff))
                gap = (datetime.fromisoformat(b[0])-datetime.fromisoformat(a[0])).total_seconds()
                age = (now-datetime.fromisoformat(b[0])).total_seconds()
                advancing = (0 < gap <= max_gap and 0 <= age <= max_gap
                             and switches.get(a[0]) == switches.get(b[0]) == 1
                             and a[2] >= 0 and b[2]-a[2] > energy_tolerance
                             and min(a[1], b[1]) >= min_active_power)
            if adaptive and points:
                # Use only the contiguous, unchanged suffix; never bridge a reset or gap.
                end = points[-1][2]
                start = len(points)-1
                while start > 0:
                    a, b = points[start-1], points[start]
                    gap = (datetime.fromisoformat(b[0])-datetime.fromisoformat(a[0])).total_seconds()
                    if not 0 < gap <= max_gap or abs(a[2]-end) > energy_tolerance:
                        break
                    start -= 1
                points = points[start:]
                # Require a contemporaneous ON observation for every retained pair.
                switches = dict(measurements_repo.relay_history(db, device['id'],cutoff))
                last_bad = max((i for i,p in enumerate(points) if switches.get(p[0]) != 1), default=-1)
                points = points[last_bad+1:]
            relay = measurements_repo.latest_relay(db, device['id'])
            relay_state = None
            if relay:
                try:
                    relay_age = (now - datetime.fromisoformat(relay[1])).total_seconds()
                    if -60 <= relay_age <= max(180, window*60/min_samples*2):
                        relay_state = bool(int(relay[0]))
                except (ValueError, TypeError, OverflowError):
                    pass
            suspicion = False
            reason = 'insufficient_data'
            if len(points) >= min_samples:
                first_at = datetime.fromisoformat(points[0][0])
                last_at = datetime.fromisoformat(points[-1][0])
                coverage = (last_at-first_at).total_seconds()
                recent = (now-last_at).total_seconds() <= max(180, window*60/min_samples*2)
                if coverage >= (minimum_seconds if adaptive else window*60*0.8) and recent and (not adaptive or 0 <= (now-last_at).total_seconds() <= max_gap):
                    stable_energy = max(p[2] for p in points)-min(p[2] for p in points) <= energy_tolerance
                    # Trapezoidal estimate from measured power, not an assumption of constant load.
                    expected_wh = sum(max(0.0, (points[i][1]+points[i+1][1])/2) *
                                      max(0.0, (datetime.fromisoformat(points[i+1][0])-
                                                datetime.fromisoformat(points[i][0])).total_seconds()) / 3600
                                      for i in range(len(points)-1))
                    if relay_state is False:
                        reason = 'switch_off'
                    elif max(p[1] for p in points) < min_active_power or expected_wh < min_expected_energy:
                        reason = 'idle_or_low_consumption'
                    elif not stable_energy:
                        reason = 'changing_readings'
                    elif relay_state is None:
                        reason = 'switch_state_unknown'
                    else:
                        suspicion = True
                        reason = 'energy_not_advancing_under_load'
                else:
                    reason = 'insufficient_time_coverage_or_stale'
            if relay_state is False:
                suspicion = False
                reason = 'switch_off'
            elif advancing and relay_state is True and not suspicion:
                reason = 'changing_readings'
            results.append({'device_id': device['id'], 'label': device.get('label', device['id']),
                            'suspected_frozen': suspicion, 'reason': reason,
                            'switch_output': relay_state,
                            'samples': len(points), 'window_minutes': window,
                            'first_at': points[0][0] if points else None,
                            'last_at': points[-1][0] if points else None,
                            'power_w': points[-1][1] if points else None,
                            'energy_wh': points[-1][2] if points else None})
    return results
