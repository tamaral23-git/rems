"""v0.3.2c: simulated fault/recovery checks; never contacts physical devices."""
import sqlite3
from datetime import datetime, timedelta, timezone

from rems.app import init_db
from rems.reporting_health import reporting_health
from rems.meter_health import detect_frozen_meters

NOW = datetime(2026, 11, 20, 5, 0, tzinfo=timezone.utc)


def at(seconds_ago):
    return (NOW - timedelta(seconds=seconds_ago)).isoformat(timespec='seconds')


def sample(conn, device_id, age, metric='power_w', value=5):
    stamp = at(age)
    conn.execute('''INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality)
                    VALUES (?,?,?,?,?,?,?,?,?)''',
                 (device_id, 'Test', metric, value, 'W', stamp, stamp, 'simulation', 'ok'))


def state(db, config, device_id, now=NOW):
    rows = reporting_health(db, config, now=now)['devices']
    return next(row for row in rows if row['device_id'] == device_id)


def test_polling_lifecycle_failure_stale_and_recovery(tmp_path):
    db = tmp_path / 'simulated.sqlite3'
    init_db(db)
    config = {'devices': [{'id': 'plug', 'type': 'shelly_plug_gen4', 'enabled': True}]}
    with sqlite3.connect(db) as conn:
        sample(conn, 'plug', 60)
        conn.execute('INSERT INTO device_health VALUES (?,?,?,?)', ('plug', at(60), at(60), None))
    assert state(db, config, 'plug')['state'] == 'reporting'
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE device_health SET last_attempt=?,error=? WHERE device_id=?',
                     (at(5), 'simulated timeout', 'plug'))
    failed = state(db, config, 'plug')
    assert failed['state'] == 'collection_error'
    assert failed['collector_error'] == 'simulated timeout'
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE device_health SET error=NULL WHERE device_id=?', ('plug',))
    assert state(db, config, 'plug', NOW + timedelta(seconds=200))['state'] == 'stale'
    with sqlite3.connect(db) as conn:
        sample(conn, 'plug', 0)
        conn.execute('UPDATE device_health SET last_attempt=?,last_success=?,error=NULL WHERE device_id=?',
                     (at(0), at(0), 'plug'))
    recovered = state(db, config, 'plug')
    assert recovered['state'] == 'reporting'
    assert recovered['collector_error'] is None


def test_mqtt_silence_and_recovery_without_false_collector_failure(tmp_path):
    db = tmp_path / 'simulated.sqlite3'
    init_db(db)
    config = {'devices': [{'id': 'ht', 'type': 'shelly_ht_gen3', 'enabled': False, 'mqtt_topic': 'test'}]}
    with sqlite3.connect(db) as conn:
        sample(conn, 'ht', 1900, metric='humidity_pct', value=60)
        conn.execute('INSERT INTO device_health VALUES (?,?,?,?)', ('ht', at(1900), at(1900), 'old mqtt error'))
    silent = state(db, config, 'ht')
    assert silent['state'] == 'stale'
    assert silent['collector_error'] is None
    assert 'MQTT silence' in silent['note']
    with sqlite3.connect(db) as conn:
        sample(conn, 'ht', 5, metric='humidity_pct', value=61)
    assert state(db, config, 'ht')['state'] == 'reporting'


def test_frozen_meter_requires_active_load_and_relay_on(tmp_path):
    db = tmp_path / 'simulated.sqlite3'
    init_db(db)
    device = {'id': 'plug', 'label': 'Simulated plug', 'type': 'shelly_plug_gen4', 'enabled': True}
    settings = {'window_minutes': 30, 'min_samples': 10}
    with sqlite3.connect(db) as conn:
        for age in range(1740, -1, -60):
            sample(conn, 'plug', age, 'power_w', 100)
            sample(conn, 'plug', age, 'energy_wh_counter', 1000)
        sample(conn, 'plug', 0, 'switch_output', 0)
    off = detect_frozen_meters(db, [device], settings, now=NOW)[0]
    assert not off['suspected_frozen'] and off['reason'] == 'switch_off'
    with sqlite3.connect(db) as conn:
        sample(conn, 'plug', 0, 'switch_output', 1)
    frozen = detect_frozen_meters(db, [device], settings, now=NOW)[0]
    assert frozen['suspected_frozen'] and frozen['reason'] == 'energy_not_advancing_under_load'
    with sqlite3.connect(db) as conn:
        sample(conn, 'plug', 0, 'energy_wh_counter', 1003)
    advancing = detect_frozen_meters(db, [device], settings, now=NOW)[0]
    assert not advancing['suspected_frozen'] and advancing['reason'] == 'changing_readings'
