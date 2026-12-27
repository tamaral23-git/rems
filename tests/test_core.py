import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from rems.app import create_app, init_db, collect_once
from rems.adapters.shelly import read_device, ShellyError

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/'rems.db'
        init_db(self.db)
        self.device={'id':'plug','label':'Plug','room':'living','type':'shelly_plug_gen4','host':'192.168.1.5','enabled':True}
        self.config={'devices':[self.device],'stale_after_seconds':900,'poll_seconds':60}
    def tearDown(self):self.tmp.cleanup()
    def test_adapter(self):
        class Response:
            def raise_for_status(self):pass
            def json(self):return {'switch:0':{'apower':39.9,'aenergy':{'total':1234},'output':True}}
        with patch('rems.adapters.shelly.requests.get',return_value=Response()):
            self.assertEqual(read_device(self.device), [('power_w',39.9,'W'),('energy_wh_counter',1234.0,'Wh'),('switch_output',1,'bool')])
    def test_collect_and_api(self):
        with patch('rems.app.read_device',return_value=[('power_w',39.9,'W')]):collect_once(self.config,self.db)
        client=create_app(self.config,self.db).test_client()
        self.assertEqual(client.get('/api/health').status_code,200)
        self.assertEqual(client.get('/api/status').json['devices'][0]['metrics']['power_w']['value'],39.9)
        self.assertEqual(len(client.get('/api/history?device_id=plug&metric=power_w').json['samples']),1)
        # Historical annotations remain readable, but new environmental notes are retired.
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO annotations(created_at,category,note) VALUES (?,?,?)",
                       ('2026-11-21T00:00:00+00:00','note','Drain hose installed'))
        self.assertEqual(client.post('/api/annotations',json={'note':'New context'}).status_code,410)
        self.assertEqual(len(client.get('/api/annotations').json),1)
        self.assertEqual(client.get('/api/annotations').json[0]['note'],'Drain hose installed')
    def test_invalid_host(self):
        with self.assertRaises(ShellyError):read_device({**self.device,'host':'evil/x'})
if __name__=='__main__':unittest.main()
