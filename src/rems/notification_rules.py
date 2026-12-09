"""Local-only notification decisions derived from persistent reporting transitions.

No network delivery, device commands, or collector modifications.
"""
import sqlite3
from datetime import datetime, timezone

DEFAULTS = {'enabled': True, 'warning_after_seconds': 300, 'critical_after_seconds': 1800,
            'cooldown_seconds': 3600}
BAD_STATES = ('stale', 'collection_error', 'no_data')


def init_notifications(db_path):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS notification_decisions (
            id INTEGER PRIMARY KEY, at TEXT NOT NULL, device_id TEXT NOT NULL,
            health_event_id INTEGER, severity TEXT NOT NULL, kind TEXT NOT NULL,
            message TEXT NOT NULL, UNIQUE(device_id, health_event_id, severity, kind))''')
        db.execute('CREATE INDEX IF NOT EXISTS notification_decisions_recent ON notification_decisions(id DESC)')
        db.execute('''CREATE TABLE IF NOT EXISTS baseline_problem_episodes (device_id TEXT PRIMARY KEY, since_at TEXT NOT NULL)''')


def evaluate_notifications(db_path, config, now=None):
    """Evaluate current persistent reporting state; persist decisions exactly once.

    Warning and critical delays are measured from the start of the latest
    uninterrupted problem episode, not from the most recent bad-state transition.
    Recovery is emitted only if a prior warning/critical decision was recorded.
    """
    settings = {**DEFAULTS, **config.get('notifications', {})}
    if not settings['enabled']:
        return []
    warning = max(0, int(settings['warning_after_seconds']))
    critical = max(warning, int(settings['critical_after_seconds']))
    cooldown = max(0, int(settings['cooldown_seconds']))
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('now must be timezone-aware')
    emitted = []
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        states = db.execute('SELECT device_id,state FROM reporting_state').fetchall()
        for entry in states:
            device_id, state = entry['device_id'], entry['state']
            # An initial unhealthy state has no transition event. Establish a
            # durable episode clock instead of silently ignoring the device.
            if state in BAD_STATES:
                db.execute('''INSERT OR IGNORE INTO baseline_problem_episodes(device_id,since_at)
                              VALUES (?,?)''', (device_id, now.isoformat(timespec='seconds')))
            else:
                db.execute('DELETE FROM baseline_problem_episodes WHERE device_id=?', (device_id,))
            history = db.execute('SELECT * FROM health_events WHERE device_id=? ORDER BY id DESC', (device_id,)).fetchall()
            if state in BAD_STATES:
                # Find the start of the current continuous bad-state episode.
                episode = []
                for event in history:
                    if event['state'] not in BAD_STATES:
                        break
                    episode.append(event)
                if not episode:
                    # No transition has been recorded for this episode; use the
                    # persistent baseline clock. NULL event ID is supported.
                    baseline = db.execute('SELECT since_at FROM baseline_problem_episodes WHERE device_id=?',
                                          (device_id,)).fetchone()
                    if not baseline:
                        continue
                    first_id = None
                    start = datetime.fromisoformat(baseline['since_at'])
                else:
                    first_id = episode[-1]['id']
                    start = datetime.fromisoformat(episode[-1]['at'])
                age = max(0, (now - start).total_seconds())
                severity = 'critical' if age >= critical else ('warning' if age >= warning else None)
                if not severity:
                    continue
                existing = db.execute('''SELECT at FROM notification_decisions
                    WHERE device_id=? AND health_event_id IS ? AND kind='problem' AND severity=?
                    AND at>=?''', (device_id, first_id, severity, start.isoformat(timespec='seconds'))).fetchone()
                if existing:
                    continue
                last = db.execute('''SELECT at FROM notification_decisions
                    WHERE device_id=? AND kind='problem' ORDER BY id DESC LIMIT 1''', (device_id,)).fetchone()
                if severity != 'critical' and last and (now - datetime.fromisoformat(last['at'])).total_seconds() < cooldown:
                    continue
                if first_id is None:
                    # Record one synthetic transition at the original baseline
                    # time, allowing recovery to be associated with this episode.
                    cur = db.execute('''INSERT INTO health_events
                        (at,device_id,label,previous_state,state,event_type,reason)
                        VALUES (?,?,?,?,?,?,?)''',
                        (start.isoformat(timespec='seconds'), device_id, device_id,
                         'baseline', state, 'problem', 'unhealthy_at_startup'))
                    first_id = cur.lastrowid
                kind, health_event_id = 'problem', first_id
                message = f'{device_id}: {state} for {int(age)} seconds'
            elif state == 'reporting' and history and history[0]['event_type'] == 'recovered':
                latest = history[0]
                health_event_id = latest['id']
                already = db.execute('''SELECT 1 FROM notification_decisions WHERE
                    device_id=? AND health_event_id=? AND kind='recovery' ''', (device_id, health_event_id)).fetchone()
                if already:
                    continue
                previous = db.execute('''SELECT id,at FROM notification_decisions WHERE device_id=?
                    AND kind='problem' ORDER BY id DESC LIMIT 1''', (device_id,)).fetchone()
                if not previous:
                    continue
                # A previous alert must belong to the episode that just recovered.
                episode_start = next((e['at'] for e in history[1:] if e['state'] in BAD_STATES and e['previous_state'] not in BAD_STATES), None)
                if episode_start is None:
                    # Baseline episode recovered without a problem transition.
                    episode_start = next((e['at'] for e in history[1:] if e['state'] in BAD_STATES), None)
                if episode_start is None or previous['at'] < episode_start:
                    continue
                kind, severity = 'recovery', 'recovery'
                message = f'{device_id}: reporting recovered'
            else:
                continue
            at = now.isoformat(timespec='seconds')
            cur = db.execute('''INSERT OR IGNORE INTO notification_decisions
                (at,device_id,health_event_id,severity,kind,message) VALUES (?,?,?,?,?,?)''',
                (at,device_id,health_event_id,severity,kind,message))
            if cur.rowcount:
                emitted.append({'at':at,'device_id':device_id,'health_event_id':health_event_id,
                                'severity':severity,'kind':kind,'message':message})
    return emitted


def recent_notification_decisions(db_path, limit=100):
    limit = max(1, min(int(limit), 500))
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('''SELECT * FROM notification_decisions
            ORDER BY id DESC LIMIT ?''', (limit,))]
