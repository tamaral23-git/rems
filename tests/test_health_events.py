import sqlite3
from datetime import datetime, timedelta, timezone
from rems.app import init_db, create_app
from rems.health_events import init_health_events, record_reporting_transitions, recent_health_events


def test_reporting_transitions_are_persistent_and_deduplicated(tmp_path):
    path = tmp_path / 'events.sqlite3'
    init_db(path)
    init_health_events(path)
    config = {'devices': [{'id': 'plug', 'label': 'Plug', 'type': 'shelly_plug_gen4',
                           'room': 'Living Room', 'enabled': True}]}
    now = datetime(2026, 11, 20, 5, 0, tzinfo=timezone.utc)
    at = lambda n: (now + timedelta(seconds=n)).isoformat(timespec='seconds')
    with sqlite3.connect(path) as db:
        db.execute('''INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality)
            VALUES (?,?,?,?,?,?,?,?,?)''', ('plug','Living Room','power_w',8,'W',at(0),at(0),'test','ok'))
    assert record_reporting_transitions(path, config, now) == []  # baseline
    assert record_reporting_transitions(path, config, now + timedelta(seconds=200))[0]['state'] == 'stale'
    assert record_reporting_transitions(path, config, now + timedelta(seconds=250)) == []
    with sqlite3.connect(path) as db:
        db.execute('''INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality)
            VALUES (?,?,?,?,?,?,?,?,?)''', ('plug','Living Room','power_w',8,'W',at(260),at(260),'test','ok'))
    recovered = record_reporting_transitions(path, config, now + timedelta(seconds=270))
    assert len(recovered) == 1 and recovered[0]['event_type'] == 'recovered'
    assert record_reporting_transitions(path, config, now + timedelta(seconds=275)) == []
    assert [x['event_type'] for x in recent_health_events(path)] == ['recovered', 'problem']
    # The baseline survives restart: no spurious new event.
    init_health_events(path)
    assert record_reporting_transitions(path, config, now + timedelta(seconds=280)) == []
    api = create_app(config, path).test_client().get('/api/health-events?limit=1')
    assert api.status_code == 200 and len(api.json['events']) == 1


def test_disabled_monitoring_produces_no_events(tmp_path):
    path = tmp_path / 'events.sqlite3'
    init_db(path)
    init_health_events(path)
    config = {'devices':[{'id':'plug','type':'shelly_plug_gen4','enabled':True}],
              'reporting_monitoring':{'enabled':False}}
    assert record_reporting_transitions(path, config) == []
    assert recent_health_events(path) == []
