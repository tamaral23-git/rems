"""Opt-in outbound Telegram delivery of persisted REMS notification decisions.

No incoming commands. Does not modify collectors or device control.
"""
import argparse
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import error, parse, request

LOG = logging.getLogger('rems.telegram')


def now_utc():
    return datetime.now(timezone.utc)


def init_delivery(db_path):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS telegram_deliveries (
            decision_id INTEGER PRIMARY KEY, status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT NOT NULL,
            last_attempt_at TEXT, delivered_at TEXT, last_error TEXT,
            FOREIGN KEY(decision_id) REFERENCES notification_decisions(id))''')
        db.execute('CREATE INDEX IF NOT EXISTS telegram_deliveries_due ON telegram_deliveries(status,next_attempt_at)')
        db.execute('''CREATE TABLE IF NOT EXISTS telegram_activation (id INTEGER PRIMARY KEY CHECK(id=1), activated_at TEXT NOT NULL, first_decision_id INTEGER NOT NULL)''')


def enqueue_decisions(db_path, now=None):
    """Idempotently enqueue all decisions, including those created while offline."""
    at = (now or now_utc()).isoformat(timespec='seconds')
    with sqlite3.connect(db_path, timeout=15) as db:
        activation = db.execute('SELECT first_decision_id FROM telegram_activation WHERE id=1').fetchone()
        if not activation:
            return 0
        result = db.execute('''INSERT OR IGNORE INTO telegram_deliveries(decision_id,status,next_attempt_at)
            SELECT n.id,'pending',? FROM notification_decisions n
            WHERE n.id>=? AND (n.kind!='recovery' OR EXISTS (
                SELECT 1 FROM telegram_deliveries d
                JOIN notification_decisions p ON p.id=d.decision_id
                WHERE d.status='delivered' AND p.kind='problem' AND p.device_id=n.device_id
                  AND p.id<n.id AND p.at>=COALESCE((
                    SELECT MAX(e.at) FROM health_events e
                    WHERE e.device_id=n.device_id AND e.event_type='problem'
                      AND e.at<=n.at), p.at)))''', (at, activation[0]))
        return result.rowcount


def init_activation(db_path, now=None):
    '''First opt-in creates a durable high-water mark, never a backlog.'''
    at = (now or now_utc()).isoformat(timespec='seconds')
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS telegram_activation (
            id INTEGER PRIMARY KEY CHECK(id=1), activated_at TEXT NOT NULL,
            first_decision_id INTEGER NOT NULL)''')
        db.execute('BEGIN IMMEDIATE')
        db.execute('''INSERT OR IGNORE INTO telegram_activation(id,activated_at,first_decision_id)
            SELECT 1,?,COALESCE(MAX(id),0)+1 FROM notification_decisions''', (at,))
        boundary = db.execute('SELECT first_decision_id FROM telegram_activation WHERE id=1').fetchone()[0]
        db.execute('''UPDATE telegram_deliveries SET status='skipped',last_error='pre_activation'
            WHERE decision_id<? AND status IN ('pending','retry','sending')''', (boundary,))
        return boundary


def send_message(token, chat_id, message, opener=None):
    if not token or not chat_id:
        raise ValueError('Telegram credentials missing')
    url = 'https://api.telegram.org/bot' + token + '/sendMessage'
    data = parse.urlencode({'chat_id': chat_id, 'text': message}).encode('utf-8')
    req = request.Request(url, data=data, method='POST')
    # Caller can inject an opener in tests; never include token or URL in error strings.
    response = (opener or request.urlopen)(req, timeout=12)
    with response as stream:
        payload = json.load(stream)
    if payload.get('ok') is not True:
        raise RuntimeError('Telegram rejected message')
    return True


def deliver_due(db_path, token, chat_id, now=None, sender=send_message, limit=10):
    """Claim rows atomically; network operations occur outside SQLite transaction.

    'sending' leases expire after 2 minutes for restart recovery. A crash after
    Telegram accepts a message but before SQLite commit may cause a duplicate.
    """
    now = now or now_utc()
    at = now.isoformat(timespec='seconds')
    claimed = []
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        db.execute('''UPDATE telegram_deliveries SET status='retry',next_attempt_at=?
            WHERE status='sending' AND last_attempt_at<=?''',
            (at, (now-timedelta(minutes=2)).isoformat(timespec='seconds')))
        rows = db.execute('''SELECT d.decision_id,n.severity,n.kind,n.device_id,n.message
            FROM telegram_deliveries d JOIN notification_decisions n ON n.id=d.decision_id
            WHERE d.status IN ('pending','retry') AND d.next_attempt_at<=?
              AND d.decision_id >= COALESCE((SELECT first_decision_id FROM telegram_activation WHERE id=1), 9223372036854775807)
            ORDER BY d.decision_id LIMIT ?''', (at, max(1,min(int(limit),50)))).fetchall()
        for r in rows:
            db.execute('''UPDATE telegram_deliveries SET status='sending',attempts=attempts+1,
                last_attempt_at=? WHERE decision_id=?''', (at,r['decision_id']))
            claimed.append(dict(r))
    results = []
    for row in claimed:
        msg = f"REMS {row['severity'].upper()} — {row['device_id']}\n{row['message']}\n{at} UTC"
        try:
            sender(token, chat_id, msg)
        except Exception as exc:
            # Do not store exception text: HTTP errors may include token-bearing URLs.
            err_type = type(exc).__name__
            with sqlite3.connect(db_path, timeout=15) as db:
                attempts = db.execute('SELECT attempts FROM telegram_deliveries WHERE decision_id=?',
                                      (row['decision_id'],)).fetchone()[0]
                delay = min(3600, 30 * (2 ** min(attempts-1, 7)))
                db.execute('''UPDATE telegram_deliveries SET status='retry',last_error=?,next_attempt_at=?
                    WHERE decision_id=?''', (err_type,(now+timedelta(seconds=delay)).isoformat(timespec='seconds'),row['decision_id']))
            LOG.warning('Telegram delivery failed for decision %s (%s)', row['decision_id'], err_type)
            results.append((row['decision_id'],'retry'))
        else:
            with sqlite3.connect(db_path, timeout=15) as db:
                db.execute('''UPDATE telegram_deliveries SET status='delivered',delivered_at=?,last_error=NULL
                    WHERE decision_id=?''', (at,row['decision_id']))
            results.append((row['decision_id'],'delivered'))
    return results


def recent_deliveries(db_path, limit=100):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('''SELECT d.*,n.severity,n.kind,n.device_id
            FROM telegram_deliveries d JOIN notification_decisions n ON n.id=d.decision_id
            ORDER BY d.decision_id DESC LIMIT ?''',(max(1,min(int(limit),500)),))]


def main():
    parser = argparse.ArgumentParser(description='Send a single manual Telegram connectivity test')
    parser.add_argument('--test', action='store_true', required=True)
    args = parser.parse_args()
    # run_rems.sh sources this file automatically; CLI can be launched independently.
    env_path = Path.home()/'.config/rems/mqtt.env'
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.strip().startswith('#') or '=' not in line:
                continue
            key,value = line.split('=',1)
            if key in ('REMS_TELEGRAM_BOT_TOKEN','REMS_TELEGRAM_CHAT_ID'):
                os.environ.setdefault(key, value.strip().strip('"').strip("'"))
    send_message(os.getenv('REMS_TELEGRAM_BOT_TOKEN'),os.getenv('REMS_TELEGRAM_CHAT_ID'),
                 'REMS v0.3.3c: manual delivery test successful. Automatic alerts remain opt-in.')
    print('Telegram API accepted test message.')


if __name__ == '__main__':
    main()
