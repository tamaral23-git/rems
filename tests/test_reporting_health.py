import sqlite3
from datetime import datetime, timedelta, timezone
from rems.app import init_db, create_app
from rems.reporting_health import reporting_health


def test_reporting_distinguishes_stale_failed_and_mqtt(tmp_path):
    db = tmp_path / 'test.sqlite3'
    init_db(db)
    now = datetime(2026, 11, 19, 6, 0, tzinfo=timezone.utc)
    at = lambda sec: (now-timedelta(seconds=sec)).isoformat(timespec='seconds')
    devices = [
        {'id':'plug', 'label':'Plug', 'room':'L', 'type':'shelly_plug_gen4','enabled':True},
        {'id':'sensor', 'label':'Sensor', 'room':'L','type':'shelly_ht_gen3','enabled':False,'mqtt_topic':'Sensor'},
        {'id':'failed', 'label':'Failed','room':'L','type':'shelly_plug_gen4','enabled':True},
    ]
    with sqlite3.connect(db) as conn:
        for device_id, age in [('plug',60),('sensor',2000),('failed',100)]:
            conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',
                         (device_id,'L','power_w',5,'W',at(age),at(age),'test','ok'))
        conn.execute('INSERT INTO device_health VALUES (?,?,?,?)',('failed',at(10),at(100),'timeout'))
    config={'devices':devices,'poll_seconds':60}
    result=reporting_health(db,config,now)
    states={d['device_id']:d['state'] for d in result['devices']}
    assert states == {'plug':'reporting','sensor':'stale','failed':'collection_error'}
    assert 'MQTT silence' in result['devices'][1]['note']
    response=create_app(config,db).test_client().get('/api/reporting-health')
    assert response.status_code==200
    assert len(response.json['devices'])==3


def test_no_data_and_disabled(tmp_path):
    db=tmp_path/'test.sqlite3';init_db(db)
    config={'devices':[{'id':'a','label':'A','room':'L','type':'shelly_plug_gen4','enabled':True},
                       {'id':'b','label':'B','room':'L','type':'shelly_plug_gen4','enabled':False}]}
    states=[d['state'] for d in reporting_health(db,config)['devices']]
    assert states==['no_data','disabled']
