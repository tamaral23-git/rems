"""Offline export tests: synthetic production-shaped DB, never live storage."""
import csv
import importlib.util
import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

import pytest
from rems.compact_schema import initialize

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/export_scientific_data.py'
spec = importlib.util.spec_from_file_location('export_scientific_data', SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
END = datetime(2026, 12, 26, tzinfo=timezone.utc)
END_MS = mod.millis(END)
START_MS = END_MS - 28 * 86400000


def rows(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode())))


def test_raw_export_with_wal_boundaries_and_history(tmp_path):
    p = tmp_path / 'compact.db'
    db = sqlite3.connect(p)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        initialize(db)
        with db:
            db.execute("INSERT INTO measurement_streams VALUES(1,'fan','Bedroom','power_w','W','poll',NULL,NULL)")
            db.execute("INSERT INTO measurement_streams VALUES(2,'outdoor-metar-pgsn','outdoor','temperature_c','C','metar',NULL,NULL)")
            db.execute("INSERT INTO observation_quality VALUES (1,'ok'),(2,'stale')")
            # More than the dashboard API's 20,000-row limit.
            db.executemany('INSERT INTO observations VALUES(?,1,?,?,8,1)', (
                (i+1, START_MS+i*60000, START_MS+i*60000+600) for i in range(40320)))
            db.execute('INSERT INTO observations VALUES(50001,1,?,?,9,1)', (START_MS-1000,START_MS-500))
            db.execute('INSERT INTO observations VALUES(50002,1,?,?,10,1)', (END_MS,END_MS))
            db.execute('INSERT INTO observations VALUES(50003,2,?,?,28.5,2)', (START_MS+300,END_MS-10))
            db.execute('CREATE TABLE frigidaire_state_transitions(id,device_id,state_key,previous_value,new_value,observed_at,previous_observed_at,event_kind)')
            db.execute("INSERT INTO frigidaire_state_transitions VALUES(1,'dehum','fanSpeedSetting',NULL,'Low','2026-11-01T00:00:00+00:00',NULL,'baseline')")
            db.execute("INSERT INTO frigidaire_state_transitions VALUES(2,'dehum','fanSpeedSetting','Low','Medium','2026-12-20T00:00:00+00:00','2026-12-19T23:59:00+00:00','change')")
            db.execute("CREATE TABLE command_audit(id,at,device_id,action,outcome,detail)")
            db.execute("INSERT INTO command_audit VALUES(1,'2026-12-20T00:00:00+00:00','fan','set_relay','verified','PRIVATE_TOKEN')")
            db.execute("CREATE TABLE environmental_context(record_id,revision,recorded_at,source,voided,payload)")
            db.execute("INSERT INTO environmental_context VALUES(1,1,'2026-12-20T00:00:00+00:00','operator',0,?)",
                       (json.dumps({'kind':'state','category':'building','subject':'Curtains','value':'Installed','notes':'PRIVATE_TOKEN'}),))
        # Keep the writer connection open: export must read committed WAL records.
        with sqlite3.connect(str(p)+'.schedule.sqlite3') as sched:
            sched.execute('CREATE TABLE schedule_configs(revision,effective_at,anchor,phase_base,on_seconds,off_seconds)')
            sched.execute('INSERT INTO schedule_configs VALUES(1,?,?,0,7200,3600)',(START_MS/1000,START_MS/1000))
            sched.execute('CREATE TABLE override_history(at,event,desired,expires,outcome,request_id)')
            sched.execute("INSERT INTO override_history VALUES(?,'override',1,NULL,'verified','PRIVATE_TOKEN')",(START_MS/1000+12,))
        c = tmp_path/'config.json'
        c.write_text(json.dumps({'devices':[{'id':'fan','label':'Fan','host':'PRIVATE_TOKEN'}],
                                 'electricity':{'usd_per_kwh':0.5},'mqtt':{'password':'PRIVATE_TOKEN'}}))
        out = tmp_path/'result.zip'
        report = mod.export(p,out,28,END,c)
        assert report['files']['observations.csv']==40321
        assert report['files']['preceding_observations.csv']==1
        assert report['stream_coverage'][0]['largest_internal_gap_ms']==60000
        assert report['stream_coverage'][1]['count_by_quality_id']=={'2':1}
        with ZipFile(out) as z:
            assert z.testzip() is None
            data=rows(z,'observations.csv')
            assert len(data)==40321
            assert all(START_MS<=int(r['observed_at_ms'])<END_MS for r in data)
            assert rows(z,'preceding_observations.csv')[0]['observation_id']=='50001'
            assert len(rows(z,'frigidaire_state_transitions.csv'))==2
            assert 'environmental_context.csv' not in z.namelist()
            assert rows(z,'schedules/shelly-vornado-lv/schedule_configs.csv')[0]['on_seconds']=='7200'
            assert all(b'PRIVATE_TOKEN' not in z.read(n) for n in z.namelist())
            assert 'schedules/shelly-vornado-br/' in report['unavailable']
        assert db.execute('SELECT COUNT(*) FROM environmental_context').fetchone()[0]==1
        assert db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==40323
        assert db.execute('SELECT value FROM observations WHERE observation_id=50002').fetchone()[0]==10
        with pytest.raises(ValueError,match='already exists'):
            mod.export(p,out,28,END)
    finally:
        db.close()


def test_refuses_missing_or_wrong_database_without_creating_export(tmp_path):
    p=tmp_path/'missing.db'
    out=tmp_path/'out.zip'
    with pytest.raises(ValueError):
        mod.export(p,out,28,END)
    assert not p.exists() and not out.exists()
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE samples (id)')
    with pytest.raises(ValueError,match='compact schema'):
        mod.export(p,out,28,END)
    assert not out.exists()
    assert not list(tmp_path.glob('.rems-export-*'))
