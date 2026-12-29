"""E4.2b — retrospective, bounded three-appliance evidence.

Read-only compact observations and separate schedule snapshots. Fan electrical
power is not air flow; nominal phases are not evidence of dispatch. No control.
"""
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
import math
import sqlite3
import time

from .frigidaire_analysis import (
    Extractor, Timeline, paired, matched, setting_label, policy as frig_policy,
    interval, stamp, millis, cost, finite, median_or_none,
    HOUR, MAX_HOURS, GAP, ROOM_MATCH, CLOUD_MATCH, OUTDOOR_MATCH, MAX_RUNS
)
from .production_repository import validate
from .environmental_analytics import psychrometrics
from .response_characterization import characterize

VERSION='joint-analysis-v2'
MAX_ROWS=650000
MAX_HISTORY=10000
FAN_ON_W=2.0
FAN_ROLES={'living_room':'vornado-lv','bedroom':'vornado-br'}
ROLES=('living_room','bedroom','frigidaire')
UNKNOWN='unknown_or_other'
OUTDOOR_FRESH=90*60000
MIN_RUN_COVERAGE=.95


def policy(config):
    frig=frig_policy(config)
    opts=config.get('joint_analysis',{})
    devices={x['id']:x for x in config.get('devices',[])}
    rel=config.get('managed_resources',{}).get('relationships',[])
    explicit=opts.get('fan_meter_ids',{})
    fans={}
    for role,target in FAN_ROLES.items():
        entries=[r for r in rel if r.get('kind')=='supplies' and r.get('target')==target
                 and devices.get(r.get('source'),{}).get('type')=='shelly_plug_gen4']
        chosen=explicit.get(role)
        if len(entries)>1 or (chosen and entries and chosen!=entries[0]['source']):
            raise ValueError('Ambiguous fan meter mapping')
        meter=chosen or (entries[0]['source'] if entries else None)
        if not meter or devices.get(meter,{}).get('type')!='shelly_plug_gen4':
            raise ValueError('Two distinct configured fan meter mappings required')
        entry=entries[0] if entries else {}
        def bound(key):
            value=entry.get(key)
            return millis(datetime.fromisoformat(value.replace('Z','+00:00'))) if value else None
        a,b=bound('effective_from'),bound('effective_until')
        if a is not None and b is not None and b<=a:raise ValueError('Invalid mapping interval')
        fans[role]={'device_id':meter,'resource_id':target,
                    'mapping':'explicit_config' if chosen else 'declared_supplies_relationship',
                    'effective_from_ms':a,'effective_until_ms':b}
    if len({frig['meter_device_id'],*(f['device_id'] for f in fans.values())})!=3:
        raise ValueError('Three distinct meters required')
    if set(explicit)-set(FAN_ROLES):raise ValueError('Unknown fan mapping role')
    base=opts.get('baseline',{})
    baseline={}
    for key,default,lo,hi in [('temperature_c',(27.5,28.0),-40,60),
                               ('relative_humidity_pct',(60.0,62.0),1,100)]:
        value=base.get(key,default)
        if not isinstance(value,(tuple,list)) or len(value)!=2 or any(not finite(v) or isinstance(v,bool) for v in value) or not lo<=value[0]<=value[1]<=hi:
            raise ValueError('Invalid environmental baseline')
        baseline[key]=list(map(float,value))
    return {'version':VERSION,'fans':fans,'frigidaire':frig,
            'baseline':baseline,'baseline_origin':'configured' if base else 'proposed_reference',
            'timezone':frig['timezone'],'rate_usd_per_kwh':frig['rate_usd_per_kwh']}


@dataclass(slots=True)
class Segment:
    a:float
    b:float
    state:str
    wh:float
    relay:bool|None=None
    setting:str=UNKNOWN
    run:int|None=None
    bracket:tuple|None=None
    cloud_state:str='unknown'

    @property
    def dt(self):return self.b-self.a

    def energy(self,a,b):
        return self.wh*(b-a)/self.dt


def outside(a,b,start,end):
    left=max(a,start) if start is not None else a
    right=min(b,end) if end is not None else b
    return (b-a)-max(0,right-left)


def meter_samples(ex,device,*,frig=False):
    raw={k:ex.metric(device,metric,unit,'shelly_plug_gen4') for k,metric,unit in
         [('w','power_w','W'),('wh','energy_wh_counter','Wh'),('relay','switch_output','bool')]}
    samples=[]; invalid=0; inconsistent=0; bad=False
    # Fan run timing is independent of counter continuity; count counter
    # evidence independently. A missing counter does not erase good power.
    times=raw['w'].keys()|raw['relay'].keys()
    if frig:times|=raw['wh'].keys()
    for t in sorted(times):
        w,wi=raw['w'].get(t,(None,None)); c,ci=raw['wh'].get(t,(None,None)); r,ri=raw['relay'].get(t,(None,None))
        contradiction=w is not None and r==0 and w>=(10 if frig else FAN_ON_W)
        inconsistent+=int(contradiction)
        if w is None or w<0 or r not in (0,1) or contradiction or (frig and (c is None or c<0)):
            invalid+=1;bad=True;continue
        samples.append({'at_ms':t,'w':w,'wh':c,'relay':bool(r),'ids':[wi,ci,ri],'bad_before':bad})
        bad=False
    counters=[(t,v[0]) for t,v in sorted(raw['wh'].items()) if v[0] is not None and v[0]>=0]
    deltas=[((b-a),y-x) for (a,x),(b,y) in zip(counters,counters[1:])]
    counter={'valid_samples':len(counters),'positive_increase_kwh':sum(max(0,d) for _,d in deltas)/1000,
             'negative_changes':sum(d<0 for _,d in deltas),
             'negative_change_wh':sum(d for _,d in deltas if d<0),
             'net_counter_change_kwh':sum(d for _,d in deltas)/1000 if deltas else None,
             'positive_increase_across_gaps_kwh':sum(d for dt,d in deltas if dt>GAP and d>0)/1000}
    return samples,{'valid_samples':len(samples),'invalid_or_unpaired_timestamps':invalid,
                    'relay_power_inconsistencies':inconsistent,'counter':counter}


