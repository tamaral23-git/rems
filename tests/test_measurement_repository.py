import sqlite3
import unittest
from rems import measurement_repository as repo

class RepositoryTests(unittest.TestCase):
    def test_legacy_semantics_and_transaction(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY, device_id TEXT, room TEXT, metric TEXT, value REAL, unit TEXT, observed_at TEXT, received_at TEXT, source TEXT, quality TEXT)')
        a = ('d','r','m',1.0,'W','2026-11-26T00:01:00+00:00','2026-11-26T00:02:00+00:00','mqtt','ok')
        b = ('d','r','m',2.0,'W','2026-11-26T00:00:00+00:00','2026-11-26T00:03:00+00:00','mqtt','suspect')
        repo.insert_many(db,[a,b])
        self.assertEqual(repo.latest_by_stream(db)[0][4],2.0)
        self.assertEqual(repo.history(db,'d','m',b[5]),[(a[5],1.0,'W','ok'),(b[5],2.0,'W','suspect')])
        db.row_factory = sqlite3.Row
        self.assertEqual(repo.latest_by_stream(db)[0]['quality'],'suspect')
        db.rollback()
        self.assertEqual(repo.latest_by_stream(db),[])

    def test_analytical_query_boundaries_and_order(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY, device_id TEXT, room TEXT, metric TEXT, value REAL, unit TEXT, observed_at TEXT, received_at TEXT, source TEXT, quality TEXT)')
        def add(metric, value, at, received, quality='ok', device='d'):
            repo.insert_many(db, [(device,'r',metric,value,'u',at,received,'mqtt',quality)])
        add('energy_wh_counter', 20, '02', '04')
        add('energy_wh_counter', 10, '01', '05', 'suspect')
        add('energy_wh_counter', 21, '02', '03')
        add('energy_wh_counter', 30, '03', '06')
        add('power_w', 4, '02', '07')
        add('switch_output', 1, '02', '04')
        add('switch_output', 0, '01', '05')
        add('switch_output', 1, '02', '06')
        add('energy_wh_counter', 99, '02', '09', device='other')
        self.assertEqual(repo.energy_counter_history(db,'d','01','02'), [('01',10),('02',20),('02',21)])
        self.assertEqual(repo.latest_environment_observation(db,'d','energy_wh_counter'), (30,'03','ok'))
        self.assertEqual(repo.environment_history(db,'d','energy_wh_counter','01','01'), [('01',10,'suspect')])
        self.assertEqual(repo.meter_observations(db,'d','02'), [('energy_wh_counter',20,'02'),('energy_wh_counter',21,'02'),('power_w',4,'02'),('energy_wh_counter',30,'03')])
        self.assertEqual(repo.relay_history(db,'d','01'), [('02',1),('01',0),('02',1)])
        self.assertEqual(repo.latest_relay(db,'d'), (1,'02'))
        self.assertEqual(repo.recovery_counter_values(db,'d','01','02'), [(20,),(21,)])
        self.assertEqual(dict(repo.latest_reception_by_device(db)), {'d':'07','other':'09'})
        self.assertEqual(dict(repo.latest_meter_reception(db,'d')), {'energy_wh_counter':'06','power_w':'07'})
        self.assertIsNone(repo.latest_relay(db,'missing'))
        db.row_factory = sqlite3.Row
        self.assertEqual(repo.latest_reception_by_device(db)[0]['last_sample'], '07')
