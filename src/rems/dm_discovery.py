"""Read-only protocol extensions. No arbitrary RPC execution."""
import hashlib
import json
import time
import requests

READ_METHODS = frozenset(('Shelly.ListMethods','Shelly.GetComponents','Schedule.List'))
# Explicit schema, not a recursive dump of vendor data.
FIELDS = {'switch': ('initial_state','auto_on','auto_on_delay','auto_off','auto_off_delay','power_limit','voltage_limit','current_limit','power_restore_delay_enable','power_restore_delay'), 'wifi': (), 'sys': (), 'cloud': ('enable',), 'mqtt': ('enable','enable_rpc','enable_control','rpc_ntf','status_ntf'), 'matter': ('enable',), 'illuminance': ('dark_thr','bright_thr'), 'temperature': ('report_thr_C',), 'humidity': ('report_thr',), 'ws': ('enable',), 'knx': ('enable',)}

def scalars(obj, keys):
    return {k:obj[k] for k in keys if k in obj and type(obj[k]) in (bool,int,float)}

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

class ReadOnlyRPC:
    def __init__(self, host): self.host=host; self.failures=0
    def get(self, method, params=None):
        if method not in READ_METHODS: raise ValueError('RPC not allowed')
        for attempt in range(2):
            try:
                r=requests.get(f'http://{self.host}/rpc/{method}',params=params,timeout=2,allow_redirects=False)
                if r.status_code!=200: raise ValueError('RPC unavailable')
                d=r.json()
                if not isinstance(d,dict) or 'error' in d: raise ValueError('Invalid RPC')
                return d
            except (requests.RequestException,ValueError):
                self.failures+=1
        raise ValueError('RPC unavailable after retry')

def inspect_extensions(host, rpc=None):
    rpc=rpc or ReadOnlyRPC(host)
    out={'methods':[], 'components':{}, 'schedules':[], 'errors':[], 'revisions':{}, 'diagnostics':{}}
    try:
        out['methods']=[m for m in rpc.get('Shelly.ListMethods').get('methods',[]) if isinstance(m,str) and len(m)<100 and m.replace('.','').replace('_','').isalnum()][:512]
    except ValueError: out['errors'].append('methods')
    try:
        offset=0; revision=None; total=None; components={}; diagnostics={}; revisions={}
        for _ in range(32):
            page=rpc.get('Shelly.GetComponents',{'offset':offset})
            if offset==0: revision=page.get('cfg_rev'); total=page['total']
            if page.get('offset')!=offset or page.get('cfg_rev')!=revision or page.get('total')!=total or not isinstance(total,int) or not 0<=total<=256: raise ValueError('Inconsistent pagination')
            items=page['components']
            for item in items:
                key=item['key']; kind=key.split(':')[0]; cfg=item.get('config') or {}; status=item.get('status') or {}
                if key in components: raise ValueError('Duplicate component')
                settings=scalars(cfg,FIELDS.get(kind,()))
                if kind=='switch' and cfg.get('initial_state') in ('off','on','restore_last','match_input'): settings['initial_state']=cfg['initial_state']
                if kind=='sys':
                    settings.update(scalars(cfg.get('device',{}),('eco_mode','discoverable','enhanced_security')))
                    revisions.update(scalars(status,('cfg_rev','schedule_rev','webhook_rev','kvs_rev','btrelay_rev','bthc_rev')))
                    diagnostics.update(scalars(status,('uptime','ram_size','ram_free','fs_size','fs_free','restart_required','reset_reason','unixtime','last_sync_ts','utc_offset')))
                    if 'unixtime' in diagnostics: diagnostics['clock_offset_seconds']=round(diagnostics['unixtime']-time.time())
                if kind=='wifi':
                    diagnostics.update(scalars(status,('rssi','channel','ap_client_count')))
                    bssid=status.get('bssid');
                    if isinstance(bssid,str) and len(bssid)==17: diagnostics['access_point_fingerprint']=fingerprint(bssid)
                    settings.update(scalars(cfg.get('roam',{}),('rssi_thr','interval')))
                components[key]={'settings':settings,'status':scalars(status,('output','apower','voltage','freq','current','timer_duration','timer_started_at','tC','rh','connected'))}
            offset+=len(items)
            if offset==total: break
            if not items or offset>total: raise ValueError('Incomplete pagination')
        else: raise ValueError('Page limit')
        out.update(components=components,diagnostics=diagnostics,revisions=revisions)
    except (ValueError,KeyError,TypeError,AttributeError): out['errors'].append('components')
    try:
        data=rpc.get('Schedule.List'); out['schedule_revision']=data.get('rev')
        for job in data['jobs']:
            calls=[]
            for call in job.get('calls',[]):
                method=call.get('method',''); calls.append({'method':method if method.lower() in ('switch.set','shelly.update') else 'other (arguments withheld)','params':scalars(call.get('params',{}),('id','on')) if method.lower()=='switch.set' else {}})
            out['schedules'].append({'id':job['id'],'enabled':bool(job.get('enable')),'timespec':job['timespec'],'calls':calls})
    except (ValueError,KeyError,TypeError,AttributeError): out['errors'].append('schedules')
    out['rpc_failures']=getattr(rpc,'failures',0)
    return out
