from .command_policy import commands_enabled
from .observation_handlers import Handler, ObservationHandlers, project
from .command_arbitration import ArbitrationBlocked
from .operational_service import OperationalService, authorized_dispatch, AuthorizationBlocked, dispatch_reboot
from .operational_contract import Action
from . import production_repository as measurements_repo
import argparse
import json
import logging
import os
import signal
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
import ipaddress
from flask import Flask, jsonify, request, send_from_directory
from .adapters.shelly import read_device, reboot_device
from .device_identity import IdentityService, IdentityError
from .adapters.mqtt import MQTTCollector
from .energy import energy_report
from .environmental_analytics import latest_environment
from .environmental_history import historical_environment
from .adapters.frigidaire import read_frigidaire, DIAGNOSTIC_KEY
from .meter_health import detect_frozen_meters
from .meter_recovery import check_meter_recovery, history as meter_recovery_history
from .reporting_health import reporting_health
from .health_events import init_health_events, record_reporting_transitions, recent_health_events
from .operational_notifications import evaluate_operational
from .notification_rules import init_notifications, evaluate_notifications, recent_notification_decisions
from .network_health import validate_network_config, init_network_db, check_once as check_network_once, recent_network_status
from .telegram_delivery import init_delivery, init_activation, enqueue_decisions, deliver_due, recent_deliveries

LOG = logging.getLogger('rems')
BASE = Path(__file__).resolve().parents[2]

def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def load_config(path):
    config = json.loads(Path(path).read_text())
    ids = [d['id'] for d in config['devices']]
    if len(ids) != len(set(ids)):
        raise ValueError('Device IDs must be unique')
    if int(config['poll_seconds']) < 10:
        raise ValueError('poll_seconds must be >= 10')
    frigidaire = config.get('frigidaire', {})
    if frigidaire.get('enabled'):
        interval = int(frigidaire.get('poll_seconds', 300))
        if not 60 <= interval <= 86400:
            raise ValueError('frigidaire.poll_seconds must be between 60 and 86400')
    monitoring = config.get('meter_monitoring', {})
    if monitoring.get('enabled', True):
        if not 5 <= int(monitoring.get('window_minutes', 30)) <= 1440:
            raise ValueError('meter_monitoring.window_minutes must be between 5 and 1440')
        if not 2 <= int(monitoring.get('min_samples', 10)) <= 10000:
            raise ValueError('meter_monitoring.min_samples must be between 2 and 10000')
    reporting = config.get('reporting_monitoring', {})
    for threshold in reporting.get('stale_seconds_by_type', {}).values():
        if not 30 <= int(threshold) <= 86400:
            raise ValueError('reporting_monitoring thresholds must be 30..86400 seconds')
    validate_network_config(config)
    return config

