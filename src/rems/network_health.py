from .command_policy import commands_enabled
"""Read-only LAN/WAN monitoring for REMS. Never sends power commands."""
import socket
import json
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlsplit
import requests
from .command_arbitration import ArbitrationBlocked
from .router_recovery import validate_recovery_config, cycle_router_power, RouterCommandUncertain
from .device_identity import IdentityError

DEFAULT_TARGETS = ('https://www.google.com/generate_204', 'https://www.gstatic.com/generate_204', 'https://www.cloudflare.com/cdn-cgi/trace')

def validate_network_config(config):
    validate_recovery_config(config)
    cfg = config.get('network_monitoring', {})
    if not cfg.get('enabled', False):
        return
    if not 30 <= int(cfg.get('interval_seconds', 60)) <= 3600:
        raise ValueError('network_monitoring.interval_seconds must be 30..3600')
    if not 2 <= int(cfg.get('failure_threshold', 5)) <= 60:
        raise ValueError('network_monitoring.failure_threshold must be 2..60')
    router = cfg.get('router_host', '192.168.1.1')
    try:
        socket.inet_aton(router)
    except OSError as exc:
        raise ValueError('network_monitoring.router_host must be an IPv4 address') from exc
    targets = cfg.get('targets', DEFAULT_TARGETS)
    if not 2 <= len(targets) <= 5 or len(set(targets)) != len(targets):
        raise ValueError('network_monitoring requires 2..5 distinct targets')
    for target in targets:
        parsed = urlsplit(target)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ValueError('network_monitoring targets must be HTTPS URLs')