def fan_state(s):
    return 'on' if s['relay'] and s['w']>=FAN_ON_W else 'powered_idle' if s['relay'] else 'off'


def fan_segments(samples):
    result=[]; gaps=[]
    for x,y in zip(samples,samples[1:]):
        a,b=x['at_ms'],y['at_ms']
        if b-a>GAP or y['bad_before']:
            gaps.append({'start_ms':a,'end_ms':b,'reason':'collection_gap' if b-a>GAP else 'invalid_or_unpaired_sample'})
            continue
        p,q=fan_state(x),fan_state(y)
        if p==q:
            result.append(Segment(a,b,p,(x['w']+y['w'])/2*(b-a)/HOUR,x['relay'],bracket=(a,b)))
        else:
            # Midpoint transition estimate; integrate measured endpoint watts
            # on each half, independent of drifting/resetting energy counters.
            m=(a+b)/2
            result.extend([Segment(a,m,p,x['w']*(m-a)/HOUR,x['relay'],bracket=(a,b)),
                           Segment(m,b,q,y['w']*(b-m)/HOUR,y['relay'],bracket=(a,b))])
    return result,gaps


def cloud_settings(ex,dev):
    cloud=paired(ex,dev,'frigidaire_cloud','internal_temperature_c','internal_humidity_pct',target=True)
    changes=[];availability_changes=[]
    for key in ('mode','fanSpeedSetting','applianceState'):
        hist=ex.history(dev,key)
        tl=Timeline((x[0],x[2]) for x in hist)
        for t,p in cloud.items:p[key]=tl.asof(t)
        target=availability_changes if key=='applianceState' else changes
        target.extend((x[3] if x[3] is not None and x[3]<=x[0] else x[0],x[0]) for x in hist)
    prev=None
    for t,p in cloud.items:
        if prev is not None and p['target_humidity_pct']!=prev['target_humidity_pct']:
            changes.append((prev['at_ms'],t))
        prev=p
    def uncertain_intervals(events):
        merged=[]
        for a,b in sorted((a-CLOUD_MATCH,b+CLOUD_MATCH) for a,b in events):
            if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
            else:merged.append((a,b))
        starts=[a for a,b in merged]
        def uncertain(a,b):
            j=bisect_right(starts,b)-1
            return j>=0 and merged[j][1]>=a
        return uncertain
    changed=uncertain_intervals(changes);availability_changed=uncertain_intervals(availability_changes)
    def label(a,b):
        if changed(a,b):return UNKNOWN
        return setting_label(matched(cloud,(a+b)/2,CLOUD_MATCH)) or UNKNOWN
    def appliance_state(a,b):
        if availability_changed(a,b):return 'unknown'
        p=matched(cloud,(a+b)/2,CLOUD_MATCH)
        state=p.get('applianceState') if p else None
        return 'reported_running' if state in ('running','on') else 'reported_off' if state=='off' else 'unknown'
    return cloud,label,appliance_state


def frig_segments(samples,label,appliance_state):
    result=[];gaps=[];unallocated=0
    for x,y in zip(samples,samples[1:]):
        a,b=x['at_ms'],y['at_ms']
        e=interval(x,y,y['bad_before'])
        if e['reason']:
            unallocated+=e['wh'] or 0
            gaps.append({'start_ms':a,'end_ms':b,'reason':e['reason'],'counter_increase_wh':e['wh']})
            continue
        setting=label(a,b);cloud_state=appliance_state(a,b)
        for s,t,state,wh in e['pieces']:
            if t>s:result.append(Segment(s,t,state,wh,relay=x['relay'] if x['relay']==y['relay'] else None,setting=setting,bracket=(a,b),cloud_state=cloud_state))
    return result,gaps,unallocated


def coverage(segs,meta,gaps,start,end,bounds):
    span=sum(s.dt for s in segs)
    return {**meta,'observed_hours':span/HOUR,'coverage_pct':100*span/(end-start),
            'unobserved_hours':(end-start-span)/HOUR,'gap_count':len(gaps),
            'outside_declared_meter_mapping_hours':sum(outside(s.a,s.b,*bounds) for s in segs)/HOUR}


