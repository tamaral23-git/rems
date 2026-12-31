from datetime import datetime, timezone, timedelta
from rems.app import init_db, create_app
from rems.environmental_analytics import psychrometrics, latest_environment
import sqlite3


def test_psychrometric_reference_and_invalid():
    p = psychrometrics(30, 50)
    assert 18.3 < p['dew_point_c'] < 18.6
    assert 15.0 < p['absolute_humidity_g_m3'] < 15.2
    assert psychrometrics(30, 0) is None
    assert psychrometrics(float('nan'), 50) is None


def test_pairing_stale_and_api(tmp_path):
    db = tmp_path / 'test.db'
    init_db(db)
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec='seconds')
    cfg = {'devices': [{'id':'sensor','label':'Sensor','room':'Bedroom','type':'shelly_ht_gen3','enabled':False}], 'poll_seconds':60}
    with sqlite3.connect(db) as conn:
        for metric,value in [('temperature_c',28),('relative_humidity_pct',65)]:
            conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)', ('sensor','Bedroom',metric,value,'',stamp,stamp,'mqtt','ok'))
    result = latest_environment(db,cfg,now=now)['devices'][0]
    assert result['quality']=='ok' and result['absolute_humidity_g_m3'] > 0
    response = create_app(cfg,db).test_client().get('/api/environmental-analytics')
    assert response.status_code == 200
    assert response.json['devices'][0]['quality']=='ok'
    later = latest_environment(db,cfg,now=now+timedelta(hours=2))['devices'][0]
    assert later['quality']=='stale' and 'dew_point_c' not in later


def test_latest_mqtt_pair_rejects_ambiguity(tmp_path):
    db=tmp_path/'sensor.db'
    init_db(db)
    now=datetime.now(timezone.utc).replace(microsecond=0)
    cfg={'devices':[{'id':'sensor','type':'shelly_ht_gen3'}]}
    def insert(metric, seconds, value):
        stamp=(now+timedelta(seconds=seconds)).isoformat()
        with sqlite3.connect(db) as conn:
            conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',
                         ('sensor','Bedroom',metric,value,'',stamp,stamp,'mqtt','ok'))
    insert('temperature_c',-8,28)
    insert('relative_humidity_pct',0,62)
    assert latest_environment(db,cfg,now=now)['devices'][0]['quality']=='ok'
    insert('temperature_c',-2,28.1)
    item=latest_environment(db,cfg,now=now)['devices'][0]
    assert item['quality']=='unpaired' and 'absolute_humidity_g_m3' not in item
