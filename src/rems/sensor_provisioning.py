"""DM2.4: explicit, identity-bound Shelly H&T MQTT recovery; no Wi-Fi writes."""
import ipaddress
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
import requests
from .command_policy import commands_enabled
from .command_arbitration import reserve, ArbitrationBlocked
from .device_identity import VerifiedTarget

FIELDS = ('enable','server','client_id','user','ssl_ca','topic_prefix','rpc_ntf',
          'status_ntf','use_client_cert','enable_rpc','enable_control')
NETWORKS = tuple(ipaddress.IPv4Network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))

class ProvisioningError(ValueError):
    pass

def private_ip(host):
    try:
        ip=ipaddress.IPv4Address(host)
    except (ValueError, TypeError):
        raise ProvisioningError('Enter a private IPv4 address') from None
    if not any(ip in n for n in NETWORKS):
        raise ProvisioningError('Enter a private IPv4 address')
    return str(ip)

def rpc(host, method, params=None):
    # The request body, raw responses and transport exceptions are never logged.
    payload={'id':1,'method':method}
    if params is not None:
        payload['params']=params
    try:
        response=requests.post(f'http://{host}/rpc',json=payload,timeout=(1,2),allow_redirects=False)
        if response.status_code!=200:
            raise ProvisioningError('Sensor RPC unavailable; wake the sensor and check its IP')
        msg=response.json()
        if not isinstance(msg,dict) or msg.get('id')!=1 or msg.get('error') is not None or not isinstance(msg.get('result'),dict):
            raise ProvisioningError('Sensor did not supply a valid RPC result')
        return msg['result']
    except (requests.RequestException, ValueError) as exc:
        if isinstance(exc,ProvisioningError):
            raise
        raise ProvisioningError('Sensor RPC unavailable; wake the sensor and retry inspection') from None