def summarize_meter(segs,rate,active):
    states={}
    for state in {s.state for s in segs}:
        dt=sum(s.dt for s in segs if s.state==state)
        wh=sum(s.wh for s in segs if s.state==state)
        states[state]={'observed_hours':dt/HOUR,'energy_kwh':wh/1000,'cost_usd':cost(wh,rate),
                       'mean_power_w':wh*HOUR/dt if dt else None}
    dt=sum(s.dt for s in segs);wh=sum(s.wh for s in segs)
    on=sum(s.dt for s in segs if s.state==active)
    return {'states':states,'energy_kwh':wh/1000,'cost_usd':cost(wh,rate),
            'active_hours':on/HOUR,'duty_pct':100*on/dt if dt else None,
            'kwh_per_24_observed_hours':24*wh/1000/(dt/HOUR) if dt else None,
            'cost_per_24_observed_hours':cost(24*wh/(dt/HOUR),rate) if dt else None}


def environmental_change(begin,finish):
    """Only two distinct chronological paired readings support a change."""
    result={}
    for k in ('living_room','bedroom','outdoor','internal'):
        p,q=begin.get(k),finish.get(k)
        if p and q and q['at_ms']>p['at_ms']:
            result[k]={'temperature_delta_c':q['temperature_c']-p['temperature_c'],
                       'absolute_humidity_delta_g_m3':q['absolute_humidity_g_m3']-p['absolute_humidity_g_m3'],
                       'observed_elapsed_minutes':(q['at_ms']-p['at_ms'])/60000}
    return result


def response_summary(items):
    summary={}
    for k in ('living_room','bedroom','outdoor','internal'):
        records=[x[k] for x in items if k in x]
        summary[k]={'pairs':len(records),
                    'median_temperature_delta_c':median_or_none(r['temperature_delta_c'] for r in records),
                    'median_absolute_humidity_delta_g_m3':median_or_none(r['absolute_humidity_delta_g_m3'] for r in records)}
    return summary

def episodes(segs,role,active,env,rate,bounds):
    """Positive-duration inferred active runs; unknown boundaries remain partial."""
    runs=[];i=0
    while i<len(segs):
        if segs[i].state!=active:i+=1;continue
        l=i;r=i
        while r+1<len(segs) and segs[r+1].state==active and segs[r+1].a==segs[r].b:r+=1
        a,b=segs[l].a,segs[r].b
        left=l>0 and segs[l-1].b==a and segs[l-1].state!=active
        right=r+1<len(segs) and segs[r+1].a==b and segs[r+1].state!=active
        wh=sum(s.wh for s in segs[l:r+1])
        labels={s.setting for s in segs[l:r+1]}
        label=next(iter(labels)) if len(labels)==1 and UNKNOWN not in labels else None
        cloud_states={s.cloud_state for s in segs[l:r+1]}
        cloud_state=next(iter(cloud_states)) if len(cloud_states)==1 else 'mixed_or_unknown'
        idx=len(runs)
        for j in range(l,r+1):segs[j].run=idx
        context=lambda t:{k:matched(v,t,OUTDOOR_MATCH if k=='outdoor' else CLOUD_MATCH if k=='internal' else ROOM_MATCH) for k,v in env.items()}
        begin,finish=context(a),context(b)
        if role=='frigidaire' and (setting_label(begin.get('internal'))!=label or setting_label(finish.get('internal'))!=label):
            label=None
        runs.append({'kind':'compressor' if role=='frigidaire' else 'fan','role':role,'run_id':idx+1,
                     'start_ms':a,'end_ms':b,'start_at':stamp(a),'end_at':stamp(b),
                     'duration_minutes':(b-a)/60000,'energy_wh':wh,'estimated_cost_usd':cost(wh,rate),
                     'mean_power_w':wh*HOUR/(b-a),'complete':left and right,
                     'left_censored':not left,'right_censored':not right,'setting':label,'frigidaire_cloud_state':cloud_state if role=='frigidaire' else None,
                     'start_bracket_ms':segs[l].bracket if left else None,'end_bracket_ms':segs[r].bracket if right else None,
                     'outside_declared_meter_mapping_period':outside(a,b,*bounds)>0,
                     'environment_start':begin,'environment_end':finish,'environment_change':environmental_change(begin,finish)})
        if len(runs)>MAX_RUNS:raise ValueError('Run budget exceeded')
        i=r+1
    return runs


def run_summary(runs):
    good=[r for r in runs if r['complete']]
    return {'runs':len(runs),'complete_runs':len(good),'partial_runs':len(runs)-len(good),
            'median_duration_minutes':median_or_none(r['duration_minutes'] for r in good),
            'median_energy_wh':median_or_none(r['energy_wh'] for r in good),
            'median_mean_power_w':median_or_none(r['mean_power_w'] for r in good)}


def overlap(series):
    """Yield only simultaneous positive-duration intersections, no imputation."""
    indexes=[0]*len(series)
    if not series or any(not x for x in series):return
    while all(i<len(ss) for i,ss in zip(indexes,series)):
        segs=[ss[i] for i,ss in zip(indexes,series)]
        a=max(s.a for s in segs);b=min(s.b for s in segs)
        if a<b:yield a,b,segs
        for i,s in enumerate(segs):
            if s.b==b:indexes[i]+=1


def schedule_path(db_path,device):
    # Historical DM2 naming, never instantiate Schedule (constructor writes).
    if device=='shelly-vornado-lv':return Path(str(Path(db_path).resolve())+'.schedule.sqlite3')
    if device=='shelly-vornado-br':return Path(str(Path(db_path).resolve())+'.'+device+'.schedule.sqlite3')
    return None


