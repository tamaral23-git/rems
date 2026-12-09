"""Read-only device reporting diagnostics; no commands or DB modifications."""
from . import production_repository as measurements_repo
import sqlite3
from datetime import datetime, timezone

DEFAULT_THRESHOLDS = {'shelly_plug_gen4': 180, 'shelly_ht_gen3': 1800, 'frigidaire_cloud': 240}


def _age(value, now):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0, round((now - parsed).total_seconds()))
    except (ValueError, TypeError):
        return None


def reporting_health(db_path, config, now=None):
    now = now or datetime.now(timezone.utc)
    settings = config.get('reporting_monitoring', {})
    thresholds = dict(DEFAULT_THRESHOLDS)
    thresholds.update(settings.get('stale_seconds_by_type', {}))
    devices = list(config['devices'])
    if config.get('frigidaire', {}).get('enabled'):
        devices.append(config['frigidaire'])
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        health = {r['device_id']: dict(r) for r in db.execute('SELECT * FROM device_health')}
        samples = {r['device_id']: dict(r) for r in measurements_repo.latest_reception_by_device(db)}
    results = []
    for device in devices:
        kind = device['type']
        active = bool(device.get('enabled')) or (kind == 'shelly_ht_gen3' and bool(device.get('mqtt_topic')))
        h = health.get(device['id'], {})
        last_sample = samples.get(device['id'], {}).get('last_sample')
        age = _age(last_sample, now)
        attempt_age = _age(h.get('last_attempt'), now)
        success_age = _age(h.get('last_success'), now)
        threshold = int(thresholds.get(kind, 900))
        error = h.get('error')
        # MQTT last_attempt is updated by incoming messages, not a periodic poll.
        # Its absence cannot prove a broker or collector failure.
        if not active:
            state, reason = 'disabled', 'not_configured_for_collection'
        elif error and kind != 'shelly_ht_gen3' and attempt_age is not None and (success_age is None or attempt_age <= success_age):
            state, reason = 'collection_error', 'latest_poll_failed'
        elif age is None:
            state, reason = 'no_data', 'no_samples_received'
        elif age > threshold:
            state, reason = 'stale', 'no_recent_samples'
        else:
            state, reason = 'reporting', 'recent_samples_received'
        results.append({
            'device_id': device['id'], 'label': device.get('label', device['id']),
            'type': kind, 'room': device.get('room'), 'state': state, 'reason': reason,
            'last_sample_at': last_sample, 'sample_age_seconds': age,
            'last_attempt_at': h.get('last_attempt'), 'last_success_at': h.get('last_success'),
            'last_attempt_age_seconds': attempt_age, 'last_success_age_seconds': success_age,
            'stale_after_seconds': threshold, 'collector_error': error if state == 'collection_error' else None,
            'note': ('MQTT silence does not identify whether the sensor, broker, or collector failed.'
                     if kind == 'shelly_ht_gen3' and state in ('stale', 'no_data') else None)
        })
    return {'generated_at': now.isoformat(timespec='seconds'), 'enabled': settings.get('enabled', True),
            'devices': results}
