import sqlite3
import tempfile
import unittest
from pathlib import Path
from rems.app import init_db, create_app
from rems.adapters.mqtt import parse_measurements, save_measurements

class MQTTTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name)/'test.db'
        init_db(self.db)
        self.device = {'id':'shelly-temp-br','label':'ShellyTemp-BR','room':'Bedroom',
                       'type':'shelly_ht_gen3','host':'192.168.1.122','enabled':False,
                       'mqtt_topic':'ShellyTemp-BR'}
        self.mapping = {'ShellyTemp-BR':self.device}
    def tearDown(self):
        self.tmp.cleanup()
    def test_measurements(self):
        for suffix,payload,metric in [('temperature:0',b'{"id":0,"tC":27.8}', 'temperature_c'),
                                       ('humidity:0',b'{"id":0,"rh":62.7}', 'relative_humidity_pct')]:
            parsed = parse_measurements('ShellyTemp-BR/status/'+suffix,payload,self.mapping)
            self.assertEqual(parsed[1][0][0],metric)
            save_measurements(self.db,*parsed)
        config = {'devices':[self.device],'stale_after_seconds':900}
        response = create_app(config,self.db).test_client().get('/api/status').json['devices'][0]
        self.assertTrue(response['enabled'])
        self.assertEqual(response['metrics']['temperature_c']['value'],27.8)
        self.assertEqual(response['metrics']['relative_humidity_pct']['value'],62.7)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM samples').fetchone()[0],2)
    def test_ignore_mirrored_and_invalid(self):
        self.assertIsNone(parse_measurements('ShellyTemp-BR/events/rpc',b'{}',self.mapping))
        self.assertIsNone(parse_measurements('ShellyTemp-BR/status/humidity:0',b'{"rh":101}',self.mapping))
        self.assertIsNone(parse_measurements('ShellyTemp-BR/status/temperature:0',b'bad',self.mapping))
        self.assertIsNone(parse_measurements('unknown/status/temperature:0',b'{"tC":22}',self.mapping))
if __name__=='__main__': unittest.main()