def read_schedule(db_path,device,end):
    p=schedule_path(db_path,device)
    if p is None or not p.is_file():return [],[],{'status':'unavailable','reason':'No supported schedule history'}
    try:
        with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            deadline=time.monotonic()+3
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
            rows=db.execute('SELECT revision,effective_at,anchor,phase_base,on_seconds,off_seconds FROM schedule_configs WHERE effective_at IS NULL OR effective_at<? ORDER BY revision LIMIT ?',(end/1000,MAX_HISTORY+1)).fetchall()
            events=db.execute('SELECT at,event,outcome FROM override_history WHERE at<? ORDER BY at,rowid LIMIT ?',(end/1000,MAX_HISTORY+1)).fetchall()
            recovery=db.execute('SELECT at,event FROM recovery_events WHERE at<? ORDER BY at,rowid LIMIT ?',(end/1000,MAX_HISTORY+1)).fetchall()
            db.rollback()
        if len(rows)+len(events)+len(recovery)>MAX_HISTORY:return [],[],{'status':'unavailable','reason':'Schedule history budget exceeded'}
        configs=[]
        for rev,effective,anchor,base,on,off in rows:
            if anchor is None:continue
            if not all(finite(v) for v in (anchor,base,on,off)) or on<300 or off<300 or int(base)!=base:
                return [],[],{'status':'unavailable','reason':'Invalid schedule configuration'}
            t=effective if effective is not None else anchor
            if finite(t):configs.append((t*1000,rev,anchor*1000,int(base),on*1000,off*1000))
        configs.sort()
        # Known requests are excluded until a verified return to the nominal
        # schedule. This is not a complete historical authority record.
        markers=[]
        for at,event,outcome in events:
            if (event in ('override','suspend','resume') and outcome=='requested') or event=='expired':
                markers.append((at*1000,True))
            elif event=='resume' and outcome=='verified':markers.append((at*1000,False))
        for at,event in recovery:
            if event=='manual recovery requested':markers.append((at*1000,True))
            elif event.startswith('phase ') and event.endswith(' observed compliant'):markers.append((at*1000,False))
        markers.sort(key=lambda r:r[0])
        return configs,markers,{'status':'observed' if configs else 'unavailable','revision_count':len(configs),
                               'event_count':len(events)+len(recovery),'separate_snapshot':True,
                               'limitations':'Nominal configured phases; known request/recovery periods excluded. No complete historical authority or dispatch guarantee.'}
    except (sqlite3.Error,OSError,ValueError,TypeError):
        return [],[],{'status':'unavailable','reason':'Schedule history inaccessible or incomplete'}


def schedule_segments(configs,markers,start,end):
    """Exact configured phase changes; use revision effective time, not new anchor."""
    if not configs:return [],0.
    ts=[x[0] for x in configs];ms=[x[0] for x in markers]
    a=max(start,ts[0]);result=[];excluded=0.
    while a<end:
        i=bisect_right(ts,a)-1;j=bisect_right(ms,a)-1
        _,rev,anchor,base,on,off=configs[i]
        cyc,rem=divmod(a-anchor,on+off)
        state=(base+2*int(cyc)+int(rem>=on))%2==0
        boundary=anchor+cyc*(on+off)+(on if rem<on else on+off)
        b=min(end,boundary,ts[i+1] if i+1<len(ts) else end,ms[j+1] if j+1<len(ms) else end)
        if b<=a:raise ValueError('Invalid schedule time boundary')
        if j>=0 and markers[j][1]:excluded+=b-a
        else:result.append(Segment(a,b,'on' if state else 'off',0,relay=state,setting=str(rev)))
        a=b
        if len(result)>MAX_HISTORY:raise ValueError('Schedule interval budget exceeded')
    return result,excluded


def schedule_comparison(measured,configs,markers,meta,start,end):
    nominal_all,_=schedule_segments(configs,[],start,end)
    planned,excluded=schedule_segments(configs,markers,start,end)
    comparable=truth=nominal=actual=operating=expected_on_actual_off=expected_off_actual_on=0.
    for a,b,(m,p) in overlap([measured,planned]):
        dt=b-a;comparable+=dt
        nominal+=dt if p.relay else 0
        actual+=dt if m.relay else 0
        operating+=dt if m.state=='on' else 0
        truth+=dt if m.relay==p.relay else 0
        expected_on_actual_off+=dt if p.relay and not m.relay else 0
        expected_off_actual_on+=dt if not p.relay and m.relay else 0
    return {**meta,'nominal_configured_hours':sum(s.dt for s in nominal_all)/HOUR,
            'nominal_configured_on_hours':sum(s.dt for s in nominal_all if s.relay)/HOUR,
            'latest_configuration':{'revision':configs[-1][1],'on_minutes':configs[-1][4]/60000,'off_minutes':configs[-1][5]/60000} if configs else None,
            'nominal_known_hours':sum(s.dt for s in planned)/HOUR,
            'nominal_planned_on_hours':sum(s.dt for s in planned if s.relay)/HOUR,
            'known_override_or_recovery_excluded_hours':excluded/HOUR,
            'comparable_hours':comparable/HOUR,'nominal_on_hours_on_comparable_intervals':nominal/HOUR,
            'measured_relay_on_hours_on_comparable_intervals':actual/HOUR,
            'measured_fan_running_hours_on_comparable_intervals':operating/HOUR,
            'relay_match_pct':100*truth/comparable if comparable else None,
            'nominal_on_measured_off_hours':expected_on_actual_off/HOUR,
            'nominal_off_measured_on_hours':expected_off_actual_on/HOUR}


