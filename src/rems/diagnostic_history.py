"""Independent operational telemetry; never authorizes commands."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS diagnostic_samples (
        id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, identity TEXT NOT NULL,
        received REAL NOT NULL, source TEXT NOT NULL, payload TEXT NOT NULL,
        UNIQUE(device_id,identity,received,source))''')
    db.execute('CREATE INDEX IF NOT EXISTS diagnostic_lookup ON diagnostic_samples(device_id,identity,received)')
    db.execute('''CREATE TABLE IF NOT EXISTS diagnostic_events (
        sample_id INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(sample_id,kind))''')


def audit_matches(raw_path, did, start, end):
    result = []
    if not Path(raw_path).is_file(): return result
    with sqlite3.connect(raw_path) as db:
        for table, field in [('meter_recovery','attempted_at'),('command_audit','at')]:
            if not db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone(): continue
            for rid, stamp, outcome in db.execute(f'SELECT id,{field},outcome FROM {table} WHERE device_id=? AND {field} IS NOT NULL ORDER BY id DESC LIMIT 100',(did,)):
                try: epoch=datetime.fromisoformat(stamp).timestamp()
                except (ValueError,TypeError): continue
                if start-5 <= epoch <= end+5:
                    result.append(dict(table=table,id=rid,at=stamp,outcome=outcome))
    return result


def record(path, raw_path, did, identity, received, source, payload):
    if not identity: return
    with sqlite3.connect(path,timeout=5) as db:
        schema(db)
        db.execute('BEGIN IMMEDIATE')
        prior=db.execute('SELECT received,payload FROM diagnostic_samples WHERE device_id=? AND identity=? AND source=? AND received<? ORDER BY received DESC LIMIT 1',(did,identity,source,received)).fetchone()
        cur=db.execute('INSERT OR IGNORE INTO diagnostic_samples(device_id,identity,received,source,payload) VALUES (?,?,?,?,?)',(did,identity,received,source,json.dumps(payload,allow_nan=False)))
        if not cur.rowcount or not prior: return
        old_at, old_json=prior; old=json.loads(old_json)
        events={}
        u=payload.get('uptime'); prev=old.get('uptime')
        if source=='http' and type(u) is int and type(prev) is int and u>=0 and prev>=0 and (u<prev or received-old_at-(u-prev)>120):
            boot=received-u
            if boot>old_at-5:
                matches=audit_matches(raw_path,did,old_at,received)
                events['restart']=dict(estimated_boot_epoch=boot,reset_reason=payload.get('reset_reason'),previous_reset_reason=old.get('reset_reason'),audit_candidates=matches,classification='audit_candidate' if matches else 'unexplained',previous_relay=old.get('relay'),relay=payload.get('relay'))
        for key in ('energy_wh','cfg_rev','schedule_rev'):
            a,b=old.get(key),payload.get(key)
            if type(a) in (int,float) and type(b) in (int,float) and b<a:
                events[key+'_decreased']={'previous':a,'current':b}
        if type(old.get('relay')) is bool and type(payload.get('relay')) is bool and old['relay']!=payload['relay']:
            events['relay_transition']={'previous':old['relay'],'current':payload['relay'],'source':payload.get('relay_source')}
        for kind, detail in events.items():
            db.execute('INSERT INTO diagnostic_events VALUES (?,?,?)',(cur.lastrowid,kind,json.dumps(detail)))


def history(path, did, limit=500):
    if not Path(path).exists(): return []
    with sqlite3.connect(path) as db:
        schema(db)
        rows=db.execute('SELECT id,identity,received,source,payload FROM diagnostic_samples WHERE device_id=? ORDER BY received DESC LIMIT ?',(did,limit)).fetchall()
        return [dict(id=i,identity=identity,received_epoch=t,source=s,telemetry=json.loads(p),events=[dict(kind=k,detail=json.loads(v)) for k,v in db.execute('SELECT kind,payload FROM diagnostic_events WHERE sample_id=?',(i,))]) for i,identity,t,s,p in rows]