def init_db(path, repository='legacy'):
    from .production_repository import validate
    if repository == 'compact' and not Path(path).is_file():
        raise ValueError('compact database must be an existing validated candidate')
    with sqlite3.connect(path) as db:
        validate(db, repository, allow_empty=True)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA foreign_keys=ON')
        if repository == 'legacy':
            db.execute('''CREATE TABLE IF NOT EXISTS samples (
              id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, room TEXT NOT NULL,
              metric TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
              observed_at TEXT NOT NULL, received_at TEXT NOT NULL,
              source TEXT NOT NULL, quality TEXT NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS samples_query ON samples(device_id,metric,observed_at)')
        db.execute('''CREATE TABLE IF NOT EXISTS device_health (
          device_id TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT, error TEXT)''')
        db.execute('''CREATE TABLE IF NOT EXISTS device_states (
          device_id TEXT NOT NULL, state_key TEXT NOT NULL, state_value TEXT NOT NULL,
          observed_at TEXT NOT NULL, PRIMARY KEY(device_id,state_key))''')
        db.execute('''CREATE TABLE IF NOT EXISTS frigidaire_state_transitions (
          id INTEGER PRIMARY KEY, device_id TEXT NOT NULL, state_key TEXT NOT NULL,
          previous_value TEXT, new_value TEXT NOT NULL, observed_at TEXT NOT NULL,
          previous_observed_at TEXT, event_kind TEXT NOT NULL,
          CHECK(event_kind IN ('baseline','change')))''')
        db.execute('''CREATE INDEX IF NOT EXISTS frigidaire_transitions_lookup
          ON frigidaire_state_transitions(device_id,state_key,observed_at)''')
        db.execute('''CREATE TABLE IF NOT EXISTS command_audit (
          id INTEGER PRIMARY KEY, at TEXT NOT NULL, device_id TEXT NOT NULL,
          action TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS annotations (
          id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, category TEXT NOT NULL, note TEXT NOT NULL)''')

def active_observation_handlers():
    return ObservationHandlers((
        Handler('shelly_plug_gen4', 'poll', read_device),
        Handler('shelly_ht_gen3', 'poll', read_device),
        Handler('frigidaire_cloud', 'cloud', read_frigidaire),
    ))


def collect_once(config, db_path, manager=None, handlers=None):
    handlers = handlers if handlers is not None else active_observation_handlers()
    for device in config['devices']:
        if not device.get('enabled', False):
            continue
        now = utc_now()
        try:
            target = manager.collection_target(device) if manager else device
            metrics = handlers.invoke(device['type'], 'poll', target)
            with sqlite3.connect(db_path, timeout=15) as db:
                measurements_repo.insert_many(db, project(device, metrics, now, device['type']))
                db.execute('''INSERT INTO device_health VALUES (?,?,?,NULL)
                    ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,
                    last_success=excluded.last_success,error=NULL''', (device['id'], now, now))
            if manager and device['type']=='shelly_plug_gen4':
                manager.record_diagnostics(device['id'], getattr(metrics,'diagnostics',None), target.get('expected_identity'))
        except Exception as exc:
            if manager and device['type']=='shelly_plug_gen4':
                manager.record_diagnostics(device['id'], None)
            LOG.warning('Device %s: %s', device['id'], exc)
            with sqlite3.connect(db_path, timeout=15) as db:
                db.execute('''INSERT INTO device_health VALUES (?,?,NULL,?)
                    ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,error=excluded.error''',
                    (device['id'], now, str(exc)[:250]))

def collect_frigidaire_once(config, db_path, handlers=None):
    handlers = handlers if handlers is not None else active_observation_handlers()
    device = config.get('frigidaire', {})
    if not device.get('enabled', False):
        return
    device_id = device['id']
    now = utc_now()
    try:
        metrics, states = handlers.invoke('frigidaire_cloud', 'cloud', device)
        with sqlite3.connect(db_path, timeout=15) as db:
            measurements_repo.insert_many(db, project(device, metrics, now, 'frigidaire_cloud'))
            # Preserve first observation and subsequent cloud-reported state changes.
            # Never infer a transition from a failed poll or an omitted field.
            for key, value in states.items():
                if key == DIAGNOSTIC_KEY:
                    continue
                previous = db.execute('''SELECT state_value,observed_at FROM device_states
                  WHERE device_id=? AND state_key=?''', (device_id, key)).fetchone()
                # A pre-existing device_states row is not evidence that transition
                # history was initialized. This matters when upgrading a live DB.
                last_transition = db.execute('''SELECT new_value FROM frigidaire_state_transitions
                  WHERE device_id=? AND state_key=? ORDER BY id DESC LIMIT 1''',
                  (device_id, key)).fetchone()
                if last_transition is None:
                    # First successful observation after tracking is installed.
                    # Do not backdate it to the legacy device_states timestamp.
                    db.execute('''INSERT INTO frigidaire_state_transitions
                      (device_id,state_key,previous_value,new_value,observed_at,
                       previous_observed_at,event_kind) VALUES (?,?,?,?,?,?,?)''',
                       (device_id,key,None,value,now,None,'baseline'))
                elif last_transition[0] != value:
                    # Compare with the last recorded transition, not a possibly
                    # pre-populated or separately refreshed current-state row.
                    db.execute('''INSERT INTO frigidaire_state_transitions
                      (device_id,state_key,previous_value,new_value,observed_at,
                       previous_observed_at,event_kind) VALUES (?,?,?,?,?,?,?)''',
                       (device_id,key,last_transition[0],value,now,
                        previous[1] if previous else None,'change'))
            db.executemany('''INSERT INTO device_states(device_id,state_key,state_value,observed_at)
              VALUES (?,?,?,?) ON CONFLICT(device_id,state_key) DO UPDATE SET
              state_value=excluded.state_value,observed_at=excluded.observed_at''', [
              (device_id, key, value, now) for key,value in states.items()])
            db.execute('''INSERT INTO device_health VALUES (?,?,?,NULL)
              ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,
              last_success=excluded.last_success,error=NULL''',(device_id,now,now))
    except Exception as exc:
        LOG.warning('Frigidaire collector failed: %s',type(exc).__name__)
        with sqlite3.connect(db_path, timeout=15) as db:
            db.execute('''INSERT INTO device_health VALUES (?,?,NULL,?)
              ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,error=excluded.error''',
              (device_id,now,f'Frigidaire collection failed ({type(exc).__name__})'))

def create_app(config, db_path):
    app = Flask(__name__, static_folder='static')
    app.json.sort_keys = False
    all_devices = config['devices'] + ([config['frigidaire']] if config.get('frigidaire',{}).get('enabled') else [])
    devices = {d['id']: d for d in all_devices}
    stale_seconds = int(config.get('stale_after_seconds', 900))

    from .device_management import DeviceManager
    manager = DeviceManager(config, db_path)
    manager.initialize_relationship_history()
    app.extensions["device_manager"] = manager
    identity_service = IdentityService(manager)
    app.extensions["device_identity"] = identity_service
    def schedule_ids():
        policy = config.get('authoritative_schedule', {})
        if policy.get('enabled') is not True or policy.get('device_id') != 'shelly-vornado-lv':
            return ()
        return tuple(d['id'] for d in config['devices'] if d['id'] in ('shelly-vornado-lv','shelly-vornado-br') and d.get('type') == 'shelly_plug_gen4')
    def authorize_schedule_action(action, device):
        policy = config.get('authoritative_schedule', {})
        return (policy.get('enabled') is True and action.action is Action.SET_RELAY
                and action.requester == 'rems-schedule'
                and action.target_id in schedule_ids()
                and device.get('type') == 'shelly_plug_gen4'
                and commands_enabled(config))
    app.extensions['operational_service'] = OperationalService(
        db_path, {d['id']: d for d in config['devices']}, identity_service, authorize_schedule_action)


    from .authoritative_schedule import Schedule
    schedules = {did: Schedule(db_path, app.extensions['operational_service'], device_id=did) for did in schedule_ids()}
    app.extensions['schedules'] = schedules
    if 'shelly-vornado-lv' in schedules:
        app.extensions['schedule'] = schedules['shelly-vornado-lv']

    @app.get('/api/authoritative-schedule')
    def schedule_status():
        schedule = schedules.get(request.args.get('device_id','shelly-vornado-lv'))
        if schedule is None:
            return jsonify({'enabled': False})
        data = schedule.details()
        data.update(enabled=True, device_id=schedule.device_id, activatable=commands_enabled(config) and data['anchor'] is None and data['outcome']=='not armed', recoverable=commands_enabled(config) and data['anchor'] is not None and data['outcome'] != 'manual suspension' and data['suspended'], commands_authorized=commands_enabled(config))
        return jsonify(data)

    @app.post('/api/authoritative-schedule/activate')
    @app.post('/api/authoritative-schedule/configure')
    def schedule_configure():
        schedule = schedules.get(request.args.get('device_id','shelly-vornado-lv'))
        remote = request.remote_addr or ''
        try:
            local = ipaddress.ip_address(remote).is_loopback
        except ValueError:
            local = False
        if (schedule is None or schedule.device_id not in schedule_ids() or not commands_enabled(config) or
                not (local or remote in config.get('commands', {}).get('trusted_client_ips', [])) or
                request.headers.get('Origin') != request.host_url.rstrip('/') or not request.is_json):
            return jsonify({'error': 'Schedule configuration not authorized'}), 403
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'device_id','on_seconds','off_seconds','revision'} or data['device_id'] != schedule.device_id:
            return jsonify({'error': 'Invalid schedule configuration'}), 400
        try:
            accepted = (schedule.activate if request.path.endswith('/activate') else schedule.configure)(data['on_seconds'],data['off_seconds'],data['revision'])
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        if not accepted:
            return jsonify({'error': 'Schedule changed or not ready; refresh and try again'}), 409
        return jsonify(schedule.details()), 202

    @app.post('/api/authoritative-schedule/override')
    def schedule_override():
        schedule = schedules.get(request.args.get('device_id','shelly-vornado-lv'))
        remote = request.remote_addr or ''
        try: local = ipaddress.ip_address(remote).is_loopback
        except ValueError: local = False
        if (schedule is None or schedule.device_id not in schedule_ids() or not commands_enabled(config) or
                not (local or remote in config.get('commands', {}).get('trusted_client_ips', [])) or
                request.headers.get('Origin') != request.host_url.rstrip('/') or not request.is_json):
            return jsonify({'error':'Override not authorized'}),403
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or set(data)!={'device_id','mode','desired','minutes'} or data['device_id']!=schedule.device_id:
            return jsonify({'error':'Invalid override request'}),400
        try: accepted=schedule.override(data['mode'],data['desired'],data['minutes'])
        except ValueError as exc: return jsonify({'error':str(exc)}),400
        if not accepted: return jsonify({'error':'Schedule not ready; check recovery status'}),409
        return jsonify(schedule.details()),202

    @app.post('/api/authoritative-schedule/recover')
    def schedule_recover():
        schedule = schedules.get(request.args.get('device_id','shelly-vornado-lv'))
        remote = request.remote_addr or ''
        try:
            local = ipaddress.ip_address(remote).is_loopback
        except ValueError:
            local = False
        if (schedule is None or schedule.device_id not in schedule_ids() or not commands_enabled(config) or
                not (local or remote in config.get('commands', {}).get('trusted_client_ips', [])) or
                request.headers.get('Origin') != request.host_url.rstrip('/') or not request.is_json):
            return jsonify({'error': 'Schedule recovery not authorized'}), 403
        if request.get_json(silent=True) != {'confirm': schedule.device_id}:
            return jsonify({'error': 'Explicit device confirmation required'}), 400
        if not schedule.recover():
            return jsonify({'error': 'Schedule not eligible for recovery'}), 409
        return jsonify({'status': 'recovery_requested'}), 202

    from .sensor_provisioning import SensorProvisioning, ProvisioningError
    provisioning = SensorProvisioning(manager)
    app.extensions['sensor_provisioning'] = provisioning

    @app.get('/api/device-management/sensor-provisioning')
    @app.post('/api/device-management/sensor-provisioning')
    def sensor_provisioning():
        remote=request.remote_addr or ''
        try: local=ipaddress.ip_address(remote).is_loopback
        except ValueError: local=False
        if not (local or remote in config.get('commands', {}).get('trusted_client_ips', [])):
            return jsonify({'error':'Device provisioning not authorized'}),403
        did=request.args.get('device_id','')
        if request.method=='GET':
            try: return jsonify(provisioning.status(did))
            except ProvisioningError as exc: return jsonify({'error':str(exc)}),400
        if not commands_enabled(config) or request.headers.get('Origin')!=request.host_url.rstrip('/') or not request.is_json:
            return jsonify({'error':'Device provisioning not authorized'}),403
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or body.get('device_id')!=did:
            return jsonify({'error':'Invalid provisioning request'}),400
        if not provisioning.lock.acquire(blocking=False):
            return jsonify({'error':'Another sensor operation is in progress'}),409
        try:
            if set(body)=={'device_id','action','host'} and body['action']=='inspect' and isinstance(body['host'],str):
                return jsonify(provisioning.inspect(did,body['host']))
            if set(body)=={'device_id','action','plan'} and body['action']=='apply' and isinstance(body['plan'],str):
                return jsonify(provisioning.apply(did,body['plan']))
            return jsonify({'error':'Invalid provisioning request'}),400
        except ProvisioningError as exc:
            return jsonify({'error':str(exc)}),400
        finally:
            provisioning.lock.release()

    @app.get('/api/device-management')
    def device_inventory():
        return jsonify(manager.inventory())

    @app.get('/api/device-diagnostics/history')
    def diagnostic_history_api():
        from .diagnostic_history import history
        did=request.args.get('device_id','')
        try:
            limit=int(request.args.get('limit','500'))
            if did not in devices or not 1<=limit<=10000: raise ValueError()
        except ValueError:
            return jsonify({'error':'valid device_id and limit 1..10000 required'}),400
        return jsonify({'device_id':did,'samples':history(manager.diagnostic_path,did,limit)})

    @app.get('/api/managed-resources')
    def managed_resources():
        return jsonify({**manager.resources.snapshot(manager.inventory()),
                        "relationship_revision": manager.relationship_revision})

    @app.get('/api/managed-resources/revisions')
    def managed_resource_revisions():
        from .relationship_history import history
        try:
            limit=int(request.args.get("limit", "100"))
            before=request.args.get("before", type=int)
            if not 1<=limit<=1000 or ("before" in request.args and (before is None or before<1)):
                raise ValueError()
        except ValueError:
            return jsonify({"error":"invalid limit or before revision"}),400
        return jsonify({"revisions":history(manager.path, limit=limit, before=before),
                        "authority":"descriptive only", "time_basis":"configuration observed at startup; declared effective periods retained"})

    @app.post('/api/device-management/probe')
    def device_probe():
        # Same-origin JSON only; never accept arbitrary URLs or command names.
        if not request.is_json or (request.headers.get('Origin') and request.headers['Origin'] != request.host_url.rstrip('/')):
            return jsonify({'error':'Same-origin JSON required'}), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get('host'), str):
            return jsonify({'error':'Private IPv4 address required'}), 400
        try:
            return jsonify(manager.probe(body['host']))
        except (ValueError, OSError):
            return jsonify({'error':'Discovery failed or rate limited; verify device address and availability'}), 400

    @app.post('/api/device-management/register')
    def device_register():
        if not request.is_json or (request.headers.get('Origin') and request.headers['Origin'] != request.host_url.rstrip('/')):
            return jsonify({'error':'Same-origin JSON required'}),403
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or not all(isinstance(body.get(k),str) for k in ('identity','role')):
            return jsonify({'error':'Identity and role required'}),400
        try:
            manager.register(body['identity'],body['role'])
            return jsonify({'registration':'read-only'})
        except (ValueError,OSError):
            return jsonify({'error':'Registration failed'}),400

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/storage-status')
    def storage_status():
        from .production_repository import architecture
        with sqlite3.connect(db_path) as db:
            return jsonify({'repository': architecture(db), 'journal_mode': db.execute('PRAGMA journal_mode').fetchone()[0]})

    @app.get('/api/scientific-status')
    def scientific_status():
        from .scientific_service import health
        return jsonify(health(BASE))

    from .forecast_analysis import ForecastAnalysisReader, PERIODS as FORECAST_PERIODS
    forecast_reader = ForecastAnalysisReader(BASE, db_path)

    from . import environmental_objectives as objectives

    def may_edit_objectives():
        remote=request.remote_addr or ''
        try: local=ipaddress.ip_address(remote).is_loopback
        except ValueError: local=False
        return local or remote in config.get('commands',{}).get('trusted_client_ips',[])

    @app.get('/api/environmental-objectives')
    @app.post('/api/environmental-objectives')
    def environmental_objectives_api():
        # A target is a scientific parameter, not device authority. The same
        # trusted-client / same-origin boundary as other operator edits applies,
        # but the physical command master flag is deliberately independent.
        authorized=may_edit_objectives()
        saved=None
        if request.method=='POST':
            if not authorized or request.headers.get('Origin')!=request.host_url.rstrip('/') or not request.is_json:
                return jsonify({'error':'Objective update not authorized'}),403
            if request.content_length is not None and request.content_length>4096:
                return jsonify({'error':'Objective request too large'}),413
            body=request.get_json(silent=True)
            if not isinstance(body,dict) or set(body)!= {'expected_revision','baseline'}:
                return jsonify({'error':'Invalid objective update'}),400
            try:
                baseline=objectives.validate(body['baseline'])
                saved=objectives.write(db_path,config,expected=body['expected_revision'],baseline=baseline)
            except objectives.Conflict as exc:
                return jsonify({'error':str(exc)}),409
            except (ValueError,TypeError,OverflowError) as exc:
                return jsonify({'error':str(exc)}),400
            except (OSError,sqlite3.Error):
                app.logger.exception('Environmental objective update failed')
                return jsonify({'error':'Objective store unavailable'}),503
        try:
            return jsonify({**objectives.status(db_path,config),'can_edit':authorized,
                            **({'saved_revision':saved} if saved else {})})
        except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,OverflowError):
            app.logger.exception('Environmental objectives unavailable')
            return jsonify({'error':'Objective store unavailable'}),503

    @app.get('/api/forecast-analysis')
    def forecast_analysis():
        hours = request.args.get('hours', default=24, type=int)
        if (request.args.get('hours') is not None and str(hours) != request.args.get('hours')) or hours not in FORECAST_PERIODS:
            return jsonify({'error': 'Unsupported forecast analysis period'}), 400
        try:
            return jsonify(forecast_reader.get(hours))
        except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, IndexError):
            app.logger.exception('Read-only forecast analysis unavailable')
            return jsonify({'authority': 'observation_only', 'status': 'unavailable',
                            'hours': hours, 'reason': 'forecast_ledger_unavailable'}), 503

    @app.get('/api/forecast-status')
    def forecast_status():
        # Memory-only status. Neither the dashboard nor an API request starts
        # a forecast, reads raw observations, or controls a device.
        worker=app.extensions.get('forecast_worker')
        return jsonify(worker.snapshot() if worker is not None else {
            'authority':'observation_only','state':'not_started','enabled':False,
            'reason':'application_worker_not_started','thread_alive':False,'stale':False})

    @app.get('/api/response-model')
    def response_model_status():
        worker=app.extensions.get('response_worker')
        return jsonify(worker.snapshot() if worker is not None else {
            'authority':'observation_only','state':'not_started','report':None,
            'enabled':False,'reason':'application_worker_not_started'})

    @app.get('/api/operating-strategies')
    def operating_strategies():
        worker=app.extensions.get('strategy_worker')
        return jsonify(worker.snapshot() if worker is not None else {
            'authority':'observation_only','state':'not_started','report':None,
            'enabled':False,'reason':'application_worker_not_started'})

    @app.get('/api/operating-strategies-status')
    def operating_strategies_status():
        worker=app.extensions.get('strategy_worker')
        if worker is None:
            return jsonify({'authority':'observation_only','state':'not_started','report':None})
        status=worker.snapshot()
        r=status.get('report')
        summary={k:r[k] for k in ('issued_ms','model_revision_id','objective_revision','counts','state','version','candidate_generation_reason') if k in r} if r else None
        if summary is not None and r.get('ranking'):
            summary['ranking']={k:r['ranking'][k] for k in ('version','state','recent_eligible_count','recent_front_count','recent_tier_count')}
        return jsonify({**status,'report':summary})

    @app.get('/api/response-model-status')
    def response_model_health():
        # Keep periodic system polling separate from the scientific summary.
        worker=app.extensions.get('response_worker')
        if worker is None:
            return jsonify({'authority':'observation_only','state':'not_started','report':None})
        status=worker.snapshot()
        r=status.get('report')
        return jsonify({**status,'report':({k:r[k] for k in
            ('trained_ms','elapsed_seconds','source_rows','objective_revision')} if r else None)})

    @app.get('/api/status')
    def status():
        with sqlite3.connect(db_path) as db:
            db.row_factory = sqlite3.Row
            samples = measurements_repo.latest_by_stream(db)
            health = {r['device_id']: dict(r) for r in db.execute('SELECT * FROM device_health')}
            states = {}
            for r in db.execute('SELECT device_id,state_key,state_value,observed_at FROM device_states'):
                states.setdefault(r['device_id'], {})[r['state_key']] = {'value':r['state_value'],'at':r['observed_at']}
        by_device = {}
        now = datetime.now(timezone.utc)
        for s in samples:
            entry = by_device.setdefault(s['device_id'], {})
            age = (now - datetime.fromisoformat(s['received_at'])).total_seconds()
            entry[s['metric']] = {'value': s['value'], 'unit': s['unit'], 'at': s['observed_at'],
                                  'quality': 'stale' if age > stale_seconds else s['quality']}
        result = []
        power_health = manager.sensor_power_health()
        for d in all_devices:
            h = health.get(d['id'], {})
            if d['type'] == 'frigidaire_cloud':
                from .frigidaire_status import property_view
                states[d['id']] = property_view(states.get(d['id'], {}), h, config.get('frigidaire', {}).get('poll_seconds', 300), now)
            result.append({'id':d['id'], 'label':d['label'], 'room':d['room'], 'type':d['type'],
                           'enabled':d.get('enabled',False) or bool(d.get('mqtt_topic')), 'metrics':by_device.get(d['id'],{}),
                           'states':states.get(d['id'],{}), 'health':h, **({'power_health':power_health.get(d['id'], {'status':'unverified'})} if d['type']=='shelly_ht_gen3' else {})})
        return jsonify({'generated_at':utc_now(), 'stale_after_seconds':stale_seconds,
                        'electricity':config.get('electricity',{}), 'frigidaire_poll_seconds':config.get('frigidaire',{}).get('poll_seconds',300), 'devices':result})

    @app.get('/api/frigidaire-analysis')
    @app.get('/api/frigidaire-analysis/runs')
    def frigidaire_analysis_api():
        # Only read precomputed snapshots. No raw scan or dispatch from HTTP.
        from .frigidaire_analysis_service import cached
        try:
            hours=int(request.args.get('hours','24'))
            page=request.path.endswith('/runs')
            result=cached(db_path,config,hours,
                offset=int(request.args.get('offset','0')) if page else None,
                limit=int(request.args.get('limit','100')) if page else 100,
                revision=request.args.get('revision') if page else None)
        except (TypeError,ValueError):
            return jsonify({'error':'hours must be 24, 168 or 672; valid offset and limit 1..200 required'}),400
        return jsonify(result),409 if result.get('status')=='revision_changed' else 200

    @app.get('/api/joint-analysis')
    @app.get('/api/joint-analysis/runs')
    def joint_analysis_api():
        from .joint_analysis_service import cached
        try:
            hours=int(request.args.get('hours','24'))
            page=request.path.endswith('/runs')
            result=cached(db_path,config,hours,
                offset=int(request.args.get('offset','0')) if page else None,
                limit=int(request.args.get('limit','100')) if page else 100,
                revision=request.args.get('revision') if page else None)
        except (TypeError,ValueError):
            return jsonify({'error':'hours must be 24, 168 or 672; valid offset and limit 1..200 required'}),400
        return jsonify(result),409 if result.get('status')=='revision_changed' else 200

    @app.get('/api/frigidaire-state-transitions')
    def frigidaire_state_transitions_api():
        device = config.get('frigidaire', {})
        if not device.get('enabled', False):
            return jsonify({'device_id': None, 'transitions': []})
        key = request.args.get('state_key', 'waterTankFull')
        if key not in ('waterTankFull', 'applianceState', 'mode', 'fanSpeedSetting',
                       'filterState', 'upgradeState'):
            return jsonify({'error': 'unsupported state_key'}), 400
        with sqlite3.connect(db_path) as db:
            rows = db.execute('''SELECT id,previous_value,new_value,observed_at,
              previous_observed_at,event_kind FROM frigidaire_state_transitions
              WHERE device_id=? AND state_key=? ORDER BY id DESC LIMIT 500''',
              (device['id'], key)).fetchall()
        return jsonify({'device_id':device['id'], 'state_key':key,
                        'timestamp_meaning':'first_successful_cloud_observation_not_physical_transition',
                        'transitions':[dict(zip(('id','previous_value','new_value',
                          'observed_at','previous_observed_at','event_kind'), row))
                          for row in reversed(rows)]})

    @app.get('/api/environmental-context')
    @app.post('/api/environmental-context')
    def environmental_context_api():
        # Retired from operational tracking. Do not create/query/update the
        # historical registry, even for callers with a cached old dashboard.
        return jsonify({'error':'Environmental context tracking has been retired'}),410

    @app.get('/api/environmental-analytics')
    def environmental_analytics_api():
        return jsonify(latest_environment(db_path, config))

    @app.get('/api/outdoor-environment')
    def outdoor_environment_api():
        from .outdoor_environment import history
        try:
            hours=int(request.args.get("hours", "24"))
            if not 1<=hours<=168: raise ValueError()
        except ValueError: return jsonify({"error":"hours must be 1..168"}),400
        return jsonify(history(db_path,hours))

    @app.get('/api/environmental-history')
    def environmental_history_api():
        try:
            hours = int(request.args.get('hours', '24'))
            aggregation = int(request.args.get('aggregation_minutes', '15'))
            if not 1 <= hours <= 168 or aggregation not in (0, 15):
                raise ValueError('out of range')
        except (ValueError, TypeError):
            return jsonify({'error': 'hours must be 1..168 and aggregation_minutes 0 or 15'}), 400
        return jsonify(historical_environment(db_path, config, hours, aggregation))

    @app.get('/api/environmental-response')
    def environmental_response_api():
        # Old on-demand episode calculation is retired in production.
        return jsonify({'error':'Legacy environmental response analysis has been retired'}),410

    @app.get('/api/history')
    def history():
        device_id = request.args.get('device_id','')
        metric = request.args.get('metric','')
        hours = min(max(int(request.args.get('hours','24')),1),168)
        if device_id not in devices or not metric or len(metric)>80:
            return jsonify({'error':'valid device_id and metric required'}),400
        cutoff = datetime.fromtimestamp(time.time()-hours*3600,timezone.utc).isoformat(timespec='seconds')
        with sqlite3.connect(db_path) as db:
            rows = measurements_repo.history(db, device_id, metric, cutoff)
        return jsonify({'device_id':device_id,'metric':metric,'samples':[
            {'at':r[0],'value':r[1],'unit':r[2],'quality':r[3]} for r in rows]})

    @app.get('/api/reporting-health')
    def reporting_health_api():
        return jsonify(reporting_health(db_path, config))

    @app.get('/api/health-events')
    def health_events_api():
        try:
            limit = int(request.args.get('limit', '100'))
        except ValueError:
            return jsonify({'error': 'limit must be an integer'}), 400
        return jsonify({'events': recent_health_events(db_path, limit), 'generated_at': utc_now()})

    @app.get('/api/notification-decisions')
    def notification_decisions_api():
        try:
            limit = int(request.args.get('limit', '100'))
        except ValueError:
            return jsonify({'error': 'limit must be an integer'}), 400
        return jsonify({'decisions': recent_notification_decisions(db_path, limit),
                        'generated_at': utc_now(), 'delivery_enabled': os.getenv('REMS_TELEGRAM_DELIVERY_ENABLED', '').lower() == 'true'})

    @app.get('/api/telegram-deliveries')
    def telegram_deliveries_api():
        try:
            limit = int(request.args.get('limit', '100'))
        except ValueError:
            return jsonify({'error': 'limit must be an integer'}), 400
        return jsonify({'deliveries': recent_deliveries(db_path, limit), 'generated_at': utc_now(),
                        'delivery_enabled': os.getenv('REMS_TELEGRAM_DELIVERY_ENABLED', '').lower() == 'true'})

    @app.get('/api/meter-recovery')
    def meter_recovery_api():
        return jsonify({'enabled': commands_enabled(config) and bool(config.get('meter_recovery', {}).get('enabled', False)), 'history': meter_recovery_history(db_path)})

    @app.get('/api/meter-health')
    def meter_health():
        settings = config.get('meter_monitoring', {})
        if not settings.get('enabled', True):
            return jsonify({'enabled': False, 'devices': []})
        rows = detect_frozen_meters(db_path, config['devices'], settings)
        for row in rows:
            row['device_diagnostics'] = manager.device_diagnostics(row['device_id'])
        return jsonify({'enabled': True, 'generated_at': utc_now(), 'devices': rows})

    def set_recovery(audit_id, outcome, detail):
        with sqlite3.connect(db_path, timeout=15) as db:
            db.execute('UPDATE command_audit SET outcome=?,detail=? WHERE id=?',
                       (outcome, detail, audit_id))

    def verify_reboot(audit_id, device, requested_at):
        # Acknowledged RPC != recovered device. Run outside the HTTP request.
        # A fresh *collector* sample after the request is required for "recovered".
        # This does not prove that an otherwise constant energy meter is unfrozen.
        settings = config.get('commands', {})
        wait_seconds = min(max(int(settings.get('recovery_timeout_seconds', 90)), 15), 300)
        interval = min(max(int(settings.get('recovery_check_seconds', 5)), 1), 30)
        deadline = time.monotonic() + wait_seconds
        reachable = False
        while time.monotonic() < deadline:
            try:
                target = identity_service.verify(device['id'])
                if target.vendor_id != device['expected_identity']:
                    raise IdentityError('Recovery identity changed')
                metrics = read_device({**device, 'host':target.endpoint})
                reachable = bool(metrics)
            except Exception:
                reachable = False
            if reachable:
                with sqlite3.connect(db_path, timeout=15) as db:
                    rows = measurements_repo.latest_meter_reception(db, device['id'])
                latest = dict(rows)
                if (latest.get('power_w', '') > requested_at and
                        latest.get('energy_wh_counter', '') > requested_at):
                    set_recovery(audit_id, 'recovered',
                                 'Connected; fresh power and energy readings received. Meter accuracy not independently verified.')
                    return
                set_recovery(audit_id, 'connected_unverified',
                             'Connected; awaiting fresh power and energy readings')
            time.sleep(interval)
        if reachable:
            set_recovery(audit_id, 'connected_unverified',
                         'Connected, but fresh metering not confirmed before timeout')
        else:
            set_recovery(audit_id, 'recovery_failed',
                         'Device did not respond before recovery timeout')

    @app.get('/api/commands')
    def commands_info():
        allowed = set(config.get('commands', {}).get('manual_reboot_device_ids', []))
        return jsonify({'enabled': commands_enabled(config),
                        'manual_reboot_device_ids': sorted(allowed),
                        'scheduled_reboot_enabled': False})

    @app.get('/api/command-audit')
    def command_audit():
        # Audit metadata is read-only.
        with sqlite3.connect(db_path) as db:
            rows = db.execute('SELECT id,at,device_id,action,outcome,detail FROM command_audit ORDER BY id DESC LIMIT 30').fetchall()
        return jsonify([dict(zip(('id','at','device_id','action','outcome','detail'), row)) for row in rows])

    @app.post('/api/devices/<device_id>/reboot')
    def manual_reboot(device_id):
        # Browser never handles command secrets. Commands are restricted to the
        # local machine by default; explicit trusted clients require configuration.
        if not commands_enabled(config):
            return jsonify({'error': 'Device commands are disabled'}), 403
        remote = request.remote_addr or ''
        trusted = config.get('commands', {}).get('trusted_client_ips', [])
        try:
            local_client = ipaddress.ip_address(remote).is_loopback
        except ValueError:
            local_client = False
        if not local_client and remote not in trusted:
            return jsonify({'error': 'Command access restricted to trusted clients'}), 403
        origin = request.headers.get('Origin', '')
        expected = urlsplit(request.host_url)
        actual = urlsplit(origin)
        if (not origin or actual.scheme != expected.scheme or
                actual.netloc != expected.netloc):
            return jsonify({'error': 'Same-origin command request required'}), 403
        if not request.is_json:
            return jsonify({'error': 'JSON request required'}), 415
        allowed = config.get('commands', {}).get('manual_reboot_device_ids', [])
        device = devices.get(device_id)
        if device_id not in allowed or not device or not device.get('enabled') or device.get('type') != 'shelly_plug_gen4':
            return jsonify({'error': 'Device is not authorized for manual reboot'}), 403
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict) or payload.get('confirm') != device_id:
            return jsonify({'error': 'Explicit device confirmation required'}), 400
        # Prevent accidental repeated requests; no automatic retries.
        now = datetime.now(timezone.utc)
        with sqlite3.connect(db_path, timeout=15) as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT at FROM command_audit WHERE device_id=? AND action=? AND outcome IN (?,?,?,?,?,?) ORDER BY id DESC LIMIT 1',
                                  (device_id, 'Shelly.Reboot', 'sent', 'error', 'verifying', 'recovered', 'connected_unverified', 'recovery_failed')).fetchone()
            if previous and (now-datetime.fromisoformat(previous[0])).total_seconds() < 300:
                return jsonify({'error':'Five-minute reboot cooldown active'}), 429
            # Reserve cooldown before issuing the network request.
            db.execute('INSERT INTO command_audit(at,device_id,action,outcome,detail) VALUES(?,?,?,?,?)',
                       (now.isoformat(timespec='seconds'),device_id,'Shelly.Reboot','verifying','Identity verification pending; command not yet dispatched'))
            audit_id = db.execute('SELECT last_insert_rowid()').fetchone()[0]
        try:
            try:
                target = identity_service.verify(device_id)
            except IdentityError:
                set_recovery(audit_id, 'identity_blocked', 'Physical identity could not be verified; no reboot sent')
                return jsonify({'error':'Physical identity verification blocked; no reboot sent', 'audit_id':audit_id}),409
            try:
                with authorized_dispatch(db_path, identity_service, target, device_id,
                                         lambda: commands_enabled(config)):
                    verified_device = {**device, 'host':target.endpoint, 'expected_identity':target.vendor_id}
                    evidence = dispatch_reboot(device, target, audit_id, "manual_reboot", reboot_device)
                    if evidence.outcome.value != "acknowledged_unverified":
                        raise RuntimeError(evidence.detail)
            except AuthorizationBlocked:
                set_recovery(audit_id, 'authorization_blocked', 'Device commands disabled before dispatch')
                return jsonify({'error':'Device commands are disabled', 'audit_id':audit_id}),403
            except ArbitrationBlocked as exc:
                set_recovery(audit_id, 'arbitration_blocked', str(exc))
                return jsonify({'error':str(exc), 'audit_id':audit_id}),429
            except IdentityError:
                set_recovery(audit_id, 'identity_blocked', 'Identity verification blocked at dispatch')
                return jsonify({'error':'Physical identity verification blocked', 'audit_id':audit_id}),409
            set_recovery(audit_id, 'verifying', f'RPC acknowledged for {target.namespace}/{target.vendor_id} at {target.endpoint}; awaiting recovery')
            threading.Thread(target=verify_reboot, args=(audit_id, verified_device, utc_now()),
                             daemon=True, name='rems-reboot-verification').start()
            return jsonify({'ok':True,'device_id':device_id,'status':'verifying', 'audit_id':audit_id}),202
        except Exception as exc:
            LOG.warning('Manual reboot of %s failed: %s',device_id,type(exc).__name__)
            with sqlite3.connect(db_path,timeout=15) as db:
                db.execute('UPDATE command_audit SET outcome=?,detail=? WHERE id=?',
                           ('error',type(exc).__name__,audit_id))
            return jsonify({'error':'Reboot request failed; device state unknown'}),502

    @app.get('/api/energy')
    def energy():
        try:
            days = min(max(int(request.args.get('days', '7')), 1), 31)
        except ValueError:
            return jsonify({'error':'days must be an integer'}), 400
        electricity = config.get('electricity', {})
        rate = electricity.get('usd_per_kwh')
        try:
            rate = float(rate)
            if not (0 < rate < 100): rate = None
        except (ValueError, TypeError):
            rate = None
        return jsonify(energy_report(db_path, config['devices'], rate, days=days))

    @app.get('/api/annotations')
    def annotations():
        with sqlite3.connect(db_path) as db:
            rows = db.execute('SELECT id,created_at,category,note FROM annotations ORDER BY id DESC LIMIT 100').fetchall()
        return jsonify([{'id':r[0],'at':r[1],'category':r[2],'note':r[3]} for r in rows])

    @app.post('/api/annotations')
    def add_annotation():
        return jsonify({'error':'Legacy environmental annotations are archived'}),410

    @app.get('/api/network-health')
    def network_health_api():
        result = recent_network_status(db_path)
        settings = config.get('network_monitoring', {})
        result['monitoring'] = {
            'enabled': bool(settings.get('enabled', False)),
            'automatic_recovery_enabled': commands_enabled(config) and bool(settings.get('automatic_recovery_enabled', False)),
            'interval_seconds': int(settings.get('interval_seconds', 60)),
            'failure_threshold': int(settings.get('failure_threshold', 5)),
        }
        return jsonify(result)

    @app.get('/api/health')
    def health():
        return jsonify({'service':'rems','status':'running','time':utc_now()})
    return app

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',default='config/config.json')
    parser.add_argument('--db',default='data/rems.sqlite3')
    parser.add_argument('--repository', choices=('legacy','compact'), default='legacy')
    parser.add_argument('--port',type=int,default=5080)
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    config=load_config(args.config)
    db_path=Path(args.db).resolve()
    db_path.parent.mkdir(parents=True,exist_ok=True)
    init_db(db_path, args.repository)
    LOG.info("Measurement repository: %s", args.repository)
    init_health_events(db_path)
    init_network_db(db_path)
    init_notifications(db_path)
    init_delivery(db_path)
    stop=threading.Event()
    # Persist the existing effective baseline once. Failure does not stop
    # acquisition or schedules; objective-dependent analytics fail closed.
    from . import environmental_objectives as objectives
    try: objectives.write(db_path,config)
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError):
        LOG.exception('Environmental objective store unavailable')
    config['_environmental_objective_store_required']=True
    app=create_app(config,db_path)
    for did, schedule in app.extensions['schedules'].items():
        threading.Thread(target=schedule.serve,args=(stop,),daemon=True,name='authoritative-schedule-'+did).start()
    if config.get("outdoor_environment", {}).get("enabled") is True:
        from .outdoor_environment import collect
        def poll_outdoor():
            while not stop.is_set():
                try: collect(db_path)
                except Exception: LOG.exception("Outdoor collection failed")
                stop.wait(300)
        threading.Thread(target=poll_outdoor,daemon=True,name="outdoor-metar").start()
    def poll():
        while not stop.is_set():
            collect_once(config,db_path,app.extensions['device_manager'])
            stop.wait(int(config['poll_seconds']))
    threading.Thread(target=poll,daemon=True).start()
    if config.get('frigidaire', {}).get('enabled'):
        def poll_frigidaire():
            interval = int(config['frigidaire'].get('poll_seconds', 300))
            while not stop.is_set():
                collect_frigidaire_once(config,db_path)
                stop.wait(interval)
        threading.Thread(target=poll_frigidaire,daemon=True).start()
    if config.get('network_monitoring', {}).get('enabled', False):
        def monitor_network():
            interval = int(config['network_monitoring'].get('interval_seconds', 60))
            while not stop.is_set():
                try:
                    result = check_network_once(config, db_path, identity_service=app.extensions['device_identity'])
                    check_meter_recovery(config, db_path, result, identity_service=app.extensions['device_identity'], diagnostics=app.extensions['device_manager'].device_diagnostics)
                    if result['state'] != 'online':
                        LOG.warning('Network monitoring: %s (WAN %s/%s)',
                                    result['state'], result['wan_successes'], result['wan_attempts'])
                except Exception:
                    LOG.exception('Network monitoring failed; other collectors unaffected')
                stop.wait(interval)
        threading.Thread(target=monitor_network, daemon=True).start()
    mqtt_collector = MQTTCollector(config, db_path, app.extensions['device_manager'].observe_mqtt)
    mqtt_collector.start()
    def monitor_reporting():
        # Allow collectors to establish initial observations before recording baseline.
        if stop.wait(75):
            return
        while not stop.is_set():
            try:
                events = record_reporting_transitions(db_path, config)
                decisions = evaluate_notifications(db_path, config)
                for decision in decisions:
                    LOG.info("Local notification decision: %s %s %s", decision["severity"], decision["device_id"], decision["kind"])
                for event in events:
                    LOG.info('Reporting health transition: %s %s -> %s',
                             event['device_id'], event['previous_state'], event['state'])
            except Exception:
                LOG.exception('Reporting event monitor failed; collection remains independent')
            stop.wait(60)
    threading.Thread(target=monitor_reporting, daemon=True).start()
    def telegram_worker():
        if stop.wait(10):
            return
        while not stop.is_set():
            try:
                # Deliberate opt-in. Prevent unexpected alerts until manually validated.
                if os.getenv('REMS_TELEGRAM_DELIVERY_ENABLED', '').lower() == 'true':
                    token = os.getenv('REMS_TELEGRAM_BOT_TOKEN')
                    chat_id = os.getenv('REMS_TELEGRAM_CHAT_ID')
                    if token and chat_id:
                        init_activation(db_path)
                        evaluate_operational(db_path, config)
                        enqueue_decisions(db_path)
                        deliver_due(db_path, token, chat_id)
                    else:
                        LOG.warning('Telegram enabled but credentials missing')
            except Exception:
                LOG.exception('Telegram delivery worker failed; collectors unaffected')
            stop.wait(30)
    threading.Thread(target=telegram_worker, daemon=True).start()
    scientific_enabled=os.getenv('REMS_SCIENTIFIC_ENABLED','true').lower() == 'true'
    if args.repository == 'compact' and scientific_enabled:
        from .scientific_service import serve
        threading.Thread(target=serve,args=(BASE,db_path,stop),daemon=True,name='scientific-processing').start()
        from .frigidaire_analysis_service import enabled, serve as serve_frigidaire_analysis
        if enabled(config) and config.get('frigidaire',{}).get('enabled'):
            threading.Thread(target=serve_frigidaire_analysis,args=(db_path,config,stop),
                             daemon=True,name='frigidaire-analysis').start()
        from .joint_analysis_service import enabled as joint_enabled, serve as serve_joint_analysis
        if joint_enabled(config) and config.get('frigidaire',{}).get('enabled'):
            threading.Thread(target=serve_joint_analysis,args=(db_path,config,stop),
                             daemon=True,name='joint-analysis').start()
    # localhost only; VPN/secure proxy design is a later milestone
    threading.Thread(target=app.extensions['device_manager'].refresh_known,args=(stop,),daemon=True,name='device-discovery').start()
    # The forecast worker belongs to the running application, not the
    # Flask factory (which is also used by tests and offline consumers).
    from .forecast_service import ForecastWorker
    forecast=ForecastWorker(BASE,db_path,config,stop,repository=args.repository,
                            scientific_enabled=scientific_enabled)
    app.extensions['forecast_worker']=forecast
    from .response_service import ResponseWorker
    response=ResponseWorker(BASE,db_path,config,stop,repository=args.repository,
                            scientific_enabled=scientific_enabled)
    app.extensions['response_worker']=response
    from .strategy_service import StrategyWorker
    strategy=StrategyWorker(BASE,db_path,config,stop,response)
    app.extensions['strategy_worker']=strategy
    # SIGTERM follows the same cooperative shutdown path as Ctrl-C. Flask's
    # built-in server handles KeyboardInterrupt; the finally block always
    # signals the other existing application workers as well.
    old_term=None
    if threading.current_thread() is threading.main_thread():
        def terminate(_signum,_frame):
            stop.set()
            raise SystemExit(0)
        old_term=signal.signal(signal.SIGTERM,terminate)
    try:
        forecast.start()
        response.start()
        strategy.start()
        app.run(host='0.0.0.0',port=args.port,debug=False,use_reloader=False)
    finally:
        stop.set()
        if not strategy.join():
            LOG.warning('Strategy worker exceeded shutdown wait; no new evaluation will start')
        if not response.join():
            LOG.warning('Response worker exceeded shutdown wait; no new fit will start')
        if not forecast.join():
            LOG.warning('Forecast worker exceeded shutdown wait; no new tick will start')
        if old_term is not None:
            signal.signal(signal.SIGTERM,old_term)

if __name__=='__main__':
    main()
