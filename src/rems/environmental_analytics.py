"""Read-only psychrometric calculations from temperature and RH observations."""
from . import production_repository as measurements_repo
import math
import sqlite3
from datetime import datetime, timezone, timedelta


def psychrometrics(temperature_c, relative_humidity_pct):
    """Magnus saturation pressure over liquid water; AH in g/m^3."""
    t, rh = float(temperature_c), float(relative_humidity_pct)
    if not (math.isfinite(t) and math.isfinite(rh) and -40 <= t <= 60 and 0 < rh <= 100):
        return None
    saturation_hpa = 6.112 * math.exp(17.62 * t / (243.12 + t))
    vapor_hpa = saturation_hpa * rh / 100
    gamma = math.log(rh / 100) + (17.62 * t) / (243.12 + t)
    dewpoint = 243.12 * gamma / (17.62 - gamma)
    absolute_humidity = 216.7 * vapor_hpa / (273.15 + t)
    return {'dew_point_c': round(dewpoint, 3),
            'absolute_humidity_g_m3': round(absolute_humidity, 3),
            'vapor_pressure_hpa': round(vapor_hpa, 3)}


def latest_environment(db_path, config, max_pair_age_seconds=900, max_sample_age_seconds=1800, now=None):
    """Pair nearest latest T/RH samples per device; refuse stale or widely separated readings."""
    now = now or datetime.now(timezone.utc)
    devices = list(config.get('devices', []))
    if config.get('frigidaire', {}).get('enabled'):
        devices.append(config['frigidaire'])
    results = []
    with sqlite3.connect(db_path) as db:
        for d in devices:
            metrics = ('internal_temperature_c', 'internal_humidity_pct') if d.get('type') == 'frigidaire_cloud' else ('temperature_c', 'relative_humidity_pct')
            latest = []
            for metric in metrics:
                row = measurements_repo.latest_environment_observation(db, d['id'], metric)
                latest.append(row)
            item = {'device_id': d['id'], 'label': d.get('label', d['id']), 'room': d.get('room'), 'source': d.get('type'), 'quality': 'insufficient_data'}
            if all(latest):
                try:
                    a, b = (datetime.fromisoformat(row[1].replace('Z', '+00:00')) for row in latest)
                    age = max((now-a).total_seconds(), (now-b).total_seconds())
                    separation = abs((a-b).total_seconds())
                    item.update({'temperature_c': latest[0][0], 'relative_humidity_pct': latest[1][0],
                                 'temperature_at': latest[0][1], 'humidity_at': latest[1][1],
                                 'sample_age_seconds': round(age), 'pair_separation_seconds': round(separation)})
                    if any(row[2] not in ('ok', 'good', 'valid') for row in latest):
                        item['quality'] = 'source_quality_unverified'
                    elif age < -60 or age > max_sample_age_seconds:
                        item['quality'] = 'stale'
                    elif separation > max_pair_age_seconds:
                        item['quality'] = 'unpaired'
                    else:
                        computed = psychrometrics(latest[0][0], latest[1][0])
                        if computed:
                            item.update(computed)
                            item['quality'] = 'ok'
                        else:
                            item['quality'] = 'invalid_measurement'
                except (ValueError, TypeError, OverflowError):
                    item['quality'] = 'invalid_timestamp'
            results.append(item)
    return {'generated_at': now.isoformat(timespec='seconds'), 'devices': results,
            'method': 'Magnus (17.62,243.12) over water; AH=216.7*e_hPa/(273.15+T_C)',
            'limits': 'Derived values are estimates from paired sensor measurements, not direct moisture measurements.'}
