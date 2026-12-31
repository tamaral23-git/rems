"""E4.2a — bounded, observational Frigidaire cycle analysis of compact v1.

No device requests, raw writes, scheduler commands or third-party dependencies.
Power regimes are estimates, not a compressor hardware signal. All times are ms.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
import math
import sqlite3
import time

from .production_repository import validate
from .compact_schema import decode_timestamp
from .environmental_analytics import psychrometrics
from . import observation_pairing as pairing

VERSION = 'frigidaire-analysis-v2'
HOUR = 3600000
MAX_HOURS = 672
GAP = 180000
CLOUD_MATCH = 120000
ROOM_MATCH = 900000
OUTDOOR_MATCH = 2700000
MAX_COUNTER_AVG_W = 600
MAX_ROWS = 400000
MAX_RUNS = 12000
QUALITY = ('ok', 'good', 'valid')
PHASES = ('compressor', 'fan_only', 'idle')
STATES = ('mode', 'fanSpeedSetting', 'applianceState')
UTC = timezone.utc


def millis(dt):
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError('timestamp requires timezone')
    return int(dt.timestamp() * 1000)


def stamp(ms):
    return decode_timestamp(int(ms))


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def policy(config):
    """Resolve configured device IDs, not stream IDs or labels.

    The present declared supplies relationship identifies the meter; its
    physical historical continuity is not proven by this analysis. Ambiguous
    mappings are refused. Explicit experiment mapping is supported, never guess.
    """
    cloud = config.get('frigidaire', {})
    if not cloud.get('enabled') or cloud.get('type', 'frigidaire_cloud') != 'frigidaire_cloud' or not cloud.get('id'):
        raise ValueError('Frigidaire collection not configured')
    devices = {d['id']: d for d in config.get('devices', [])}
    opts = config.get('frigidaire_analysis', {})
    explicit = opts.get('meter_device_id')
    candidates = {r['source'] for r in config.get('managed_resources', {}).get('relationships', [])
                  if r.get('kind') == 'supplies' and r.get('target') == cloud['id']
                  and r.get('source') in devices and devices[r['source']].get('type') == 'shelly_plug_gen4'}
    if explicit:
        if explicit not in devices or devices[explicit].get('type') != 'shelly_plug_gen4':
            raise ValueError('Invalid configured Frigidaire meter')
        if candidates and candidates != {explicit}:
            raise ValueError('Frigidaire meter differs from declared supplies relationship')
        meter = explicit
    elif len(candidates) == 1:
        meter = next(iter(candidates))
    else:
        raise ValueError('One unambiguous Frigidaire supplies meter or explicit mapping required')
    declarations = [r for r in config.get('managed_resources', {}).get('relationships', [])
                    if r.get('kind') == 'supplies' and r.get('target') == cloud['id'] and r.get('source') == meter]
    if len(declarations)>1:
        raise ValueError('Multiple declared mapping periods require historical identity review')
    declaration=declarations[0] if declarations else {}
    def bound(key):
        value=declaration.get(key)
        return millis(datetime.fromisoformat(value.replace('Z','+00:00'))) if value else None
    declared_from,declared_until=bound('effective_from'),bound('effective_until')
    if declared_until is not None and declared_from is not None and declared_until<=declared_from:
        raise ValueError('Invalid declared meter mapping period')
    rooms = {}
    for d in devices.values():
        if d.get('type') != 'shelly_ht_gen3':
            continue
        room = str(d.get('room', '')).strip().lower()
        if room not in ('living room', 'bedroom'):
            continue
        key = 'living_room' if room == 'living room' else 'bedroom'
        if key in rooms:
            raise ValueError('Ambiguous room sensor; explicit room selection needed')
        rooms[key] = {'device_id': d['id'], 'source': 'mqtt' if d.get('mqtt_topic') else 'shelly_ht_gen3'}
    rate = config.get('electricity', {}).get('usd_per_kwh')
    if rate is not None and (not finite(rate) or isinstance(rate, bool) or rate < 0):
        raise ValueError('Invalid electricity rate')
    tz = str(config.get('timezone', 'Pacific/Saipan'))
    ZoneInfo(tz)
    return {'device_id': cloud['id'], 'meter_device_id': meter, 'room_sensors': rooms,
            'outdoor_device_id': 'outdoor-metar-pgsn', 'timezone': tz, 'rate_usd_per_kwh': rate,
            'mapping': 'explicit_config' if explicit else 'declared_supplies_relationship',
            'mapping_declared_effective_from_ms':declared_from,
            'mapping_declared_effective_until_ms':declared_until,
            'version': VERSION, 'room_pairing':pairing.METHOD}


class Extractor:
    """Indexed per-stream reads from one short read-only SQLite snapshot."""
    def __init__(self, db, start, end, row_limit):
        self.db, self.start, self.end, self.remaining = db, start, end, row_limit
        self.receipt = []
        self.rows = 0

    def metric(self, device, metric, unit, source, *, pad=0):
        streams = self.db.execute('''SELECT stream_id,valid_from_ms,valid_to_ms
            FROM measurement_streams WHERE device_id=? AND metric=? AND unit=? AND source=?
            AND (valid_from_ms IS NULL OR valid_from_ms<?)
            AND (valid_to_ms IS NULL OR valid_to_ms>?) ORDER BY stream_id''',
            (device, metric, unit, source, self.end, self.start-pad)).fetchall()
        # Versioned streams are not silently merged: physical continuity matters.
        if len(streams) > 1 or any(lo is not None or hi is not None for _, lo, hi in streams):
            raise ValueError('Ambiguous or versioned analysis stream')
        data = {}
        count = 0
        if streams:
            sid = streams[0][0]
            for t, ident, value, label in self.db.execute('''SELECT o.observed_at_ms,o.observation_id,o.value,q.label
                FROM observations o LEFT JOIN observation_quality q USING(quality_id)
                WHERE o.stream_id=? AND o.observed_at_ms>=? AND o.observed_at_ms<? 
                ORDER BY o.observed_at_ms,o.observation_id LIMIT ?''',
                (sid, self.start-pad, self.end, self.remaining+1)):
                count += 1
                if count > self.remaining:
                    raise ValueError('Analysis row budget exceeded; no partial publication')
                # Later insertion at same timestamp wins, including bad quality.
                data[t] = (float(value), ident) if label in QUALITY and finite(value) else (None, ident)
        self.rows += count
        self.remaining -= count
        self.receipt.append({'device_id': device, 'metric': metric, 'unit': unit, 'source': source,
            'stream_id': streams[0][0] if streams else None, 'rows': count,
            'unique_timestamps': len(data), 'valid_timestamps': sum(v[0] is not None for v in data.values())})
        return data

    def history(self, device, key):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='frigidaire_state_transitions'").fetchone():
            return []
        # App records canonical UTC ISO strings. Read in-window plus one
        # pre-window baseline, never backdate device_states.
        # Whole-second vs fractional strings have the same prefix but different
        # lexical ordering. Use a one-second superset then filter parsed times.
        lower, upper = stamp(self.start-OUTDOOR_MATCH-1000), stamp(self.end+1000)
        before = self.db.execute('''SELECT id,observed_at,new_value,previous_observed_at,event_kind
            FROM frigidaire_state_transitions WHERE device_id=? AND state_key=? AND observed_at<?
            ORDER BY observed_at DESC,id DESC LIMIT 1''', (device,key,lower)).fetchall()
        rows = self.db.execute('''SELECT id,observed_at,new_value,previous_observed_at,event_kind
            FROM frigidaire_state_transitions WHERE device_id=? AND state_key=? AND observed_at>=? AND observed_at<=?
            ORDER BY observed_at,id LIMIT ?''', (device,key,lower,upper,self.remaining+1)).fetchall()
        if len(rows)+len(before) > self.remaining:
            raise ValueError('Analysis row budget exceeded; no partial publication')
        self.remaining -= len(rows)+len(before)
        self.rows += len(rows)+len(before)
        out = []
        for ident, at, value, prev, kind in before+rows:
            try:
                t = millis(datetime.fromisoformat(at.replace('Z','+00:00')))
                p = millis(datetime.fromisoformat(prev.replace('Z','+00:00'))) if prev else None
            except (ValueError, TypeError, AttributeError, OverflowError):
                continue
            if t < self.end:
                out.append((t,ident,value,p,kind))
        return sorted(out)


class Timeline:
    def __init__(self, items):
        self.items = sorted(items, key=lambda r:r[0])
        self.times = [r[0] for r in self.items]

    def nearest(self, t, tolerance):
        i = bisect_left(self.times, t)
        choices = [j for j in (i-1,i) if 0 <= j < len(self.times)]
        if not choices:
            return None
        j = min(choices, key=lambda j:(abs(self.times[j]-t), self.times[j]))
        if abs(self.times[j]-t) > tolerance:
            return None
        return self.items[j][1]

    def asof(self,t):
        i = bisect_right(self.times,t)-1
        return self.items[i][1] if i >= 0 else None


def paired(extract, device, source, tmetric, rhmetric, *, target=False, outdoor=False, pad=OUTDOOR_MATCH):
    t = extract.metric(device,tmetric,'C',source,pad=pad)
    rh = extract.metric(device,rhmetric,'%', 'metar-derived' if outdoor else source,pad=pad)
    a = extract.metric(device,'absolute_humidity_g_m3','g/m3','metar-derived',pad=pad) if outdoor else None
    sp = extract.metric(device,'target_humidity_pct','%',source,pad=pad) if target else None
    times = t.keys() & rh.keys()
    if target:
        times &= sp.keys()
    if outdoor:
        times &= a.keys()
    points=[]
    matched_times=(pairing.PairIndex(t,rh,pairing.tolerance(source)).matches()
                   if source=='mqtt' and not target and not outdoor
                   else ((at,at,at) for at in sorted(times)))
    for at,ta,ha in matched_times:
        v,r = t[ta][0],rh[ha][0]
        if v is None or r is None:
            continue
        psy = psychrometrics(v,r)
        if not psy or (target and (sp[at][0] is None or not 0<sp[at][0]<=100)) or (outdoor and (a[at][0] is None or a[at][0]<0)):
            continue
        rec = {'at_ms':at,'temperature_c':v,'relative_humidity_pct':r,
               'absolute_humidity_g_m3':a[at][0] if outdoor else psy['absolute_humidity_g_m3']}
        if source=='mqtt' and not target and not outdoor:
            rec.update(temperature_at_ms=ta,humidity_at_ms=ha,
                       temperature_observation_id=t[ta][1],humidity_observation_id=rh[ha][1])
        if target:
            rec['target_humidity_pct']=sp[at][0]
        points.append((at,rec))
    return Timeline(points)


def phase(w):
    return 'compressor' if w >= 150 else 'fan_only' if w >= 10 else 'idle'


def interval(a,b,bad_between=False):
    """Counter-preserving interval split or explicit nonallocation."""
    dt=b['at_ms']-a['at_ms']
    wh=b['wh']-a['wh']
    result={'duration_ms':dt,'wh':wh if wh>=0 else None,'reason':None,
            'pieces':[],'boundary_ms':None,'boundary_wh':None,'clipped':False}
    if wh < 0:
        result['reason']='counter_reset'
    elif dt>GAP:
        result['reason']='collection_gap'
    elif bad_between:
        result['reason']='invalid_or_unpaired_meter_sample'
    elif dt<=0 or wh*HOUR/dt>MAX_COUNTER_AVG_W:
        result['reason']='counter_interval_anomaly'
    if result['reason']:
        return result
    p,q=phase(a['w']),phase(b['w'])
    if p==q:
        result['pieces']=[(a['at_ms'],b['at_ms'],p,wh)]
        return result
    avg=wh*HOUR/dt
    raw=(b['w']-avg)/(b['w']-a['w'])
    f=max(0,min(1,raw))
    mid=a['at_ms']+dt*f
    model0=a['w']*f; model1=b['w']*(1-f)
    # Clipped zero-power boundary still conserves measured energy.
    first=wh*model0/(model0+model1) if model0+model1>0 else wh*f
    result.update(boundary_ms=mid,boundary_wh=a['wh']+first,clipped=(raw<=0 or raw>=1),
        pieces=[(a['at_ms'],mid,p,first),(mid,b['at_ms'],q,wh-first)])
    return result


def matched(timeline,t,tolerance):
    if timeline is None:
        return None
    value=timeline.nearest(t,tolerance)
    return {**value,'offset_seconds':(value['at_ms']-t)/1000} if value else None


def setting_label(point):
    if point is not None and point.get('mode')=='dry' and point.get('fanSpeedSetting') in ('low','middle') and point['target_humidity_pct'] in (55,60):
        return ('Low' if point['fanSpeedSetting']=='low' else 'Medium')+' / '+str(int(point['target_humidity_pct']))+'%'
    return None


def median_or_none(values):
    values=[v for v in values if v is not None]
    return median(values) if values else None


def cost(wh,rate):
    return wh/1000*rate if rate is not None and wh is not None else None


def run_stats(runs,rate,*,stable_only=False):
    complete=[r for r in runs if r['complete']]
    full=[r for r in complete if r.get('full_cycle') is not None and (not stable_only or r['full_cycle']['same_stable_setting'])]
    return {'runs':len(runs),'complete_runs':len(complete),'partial_runs':len(runs)-len(complete),
        'median_duration_minutes':median_or_none(r['duration_minutes'] for r in complete),
        'median_energy_wh':median_or_none(r['energy_wh'] for r in complete),
        'median_cost_usd':cost(median_or_none(r['energy_wh'] for r in complete),rate),
        'median_running_power_w':median_or_none(r['median_power_w'] for r in complete),
        'complete_energy_kwh':sum(r['energy_wh'] for r in complete)/1000,
        'full_cycle_count':len(full),'median_full_cycle_minutes':median_or_none(r['full_cycle']['duration_minutes'] for r in full),
        'median_full_cycle_energy_wh':median_or_none(r['full_cycle']['energy_wh'] for r in full),
        'median_full_cycle_cost_usd':cost(median_or_none(r['full_cycle']['energy_wh'] for r in full),rate)}


def analyze(db_path, config, hours=24, *, end_ms=None, row_limit=MAX_ROWS):
    """Reconstruct a finite retrospective window; no source writes or unbounded scans."""
    if type(hours) is not int or not 1<=hours<=MAX_HOURS:
        raise ValueError('hours must be 1..672')
    if type(row_limit) is not int or not 1<=row_limit<=MAX_ROWS:
        raise ValueError('invalid row budget')
    end = millis(datetime.now(UTC)) if end_ms is None else end_ms
    if type(end) is not int or end<=hours*HOUR:
        raise ValueError('invalid end timestamp')
    start=end-hours*HOUR
    spec=policy(config); rate=spec['rate_usd_per_kwh']; tic=time.monotonic()
    path=Path(db_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        # Bound SQL even if source is unexpectedly huge or an index is damaged.
        deadline=time.monotonic()+20
        db.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
        db.execute('BEGIN')
        validate(db,'compact')
        ex=Extractor(db,start,end,row_limit)
        meter=spec['meter_device_id']; dev=spec['device_id']
        power=ex.metric(meter,'power_w','W','shelly_plug_gen4')
        counter=ex.metric(meter,'energy_wh_counter','Wh','shelly_plug_gen4')
        relay=ex.metric(meter,'switch_output','bool','shelly_plug_gen4')
        cloud=paired(ex,dev,'frigidaire_cloud','internal_temperature_c','internal_humidity_pct',target=True)
        histories={key:ex.history(dev,key) for key in STATES}
        env={k:paired(ex,v['device_id'],v['source'],'temperature_c','relative_humidity_pct') for k,v in spec['room_sensors'].items()}
        env['outdoor']=paired(ex,spec['outdoor_device_id'],'metar','temperature_c','relative_humidity_pct',outdoor=True)
        db.rollback()
    # State transitions are first successful cloud observations: use only as-of
    # the matched cloud report, not current device_states or guessed settings.
    transitions={k:Timeline((x[0],x[2]) for x in v) for k,v in histories.items()}
    changes=[]
    for k in ('mode','fanSpeedSetting'):
        # A baseline is a known-state boundary; pre-window baselines do not
        # prove older states. Transition uncertainty extends from prior poll.
        changes.extend((x[3] if x[3] is not None and x[3]<=x[0] else x[0],x[0]) for x in histories[k])
    prev=None
    for at,p in cloud.items:
        for k,tl in transitions.items():
            p[k]=tl.asof(at)
        if prev is not None and p['target_humidity_pct']!=prev['target_humidity_pct']:
            changes.append((prev['at_ms'],at))
        prev=p
    merged=[]
    for a,b in sorted((a-CLOUD_MATCH,b+CLOUD_MATCH) for a,b in changes):
        if merged and a<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else: merged.append((a,b))
    change_starts=[x[0] for x in merged]
    def near_change(a,b):
        i=bisect_right(change_starts,b)-1
        return i>=0 and merged[i][1]>=a

    samples=[]; invalid=0; bad=False; relay_inconsistent=0
    for t in sorted(power.keys()|counter.keys()|relay.keys()):
        w,wi=power.get(t,(None,None)); c,ci=counter.get(t,(None,None)); r,ri=relay.get(t,(None,None))
        if w is None or c is None or r not in (0,1) or w<0 or c<0:
            invalid+=1; bad=True; continue
        relay_inconsistent+=int(r==0 and w>=10)
        samples.append({'at_ms':t,'w':w,'wh':c,'relay':bool(r),'ids':[wi,ci,ri],'bad_before':bad})
        bad=False
    del power,counter,relay
    intervals=[]; totals={k:{'duration_ms':0.0,'wh':0.0} for k in PHASES}
    exposure=defaultdict(lambda:{'duration_ms':0.0,'wh':0.0,'compressor_ms':0.0})
    daily=defaultdict(lambda:{'duration_ms':0.0,'wh':0.0,'compressor_ms':0.0})
    zone=ZoneInfo(spec['timezone'])
    gaps=[]; unallocated_wh=0.0; counter_wh=0.0; reset_count=0
    anomalies=0; clipped=0; observed_ms=0; unavailable_ms=0; outside_declared_ms=0
    declared_from=spec['mapping_declared_effective_from_ms'];declared_until=spec['mapping_declared_effective_until_ms']
    def outside_declared(a,b):
        return (declared_from is not None and a<declared_from) or (declared_until is not None and b>declared_until)
    def day_pieces(a,b):
        while a<b:
            local=datetime.fromtimestamp(a/1000,UTC).astimezone(zone)
            midnight=datetime.combine(local.date()+timedelta(days=1),datetime.min.time(),zone)
            cut=min(b,millis(midnight))
            yield local.date().isoformat(),cut-a
            a=cut
    for a,b in zip(samples,samples[1:]):
        edge=interval(a,b,b['bad_before']); intervals.append(edge)
        if edge['wh'] is not None:
            counter_wh+=edge['wh']
        if edge['reason']:
            unavailable_ms+=edge['duration_ms']
            reset_count+=int(edge['reason']=='counter_reset')
            anomalies+=int(edge['reason']=='counter_interval_anomaly')
            unallocated_wh+=edge['wh'] or 0
            gaps.append({'start_ms':a['at_ms'],'end_ms':b['at_ms'],'reason':edge['reason'],'counter_increase_wh':edge['wh']})
            continue
        observed_ms+=edge['duration_ms']; clipped+=int(edge['clipped'])
        # Preserve pre-declaration evidence but identify its unverified attribution.
        mapped_start=max(a['at_ms'],declared_from) if declared_from is not None else a['at_ms']
        mapped_end=min(b['at_ms'],declared_until) if declared_until is not None else b['at_ms']
        outside_declared_ms+=edge['duration_ms']-max(0,mapped_end-mapped_start)
        s=matched(cloud,(a['at_ms']+b['at_ms'])/2,CLOUD_MATCH)
        label=setting_label(s) if not near_change(a['at_ms'],b['at_ms']) else None
        label=label or 'unknown_or_other'
        for x,y,p,wh in edge['pieces']:
            totals[p]['duration_ms']+=y-x; totals[p]['wh']+=wh
            bucket=exposure[label]; bucket['duration_ms']+=y-x;bucket['wh']+=wh
            if p=='compressor':bucket['compressor_ms']+=y-x
            if y>x:
                for date,span in day_pieces(x,y):
                    d=daily[date];d['duration_ms']+=span;d['wh']+=wh*span/(y-x)
                    if p=='compressor':d['compressor_ms']+=span
            elif wh:
                # Zero-duration clipped transition: retain counter increment
                # in the boundary's civil day, with clipped flag exposed.
                date=datetime.fromtimestamp(x/1000,UTC).astimezone(zone).date().isoformat()
                daily[date]['wh']+=wh
    # Runs are high-power sample groups. Never bridge an unavailable edge.
    runs=[]; i=0
    while i<len(samples):
        if phase(samples[i]['w'])!='compressor':
            i+=1;continue
        l=i;r=i
        while r+1<len(samples) and not intervals[r]['reason'] and phase(samples[r+1]['w'])=='compressor':
            r+=1
        left=l>0 and not intervals[l-1]['reason'] and phase(samples[l-1]['w'])!='compressor'
        right=r<len(intervals) and not intervals[r]['reason'] and phase(samples[r+1]['w'])!='compressor'
        a=intervals[l-1]['boundary_ms'] if left else samples[l]['at_ms']
        b=intervals[r]['boundary_ms'] if right else samples[r]['at_ms']
        ca=intervals[l-1]['boundary_wh'] if left else samples[l]['wh']
        cb=intervals[r]['boundary_wh'] if right else samples[r]['wh']
        env_start={k:matched(t,a,OUTDOOR_MATCH if k=='outdoor' else ROOM_MATCH) for k,t in env.items()}
        env_end={k:matched(t,b,OUTDOOR_MATCH if k=='outdoor' else ROOM_MATCH) for k,t in env.items()}
        env_start['internal']=matched(cloud,a,CLOUD_MATCH);env_end['internal']=matched(cloud,b,CLOUD_MATCH)
        st=setting_label(env_start['internal']); et=setting_label(env_end['internal'])
        complete=bool(left and right and b>a)
        label=st if complete and st and st==et and not near_change(a,b) else None
        run={'run_id':len(runs)+1,'start_ms':a,'end_ms':b,'start_at':stamp(a),'end_at':stamp(b),
             'duration_minutes':(b-a)/60000,'energy_wh':max(0,cb-ca),'estimated_cost_usd':cost(max(0,cb-ca),rate),
             'complete':complete,'outside_declared_meter_mapping_period':outside_declared(a,b),'left_censored':not left,'right_censored':not right,
             'start_bracket_ms':[samples[l-1]['at_ms'],samples[l]['at_ms']] if left else None,
             'end_bracket_ms':[samples[r]['at_ms'],samples[r+1]['at_ms']] if right else None,
             'median_power_w':median(s['w'] for s in samples[l:r+1]),'high_power_samples':r-l+1,
             'first_sample_ids':samples[l]['ids'],'last_sample_ids':samples[r]['ids'],
             'environment_start':env_start,'environment_end':env_end,'setting':label,
             'full_cycle':None,'_l':l,'_r':r,'_ca':ca}
        runs.append(run)
        if len(runs)>MAX_RUNS:
            raise ValueError('Analysis run budget exceeded; no partial publication')
        i=r+1
    for run,nxt in zip(runs,runs[1:]):
        if run['complete'] and not nxt['left_censored'] and all(not edge['reason'] for edge in intervals[run['_l']:nxt['_l']]):
            wh=nxt['_ca']-run['_ca']; duration=(nxt['start_ms']-run['start_ms'])/60000
            if wh+1e-8>=run['energy_wh'] and duration>=run['duration_minutes']:
                run['full_cycle']={'duration_minutes':duration,'energy_wh':wh,'cost_usd':cost(wh,rate),
                    'post_compressor_energy_wh':max(0,wh-run['energy_wh']),
                    'post_compressor_minutes':duration-run['duration_minutes'],
                    'same_stable_setting':bool(run['setting'] and run['setting']==nxt['setting'] and not near_change(run['start_ms'],nxt['start_ms']))}
    for run in runs:
        for k in ('_l','_r','_ca'):del run[k]
    grouped=defaultdict(list)
    for r in runs:
        if r['setting']:grouped[r['setting']].append(r)
    def exposure_summary(v):
        h=v['duration_ms']/HOUR
        return {'observed_hours':h,'energy_kwh':v['wh']/1000,'cost_usd':cost(v['wh'],rate),
            'compressor_duty_pct':100*v['compressor_ms']/v['duration_ms'] if h else None,
            'kwh_per_24_observed_hours':24*v['wh']/1000/h if h else None,
            'cost_per_24_observed_hours':cost(24*v['wh']/h,rate) if h else None}
    def context_summary(items):
        result={}
        for location in ('internal','living_room','bedroom','outdoor'):
            result[location]={}
            for endkey in ('start','end'):
                matched_points=[r['environment_'+endkey].get(location) for r in items]
                matched_points=[x for x in matched_points if x is not None]
                result[location][endkey]={'count':len(matched_points),**{
                    'median_'+key:median_or_none(x[key] for x in matched_points)
                    for key in ('temperature_c','relative_humidity_pct','absolute_humidity_g_m3')}}
        return result
    settings=[]
    bins=[]
    for label in ('Medium / 55%','Low / 55%','Medium / 60%','Low / 60%'):
        items=grouped[label]; exp=exposure[label]
        setting=dict(setting=label,**run_stats(items,rate,stable_only=True),**exposure_summary(exp),environment=context_summary(items))
        setting['complete_runs_per_24_observed_hours']=24*len(items)/(exp['duration_ms']/HOUR) if exp['duration_ms'] else None
        settings.append(setting)
        # RH groups relative to setpoint; keep each group's sample counts and environment.
        groups=defaultdict(list)
        for r in items:
            x=r['environment_start']['internal']; delta=x['relative_humidity_pct']-x['target_humidity_pct']
            name='at_or_below' if delta<=0 else '0_to_2' if delta<=2 else '2_to_4' if delta<=4 else '4_to_6' if delta<=6 else 'over_6'
            groups[name].append(r)
        for name in ('at_or_below','0_to_2','2_to_4','4_to_6','over_6'):
            if groups[name]:
                g=groups[name]
                bins.append(dict(setting=label,rh_above_target_band=name,**run_stats(g,rate,stable_only=True),environment=context_summary(g)))
    phases={}
    for p,v in totals.items():
        phases[p]={'observed_hours':v['duration_ms']/HOUR,'energy_kwh':v['wh']/1000,'estimated_cost_usd':cost(v['wh'],rate),
                   'median_sample_power_w':median_or_none(s['w'] for s in samples if phase(s['w'])==p)}
    first=samples[0]['at_ms'] if samples else None; last=samples[-1]['at_ms'] if samples else None
    observed_wh=sum(v['wh'] for v in totals.values())
    return {'version':VERSION,'status':'observed' if observed_ms else 'insufficient_data','authority':'read_only_observational',
        'hours':hours,'start_ms':start,'end_ms':end,'start_at':stamp(start),'end_at':stamp(end),
        'policy':spec,'generated_at_ms':millis(datetime.now(UTC)),
        'coverage':{'meter_samples':len(samples),'invalid_or_unpaired_timestamps':invalid,'relay_on_samples':sum(s['relay'] for s in samples),
            'relay_power_inconsistencies':relay_inconsistent,'first_ms':first,'last_ms':last,
            'observed_hours':observed_ms/HOUR,'outside_declared_meter_mapping_hours':outside_declared_ms/HOUR,'coverage_pct':100*observed_ms/(end-start),
            'unavailable_internal_hours':unavailable_ms/HOUR,
            'unobserved_window_edge_hours':max(0,(end-start-observed_ms-unavailable_ms)/HOUR),
            'gap_count':len(gaps),'counter_reset_count':reset_count,'counter_anomaly_count':anomalies,
            'clipped_transition_count':clipped,'gaps':gaps},
        'energy':{'recorded_nonnegative_counter_increase_kwh':counter_wh/1000,
            'estimated_total_cost_usd':cost(counter_wh,rate),'allocated_kwh':observed_wh/1000,
            'unallocated_counter_increase_kwh':unallocated_wh/1000,'phases':phases,
            'compressor_duty_pct':100*totals['compressor']['duration_ms']/observed_ms if observed_ms else None},
        'cycles':run_stats(runs,rate),'settings':settings,'rh_bins':bins,
        'unknown_or_other_setting':exposure_summary(exposure['unknown_or_other']),
        'daily':[{'date':d,**exposure_summary(v)} for d,v in sorted(daily.items())],
        'environment_at_runs':context_summary([r for r in runs if r['complete']]),
        'runs':runs,'provenance':{'stream_receipts':ex.receipt,'source_rows':ex.rows,'row_budget':row_limit,
            'elapsed_seconds':round(time.monotonic()-tic,3),'time_match':'retrospective nearest paired timestamps, as-of cloud transitions',
            'meter_gap_ms':GAP,'compressor_threshold_w':150,'fan_only_threshold_w':10,
            'counter_anomaly_threshold_w':MAX_COUNTER_AVG_W,
            'environment_match_ms':{'internal':CLOUD_MATCH,'rooms':ROOM_MATCH,'outdoor':OUTDOOR_MATCH}},
        'limitations':['Power regimes and switch times inferred from minute-resolution measurements; not direct compressor status.',
            'Exact paired metrics, good quality only; missing samples, counter decreases and large gaps not interpolated.',
            'Recorded counter increases across excluded intervals are unallocated, not assigned to individual cycles or settings.',
            'Cloud settings are retrospective observations, not commands or proof of physical transitions. Current meter mapping does not prove historical identity; data outside its declared period are explicitly flagged.',
            'Nearest environmental measurements may be after run boundary. Outdoor station is a proxy. No causal efficiency or water-removal claim.',
            'Current configured tariff applied retrospectively; not actual billed cost. Other appliances and AC excluded.']}
