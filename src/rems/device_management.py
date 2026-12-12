"""DM.1: read-only capability adapters and bounded discovery; no control authority."""
import ipaddress
import json
import sqlite3
import threading
import time
from pathlib import Path
from datetime import datetime, timezone
import requests
from .reporting_health import reporting_health, DEFAULT_THRESHOLDS
from .dm_discovery import inspect_extensions, fingerprint
from .dm_observations import changes
from .dm_interfaces import ConfiguredInventory, MQTTDiscovery, MDNSDiscovery, InspectionAdapter
from . import ht_status, diagnostic_history
from .adapters.shelly_diagnostics import telemetry
import logging
LOG=logging.getLogger(__name__)

from .dm_registry import DEFAULT_REGISTRY
from .managed_resources import ManagedResources
from . import relationship_history

def can_reuse(prior, current, now):
    """Only skip full reads with complete, recent, same-device evidence."""
    if not prior or prior.get('errors') or not prior.get('configuration_available'): return False
    if any(prior.get(k)!=current.get(k) for k in ('identity','host','model','firmware','generation','revisions')): return False
    if not current.get('firmware') or not {'cfg_rev','schedule_rev'} <= current.get('revisions',{}).keys(): return False
    try:
        full=datetime.fromisoformat(prior['last_full_inspection_at'])
        checked=datetime.fromisoformat(prior['last_revision_check_at'])
        age=(now-full).total_seconds(); elapsed=(now-checked).total_seconds()
        old=prior['revision_uptime']; new=current['revision_uptime']
        return 0<=age<86400 and elapsed>=0 and type(old) is int and type(new) is int and new>=old and abs(new-old-elapsed)<=120
    except (KeyError,TypeError,ValueError): return False

