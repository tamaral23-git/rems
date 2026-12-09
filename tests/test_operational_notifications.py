import sqlite3
from datetime import datetime, timezone, timedelta
from rems.notification_rules import init_notifications
from rems.operational_notifications import evaluate_operational


def test_operational(tmp_path):
    p=tmp_path/'test.db'; init_notifications(p)
    t=datetime(2026,11,26,12,tzinfo=timezone.utc)
    cfg={'frigidaire':{'enabled':True}}
    with sqlite3.connect(p) as db:
        db.executescript('''CREATE TABLE network_incidents(id INTEGER,confirmed_at TEXT,recovered_at TEXT);
        CREATE TABLE router_recovery_attempts(id INTEGER,attempted_at TEXT,outcome TEXT);
        CREATE TABLE meter_recovery(id INTEGER,device_id TEXT,attempted_at TEXT,outcome TEXT,closed_at TEXT);
        CREATE TABLE frigidaire_state_transitions(id INTEGER,device_id TEXT,state_key TEXT,previous_value TEXT,new_value TEXT,observed_at TEXT);''')
        db.execute('INSERT INTO network_incidents VALUES(1,?,?)',((t-timedelta(days=2)).isoformat(),(t-timedelta(days=1)).isoformat()))
    evaluate_operational(p,cfg,t)
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_decisions').fetchone()[0]==0
        db.execute('INSERT INTO network_incidents VALUES(2,?,NULL)',(t.isoformat(),))
        db.execute("INSERT INTO meter_recovery VALUES(1,'plug',?,'unverified',NULL)",(t.isoformat(),))
        db.execute("INSERT INTO frigidaire_state_transitions VALUES(1,'dehum','waterTankFull','NO','YES',?)",(t.isoformat(),))
    evaluate_operational(p,cfg,t); evaluate_operational(p,cfg,t)
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_decisions').fetchone()[0]==3
        db.execute('UPDATE network_incidents SET recovered_at=? WHERE id=2',(t.isoformat(),))
        db.execute("UPDATE meter_recovery SET outcome='recovered',closed_at=?",(t.isoformat(),))
        db.execute("INSERT INTO frigidaire_state_transitions VALUES(2,'dehum','waterTankFull','YES','NO',?)",(t.isoformat(),))
    evaluate_operational(p,cfg,t); evaluate_operational(p,cfg,t)
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_decisions').fetchone()[0]==6
    evaluate_operational(p,cfg,t+timedelta(days=1))
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_decisions').fetchone()[0]==7
