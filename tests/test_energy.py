import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from rems.energy import energy_report

class EnergyTests(unittest.TestCase):
    def test_midnight_gap_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.sqlite3'
            with sqlite3.connect(db) as con:
                con.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY,device_id TEXT,room TEXT,metric TEXT,value REAL,unit TEXT,observed_at TEXT,received_at TEXT,source TEXT,quality TEXT)')
            # Saipan Nov 11 midnight = UTC Nov 10 14:00.
            points=[('2026-11-10T13:55:00+00:00',1000),('2026-11-10T14:05:00+00:00',2000),
                    ('2026-11-10T14:10:00+00:00',2200),('2026-11-10T15:10:00+00:00',5000),
                    ('2026-11-10T15:15:00+00:00',100),('2026-11-10T15:20:00+00:00',300)]
            with sqlite3.connect(db) as con:
                con.executemany('INSERT INTO samples(device_id,room,metric,value,unit,observed_at,received_at,source,quality) VALUES (?,?,?,?,?,?,?,?,?)', [('plug','Bedroom','energy_wh_counter',v,'Wh',t,t,'test','ok') for t,v in points])
            devices=[{'id':'plug','label':'Bedroom fan','room':'Bedroom','type':'shelly_plug_gen4'}]
            report=energy_report(db,devices,0.53486,now=datetime(2026,11,10,16,tzinfo=timezone.utc))
            self.assertAlmostEqual(report['today_kwh'],.9)
            self.assertEqual(report['gap_count'],1)
            self.assertEqual(report['reset_count'],1)
            self.assertEqual(report['today_cost_usd'],.48)

if __name__=='__main__': unittest.main()
