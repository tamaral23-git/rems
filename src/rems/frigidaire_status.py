"""Read-only cloud property presentation; retain historical values without implying freshness."""
from datetime import datetime, timezone
from .adapters.frigidaire import STATE_FIELDS

CANDIDATES = {'power':'set_power','mode':'set_mode','fan_speed':'set_fan_speed','target_humidity':'set_humidity'}

def property_view(states, health, poll_seconds=300, now=None):
    now = now or datetime.now(timezone.utc)
    limit = max(120, 3 * int(poll_seconds))
    result = {}
    for key in STATE_FIELDS:
        item = states.get(key, {})
        at = item.get('at')
        value = item.get('value')
        quality = 'unavailable'
        if at and value is not None:
            try:
                age = (now - datetime.fromisoformat(at)).total_seconds()
                if health.get('error') or not 0 <= age <= limit:
                    quality = 'stale'
                elif at != health.get('last_success'):
                    quality = 'not reported in latest poll'
                else:
                    quality = 'reported'
            except (ValueError, TypeError):
                quality = 'unavailable'
        result[key] = {'value': value, 'at': at, 'quality': quality}
    return result


def diagnostic_view(item, health, poll_seconds=300, now=None):
    import json
    view=property_view({'filterState':item},health,poll_seconds,now)['filterState']
    try: view['value']=json.loads(view['value'])
    except (TypeError,ValueError): view['value']=None
    return view