class ShellyAdapter:
    def inspect(self, host, reuse=None):
        address = ipaddress.ip_address(host)
        if address.version != 4 or not any(address in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Only private IPv4 device addresses are supported')
        def rpc(method):
            r = requests.get(f'http://{address}/rpc/{method}', timeout=2, allow_redirects=False)
            if r.status_code != 200:
                raise ValueError('Device RPC unavailable')
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError('Invalid RPC response')
            return data
        info = rpc('Shelly.GetDeviceInfo')
        identity = info.get('id')
        if not isinstance(identity,str) or not identity.lower().startswith('shelly') or not info.get('mac'):
            raise ValueError('Shelly identity not established')
        status = rpc('Shelly.GetStatus')
        wifi = status.get('wifi') or {}
        sw = status.get('switch:0') or {}
        capabilities = [k for k,v in [('power_w',sw.get('apower')),('energy_wh_counter',(sw.get('aenergy') or {}).get('total')),('switch_output',sw.get('output')),('temperature_c',(status.get('temperature:0') or {}).get('tC')),('relative_humidity_pct',(status.get('humidity:0') or {}).get('rh'))] if v is not None]
        sys = status.get('sys') or {}
        revisions = {k:sys[k] for k in ('cfg_rev','schedule_rev','webhook_rev','kvs_rev','btrelay_rev','bthc_rev') if type(sys.get(k)) is int}
        observation = dict(identity=identity.lower(), model=info.get('model'), firmware=info.get('ver'), generation=info.get('gen'), host=str(address), rssi=wifi.get('rssi'), capabilities=capabilities, revisions=revisions, revision_uptime=sys.get('uptime'))
        if reuse is not None and reuse(observation):
            return observation
        # Explicit allowlist: never persist credentials, SSIDs or full RPC configuration.
        settings = {}
        config_available = False
        try:
            cfg = rpc('Shelly.GetConfig')
            config_available = True
            switch = cfg.get('switch:0') or {}
            settings = {k:switch[k] for k in ('initial_state','auto_on','auto_on_delay','auto_off','auto_off_delay') if k in switch and isinstance(switch[k],(str,int,float,bool))}
            ntp=((cfg.get('sys') or {}).get('sntp') or {}).get('server')
            if isinstance(ntp,str) and len(ntp)<=253: settings['ntp_server']=ntp
        except (requests.RequestException, ValueError):
            pass
        return dict(observation, configuration_available=config_available, configuration=settings)


class DeviceManager:
    def __init__(self, config, raw_path, adapter=None, registry=None):
        self.registry=DEFAULT_REGISTRY if registry is None else registry
        self.config=config
        self.raw_path=raw_path
        self.path=Path(raw_path).parent / 'device-management.db'
        self.adapter: InspectionAdapter=adapter or ShellyAdapter()
        self.configured=ConfiguredInventory(config)
        self.resources=ManagedResources(config, self.configured, self.registry)
        self.relationship_revision=None
        self.mqtt_discovery=MQTTDiscovery()
        self.mdns_discovery=MDNSDiscovery()
        self.mqtt_devices={d["mqtt_topic"]:d for d in config["devices"] if d.get("mqtt_topic") and d.get("type")=="shelly_ht_gen3"}
        self.mqtt_seen={}
        self.adapters={"shelly":self.adapter}
        self.protocols={"http-json-rpc": "read-only"}
        self.lock=threading.Lock()
        self.diagnostic_lock=threading.Lock()
        self.diagnostics={}
        self.diagnostic_path=self.path.with_name('device-diagnostics.db')
        self.last_probe=0
        self.hints={}
        self.hint_lock=threading.Lock()
        self.discovery_health={"last_cycle":None,"mdns":"not run","mqtt_announcements":0,"probe_failures":0}

    def initialize_relationship_history(self):
        """Explicit application startup persistence; construction remains read-only."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.relationship_revision=relationship_history.record(self.path, self.resources)
        return self.relationship_revision

    def record_diagnostics(self, device_id, evidence, identity=None):
        with self.diagnostic_lock:
            self.diagnostics[device_id] = evidence
        if evidence and identity:
            try:
                received=evidence['received_epoch']
                data=telemetry(evidence.get('status_evidence',{}),received)
                data['issues']=evidence.get('issues',[])
                with sqlite3.connect(self.path) as db:
                    row=db.execute('SELECT payload FROM discoveries WHERE identity=?',(identity,)).fetchone()
                if row:
                    cfg=json.loads(row[0])
                    data['firmware']=cfg.get('firmware')
                    data['configuration_verification']=cfg.get('configuration_verification')
                    data['configuration_revisions']=cfg.get('revisions')
                    data['configuration_reference_at']=cfg.get('last_full_inspection_at')
                    data['ntp_server']=cfg.get('configuration',{}).get('ntp_server')
                diagnostic_history.record(self.diagnostic_path,self.raw_path,device_id,identity,received,'http',data)
            except Exception:
                LOG.exception('Diagnostic persistence failed; measurement collection unaffected')

    def device_diagnostics(self, device_id):
        with self.diagnostic_lock:
            evidence = self.diagnostics.get(device_id)
        if not evidence or not 0 <= time.time()-evidence['received_epoch'] <= max(180, 3*int(self.config.get('poll_seconds',60))):
            return {'state':'unknown','issues':[], 'recovery_authorized':False}
        return dict(evidence)

    def sensor_power_health(self, reports=None):
        """Shared read-only assessment for Overview and inventory."""
        reports = reporting_health(self.raw_path, self.config)['devices'] if reports is None else reports
        snapshots = {}
        if self.path.exists():
            with sqlite3.connect(self.path) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ht_status'").fetchone():
                    snapshots = {r[0]: json.loads(r[1]) for r in db.execute('SELECT device_id,payload FROM ht_status')}
        return {r['device_id']: ht_status.power_health(snapshots.get(r['device_id']), r['state'], r.get('stale_after_seconds', int(self.config.get('reporting_monitoring', {}).get('stale_seconds_by_type', {}).get(r['type'], DEFAULT_THRESHOLDS[r['type']])))) for r in reports if r['type']=='shelly_ht_gen3'}

    def inventory(self):
        health=reporting_health(self.raw_path,self.config)
        power_health=self.sensor_power_health(health['devices'])
        configured=self.configured.devices
        rows=[]
        for h in health['devices']:
            d=configured.get(h['device_id'],{})
            rows.append({**h,'host':d.get('host'),'capabilities':self.registry.describe(h['type'])['configured_capabilities'], 'capability_source':'configured adapter','registration':'configured'})
        candidates=[]
        bindings={}
        attempts={}
        ht_snapshots={}
        with self.hint_lock: mqtt_seen=dict(self.mqtt_seen)
        if self.path.exists():
            with sqlite3.connect(self.path) as db:
                self.schema(db)
                ht_status.schema(db)
                ht_snapshots={r[0]:json.loads(r[1]) for r in db.execute("SELECT device_id,payload FROM ht_status")}
                bindings=dict(db.execute('SELECT device_id,identity FROM dm_binding'))
                attempts={r[0]:json.loads(r[1]) for r in db.execute('SELECT host,payload FROM dm_inspection_attempt')}
                candidates=[json.loads(r[0]) for r in db.execute('SELECT payload FROM discoveries ORDER BY identity')]
                for c in candidates:
                    c['address_history']=[dict(observed_at=r[0],previous_host=r[1],host=r[2]) for r in db.execute('SELECT observed_at,previous_host,host FROM dm_address_history WHERE identity=? ORDER BY rowid DESC LIMIT 20',(c['identity'],))]
                    c['history']=[dict(observed_at=r[0], fingerprint=r[1]) for r in db.execute('SELECT observed_at,fingerprint FROM dm_history WHERE identity=? ORDER BY rowid DESC LIMIT 20',(c['identity'],))]
                    snapshots=[json.loads(r[0]) for r in db.execute('SELECT payload FROM dm_history WHERE identity=? ORDER BY rowid DESC LIMIT 2',(c['identity'],))]
                    c['last_configuration_change_at']=c['history'][0]['observed_at'] if len(c['history'])>1 else None
                    c['configuration_changes']=changes(snapshots[1],snapshots[0]) if len(snapshots)==2 else []
                    reg=db.execute('SELECT role FROM dm_registration WHERE identity=?',(c['identity'],)).fetchone()
                    if reg: c['registration']='registered read-only'; c['role']=reg[0]
        for c in candidates:
            associated=[d for d,i in bindings.items() if i==c['identity'] and d in configured]
            hinted=[d for d,v in configured.items() if self.configured.hardware_hint(v)==c['identity']]
            conflicts=[d for d,v in configured.items() if v.get('host')==c.get('host') and c.get('host') and bindings.get(d)!=c['identity'] and self.configured.hardware_hint(v)!=c['identity']]
            c['associated_devices']=[{'device_id':d,'label':configured[d].get('label',d)} for d in associated or hinted]
            c['association_status']='identity conflict' if conflicts or len(set(associated+hinted))>1 else 'already monitored' if associated else 'configured identity (unverified)' if hinted else 'registered read-only' if c.get('registration')=='registered read-only' else 'unregistered'
            c['registration_allowed']=c['association_status']=='unregistered'
            c['inspection_attempt']=attempts.get(c.get('host'))
        cloud = self.config.get('frigidaire', {})
        cloud_states, cloud_health = {}, {}
        if cloud.get('enabled'):
            with sqlite3.connect(self.raw_path) as db:
                db.row_factory = sqlite3.Row
                cloud_states = {r['state_key']: {'value':r['state_value'],'at':r['observed_at']} for r in db.execute('SELECT * FROM device_states WHERE device_id=?',(cloud['id'],))}
                h = db.execute('SELECT * FROM device_health WHERE device_id=?',(cloud['id'],)).fetchone()
                cloud_health = dict(h) if h else {}
        for row in rows:
            d=configured.get(row['device_id'],{})
            binding=bindings.get(row['device_id'])
            row['inspection']=next((c for c in candidates if c['identity']==binding),None) if binding else None
            if row['inspection']:
                row['collection_address']=row['inspection'].get('host')
                row['address_changed']=row['inspection'].get('host')!=row.get('host')
                row['identity_conflict']=any(c['identity']!=binding and c.get('host')==row.get('host') for c in candidates)
            row['interface_evidence']=self.configured.evidence(d,row,row['inspection'],mqtt_seen.get(row['device_id']) or (row.get('last_sample_at') if d.get('mqtt_topic') else None),attempts.get(row.get('collection_address') or row.get('host')))
            row['identity_evidence']='persistent RPC binding; original enrollment may be legacy' if binding else 'configured only; hardware unverified'
            if row['type']=='shelly_plug_gen4':
                row['device_diagnostics']=self.device_diagnostics(row['device_id'])
                row['enrollment_status']='bound' if binding else 'awaiting explicit hardware_identity and matching inspection'
                if binding and d.get('hardware_identity') and self.configured.hardware_hint(d)!=binding:
                    row['enrollment_status']='configured hardware identity conflicts with persistent binding'
            row['adapter_descriptor']=self.registry.describe(row['type'], (row['inspection'] or {}).get('capabilities',()), passive=bool(d.get('mqtt_topic')))
            row['control_class']=ht_status.control_class({**d,'type':row['type']})
            if row['type']=='frigidaire_cloud':
                from .frigidaire_status import property_view, CANDIDATES
                row['registration_method']='configured cloud account and nickname'
                row['identity_evidence']='nickname selection; hardware identity unverified'
                row['operational_status']=property_view(cloud_states, cloud_health, cloud.get('poll_seconds',300))
                from .adapters.frigidaire import DIAGNOSTIC_KEY
                diagnostic=cloud_states.get(DIAGNOSTIC_KEY,{})
                from .frigidaire_status import diagnostic_view
                row['filter_diagnostics']=diagnostic_view(diagnostic,cloud_health,cloud.get('poll_seconds',300))
                row['cloud_capabilities']={'communication':'vendor cloud; local interface unverified', 'authorization':'read-only', 'candidate_commands':{k:{'library_method':v,'status':'model support unverified'} for k,v in CANDIDATES.items()}}
            if row['type']=='shelly_ht_gen3':
                row['registration_method']='manual configuration'
                row['operational_status']=ht_snapshots.get(row['device_id'])
                row['power_health']=power_health[row['device_id']]
                if row['operational_status'] and row['operational_status'].get('identity'):
                    row['identity_evidence']='MQTT hardware ID and MAC corroborated'
                if row['operational_status'] and row['operational_status'].get('identity_conflict'):
                    row['identity_evidence']='MQTT identity conflict'
        return {'devices':rows,'discoveries':candidates,'generated_at':health['generated_at'],'discovery_health':dict(self.discovery_health)}

    @staticmethod
    def schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS discoveries(identity TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS dm_history(identity TEXT, observed_at TEXT, fingerprint TEXT, payload TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS dm_binding(device_id TEXT PRIMARY KEY,identity TEXT UNIQUE NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS dm_address_history(identity TEXT, observed_at TEXT, previous_host TEXT, host TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS dm_registration(identity TEXT PRIMARY KEY, role TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS dm_inspection_attempt(host TEXT PRIMARY KEY,payload TEXT NOT NULL)')

    def collection_target(self, device):
        """Resolve only a previously bound identity; never mutate control configuration."""
        if device.get('type') != 'shelly_plug_gen4':
            return device
        if not self.path.exists():
            raise ValueError('Awaiting hardware identity discovery')
        with sqlite3.connect(self.path) as db:
            self.schema(db)
            row=db.execute('SELECT identity FROM dm_binding WHERE device_id=?',(device['id'],)).fetchone()
            if not row:
                raise ValueError('Awaiting hardware identity discovery')
            identity=row[0]
            if device.get('hardware_identity') and self.configured.hardware_hint(device)!=identity:
                raise ValueError('Configured hardware identity conflicts with persistent binding')
            if any(d['id']!=device['id'] and self.configured.hardware_hint(d)==identity for d in self.config['devices']):
                raise ValueError('Duplicate configured hardware identity')
            found=db.execute('SELECT payload FROM discoveries WHERE identity=?',(identity,)).fetchone()
            if not found:
                raise ValueError('No observed address for bound identity')
            host=json.loads(found[0])['host']
        address=ipaddress.IPv4Address(host)
        network=ipaddress.IPv4Network(f"{device['host']}/24",strict=False)
        if address not in network or address in (network.network_address,network.broadcast_address):
            raise ValueError('Observed address outside configured device subnet')
        return {**device,'host':str(address),'expected_identity':identity}

    def register(self, identity, role):
        if role not in ('sensor','actuator','infrastructure','other'): raise ValueError('Invalid role')
        with self.lock, sqlite3.connect(self.path) as db:
            self.schema(db)
            found=db.execute('SELECT payload FROM discoveries WHERE identity=?',(identity,)).fetchone()
            if not found: raise ValueError('Unknown identity')
            host=json.loads(found[0]).get('host')
            if db.execute('SELECT 1 FROM dm_binding WHERE identity=?',(identity,)).fetchone() or any(self.configured.hardware_hint(d)==identity or (host and d.get('host')==host) for d in self.configured.devices.values()):
                raise ValueError('Device already associated or address conflict')
            if db.execute('SELECT 1 FROM dm_registration WHERE identity=?',(identity,)).fetchone(): raise ValueError('Already registered')
            db.execute('INSERT INTO dm_registration VALUES (?,?)',(identity,role))

    def observe_mqtt(self, topic, payload):
        prefix,_,suffix=topic.partition("/")
        if suffix=="events/rpc" and prefix in self.mqtt_devices:
            observation=ht_status.observe(self.path,self.mqtt_devices[prefix],payload)
            if observation:
                try:
                    identity,status,received=observation
                    diagnostic_history.record(self.diagnostic_path,self.raw_path,self.mqtt_devices[prefix]['id'],identity,received,'mqtt',telemetry(status,received))
                except Exception:
                    LOG.exception('Passive diagnostic persistence failed')
            return
        device_id=self.mqtt_discovery.measurement(topic,payload,self.mqtt_devices)
        if device_id:
            with self.hint_lock: self.mqtt_seen[device_id]=datetime.now(timezone.utc).isoformat()
        hint=self.mqtt_discovery.announcement(topic,payload)
        if hint:
            with self.hint_lock:
                if len(self.hints)<64: self.hints[hint[1]]=hint[0]
                self.discovery_health['mqtt_announcements']+=1

    def refresh_known(self, stop):
        if stop.wait(60): return
        while not stop.is_set():
            try:
                hosts=self.mdns_discovery.discover()
                self.discovery_health['mdns']='query completed'
            except OSError:
                hosts=[]; self.discovery_health['mdns']='query failed'
            with self.hint_lock:
                hints=self.hints; self.hints={}
            known=[d['host'] for d in self.config['devices'] if d.get('type')=='shelly_plug_gen4' and d.get('enabled') and d.get('host')]
            for host in list(dict.fromkeys(known+hosts+list(hints)))[:16]:
                try: self.probe(host, expected_identity=hints.get(host) if host not in known else None, periodic=True)
                except Exception:
                    self.discovery_health['probe_failures']+=1
                    LOG.debug('Discovery inspection failed',exc_info=True)
                if stop.wait(4): return
            self.discovery_health['last_cycle']=datetime.now(timezone.utc).isoformat()
            if stop.wait(840): return

    def record_attempt(self, host, reachability, error=None):
        with sqlite3.connect(self.path) as db:
            self.schema(db)
            db.execute('INSERT INTO dm_inspection_attempt VALUES (?,?) ON CONFLICT(host) DO UPDATE SET payload=excluded.payload',(host,json.dumps({'observed_at':datetime.now(timezone.utc).isoformat(),'reachability':reachability,'error':error})))

    def probe(self, host, expected_identity=None, periodic=False):
        address = ipaddress.ip_address(host)
        networks = []
        for device in self.config['devices']:
            try:
                known = ipaddress.IPv4Address(device.get('host',''))
                networks.append(ipaddress.IPv4Network(f'{known}/24', strict=False))
            except ValueError:
                continue
        if address.version != 4 or not any(address in n and address not in (n.network_address,n.broadcast_address) for n in networks):
            raise ValueError('Address outside configured device subnets')
        with self.lock:
            if time.monotonic()-self.last_probe < 3:
                raise ValueError('Wait three seconds between discovery requests')
            self.last_probe=time.monotonic()
            prior = None
            reused = False
            def reuse(observation):
                nonlocal prior, reused
                if not self.path.exists(): return False
                with sqlite3.connect(self.path) as db:
                    self.schema(db)
                    row=db.execute('SELECT payload FROM discoveries WHERE identity=?',(observation['identity'],)).fetchone()
                prior=json.loads(row[0]) if row else None
                reused=periodic and bool(prior and prior.get('ntp_extraction_version') == 1) and can_reuse(prior, observation, datetime.now(timezone.utc))
                return reused
            try:
                result=self.adapter.inspect(host, reuse=reuse) if isinstance(self.adapter,ShellyAdapter) else self.adapter.inspect(host)
            except requests.RequestException:
                self.record_attempt(str(address),'unavailable at last attempt','HTTP RPC request failed or timed out')
                raise ValueError('HTTP RPC unavailable; device may be asleep or unreachable') from None
            except ValueError:
                self.record_attempt(str(address),'unknown','RPC inspection rejected')
                raise
            # A rejected announcement must not create an identity or inventory record.
            if expected_identity and result['identity']!=expected_identity: raise ValueError('Announcement identity mismatch')
            now=datetime.now(timezone.utc).isoformat()
            if isinstance(self.adapter,ShellyAdapter):
                if reused:
                    result={**prior, **result, 'configuration_verification':'revision unchanged; retained full snapshot'}
                else:
                    revisions=result['revisions']
                    result.update(inspect_extensions(str(address)))
                    result['revisions']=revisions
                    # Reject inconsistent identity or revisions across the full inspection.
                    try:
                        end=self.adapter.inspect(host, reuse=lambda _: True)
                        if end['identity']!=result['identity']: raise ValueError('Identity changed during inspection')
                        if any(end.get(k)!=result.get(k) for k in ('firmware','revisions')):
                            result['errors'].append('revision changed during inspection')
                    except (ValueError, requests.RequestException):
                        self.record_attempt(str(address),'unknown','Final identity verification failed')
                        raise ValueError('Final identity verification failed') from None
                    if result.get('errors') or not result.get('configuration_available'):
                        result['configuration_verification']='full inspection failed or incomplete'
                        result['last_full_inspection_at']=(prior or {}).get('last_full_inspection_at')
                        if prior and prior.get('last_full_inspection_at'):
                            for key in ('configuration','components','schedules','methods'):
                                result[key]=prior.get(key)
                            result['configuration_available']=True
                    else:
                        result['configuration_verification']='full inspection verified'
                        result['ntp_extraction_version']=1
                        result['last_full_inspection_at']=now
                result['last_revision_check_at']=now
            self.record_attempt(str(address),'reachable at last attempt', 'partial inspection' if result.get('errors') or not result.get('configuration_available') else None)
            result['observed_at']=now
            result['registration']='observed only; no control authorization'
            with sqlite3.connect(self.path) as db:
                self.schema(db)
                # Serialize enrollment against other database writers. An address
                # is a transport constraint, never an enrollment credential.
                db.execute('BEGIN IMMEDIATE')
                matches=[d for d in self.config['devices'] if self.configured.hardware_hint(d)==result['identity']]
                if len(matches)==1:
                    d=matches[0]
                    try:
                        network=ipaddress.IPv4Network(f"{d['host']}/24",strict=False)
                        permitted=address in network and address not in (network.network_address,network.broadcast_address)
                    except (KeyError,ValueError):
                        permitted=False
                    compatible=(not isinstance(self.adapter,ShellyAdapter) or
                                (result.get('generation')==4 and 'switch_output' in result.get('capabilities',[])))
                    if (d.get('type')=='shelly_plug_gen4' and d.get('hardware_identity') and permitted and compatible
                        and not db.execute('SELECT 1 FROM dm_registration WHERE identity=?',(result['identity'],)).fetchone()):
                        db.execute('INSERT OR IGNORE INTO dm_binding VALUES (?,?)',(d['id'],result['identity']))
                if not reused and not result.get('errors') and result.get('configuration_available'):
                    snapshot={'firmware':result.get('firmware'),'configuration':result.get('configuration'),'components':{k:v['settings'] for k,v in result.get('components',{}).items()},'schedules':result.get('schedules',[])}
                    digest=fingerprint(snapshot)
                    previous=db.execute('SELECT fingerprint FROM dm_history WHERE identity=? ORDER BY rowid DESC LIMIT 1',(result['identity'],)).fetchone()
                    if not previous or previous[0]!=digest: db.execute('INSERT INTO dm_history VALUES (?,?,?,?)',(result['identity'],result['observed_at'],digest,json.dumps(snapshot)))
                prior=db.execute('SELECT payload FROM discoveries WHERE identity=?',(result['identity'],)).fetchone()
                old_host=json.loads(prior[0]).get('host') if prior else None
                if old_host!=result['host']:
                    db.execute('INSERT INTO dm_address_history VALUES (?,?,?,?)',(result['identity'],result['observed_at'],old_host,result['host']))
                db.execute('INSERT INTO discoveries VALUES (?,?) ON CONFLICT(identity) DO UPDATE SET payload=excluded.payload',(result['identity'],json.dumps(result)))
            return result
