import json, sqlite3
from rems.ht_status import observe, control_class

def test_passive_lifecycle(tmp_path):
    p=tmp_path/'dm.db'; d={'id':'alias','mqtt_topic':'Temp','type':'shelly_ht_gen3'}
    def send(method,params,src='shellyhtg3-70af09e419ac'):
        observe(p,d,json.dumps(dict(src=src,dst='Temp/events',method=method,params=params)))
    def read():
        with sqlite3.connect(p) as db: return json.loads(db.execute('SELECT payload FROM ht_status').fetchone()[0])
    send('NotifyFullStatus',{'ts':2,'sys':{'mac':'70AF09E419AC','cfg_rev':20},'wifi':{'sta_ip':'192.168.1.122','rssi':-84,'ssid':'private'}})
    send('NotifyStatus',{'ts':1,'sys':{'unixtime':1}})
    send('NotifyEvent',{'events':[{'component':'sys','event':'sleep'}]})
    r=read(); assert r['lifecycle']=='sleep announced'; assert r['properties']['sys']['cfg_rev']==20; assert r['properties']['sys']['unixtime']==1; assert 'ssid' not in r['properties']['wifi']
    send('NotifyFullStatus',{'sys':{'mac':'AAAAAAAAAAAA'}},'shellyhtg3-aaaaaaaaaaaa'); assert read()['identity_conflict']; assert read()['identity']==r['identity']
    assert control_class(d)=='read-only'
