import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from rems.app import init_db, collect_frigidaire_once, create_app

class FrigidaireIntegrationTests(unittest.TestCase):
    def test_collect_status_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.sqlite3'
            init_db(db)
            device={'id':'frigidaire-dehum-lv','label':'Frigidaire DehumLV','room':'Living Room',
                    'type':'frigidaire_cloud','enabled':True,'nickname':'DehumLV'}
            config={'devices':[], 'frigidaire':device,'stale_after_seconds':900}
            with patch('rems.app.read_frigidaire',return_value=([
                ('internal_humidity_pct',56.0,'%'),('target_humidity_pct',55.0,'%'),
                ('internal_temperature_c',28.0,'C')],{'mode':'dry','applianceState':'running'})):
                collect_frigidaire_once(config,db)
            client=create_app(config,db).test_client()
            result=client.get('/api/status').json['devices'][0]
            self.assertEqual(result['metrics']['internal_humidity_pct']['value'],56.0)
            self.assertEqual(result['states']['mode']['value'],'dry')
            self.assertEqual(len(client.get('/api/history?device_id=frigidaire-dehum-lv&metric=internal_humidity_pct').json['samples']),1)
    def test_failure_does_not_break_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.sqlite3';init_db(db)
            device={'id':'frigidaire-dehum-lv','label':'Dehum','room':'Living Room','type':'frigidaire_cloud','enabled':True}
            config={'devices':[], 'frigidaire':device}
            with patch('rems.app.read_frigidaire',side_effect=RuntimeError('secret token')):
                collect_frigidaire_once(config,db)
            result=create_app(config,db).test_client().get('/api/status').json['devices'][0]
            self.assertIn('RuntimeError',result['health']['error'])
            self.assertNotIn('secret token',result['health']['error'])

    def test_omitted_filter_visible_as_unverified_in_both_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.sqlite3'; init_db(db)
            config={'devices':[], 'frigidaire':{'id':'frigidaire-dehum-lv','label':'Dehum','room':'Living Room','type':'frigidaire_cloud','enabled':True}}
            with patch('rems.app.read_frigidaire',side_effect=[([],{'filterState':'Clean'}),([],{'mode':'dry'})]), patch('rems.app.utc_now',side_effect=['2026-12-05T00:00:00+00:00','2026-12-05T00:01:00+00:00']):
                collect_frigidaire_once(config,db)
                collect_frigidaire_once(config,db)
            client=create_app(config,db).test_client()
            state=client.get('/api/status').json['devices'][0]['states']['filterState']
            dm=client.get('/api/device-management').json['devices'][0]
            self.assertEqual(state['value'],'Clean')
            self.assertNotEqual(state['quality'],'reported')
            self.assertEqual(dm['operational_status']['filterState'],state)
            self.assertEqual(dm['cloud_capabilities']['authorization'],'read-only')