def environment_spans(timelines,start,end):
    """Previous actual paired sample, bounded expiry. No future interpolation."""
    names=('living_room','bedroom','outdoor')
    points={k:timelines.get(k,Timeline([])) for k in names}
    a=start
    while a<end:
        b=end;values={}
        for k,tl in points.items():
            i=bisect_right(tl.times,a)-1
            if i+1<len(tl.times):b=min(b,tl.times[i+1])
            if i>=0:
                t,p=tl.items[i]
                expiry=t+(OUTDOOR_FRESH if k=='outdoor' else ROOM_MATCH)
                if a<expiry:
                    values[k]=p;b=min(b,expiry)
        if b<=a:raise ValueError('Invalid environmental boundary')
        yield a,b,values
        a=b


def baseline_point(p,baseline):
    t=p['temperature_c'];ah=p['absolute_humidity_g_m3']
    tl,th=baseline['temperature_c'];rl,rh=baseline['relative_humidity_pct']
    al=psychrometrics(t,rl)['absolute_humidity_g_m3']
    hi=psychrometrics(t,rh)['absolute_humidity_g_m3']
    td=max(0,tl-t,t-th);ad=max(0,al-ah,ah-hi)
    return td,ad


class Bucket:
    __slots__=('dt','wh','on','env','both_dt','both_in','provisional')
    def __init__(self):
        self.dt=0.;self.wh=[0.,0.,0.];self.on=[0.,0.,0.]
        self.env=defaultdict(lambda:[0.]*9);self.both_dt=0.;self.both_in=0.;self.provisional=0.

    def add(self,dt,wh,segs,values,base,provisional):
        self.dt+=dt;self.provisional+=provisional
        for i,s in enumerate(segs):
            self.wh[i]+=wh[i];self.on[i]+=dt if s.state==('compressor' if i==2 else 'on') else 0
        within={}
        for k,p in values.items():
            x=self.env[k]
            x[0]+=dt;x[1]+=p['temperature_c']*dt;x[2]+=p['relative_humidity_pct']*dt;x[3]+=p['absolute_humidity_g_m3']*dt
            if k!='outdoor':
                td,ad=base[k]
                within[k]=td==0 and ad==0
                x[4]+=dt if within[k] else 0
                x[5]+=td*dt;x[6]+=ad*dt;x[7]+=dt if td==0 else 0;x[8]+=dt if ad==0 else 0
        if len(within)==2:
            self.both_dt+=dt;self.both_in+=dt if all(within.values()) else 0

    def result(self,rate):
        env={}
        for k in ('living_room','bedroom','outdoor'):
            d,t,rh,ah,inside,td,ad,t_inside,ah_inside=self.env[k]
            env[k]={'observed_hours':d/HOUR,'coverage_pct':100*d/self.dt if self.dt else None,
                    'mean_temperature_c':t/d if d else None,'mean_relative_humidity_pct':rh/d if d else None,
                    'mean_absolute_humidity_g_m3':ah/d if d else None}
            if k!='outdoor':env[k].update(in_baseline_pct=100*inside/d if d else None,
                temperature_in_band_pct=100*t_inside/d if d else None,absolute_humidity_in_band_pct=100*ah_inside/d if d else None,
                temperature_deviation_degree_hours=td/HOUR if d else None,
                absolute_humidity_deviation_g_m3_hours=ad/HOUR if d else None)
        wh=sum(self.wh)
        return {'observed_hours':self.dt/HOUR,'outside_declared_mapping_hours':self.provisional/HOUR,'energy_kwh_by_device':{k:v/1000 for k,v in zip(ROLES,self.wh)},
                'energy_kwh':wh/1000,'cost_usd':cost(wh,rate),
                'kwh_per_24_observed_hours':24*wh/1000/(self.dt/HOUR) if self.dt else None,
                'cost_per_24_observed_hours':cost(24*wh/(self.dt/HOUR),rate) if self.dt else None,
                'fan_energy_share_pct':100*sum(self.wh[:2])/wh if wh else None,
                'active_pct_by_device':{k:100*v/self.dt if self.dt else None for k,v in zip(ROLES,self.on)},
                'environment':env,'both_rooms_observed_hours':self.both_dt/HOUR,
                'both_rooms_in_baseline_pct':100*self.both_in/self.both_dt if self.both_dt else None}


def fan_pattern(a,b):
    return 'both_on' if a=='on' and b=='on' else 'living_room_only' if a=='on' and b=='off' else 'bedroom_only' if a=='off' and b=='on' else 'both_off' if a==b=='off' else 'powered_idle_or_mixed'


