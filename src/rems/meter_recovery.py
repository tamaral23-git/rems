from .command_policy import commands_enabled
"""Persistent single-attempt recovery for confirmed frozen Gen4 meters."""
from . import production_repository as measurements_repo
import sqlite3
import json
from .adapters.shelly_diagnostics import recovery_candidate
from datetime import datetime, timezone
from .device_identity import IdentityError
from .command_arbitration import ArbitrationBlocked
from .operational_service import authorized_dispatch, AuthorizationBlocked, dispatch_reboot
from .meter_health import detect_frozen_meters
from .adapters.shelly import read_device, reboot_device


def init_meter_recovery(path):
    with sqlite3.connect(path) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS meter_recovery (
          id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, suspected_at TEXT NOT NULL,
          last_seen TEXT NOT NULL, attempted_at TEXT, outcome TEXT NOT NULL,
          detail TEXT NOT NULL DEFAULT '', closed_at TEXT)''')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS meter_recovery_active ON meter_recovery(device_id) WHERE closed_at IS NULL')


def history(path):
    init_meter_recovery(path)
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('SELECT * FROM meter_recovery ORDER BY id DESC LIMIT 100')]


def check_meter_recovery(config, path, network, *, identity_service=None, now=None, detect=detect_frozen_meters, read=read_device, reboot=reboot_device, diagnostics=None):
    cfg = config.get('meter_recovery', {})
    if not cfg.get('enabled', False) or not config.get('meter_monitoring', {}).get('enabled', True):
        return
    confirmation = int(cfg.get('confirmation_seconds', 0))
    verification = int(cfg.get('verification_seconds', 300))
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec='seconds')
    def age(value):
        return (now-datetime.fromisoformat(value)).total_seconds()
    net_ok = (network.get('state') == 'online' and network.get('router_reachable') and
              network.get('wan_successes') == network.get('wan_attempts') and
              not network.get('recovery_attempted') and 0 <= age(network['checked_at']) <= 90)
    init_meter_recovery(path)
    def verified(did):
        if identity_service is None:
            raise IdentityError('Identity service unavailable')
        target = identity_service.verify(did)
        if target.logical_id != did:
            raise IdentityError('Logical identity mismatch')
        return target
    def identity_prefix(target):
        return f'{target.namespace}/{target.vendor_id} | '
    devices = {d['id']:d for d in config['devices'] if d.get('enabled') and d.get('type')=='shelly_plug_gen4'}
    for meter in detect(path, list(devices.values()), config.get('meter_monitoring', {}), now):
        did = meter['device_id']
        if did not in devices or did not in cfg.get('device_ids', []):
            continue
        candidate = bool(diagnostics and did != config.get("network_monitoring", {}).get("router_plug_device_id") and recovery_candidate(diagnostics(did)))
        diagnostic = False
        reserved = None
        with sqlite3.connect(path, timeout=15) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM meter_recovery WHERE device_id=? AND closed_at IS NULL',(did,)).fetchone()
            if row and row['attempted_at']:
                if 'diagnostic:' in row['detail']:
                    if not net_ok:
                        continue
                    try:
                        target = verified(did)
                        if not row['detail'].startswith(identity_prefix(target)):
                            raise IdentityError('Original recovery identity changed')
                        fresh = read({**devices[did], 'host':target.endpoint, 'expected_identity':target.vendor_id})
                        evidence = getattr(fresh, 'diagnostics', {})
                        before = json.loads(row['detail'].split('diagnostic:',1)[1].split(' | dispatch:',1)[0])
                        prior = before.get('status_evidence', {}).get('sys', {}).get('uptime')
                        current = evidence.get('status_evidence', {}).get('sys', {}).get('uptime')
                        # Verify a new boot and cleared time faults, not merely a successful RPC.
                        if (evidence.get('state') == 'no_anomaly_detected' and
                            (not before.get('zero_meter_with_relay_on') or
                             (evidence.get('status_evidence', {}).get('switch:0', {}).get('output') is True and
                              not evidence.get('zero_meter_with_relay_on'))) and
                            isinstance(prior,(int,float)) and isinstance(current,(int,float)) and
                            current <= age(row['attempted_at']) + 10 and current < prior + age(row['attempted_at']) - 2):
                            db.execute("UPDATE meter_recovery SET outcome='recovered',closed_at=?,detail=detail || ? WHERE id=?",(stamp,' | verified:'+json.dumps(evidence),row['id']))
                            continue
                    except Exception:
                        pass
                    if age(row['attempted_at']) >= verification and row['outcome'] != 'unverified':
                        db.execute("UPDATE meter_recovery SET outcome='unverified',detail=detail || '; verification expired; retry locked' WHERE id=?",(row['id'],))
                    continue
                values = measurements_repo.recovery_counter_values(db, did,row['attempted_at'],stamp)
                if len(values)>=2 and values[-1][0]-values[0][0] > float(config.get('meter_monitoring',{}).get('energy_tolerance_wh',.001)):
                    try:
                        target = verified(did)
                        if not row['detail'].startswith(identity_prefix(target)):
                            raise IdentityError('Original recovery identity unavailable or changed')
                    except IdentityError:
                        db.execute("UPDATE meter_recovery SET outcome='unverified' WHERE id=?",(row['id'],))
                    else:
                        db.execute("UPDATE meter_recovery SET outcome='recovered',closed_at=?,detail=? WHERE id=?",(stamp,identity_prefix(target)+'Post-attempt energy counter advanced',row['id']))
                elif age(row['attempted_at']) >= verification and row['outcome'] in ('reserved','command_sent','command_uncertain'):
                    db.execute("UPDATE meter_recovery SET outcome='unverified',detail=detail || '; verification window expired; automatic retry locked' WHERE id=?",(row['id'],))
                continue
            if not net_ok or not (meter['suspected_frozen'] or candidate):
                if row:
                    db.execute("UPDATE meter_recovery SET outcome='cleared',closed_at=? WHERE id=?",(stamp,row['id']))
                continue
            if not row or age(row['last_seen']) > 180:
                if row:
                    db.execute("UPDATE meter_recovery SET outcome='cleared',closed_at=? WHERE id=?",(stamp,row['id']))
                db.execute("INSERT INTO meter_recovery(device_id,suspected_at,last_seen,outcome) VALUES(?,?,?,'confirming')",(did,stamp,stamp))
                row = db.execute('SELECT * FROM meter_recovery WHERE device_id=? AND closed_at IS NULL',(did,)).fetchone()
            db.execute('UPDATE meter_recovery SET last_seen=? WHERE id=?',(stamp,row['id']))
            last = db.execute('SELECT MAX(attempted_at) FROM meter_recovery WHERE device_id=?',(did,)).fetchone()[0]
            if (not candidate and age(row['suspected_at']) < confirmation) or (last and age(last)<3600):
                continue
            if not commands_enabled(config):
                continue
            # Fresh direct RPC must agree with the collector before reserving a reboot.
            try:
                target = verified(did)
                diagnostic_device = {**devices[did], 'host':target.endpoint, 'expected_identity':target.vendor_id}
                fresh = read(diagnostic_device)
                evidence = getattr(fresh, "diagnostics", {})
                diagnostic = candidate and recovery_candidate(evidence)
                metrics = {k:v for k,v,u in fresh}
                if not diagnostic and (not meter['suspected_frozen'] or metrics.get('switch_output') != 1 or metrics.get('power_w',0)<float(config.get('meter_monitoring',{}).get('min_active_power_w',1)) or abs(metrics['energy_wh_counter']-meter['energy_wh'])>float(config.get('meter_monitoring',{}).get('energy_tolerance_wh',.001))):
                    continue
            except IdentityError:
                db.execute("UPDATE meter_recovery SET outcome='identity_blocked',detail='Physical identity not verified; no reboot sent' WHERE id=?",(row['id'],))
                continue
            except Exception:
                continue
            reserved = row['id']
            db.execute("UPDATE meter_recovery SET attempted_at=?,outcome='reserved',detail=? WHERE id=?",(stamp,identity_prefix(target)+('diagnostic:'+json.dumps(evidence) if diagnostic else 'Dispatch pending'),reserved))
        if reserved is not None:
            try:
                with authorized_dispatch(path, identity_service, target, did,
                                         lambda: commands_enabled(config)):
                    try:
                        result = dispatch_reboot(devices[did], target, reserved, "meter_recovery", reboot)
                        if result.outcome.value != "acknowledged_unverified":
                            raise RuntimeError(result.detail)
                        outcome, detail = 'command_sent', 'Shelly.Reboot accepted; awaiting diagnostic verification' if diagnostic else 'Shelly.Reboot accepted; awaiting energy advancement'
                    except Exception as exc:
                        outcome, detail = 'command_uncertain', type(exc).__name__ + '; no automatic retry'
            except AuthorizationBlocked:
                with sqlite3.connect(path) as db:
                    db.execute("UPDATE meter_recovery SET attempted_at=NULL,outcome='authorization_blocked',detail='Device commands disabled' WHERE id=?", (reserved,))
                return
            except (IdentityError, ArbitrationBlocked) as exc:
                with sqlite3.connect(path) as db:
                    db.execute("UPDATE meter_recovery SET attempted_at=NULL,outcome=?,detail=? WHERE id=?",('arbitration_blocked' if isinstance(exc, ArbitrationBlocked) else 'identity_blocked',str(exc),reserved))
                return
            with sqlite3.connect(path) as db:
                if diagnostic:
                    db.execute('UPDATE meter_recovery SET outcome=?,detail=detail || ? WHERE id=?',(outcome,' | dispatch:'+detail,reserved))
                else:
                    db.execute('UPDATE meter_recovery SET outcome=?,detail=? WHERE id=?',(outcome,identity_prefix(target)+detail,reserved))
            # At most one reboot per network check; recheck WAN before another.
            return
