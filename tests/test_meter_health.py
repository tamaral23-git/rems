import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from rems.app import init_db, load_config, create_app
from rems.meter_health import detect_frozen_meters

class MeterHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=Path(self.temp.name)/'test.sqlite3'
        init_db(self.db)
        self.device={'id':'plug','label':'Plug','room':'Living Room','type':'shelly_plug_gen4','enabled':True}
        self.now=datetime.now(timezone.utc).replace(microsecond=0)
    def tearDown(self): self.temp.cleanup()
    def add(self, varying=False, power=1.5, relay=1):
        with sqlite3.connect(self.db) as db:
            for i in range(31):
                at=(self.now-timedelta(minutes=30-i)).isoformat(timespec='seconds')
                for metric,value,unit in [('power_w',power+i*0.1 if varying else power,'W'),('energy_wh_counter',100+i if varying else 100,'Wh'),('switch_output',relay,'bool')]:
                    db.execute('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)',('plug','Living Room',metric,value,unit,at,at,'shelly_plug_gen4','ok'))
    def test_frozen(self):
        self.add()
        result=detect_frozen_meters(self.db,[self.device],{},self.now)[0]
        self.assertTrue(result['suspected_frozen'])
        self.assertEqual(result['reason'],'energy_not_advancing_under_load')
    def test_off_is_not_frozen(self):
        self.add(power=0, relay=0)
        result=detect_frozen_meters(self.db,[self.device],{},self.now)[0]
        self.assertFalse(result['suspected_frozen'])
        self.assertEqual(result['reason'],'switch_off')
        self.assertIs(result['switch_output'],False)
    def test_on_but_idle_is_not_frozen(self):
        self.add(power=0, relay=1)
        result=detect_frozen_meters(self.db,[self.device],{},self.now)[0]
        self.assertFalse(result['suspected_frozen'])
        self.assertEqual(result['reason'],'idle_or_low_consumption')
    def test_unknown_switch_state_not_frozen(self):
        self.add(power=20, relay=1)
        with sqlite3.connect(self.db) as db:
            db.execute("DELETE FROM samples WHERE metric='switch_output'")
        result=detect_frozen_meters(self.db,[self.device],{},self.now)[0]
        self.assertFalse(result['suspected_frozen'])
        self.assertEqual(result['reason'],'switch_state_unknown')
    def test_low_power_counter_resolution(self):
        self.add(power=0.5, relay=1)
        result=detect_frozen_meters(self.db,[self.device],{},self.now)[0]
        self.assertEqual(result['reason'],'idle_or_low_consumption')
    def test_changing(self):
        self.add(varying=True)
        self.assertFalse(detect_frozen_meters(self.db,[self.device],{},self.now)[0]['suspected_frozen'])
    def test_insufficient(self):
        self.assertEqual(detect_frozen_meters(self.db,[self.device],{},self.now)[0]['reason'],'insufficient_data')
    def test_endpoint(self):
        self.add()
        app=create_app({'devices':[self.device], 'poll_seconds':60, 'meter_monitoring':{}},self.db)
        self.assertEqual(app.test_client().get('/api/meter-health').status_code,200)
    def test_interval_validation(self):
        path=Path(self.temp.name)/'config.json'
        config={'devices':[self.device], 'poll_seconds':60,'frigidaire':{'enabled':True,'poll_seconds':59}}
        path.write_text(json.dumps(config))
        with self.assertRaises(ValueError):load_config(path)
        config['frigidaire']['poll_seconds']=60
        path.write_text(json.dumps(config))
        self.assertEqual(load_config(path)['frigidaire']['poll_seconds'],60)

if __name__=='__main__': unittest.main()