def full_cycles(series,runs,bounds,rate):
    """Complete start-to-next-start Frigidaire cycles with common-meter cost."""
    candidates=[]
    for i,(r,nxt) in enumerate(zip(runs,runs[1:])):
        if r['complete'] and not nxt['left_censored'] and nxt['start_ms']>r['start_ms']:
            candidates.append(Segment(r['start_ms'],nxt['start_ms'],'cycle',0,run=i))
    # Require uninterrupted qualified Frigidaire evidence across cycle.
    fr_covered=defaultdict(float);settings=defaultdict(set)
    for a,b,(c,f) in overlap([candidates,series[2]]):
        fr_covered[c.run]+=b-a;settings[c.run].add(f.setting)
    known=[c for c in candidates if abs(fr_covered[c.run]-c.dt)<.01]
    accum={c.run:[0.,0.,0.,0.,0.,0.,0.] for c in known}
    for a,b,(c,lv,br,fr) in overlap([known,*series]):
        x=accum[c.run];dt=b-a;x[0]+=dt
        x[1]+=dt if lv.state=='on' else 0;x[2]+=dt if br.state=='on' else 0
        for j,s in enumerate((lv,br,fr)):x[3+j]+=s.energy(a,b)
        x[6]+=outside(a,b,*bounds)
    groups=defaultdict(list)
    for c in known:
        r=runs[c.run];nxt=runs[c.run+1]
        dt,lv,br,lwh,bwh,fwh,provisional=accum[c.run]
        pc=dt/c.dt
        label=r['setting']
        stable=bool(label and nxt['setting']==label and settings[c.run]=={label})
        klass=lambda x:'mostly_on' if x>=.8 else 'mostly_off' if x<=.2 else 'mixed'
        pattern=f'{klass(lv/dt)} / {klass(br/dt)}' if dt else None
        eligible=stable and pc>=MIN_RUN_COVERAGE
        r['full_cycle_joint']={'duration_minutes':c.dt/60000,'observed_minutes':dt/60000,
             'coverage_pct':100*pc,'fan_pattern':pattern,'same_stable_setting':stable,
             'living_room_running_pct':100*lv/dt if dt else None,'bedroom_running_pct':100*br/dt if dt else None,
             'energy_wh_by_device':{'living_room':lwh,'bedroom':bwh,'frigidaire':fwh},
             'energy_wh':lwh+bwh+fwh,'estimated_cost_usd':cost(lwh+bwh+fwh,rate),
             'outside_declared_mapping_hours':provisional/HOUR,'eligible_for_comparison':eligible,
             'environment_change':environmental_change(r['environment_start'],nxt['environment_start'])}
        if eligible:groups[(label,pattern)].append(r['full_cycle_joint'])
    return [{'setting':k[0],'fan_pattern':k[1],'cycles':len(g),
             'median_cycle_minutes':median(r['duration_minutes'] for r in g),
             'median_joint_energy_wh_on_overlap':median(r['energy_wh'] for r in g),
             'median_joint_cost_usd_on_overlap':cost(median(r['energy_wh'] for r in g),rate),
             'median_joint_coverage_pct':median(r['coverage_pct'] for r in g),
             'environment_change':response_summary([r['environment_change'] for r in g])}
            for k,g in sorted(groups.items())]

