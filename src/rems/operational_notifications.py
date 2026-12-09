"""Read-only operational event projection into the existing durable outbox."""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def evaluate_operational(db_path, config, now=None):
    if not config.get('notifications', {}).get('enabled', True):
        return
    now = now or datetime.now(timezone.utc)
    at = now.isoformat(timespec='seconds')
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS operational_notification_keys (key TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS operational_notification_start (id INTEGER PRIMARY KEY, at TEXT NOT NULL)')
        db.execute('INSERT OR IGNORE INTO operational_notification_start VALUES (1,?)',(at,))
        start = db.execute('SELECT at FROM operational_notification_start').fetchone()[0]
        def emit(key, device, severity, message):
            if db.execute('INSERT OR IGNORE INTO operational_notification_keys VALUES (?)',(key,)).rowcount:
                db.execute('INSERT INTO notification_decisions(at,device_id,severity,kind,message) VALUES (?,?,?,?,?)',
                           (at,device,severity,'operational',message))
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'network_incidents' in tables:
            for r in db.execute('SELECT * FROM network_incidents WHERE confirmed_at>=? OR recovered_at>=? OR recovered_at IS NULL',(start,start)):
                k = f"wan:{r['id']}"
                emit(k+':outage','WAN','warning',f"WAN outage confirmed at {r['confirmed_at']}; delivery may be delayed by outage.")
                if r['recovered_at']:
                    emit(k+':restored','WAN','recovery',f"WAN restored at {r['recovered_at']} (incident {r['id']}).")
            for r in db.execute("SELECT * FROM router_recovery_attempts WHERE attempted_at>=? AND outcome IN ('failed','identity_blocked','command_uncertain')",(start,)):
                emit(f"router:{r['id']}:failed",'WAN','warning','Router recovery blocked, failed or uncertain; inspect System Status.')
        if 'meter_recovery' in tables:
            for r in db.execute("SELECT * FROM meter_recovery WHERE outcome='unverified' AND (attempted_at>=? OR closed_at IS NULL)",(start,)):
                emit(f"meter:{r['id']}:unverified",r['device_id'],'warning','Meter recovery not verified; inspect energy counter and System Status.')
            for r in db.execute("SELECT * FROM meter_recovery WHERE outcome='recovered' AND closed_at>=?",(start,)):
                if db.execute('SELECT 1 FROM operational_notification_keys WHERE key=?',(f"meter:{r['id']}:unverified",)).fetchone():
                    emit(f"meter:{r['id']}:restored",r['device_id'],'recovery','Energy counter advancement verified after earlier warning.')
            cutoff = max(start,(now-timedelta(hours=24)).isoformat(timespec='seconds'))
            for r in db.execute('SELECT device_id,COUNT(*) AS n,MAX(id) AS latest FROM meter_recovery WHERE attempted_at>=? GROUP BY device_id HAVING COUNT(*)>=3',(cutoff,)):
                day = now.astimezone(ZoneInfo('Pacific/Saipan')).date()
                emit(f"repeat:{r['device_id']}:{day}",r['device_id'],'warning',f"{r['n']} meter recovery attempts in the last 24 hours; inspect history.")
            local = now.astimezone(ZoneInfo('Pacific/Saipan'))
            end = local.replace(hour=0,minute=0,second=0,microsecond=0)
            begin = end-timedelta(days=1)
            lo = max(start,begin.astimezone(timezone.utc).isoformat(timespec='seconds'))
            hi = end.astimezone(timezone.utc).isoformat(timespec='seconds')
            rows = db.execute("SELECT device_id,COUNT(*) AS n FROM meter_recovery WHERE outcome='recovered' AND closed_at>=? AND closed_at<? GROUP BY device_id",(lo,hi)).fetchall()
            if rows:
                emit(f'daily:{begin.date()}','Meters','info',f'Meter recovery summary {begin.date()} ChST: '+', '.join(f"{r['device_id']}: {r['n']} verified" for r in rows))
        if 'frigidaire_state_transitions' in tables and config.get('frigidaire',{}).get('enabled'):
            for r in db.execute("SELECT * FROM frigidaire_state_transitions WHERE state_key='waterTankFull' AND (observed_at>=? OR id IN (SELECT MAX(id) FROM frigidaire_state_transitions WHERE state_key='waterTankFull' GROUP BY device_id)) ORDER BY id",(start,)):
                k = f"bucket:{r['id']}"
                if r['new_value']=='YES':
                    emit(k,r['device_id'],'critical','Empty dehumidifier water bucket; dehumidification suspended.')
                elif r['new_value']=='NO' and r['previous_value']=='YES' and r['observed_at']>=start:
                    prev = db.execute("SELECT MAX(id) FROM frigidaire_state_transitions WHERE device_id=? AND state_key='waterTankFull' AND new_value='YES' AND id<?",(r['device_id'],r['id'])).fetchone()[0]
                    if db.execute('SELECT 1 FROM operational_notification_keys WHERE key=?',(f'bucket:{prev}',)).fetchone():
                        emit(k,r['device_id'],'recovery','Dehumidifier bucket no longer reports full.')
