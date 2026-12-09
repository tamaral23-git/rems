from datetime import datetime, timezone, timedelta
import sqlite3
from rems.app import init_db, create_app
from rems.environmental_history import historical_environment


def test_history_pairing_median_and_differential(tmp_path):
    db=tmp_path/'history.db'; init_db(db)
    now=datetime(2026,11,21,4,0,tzinfo=timezone.utc)
    devices=[{'id':'br','label':'Bedroom','room':'Bedroom','type':'shelly_ht_gen3'}, {'id':'lv','label':'Living','room':'Living Room','type':'shelly_ht_gen3'}]
    with sqlite3.connect(db) as conn:
        for d in devices:
            for minute in (0,10,20,30,40,50):
                stamp=(now-timedelta(minutes=60-minute)).isoformat(timespec='seconds')
                for metric,value in (('temperature_c',28),('relative_humidity_pct',65 if d['id']=='br' else 55)):
                    conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',(d['id'],d['room'],metric,value,'',stamp,stamp,'mqtt','ok'))
    result=historical_environment(db,{'devices':devices},hours=2,now=now)
    assert len(result['devices'])==2
    assert result['devices'][0]['paired_count']==6
    assert len(result['bedroom_minus_living_room'])>=3
    assert all(x['absolute_humidity_g_m3']>0 for x in result['bedroom_minus_living_room'])
    assert all(p['count']>=1 for p in result['devices'][0]['samples'])
    assert historical_environment(db,{'devices':devices},hours=2,aggregation_minutes=0,now=now)['devices'][0]['paired_count']==6


def test_invalid_queries_and_bad_quality(tmp_path):
    db=tmp_path/'history.db'; init_db(db)
    cfg={'devices':[{'id':'br','label':'Bedroom','room':'Bedroom','type':'shelly_ht_gen3'}], 'poll_seconds':60}
    client=create_app(cfg,db).test_client()
    for query in ('hours=0','hours=169','hours=oops','aggregation_minutes=7'):
        assert client.get('/api/environmental-history?'+query).status_code==400
    assert client.get('/api/environmental-history?hours=24').status_code==200
    now=datetime.now(timezone.utc).isoformat(timespec='seconds')
    with sqlite3.connect(db) as conn:
        for metric,value,quality in (('temperature_c',28,'ok'),('relative_humidity_pct',65,'invalid')):
            conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',('br','Bedroom',metric,value,'',now,now,'mqtt',quality))
    assert client.get('/api/environmental-history').json['devices'][0]['paired_count']==0