def combine(series,env,start,end,zone,baseline,rate,compressor_runs,mapping_bounds):
    total=Bucket();by_state=defaultdict(Bucket);by_pattern=defaultdict(Bucket)
    by_setting=defaultdict(Bucket);by_setting_pattern=defaultdict(Bucket);by_day=defaultdict(Bucket);by_time=defaultdict(Bucket)
    by_appliance_state=defaultdict(Bucket);by_setting_state=defaultdict(Bucket)
    # Join actual common meter time to an as-of environmental timeline. Split
    # at local 6h/day boundaries and sensor expiry; no invented data.
    spans=iter(environment_spans(env,start,end));current=next(spans,None)
    previous_span=None;span_base={}
    per_run=[[0.,0.,0.,0.,0.,0.,0.] for _ in compressor_runs] # observed ms, LV ms, BR ms, LV Wh, BR Wh, Fr Wh, provisional ms
    for a,b,segs in overlap(series):
        lv,br,fr=segs
        if fr.state=='compressor' and fr.run is not None:
            x=per_run[fr.run];dt=b-a;x[0]+=dt
            x[1]+=dt if lv.state=='on' else 0;x[2]+=dt if br.state=='on' else 0
            x[3]+=lv.energy(a,b);x[4]+=br.energy(a,b);x[5]+=fr.energy(a,b);x[6]+=outside(a,b,*mapping_bounds)
        p=fan_pattern(lv.state,br.state);state=(lv.state,br.state,fr.state)
        while a<b:
            while current and current[1]<=a:current=next(spans,None)
            if current is None:raise ValueError('Environmental timeline exhausted')
            _,limit,values=current
            local=datetime.fromtimestamp(a/1000,timezone.utc).astimezone(zone)
            hour=(local.hour//6)*6
            next_block=local.replace(hour=hour,minute=0,second=0,microsecond=0)+timedelta(hours=6)
            cut=min(b,limit,millis(next_block))
            if cut<=a:raise ValueError('Invalid local-time boundary')
            dt=cut-a;wh=[s.energy(a,cut) for s in segs]
            if current is not previous_span:
                span_base={k:baseline_point(v,baseline) for k,v in values.items() if k!='outdoor'}
                previous_span=current
            provisional=outside(a,cut,*mapping_bounds)
            for bucket in (total,by_state[state],by_pattern[p],by_setting[fr.setting],
                           by_setting_pattern[(fr.setting,p)],by_day[local.date().isoformat()],by_time[(fr.setting,f'{hour:02d}-{hour+6:02d}')],
                           by_appliance_state[fr.cloud_state],by_setting_state[(fr.setting,fr.cloud_state)]):
                bucket.add(dt,wh,segs,values,span_base,provisional)
            a=cut
    # Per-compressor-run energy for all three meters uses exactly the same
    # observed intersections, never an entire compressor run vs partial fans.
    run_groups=defaultdict(list)
    for i,(r,x) in enumerate(zip(compressor_runs,per_run)):
        dt,lv_on,br_on,lv_wh,br_wh,fr_wh,provisional=x
        pc=dt/(r['end_ms']-r['start_ms'])
        l=lv_on/dt if dt else None;k=br_on/dt if dt else None
        klass=lambda f:'mostly_on' if f>=.8 else 'mostly_off' if f<=.2 else 'mixed'
        pattern=f'{klass(l)} / {klass(k)}' if dt else None
        eligible=r['complete'] and pc>=MIN_RUN_COVERAGE and r['setting'] is not None
        r['joint']={'coverage_pct':100*pc,'observed_minutes':dt/60000,'living_room_running_pct':100*l if l is not None else None,
                    'bedroom_running_pct':100*k if k is not None else None,'fan_pattern':pattern,
                    'energy_wh_by_device':{'living_room':lv_wh,'bedroom':br_wh,'frigidaire':fr_wh},
                    'energy_wh':lv_wh+br_wh+fr_wh,'outside_declared_mapping_hours':provisional/HOUR,'eligible_for_comparison':eligible}
        if eligible:run_groups[(r['setting'],pattern)].append(r)
    cycles=full_cycles(series,compressor_runs,mapping_bounds,rate)
    all_cycles=[r['full_cycle_joint'] for r in compressor_runs if 'full_cycle_joint' in r]
    cycle_stats={'full_cycles':len(all_cycles),'qualified_comparison_cycles':sum(r['eligible_for_comparison'] for r in all_cycles),
                 'median_duration_minutes':median_or_none(r['duration_minutes'] for r in all_cycles),
                 'median_joint_energy_wh_for_95pct_coverage_cycles':median_or_none(r['energy_wh'] for r in all_cycles if r['coverage_pct']>=95)}
    def records(mapping,keys):
        return [{**dict(zip(keys,k if isinstance(k,tuple) else (k,))),**v.result(rate)} for k,v in sorted(mapping.items())]
    comparison=[]
    for (setting,pattern),runs in sorted(run_groups.items()):
        comparison.append({'setting':setting,'fan_pattern':pattern,'complete_runs':len(runs),
             'median_duration_minutes':median(r['duration_minutes'] for r in runs),
             'median_compressor_energy_wh':median(r['energy_wh'] for r in runs),
             'median_joint_energy_wh_on_overlap':median(r['joint']['energy_wh'] for r in runs),
             'median_joint_coverage_pct':median(r['joint']['coverage_pct'] for r in runs),
             'environment_change':response_summary([r['environment_change'] for r in runs])})
    return {'total':total.result(rate),'by_operating_state':records(by_state,['living_room_state','bedroom_state','frigidaire_state']),
            'by_fan_pattern':records(by_pattern,['fan_pattern']),'by_setting':records(by_setting,['setting']),
            'by_setting_and_fans':records(by_setting_pattern,['setting','fan_pattern']),
            'by_frigidaire_cloud_state':records(by_appliance_state,['cloud_appliance_state']),
            'by_setting_and_cloud_state':records(by_setting_state,['setting','cloud_appliance_state']),
            'daily':records(by_day,['date']),'by_local_time_block':records(by_time,['setting','local_time_block']),
            'compressor_run_comparison':comparison,'full_cycle_summary':cycle_stats,'full_cycle_comparison':cycles}


def analyze(db_path,config,hours=24,*,end_ms=None,row_limit=MAX_ROWS):
    if type(hours) is not int or not 1<=hours<=MAX_HOURS:raise ValueError('hours must be 1..672')
    if type(row_limit) is not int or not 1<=row_limit<=MAX_ROWS:raise ValueError('invalid row budget')
    end=millis(datetime.now(timezone.utc)) if end_ms is None else end_ms
    if type(end) is not int or end<=hours*HOUR:raise ValueError('invalid end timestamp')
    start=end-hours*HOUR;spec=policy(config);rate=spec['rate_usd_per_kwh'];tic=time.monotonic()
    path=Path(db_path).resolve(strict=True);frig=spec['frigidaire']
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON');deadline=time.monotonic()+20
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        db.execute('BEGIN');validate(db,'compact')
        ex=Extractor(db,start,end,row_limit)
        data={k:meter_samples(ex,v['device_id']) for k,v in spec['fans'].items()}
        data['frigidaire']=meter_samples(ex,frig['meter_device_id'],frig=True)
        cloud,label,appliance_state=cloud_settings(ex,frig['device_id'])
        env={k:paired(ex,v['device_id'],v['source'],'temperature_c','relative_humidity_pct') for k,v in frig['room_sensors'].items()}
        env['outdoor']=paired(ex,frig['outdoor_device_id'],'metar','temperature_c','relative_humidity_pct',outdoor=True,pad=OUTDOOR_FRESH)
        db.rollback()
    series=[];runs=[];all_gaps=[];meters={};by_role={};mapping_periods=[]
    for role in ROLES:
        points,meta=data.pop(role)
        if role=='frigidaire':
            segs,gaps,unallocated=frig_segments(points,label,appliance_state)
            bounds=(frig['mapping_declared_effective_from_ms'],frig['mapping_declared_effective_until_ms'])
            active='compressor'
            meta['unallocated_counter_increase_kwh']=unallocated/1000
            meta['energy_method']='qualified counter delta with counter-assisted transition'
            meta['relay_off_observed_hours']=sum(s.dt for s in segs if s.relay is False)/HOUR
            meta['relay_unknown_transition_hours']=sum(s.dt for s in segs if s.relay is None)/HOUR
        else:
            segs,gaps=fan_segments(points);fan=spec['fans'][role]
            bounds=(fan['effective_from_ms'],fan['effective_until_ms'])
            active='on'
            meta['energy_method']='integrated measured power over qualified intervals (counter diagnostic only)'
            power=[s['w'] for s in points if fan_state(s)=='on']
            meta['median_running_sample_power_w']=median_or_none(power)
            meta['running_sample_count']=len(power)
            bands=defaultdict(int)
            for w in power:bands[str(min(101,int(math.floor(w+.5))))]+=1
            meta['power_bin_101_means_at_least_101w']=True
            meta['running_sample_power_1w_bins']=dict(sorted(bands.items(),key=lambda x:int(x[0])))
        mapping_periods.append(bounds)
        for g in gaps:all_gaps.append({'role':role,**g})
        meters[role]={**coverage(segs,meta,gaps,start,end,bounds),**summarize_meter(segs,rate,active)}
        events=episodes(segs,role,active,{**env,'internal':cloud} if role=='frigidaire' else env,rate,bounds)
        meters[role]['runs']=run_summary(events)
        by_role[role]=events;runs.extend(events);series.append(segs)
        if len(runs)>MAX_RUNS:raise ValueError('Run budget exceeded; no partial publication')
        if role!='frigidaire':
            cfg,markers,smeta=read_schedule(path,spec['fans'][role]['device_id'],end)
            meters[role]['schedule']=schedule_comparison(segs,cfg,markers,smeta,start,end)
    starts=[a for a,b in mapping_periods if a is not None];ends=[b for a,b in mapping_periods if b is not None]
    bounds=(max(starts) if starts else None,min(ends) if ends else None)
    combined=combine(series,env,start,end,ZoneInfo(spec['timezone']),spec['baseline'],rate,by_role['frigidaire'],bounds)
    response_tic=time.monotonic()
    response,response_detail=characterize(env,lambda:overlap(series),start,end,spec['baseline'],baseline_point,ZoneInfo(spec['timezone']),bounds,rate)
    observed=combined['total']['observed_hours']
    cov={'observed_hours':observed,'coverage_pct':100*observed/(end-start)*HOUR,
         'unavailable_hours':(end-start)/HOUR-observed,'outside_declared_mapping_hours':combined['total']['outside_declared_mapping_hours'],'gap_count':len(all_gaps),'gaps':sorted(all_gaps,key=lambda x:(x['start_ms'],x['role']))}
    # Unknown prior physical mappings are flagged on each per-meter episode and summary.
    return {'version':VERSION,'authority':'read_only_observational','status':'observed' if observed else 'insufficient_data',
            'hours':hours,'start_ms':start,'end_ms':end,'start_at':stamp(start),'end_at':stamp(end),
            'generated_at_ms':millis(datetime.now(timezone.utc)),'policy':spec,'coverage':cov,
            'meters':meters,'combined':combined,'environmental_response':response,'response_detail':response_detail,'runs':sorted(runs,key=lambda r:(r['start_ms'],r['role'],r['run_id'])),
            'provenance':{'source_rows':ex.rows,'stream_receipts':ex.receipt,'row_budget':row_limit,
                          'elapsed_seconds':round(time.monotonic()-tic,3),'response_elapsed_seconds':round(time.monotonic()-response_tic,3),'meter_gap_ms':GAP,'fan_running_threshold_w':FAN_ON_W,
                          'room_freshness_ms':ROOM_MATCH,'outdoor_freshness_ms':OUTDOOR_FRESH,
                          'compressor_joint_minimum_coverage_pct':100*MIN_RUN_COVERAGE},
            'limitations':['Fan running inferred from relay plus >=2 W, not airflow or mechanically measured speed; midpoint transitions and power integration are estimates.',
                           'Frigidaire high-power regime inferred, not direct compressor signal; positive-duration episodes may differ from E4.2a zero-duration or clipped samples. Separately matched cloud applianceState is not proof of availability or power; by-setting exposure includes off and unknown cloud states unless filtered.',
                           'Energy comparisons use common qualified intervals only; independent meter coverage and energy are separate. Missing data never assumed OFF.',
                           'Schedule phases are nominal historical configurations with known override/recovery exclusions, not complete historical authority or proof of dispatch.',
                           'Current meter mapping is provisional outside its declared period. The current tariff and baseline are applied retrospectively.',
                           'Environmental exposure uses recent previous paired measurements; run endpoint context uses explicit nearest observation timestamps; no causal fan effect or moisture removal claim.',
                           'AC/router/other loads excluded; different settings, weather, prior operating history and occupancy confound observational comparisons. No recommendations or commands.']}
