"""Persistent, local-only reporting-health transitions; never issues device commands."""
import sqlite3
from datetime import datetime, timezone
from .reporting_health import reporting_health


def init_health_events(db_path):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS reporting_state (
            device_id TEXT PRIMARY KEY, state TEXT NOT NULL, observed_at TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS health_events (
            id INTEGER PRIMARY KEY, at TEXT NOT NULL, device_id TEXT NOT NULL,
            label TEXT NOT NULL, previous_state TEXT NOT NULL,
            state TEXT NOT NULL, event_type TEXT NOT NULL, reason TEXT NOT NULL)''')
        db.execute('CREATE INDEX IF NOT EXISTS health_events_recent ON health_events(id DESC)')


def record_reporting_transitions(db_path, config, now=None):
    """One atomic batch; first observation establishes a baseline, not an alert."""
    now = now or datetime.now(timezone.utc)
    result = reporting_health(db_path, config, now)
    if not result['enabled']:
        return []
    timestamp = now.isoformat(timespec='seconds')
    emitted = []
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('BEGIN IMMEDIATE')
        for device in result['devices']:
            device_id, state = device['device_id'], device['state']
            old = db.execute('SELECT state FROM reporting_state WHERE device_id=?', (device_id,)).fetchone()
            if old is not None and old[0] != state:
                previous = old[0]
                if state == 'reporting' and previous not in ('reporting', 'disabled'):
                    event_type = 'recovered'
                elif state in ('stale', 'collection_error', 'no_data'):
                    event_type = 'problem'
                else:
                    event_type = 'state_change'
                event = (timestamp, device_id, device['label'], previous, state, event_type, device['reason'])
                db.execute('''INSERT INTO health_events
                    (at,device_id,label,previous_state,state,event_type,reason)
                    VALUES (?,?,?,?,?,?,?)''', event)
                emitted.append(dict(zip(('at','device_id','label','previous_state','state','event_type','reason'), event)))
            db.execute('''INSERT INTO reporting_state(device_id,state,observed_at) VALUES (?,?,?)
                ON CONFLICT(device_id) DO UPDATE SET state=excluded.state, observed_at=excluded.observed_at''',
                (device_id,state,timestamp))
    return emitted


def recent_health_events(db_path, limit=100):
    limit = max(1, min(int(limit), 500))
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('''SELECT id,at,device_id,label,previous_state,state,event_type,reason
            FROM health_events ORDER BY id DESC LIMIT ?''', (limit,))]