def init_network_db(db_path):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS network_checks (
            id INTEGER PRIMARY KEY, checked_at TEXT NOT NULL, router_reachable INTEGER NOT NULL,
            wan_successes INTEGER NOT NULL, wan_attempts INTEGER NOT NULL, state TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS network_incidents (
            id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, confirmed_at TEXT,
            recovered_at TEXT, last_state TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '')''')
        db.execute('CREATE INDEX IF NOT EXISTS network_checks_recent ON network_checks(checked_at)')
        db.execute('''CREATE TABLE IF NOT EXISTS router_recovery_attempts (
            id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL UNIQUE,
            attempted_at TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL)''')

def probe_router(host, timeout=3):
    # TCP connect tests router LAN reachability, not authenticated management access.
    try:
        with socket.create_connection((host, 80), timeout=timeout):
            return True
    except OSError:
        return False

def probe_wan(url, timeout=4):
    try:
        # Avoid redirect following, which can hide captive portals.
        response = requests.get(url, timeout=timeout, allow_redirects=False)
        return 200 <= response.status_code < 300
    except requests.RequestException:
        return False

def classify(router_reachable, wan_successes, wan_attempts):
    if wan_successes >= 2:
        return 'online'
    if wan_successes > 0:
        return 'degraded'
    if not router_reachable:
        return 'router_unreachable'
    return 'wan_unreachable'

def check_once(config, db_path, *, router_probe=probe_router, wan_probe=probe_wan, now=None, recovery_action=None, identity_service=None):
    cfg = config['network_monitoring']
    timestamp = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    router_ok = bool(router_probe(cfg.get('router_host', '192.168.1.1')))
    targets = cfg.get('targets', DEFAULT_TARGETS)
    successes = sum(bool(wan_probe(target)) for target in targets)
    state = classify(router_ok, successes, len(targets))
    threshold = int(cfg.get('failure_threshold', 5))
    reserved_incident = None
    enabled = commands_enabled(config) and bool(cfg.get('automatic_recovery_enabled', False))
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute('INSERT INTO network_checks(checked_at,router_reachable,wan_successes,wan_attempts,state) VALUES(?,?,?,?,?)',
                   (timestamp, int(router_ok), successes, len(targets), state))
        recent = db.execute('SELECT state FROM network_checks ORDER BY id DESC LIMIT ?', (threshold,)).fetchall()
        active = db.execute('SELECT id FROM network_incidents WHERE recovered_at IS NULL ORDER BY id DESC LIMIT 1').fetchone()
        if state == 'online':
            if active:
                db.execute('UPDATE network_incidents SET recovered_at=?,last_state=? WHERE id=?', (timestamp, 'recovered', active[0]))
        elif state == 'wan_unreachable':
            if not active and len(recent) == threshold and all(row[0] == 'wan_unreachable' for row in recent):
                cursor = db.execute('INSERT INTO network_incidents(started_at,confirmed_at,last_state,notes) VALUES(?,?,?,?)',
                           (timestamp, timestamp, state, 'WAN outage confirmed'))
                if enabled:
                    reserved_incident = cursor.lastrowid
                    db.execute('INSERT INTO router_recovery_attempts(incident_id,attempted_at,outcome,detail) VALUES(?,?,?,?)',
                               (reserved_incident, timestamp, 'reserved', 'Single recovery attempt reserved'))
            elif active:
                db.execute('UPDATE network_incidents SET last_state=? WHERE id=?', (state, active[0]))
        elif active:
            db.execute('UPDATE network_incidents SET last_state=? WHERE id=?', (state, active[0]))
        # Retain latest 10,000 samples to avoid unbounded database growth.
        db.execute('DELETE FROM network_checks WHERE id NOT IN (SELECT id FROM network_checks ORDER BY id DESC LIMIT 10000)')
    if reserved_incident is not None:
        try:
            if recovery_action is None:
                recovery_action = lambda c: cycle_router_power(c, identity_service=identity_service, arbitration_path=db_path)
            detail = str(recovery_action(config))
            outcome = 'command_sent'
        except ArbitrationBlocked as exc:
            outcome, detail = 'arbitration_blocked', str(exc)
        except IdentityError as exc:
            outcome, detail = 'identity_blocked', str(exc)
        except RouterCommandUncertain as exc:
            outcome, detail = 'command_uncertain', str(exc)
        except Exception as exc:
            outcome = 'failed'
            detail = f'{type(exc).__name__}: {exc}'[:500]
        with sqlite3.connect(db_path, timeout=15) as db:
            db.execute('UPDATE router_recovery_attempts SET outcome=?,detail=? WHERE incident_id=?',
                       (outcome, detail, reserved_incident))
    # WAN restoration is independent of command acknowledgement. Verify the original
    # plug after restoration, including after a process restart. Never send another command.
    if state == 'online' and identity_service is not None:
        with sqlite3.connect(db_path, timeout=15) as db:
            pending = db.execute("""SELECT a.id,a.detail,a.outcome FROM router_recovery_attempts a
                JOIN network_incidents i ON i.id=a.incident_id
                WHERE i.recovered_at IS NOT NULL AND a.outcome IN ('command_sent','command_uncertain')
                ORDER BY a.id DESC LIMIT 1""").fetchone()
        if pending:
            try:
                detail = json.loads(pending[1])
                if not isinstance(detail, dict):
                    raise ValueError('Legacy attempt has no identity')
                target = identity_service.verify(detail['logical_id'])
                if (target.namespace, target.vendor_id) != (detail['namespace'], detail['vendor_id']):
                    raise IdentityError('Original router plug identity not verified')
            except (ValueError, KeyError, TypeError):
                pass  # Leave unverified; a later online check may corroborate identity.
            else:
                detail.update(verified_at=timestamp, verified_endpoint=target.endpoint,
                              dispatch_outcome=pending[2])
                with sqlite3.connect(db_path, timeout=15) as db:
                    db.execute('UPDATE router_recovery_attempts SET outcome=?,detail=? WHERE id=? AND outcome=?',
                               ('identity_and_wan_verified', json.dumps(detail), pending[0], pending[2]))
    return {'checked_at': timestamp, 'router_reachable': router_ok,
            'wan_successes': successes, 'wan_attempts': len(targets), 'state': state,
            'automatic_recovery_enabled': enabled, 'recovery_attempted': reserved_incident is not None}

def recent_network_status(db_path):
    with sqlite3.connect(db_path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        latest = db.execute('SELECT * FROM network_checks ORDER BY id DESC LIMIT 1').fetchone()
        incidents = db.execute('SELECT * FROM network_incidents ORDER BY id DESC LIMIT 20').fetchall()
        attempts = db.execute('SELECT * FROM router_recovery_attempts ORDER BY id DESC LIMIT 20').fetchall()
    return {'latest': dict(latest) if latest else None,
            'incidents': [dict(row) for row in incidents],
            'recovery_attempts': [dict(row) for row in attempts]}
