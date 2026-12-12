"""Passive, configured H&T operational snapshots; never publishes RPC."""
import json
import re
import sqlite3
import ipaddress
from datetime import datetime, timezone

FIELDS = {'sys': ('mac','cfg_rev','uptime','ram_size','ram_free','fs_size','fs_free','wakeup_period','restart_required','last_sync_ts','unixtime','time','reset_reason'), 'wifi': ('sta_ip','rssi','channel','status'), 'cloud': ('connected',), 'mqtt': ('connected',), 'temperature:0': ('tC',), 'humidity:0': ('rh',)}

def control_class(device):
    if device.get('type') == 'shelly_plug_gen4':
        return 'restricted control' if device.get('id') == 'shelly-lr-lamp' else 'controllable'
    return 'read-only' if device.get('type') != 'frigidaire_cloud' else 'control not validated'

def schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS ht_status(device_id TEXT PRIMARY KEY, payload TEXT NOT NULL)')

def observe(path, device, payload):
    try:
        msg=json.loads(payload)
        src=msg['src']; method=msg['method']; params=msg['params']
        if not isinstance(params,dict) or not isinstance(src,str) or not re.fullmatch(r'shellyhtg3-[0-9a-f]{12}',src): return
        if msg.get('dst') != device['mqtt_topic']+'/events': return
    except (ValueError,TypeError,KeyError): return
    if method not in ('NotifyFullStatus','NotifyStatus','NotifyEvent'): return
    now=datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path,timeout=5) as db:
        schema(db)
        db.execute('BEGIN IMMEDIATE')
        found=db.execute('SELECT payload FROM ht_status WHERE device_id=?',(device['id'],)).fetchone()
        old=json.loads(found[0]) if found else {}
        expected=device.get('hardware_identity') or (device['id'] if re.fullmatch(r'shellyhtg3-[0-9a-f]{12}',device['id']) else old.get('identity'))
        if expected and src!=expected.lower():
            old.update(identity_conflict=True, conflict_observed_at=now)
        else:
            if method=='NotifyFullStatus':
                sys=params.get('sys')
                if not isinstance(sys,dict) or str(sys.get('mac','')).lower()!=src.split('-')[1]: return
                old.update(identity=src, identity_conflict=False, full_status_at=now, lifecycle='awake', properties={})
            elif old.get('identity')!=src or old.get('identity_conflict'): return
            props=old['properties']
            for component,keys in FIELDS.items():
                data=params.get(component)
                if isinstance(data,dict):
                    clean={k:data[k] for k in keys if k in data and type(data[k]) in (str,int,float,bool,type(None))}
                    if component=='wifi' and 'sta_ip' in clean:
                        try: clean['sta_ip']=str(ipaddress.IPv4Address(clean['sta_ip']))
                        except (ValueError,TypeError): clean.pop('sta_ip')
                    props.setdefault(component,{}).update(clean)
            power=params.get('devicepower:0')
            if isinstance(power,dict):
                for key,fields in [('external',('present',)),('battery',('V','percent'))]:
                    value=power.get(key)
                    if isinstance(value,dict):
                        props.setdefault('devicepower:0',{}).setdefault(key,{}).update({k:value[k] for k in fields if k in value and type(value[k]) in (int,float,bool)})
            events=params.get('events',[])
            if method=='NotifyEvent' and isinstance(events,list) and any(isinstance(e,dict) and e.get('component')=='sys' and e.get('event')=='sleep' for e in events):
                old.update(lifecycle='sleep announced',sleep_at=now)
            old.update(received_at=now,device_timestamp=params.get('ts') if type(params.get('ts')) in (int,float) else None)
        db.execute('INSERT OR REPLACE INTO ht_status VALUES (?,?)',(device['id'],json.dumps(old,allow_nan=False)))
    if not old.get('identity_conflict') and old.get('identity')==src:
        return src, params, datetime.fromisoformat(now).timestamp()


def power_health(snapshot, reporting_state, stale_seconds=1800, now=None):
    import math
    if not snapshot or snapshot.get('identity_conflict') or reporting_state != 'reporting':
        return {'status':'unverified'}
    try:
        age=((now or datetime.now(timezone.utc))-datetime.fromisoformat(snapshot['full_status_at'])).total_seconds()
        if not 0 <= age <= stale_seconds: return {'status':'stale'}
    except (KeyError, ValueError, TypeError): return {'status':'unverified'}
    power=snapshot.get('properties',{}).get('devicepower:0',{})
    external=power.get('external',{}).get('present')
    if external is True: return {'status':'external power; battery warning not applicable'}
    percent=power.get('battery',{}).get('percent')
    if external is not False or type(percent) not in (int,float) or not math.isfinite(percent) or not 0<=percent<=100:
        return {'status':'unverified'}
    return {'status':'battery replacement recommended' if percent<=10 else 'battery powered', 'battery_percent':percent}
