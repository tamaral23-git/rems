from datetime import datetime, timezone, timedelta
import sqlite3
from rems.app import init_db, create_app
from rems.environmental_response import environmental_response


def test_response_observed_rebound_and_variability(tmp_path):
    db=tmp_path/'r.db';init_db(db)
    now=datetime(2026,11,21,6,tzinfo=timezone.utc)
    cfg={'devices':[{'id':'lv','label':'Living','room':'Living Room','type':'shelly_ht_gen3'}]}
    with sqlite3.connect(db) as conn:
        for m,(temp,rh) in enumerate([(28.8,62),(28.5,62),(28.0,60),(28.3,61),(28.7,62)]):
            stamp=(now-timedelta(minutes=(4-m)*10)).isoformat(timespec='seconds')
            for metric,value in [('temperature_c',temp),('relative_humidity_pct',rh)]:
                conn.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',('lv','Living Room',metric,value,'',stamp,stamp,'mqtt','ok'))
    result=environmental_response(db,cfg,2,now)
    device=result['devices'][0]
    assert device['temperature']['status']=='observed'
    assert device['temperature']['range']==0.8
    from rems.environmental_history import historical_environment
    history=historical_environment(db,cfg,hours=2,aggregation_minutes=0,now=now)
    assert device['trend_3h']==history['devices'][0]['trend_3h']
    assert device['rebound_candidates']
    assert device['rebound_candidates'][0]['interpretation']=='candidate_only_not_attributed_to_ac'


def test_retired_response_api_never_calculates_episodes(tmp_path):
    from unittest.mock import patch
    db=tmp_path/'r.db';init_db(db)
    cfg={'devices':[{'id':'lv','label':'Living','room':'Living Room','type':'shelly_ht_gen3'}]}
    client=create_app(cfg,db).test_client()
    with patch('rems.environmental_response.environmental_response',side_effect=AssertionError('retired')):
        for hours in ('0','abc','24'):
            result=client.get('/api/environmental-response?hours='+hours)
            assert result.status_code==410
            assert 'retired' in result.json['error']
    assert client.get('/api/environmental-history?hours=24').status_code==200