class SensorProvisioning:
    def __init__(self, manager, call=rpc, clock=time.time):
        self.manager=manager
        self.call=call
        self.clock=clock
        self.lock=threading.Lock()
        self.plans={}

    def device(self, did):
        d=self.manager.configured.devices.get(did)
        if not d or d.get('type')!='shelly_ht_gen3' or not d.get('mqtt_topic'):
            raise ProvisioningError('Only configured MQTT H&T Gen3 sensors are supported')
        return d

    def snapshot(self,did):
        if not self.manager.path.exists():
            return {}
        with sqlite3.connect(self.manager.path) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ht_status'").fetchone():
                return {}
            row=db.execute('SELECT payload FROM ht_status WHERE device_id=?',(did,)).fetchone()
        return json.loads(row[0]) if row else {}

    def identity(self,did):
        d=self.device(did)
        snap=self.snapshot(did)
        hint=self.manager.configured.hardware_hint(d)
        seen=snap.get('identity')
        expected=hint or seen
        if (not isinstance(expected,str) or not re.fullmatch(r'shellyhtg3-[0-9a-f]{12}',expected)
                or snap.get('identity_conflict') or (hint and seen and hint!=seen)):
            raise ProvisioningError('No unambiguous enrolled hardware identity; resolve identity first')
        return expected

    def verify(self,host,expected):
        info=self.call(host,'Shelly.GetDeviceInfo')
        if (str(info.get('id','')).lower()!=expected or str(info.get('mac','')).lower()!=expected.split('-')[1]
                or info.get('gen')!=3 or info.get('app')!='HTG3'):
            raise ProvisioningError('Sensor hardware identity or model mismatch; no changes made')

    def desired(self,did):
        d=self.device(did)
        mqtt=self.manager.config.get('mqtt',{})
        # Collector may use localhost; never advertise it to a remote sensor.
        server=mqtt.get('device_broker')
        if not isinstance(server,str) or server.count(':')!=1:
            raise ProvisioningError('Set mqtt.device_broker in REMS configuration to the LAN broker IP:port')
        host,port=server.split(':')
        try:
            address=private_ip(host)
            if not port.isdigit() or not 1<=int(port)<=65535:
                raise ValueError()
        except ValueError:
            raise ProvisioningError('mqtt.device_broker must be private IPv4:port') from None
        topic=d['mqtt_topic']
        if not isinstance(topic,str) or not re.fullmatch(r'[A-Za-z0-9_./-]{1,128}',topic):
            raise ProvisioningError('Unsupported configured MQTT topic')
        if sum(x.get('mqtt_topic')==topic for x in self.manager.config['devices'])!=1:
            raise ProvisioningError('MQTT topic is not unique')
        user=mqtt.get('username','rems_sensor')
        if not isinstance(user,str) or not user:
            raise ProvisioningError('Missing MQTT username in REMS configuration')
        return dict(enable=True,server=f'{address}:{int(port)}',user=user,client_id=topic,topic_prefix=topic,
                    rpc_ntf=True,status_ntf=True)

    def read(self,host,expected):
        self.verify(host,expected)
        raw=self.call(host,'MQTT.GetConfig')
        if not all(k in raw for k in FIELDS):
            raise ProvisioningError('Incomplete MQTT configuration; no changes made')
        # Allowlisted non-secret fields only; malformed objects never persisted.
        current={k:raw[k] for k in FIELDS if type(raw[k]) in (str,bool,type(None))}
        if len(current)!=len(FIELDS):
            raise ProvisioningError('Unexpected MQTT configuration; no changes made')
        if current['ssl_ca'] is not None or current['use_client_cert'] is not False:
            raise ProvisioningError('TLS/client-certificate configuration requires manual review; not changed')
        return current

    def audit(self, did, event, **data):
        self.manager.path.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(self.manager.path,timeout=5) as db:
            db.execute('CREATE TABLE IF NOT EXISTS sensor_provisioning(id INTEGER PRIMARY KEY, device_id TEXT, at REAL, event TEXT, payload TEXT)')
            db.execute('INSERT INTO sensor_provisioning(device_id,at,event,payload) VALUES(?,?,?,?)',
                       (did,self.clock(),event,json.dumps(data,allow_nan=False)))

    def history(self,did):
        self.device(did)
        if not self.manager.path.exists():
            return []
        with sqlite3.connect(self.manager.path) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sensor_provisioning'").fetchone():
                return []
            return [dict(at=at,event=event,**json.loads(payload)) for at,event,payload in
                    db.execute('SELECT at,event,payload FROM sensor_provisioning WHERE device_id=? ORDER BY id DESC LIMIT 30',(did,))]

    def status(self,did):
        d=self.device(did); snap=self.snapshot(did); history=self.history(did)
        observed=snap.get('properties',{}).get('wifi',{}).get('sta_ip')
        try: expected=self.identity(did)
        except ProvisioningError: expected=None
        # Fresh full-status received on the enrolled MQTT topic, not inferred from HTTP ack.
        latest=next((h for h in history if h['event'] in ('restart_acknowledged','configuration_verified','verification_incomplete')),None)
        confirmed=False
        if latest and expected and latest.get('identity')==expected and snap.get('identity')==expected:
            try: confirmed=datetime.fromisoformat(snap['full_status_at']).timestamp()>latest['at']
            except (KeyError,TypeError,ValueError): pass
        return dict(device_id=did,host=observed or d.get('host'),identity=expected,
                    latest_full_status=snap.get('full_status_at'),reporting_after_repair=confirmed,
                    history=history,commands_authorized=commands_enabled(self.manager.config))

    def inspect(self,did,host):
        host=private_ip(host); expected=self.identity(did); desired=self.desired(did)
        current=self.read(host,expected)
        connected=self.call(host,'MQTT.GetStatus').get('connected') is True
        self.verify(host,expected)
        diff={k:{'current':current[k],'desired':v} for k,v in desired.items() if current[k]!=v}
        # When a prior acknowledged configuration awaits reboot, don't rewrite credentials.
        # Sys.GetStatus is only needed for a matching but disconnected sensor.
        restart_only=False
        if not diff and not connected:
            restart_only=self.call(host,'Sys.GetStatus').get('restart_required') is True
            self.verify(host,expected)
        token=uuid.uuid4().hex
        self.plans[did]=(token,self.clock()+180,host,expected,current,desired,restart_only)
        return dict(plan=token,identity=expected,host=host,current=current,desired=desired,
                    differences=diff,connected=connected,restart_only=restart_only,repair_needed=bool(diff) or not connected)

    def apply(self,did,token):
        plan=self.plans.pop(did,None)
        if not plan or plan[0]!=token or self.clock()>plan[1]:
            raise ProvisioningError('Inspection expired; wake sensor and inspect again')
        _,_,host,expected,previous,desired,restart_only=plan
        if not commands_enabled(self.manager.config) or self.identity(did)!=expected or self.desired(did)!=desired:
            raise ProvisioningError('Authorization or enrolled identity/configuration changed')
        password=os.environ.get('REMS_MQTT_PASSWORD')
        if not password and not restart_only:
            raise ProvisioningError('REMS_MQTT_PASSWORD is not available to the backend')
        target=VerifiedTarget(did,'shelly:hardware-id',expected,host)
        try:
            # Fresh compare before reservation: no cooldown consumed by a stale or sleeping sensor.
            if self.read(host,expected)!=previous:
                raise ProvisioningError('Sensor configuration changed; inspect again')
            connected=self.call(host,'MQTT.GetStatus').get('connected') is True
            if connected and all(previous[k]==v for k,v in desired.items()):
                self.audit(did,'already_configured',identity=expected,host=host)
                return dict(outcome='already configured and connected')
            if restart_only and self.call(host,'Sys.GetStatus').get('restart_required') is not True:
                raise ProvisioningError('Restart state changed; inspect again')
            with reserve(self.manager.raw_path,target,clock=self.clock):
                self.verify(host,expected)
                if not commands_enabled(self.manager.config) or self.identity(did)!=expected:
                    raise ProvisioningError('Authorization or hardware identity changed')
                self.audit(did,'apply_started',identity=expected,host=host,previous=previous,desired=desired)
                # Once an intent is recorded, any uncertainty is recorded, never replayed.
                try:
                    if restart_only:
                        restart=True
                    else:
                        result=self.call(host,'MQTT.SetConfig',{'config':{**desired,'pass':password}})
                        restart=result.get('restart_required')
                        if type(restart) is not bool:
                            raise ProvisioningError('Configuration acknowledgment unclear')
                        after=self.read(host,expected)
                        if any(after[k]!=v for k,v in desired.items()):
                            raise ProvisioningError('Configuration readback did not match')
                    self.audit(did,'configuration_verified',identity=expected,host=host,restart_required=restart)
                    if restart:
                        self.verify(host,expected)
                        if not commands_enabled(self.manager.config):
                            raise ProvisioningError('Authorization withdrawn; restart not sent')
                        self.call(host,'Shelly.Reboot')
                        self.audit(did,'restart_acknowledged',identity=expected,host=host)
                    return dict(outcome='configuration verified; awaiting fresh MQTT report',restart_required=restart)
                except Exception:
                    self.audit(did,'verification_incomplete',identity=expected,host=host)
                    return dict(outcome='Verification incomplete — wake sensor and inspect before any further change')
        except ArbitrationBlocked:
            raise ProvisioningError('Physical device cooldown or operation in progress; inspect again later') from None
