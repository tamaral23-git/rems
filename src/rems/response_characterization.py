"""E4.3 observational response characterization from the joint read-only snapshot.

Rates use actual paired observations, not resampled or interpolated points.
Equipment evidence is common-meter exposure, not attributed causation.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from math import floor
from statistics import median

from .frigidaire_analysis import HOUR, ROOM_MATCH, Timeline, median_or_none

VERSION = 'environmental-response-v1'
OUTDOOR_FRESH = 90 * 60000
MIN_SPAN = 45 * 60000
MIN_METER_COVERAGE = 95.0
MAX_EPISODES = 12000
ROOMS = ('living_room', 'bedroom')
DEVICES = (*ROOMS, 'frigidaire')
DIMENSIONS = ('temperature', 'moisture', 'combined')


def weather_at(timeline, a, b):
    """Previous real station observations at both endpoints, no stale bridge."""
    if not timeline or not timeline.items:
        return None
    times = timeline.times
    i, j = bisect_right(times, a)-1, bisect_right(times, b)-1
    if i < 0 or a-times[i] >= OUTDOOR_FRESH or b-times[j] >= OUTDOOR_FRESH:
        return None
    if any(y-x > OUTDOOR_FRESH for x,y in zip(times[i:j],times[i+1:j+1])):
        return None
    p,q = timeline.items[i][1],timeline.items[j][1]
    return {'start_at_ms': times[i], 'end_at_ms': times[j],
            'start_temperature_c': p['temperature_c'],
            'start_absolute_humidity_g_m3': p['absolute_humidity_g_m3'],
            'end_temperature_c': q['temperature_c'],
            'end_absolute_humidity_g_m3': q['absolute_humidity_g_m3']}


def hourly_windows(timeline, outdoor, start, end, baseline, deviation, zone):
    """Non-overlapping full clock-hours, actual observed span >=45 min.
    At most one shared boundary reading; no gap > room freshness.
    """
    records = []
    attempted = rejected = 0
    for a in range(((start+HOUR-1)//HOUR)*HOUR, end-HOUR+1, HOUR):
        attempted += 1
        i,j = bisect_left(timeline.times,a),bisect_right(timeline.times,a+HOUR)
        rows = timeline.items[i:j]
        if len(rows)<2 or rows[-1][0]-rows[0][0]<MIN_SPAN or any(
                y[0]-x[0]>ROOM_MATCH for x,y in zip(rows,rows[1:])):
            rejected += 1
            continue
        begin,p = rows[0];finish,q = rows[-1];span = finish-begin
        temps = [v['temperature_c'] for _,v in rows]
        ah = [v['absolute_humidity_g_m3'] for _,v in rows]
        td = ad = 0.
        for (t,v),(n,_) in zip(rows,rows[1:]):
            x,y = deviation(v,baseline)
            td += x*(n-t)/HOUR
            ad += y*(n-t)/HOUR
        w = weather_at(outdoor,begin,finish)
        if w:
            w['temperature_gradient_c'] = w['start_temperature_c']-p['temperature_c']
            w['moisture_gradient_g_m3'] = w['start_absolute_humidity_g_m3']-p['absolute_humidity_g_m3']
        records.append({'clock_start_ms':a,'start_ms':begin,'end_ms':finish,
              'local_day':datetime.fromtimestamp(a/1000,timezone.utc).astimezone(zone).date().isoformat(),
              'observed_minutes':span/60000,'samples':len(rows),
              'start_temperature_c':temps[0],'end_temperature_c':temps[-1],
              'start_absolute_humidity_g_m3':ah[0],'end_absolute_humidity_g_m3':ah[-1],
              'temperature_rate_c_h':(temps[-1]-temps[0])*HOUR/span,
              'moisture_rate_g_m3_h':(ah[-1]-ah[0])*HOUR/span,
              'temperature_range_c':max(temps)-min(temps),
              'moisture_range_g_m3':max(ah)-min(ah),
              'temperature_deviation_degree_hours':td,'moisture_deviation_g_m3_hours':ad,
              'outdoor':w})
    return records,{'clock_hours':attempted,'rejected_room_windows':rejected}


def attach_exposure(records, intersections, bounds, rate):
    """Use indexed common intersections; partial common coverage is visible.
    Never count missing relay/meter time as OFF or infer energy from schedule.
    """
    common,ends=intersections
    for r in records:
        a,b=r['start_ms'],r['end_ms'];covered=provisional=0.
        wh=[0.]*3;active=[0.]*3;active_wh=[0.]*3;settings=set()
        i=bisect_right(ends,a)
        while i<len(common) and common[i][0]<b:
            x,y,segs=common[i];l,h=max(x,a),min(y,b)
            if l<h:
                dt=h-l;covered+=dt
                lo=max(l,bounds[0]) if bounds[0] is not None else l
                hi=min(h,bounds[1]) if bounds[1] is not None else h
                provisional+=dt-max(0,hi-lo)
                for j,s in enumerate(segs):
                    e=s.energy(l,h);wh[j]+=e
                    if s.state==('compressor' if j==2 else 'on'):
                        active[j]+=dt;active_wh[j]+=e
                settings.add(segs[2].setting)
            i+=1
        coverage=min(100,100*covered/(b-a))
        r['equipment']={'coverage_pct':coverage,'observed_minutes':covered/60000,
             'qualified':coverage+1e-8>=MIN_METER_COVERAGE,
             'provisional_mapping_minutes':provisional/60000,
             'setting':next(iter(settings)) if len(settings)==1 and 'unknown_or_other' not in settings else None,
             'active_pct':{k:100*v/covered if covered else None for k,v in zip(DEVICES,active)},
             'active_mean_power_w':{k:e*HOUR/d if d else None for k,e,d in zip(DEVICES,active_wh,active)},
             'observed_energy_wh':sum(wh) if covered else None,
             'observed_cost_usd':sum(wh)*rate/1000 if covered and rate is not None else None}


def state_band(v):
    return 'off' if v==0 else 'mostly_on' if v>=80 else 'mixed'


def response_summary(rows):
    return {'windows':len(rows),
            'observed_hours':sum(r['observed_minutes']/60 for r in rows),
            'median_temperature_rate_c_h':median_or_none(r['temperature_rate_c_h'] for r in rows),
            'median_moisture_rate_g_m3_h':median_or_none(r['moisture_rate_g_m3_h'] for r in rows),
            'median_warming_rate_c_h':median_or_none(r['temperature_rate_c_h'] for r in rows if r['temperature_rate_c_h']>1e-8),
            'median_cooling_rate_c_h':median_or_none(r['temperature_rate_c_h'] for r in rows if r['temperature_rate_c_h']< -1e-8),
            'median_moisture_rise_g_m3_h':median_or_none(r['moisture_rate_g_m3_h'] for r in rows if r['moisture_rate_g_m3_h']>1e-8),
            'median_moisture_fall_g_m3_h':median_or_none(r['moisture_rate_g_m3_h'] for r in rows if r['moisture_rate_g_m3_h']< -1e-8),
            'median_temperature_range_c':median_or_none(r['temperature_range_c'] for r in rows),
            'median_moisture_range_g_m3':median_or_none(r['moisture_range_g_m3'] for r in rows),
            'low_variation_pct':100*sum(r['temperature_range_c']<=.2+1e-8 and r['moisture_range_g_m3']<=.3+1e-8 for r in rows)/len(rows) if rows else None}


def operating_profiles(rows,role):
    groups=defaultdict(list)
    for r in rows:
        e=r['equipment']
        if e['qualified']:
            groups[(e['setting'] or 'unknown_or_other',state_band(e['active_pct'][role]),state_band(e['active_pct']['frigidaire']))].append(r)
    return [{'setting':k[0],'room_fan':k[1],'compressor':k[2],**response_summary(g),
             'median_room_fan_running_power_w':median_or_none(r['equipment']['active_mean_power_w'][role] for r in g),
             'median_compressor_duty_pct':median_or_none(r['equipment']['active_pct']['frigidaire'] for r in g),
             'weather_qualified_windows':sum(bool(r['outdoor']) for r in g),
             'median_outdoor_moisture_gradient_g_m3':median_or_none(r['outdoor']['moisture_gradient_g_m3'] for r in g if r['outdoor']),
             'median_common_power_w':median_or_none(r['equipment']['observed_energy_wh']*60/r['equipment']['observed_minutes'] for r in g),
             'provisional_windows':sum(r['equipment']['provisional_mapping_minutes']>0 for r in g)}
            for k,g in sorted(groups.items())]


def excursions(timeline,start,end,baseline,deviation,dimension):
    """Two consecutive outside readings; two inside readings confirm return.
    Censor at gaps, left/window boundaries. Report observed duration, not exact
    crossing time. A one-sample return is not deemed a recovery.
    """
    points=[(t,p) for t,p in timeline.items if start<=t<=end]
    output=[];candidate=None;prev=None;inside_at=None
    def finish(reason,at,return_at=None,confirm_at=None):
        nonlocal candidate,inside_at
        if candidate and candidate['confirmed']:
            r=candidate.copy()
            r.update(end_ms=at,return_ms=return_at,return_confirmed_ms=confirm_at,
                     end_reason=reason,complete=reason=='recovered' and not r['left_censored'],
                     return_bracket_ms=[r['last_outside_ms'],return_at] if return_at is not None else None,
                     observed_minutes=(at-r['start_ms'])/60000)
            if at>r['start_ms']:output.append(r)
            if len(output)>MAX_EPISODES:raise ValueError('Response episode budget exceeded')
        candidate=None;inside_at=None
    for t,p in points:
        if prev is not None and t-prev[0]>ROOM_MATCH:
            finish('sensor_gap',prev[0]);prev=None
        td,ad=deviation(p,baseline)
        # Combined tracks both different dimensions separately; never compare
        # their numeric magnitudes as a physical quantity.
        outside_now=td>1e-8 if dimension=='temperature' else ad>1e-8 if dimension=='moisture' else (td>1e-8 or ad>1e-8)
        if outside_now:
            if candidate is None:
                candidate={'start_ms':t,'start_bracket_ms':[prev[0],t] if prev else None,
                           'left_censored':prev is None,'outside_count':0,'confirmed':False,
                           'peak_temperature_deviation_c':0.,'peak_moisture_deviation_g_m3':0.}
            candidate['last_outside_ms']=t
            candidate['outside_count']+=1
            if candidate['outside_count']>=2:candidate['confirmed']=True
            candidate['peak_temperature_deviation_c']=max(candidate['peak_temperature_deviation_c'],td)
            candidate['peak_moisture_deviation_g_m3']=max(candidate['peak_moisture_deviation_g_m3'],ad)
            inside_at=None
        elif candidate is not None:
            if not candidate['confirmed']:
                candidate=None;inside_at=None
            elif inside_at is None:inside_at=t
            else:finish('recovered',inside_at,inside_at,t)
        prev=(t,p)
    if prev is not None:finish('window_end',prev[0])
    return output


def recovery_summary(records):
    complete=[r for r in records if r['complete']]
    qualified=[r for r in complete if r['equipment']['qualified']]
    return {'confirmed_excursions':len(records),'complete_recoveries':len(complete),
            'left_censored':sum(r['left_censored'] for r in records),
            'gap_censored':sum(r['end_reason']=='sensor_gap' for r in records),
            'window_end_censored':sum(r['end_reason']=='window_end' for r in records),
            'median_recovery_minutes':median_or_none(r['observed_minutes'] for r in complete),
            'energy_qualified_recoveries':len(qualified),
            'median_common_energy_wh':median_or_none(r['equipment']['observed_energy_wh'] for r in qualified),
            'median_common_cost_usd':median_or_none(r['equipment']['observed_cost_usd'] for r in qualified if r['equipment']['observed_cost_usd'] is not None),
            'recent':[{k:r[k] for k in ('start_ms','end_ms','end_reason','complete','left_censored','observed_minutes','peak_temperature_deviation_c','peak_moisture_deviation_g_m3','equipment')} for r in records[-6:]]}


def stratum(r):
    e,w=r['equipment'],r['outdoor']
    if not e['qualified'] or e['provisional_mapping_minutes']>1e-8 or not e['setting'] or not w:return None
    return (e['setting'],*(min(5,floor(e['active_pct'][k]/20)) for k in DEVICES),
          *(floor((e['active_mean_power_w'][k] or 0)/4) for k in ROOMS),
          floor(r['start_temperature_c']),floor(r['start_absolute_humidity_g_m3']),
          floor(w['start_temperature_c']/2),floor(w['moisture_gradient_g_m3']/2))


def regime_comparison(rows,start,end):
    """Exploratory matched chronological comparison, not a fitted model.
    Equal stratum weight; require >=4 windows and >=2 local days per half.
    Candidate shift requires two or more strata, 75% agreement and threshold.
    """
    result={'status':'insufficient_window','matched_strata':0,'early_windows':0,'recent_windows':0,
            'temperature_shift_c_h':None,'moisture_shift_g_m3_h':None,
            'temperature_candidate':False,'moisture_candidate':False,'strata':[]}
    if end-start<48*HOUR:return result
    mid=(start+end)/2;groups=defaultdict(lambda:[[],[]])
    for r in rows:
        key=stratum(r)
        if key is None or (r['start_ms']<mid<r['end_ms']):continue
        groups[key][int(r['start_ms']>=mid)].append(r)
    comparisons=[]
    for key,(early,recent) in sorted(groups.items()):
        if any(len(g)<4 or len({r['local_day'] for r in g})<2 for g in (early,recent)):continue
        t=[median(r['temperature_rate_c_h'] for r in g) for g in (early,recent)]
        a=[median(r['moisture_rate_g_m3_h'] for r in g) for g in (early,recent)]
        comparisons.append({'stratum':list(key),'early_windows':len(early),'recent_windows':len(recent),
             'early_temperature_rate_c_h':t[0],'recent_temperature_rate_c_h':t[1],
             'early_moisture_rate_g_m3_h':a[0],'recent_moisture_rate_g_m3_h':a[1],
             'temperature_shift_c_h':t[1]-t[0],'moisture_shift_g_m3_h':a[1]-a[0]})
    result.update(status='observed' if len(comparisons)>=2 else 'limited_matched_evidence' if comparisons else 'insufficient_matched_evidence',
                  matched_strata=len(comparisons),early_windows=sum(r['early_windows'] for r in comparisons),
                  recent_windows=sum(r['recent_windows'] for r in comparisons),strata=comparisons)
    for metric,threshold,flag in [('temperature_shift_c_h',.1,'temperature_candidate'),('moisture_shift_g_m3_h',.2,'moisture_candidate')]:
        changes=[r[metric] for r in comparisons]
        result[metric]=median_or_none(changes)
        if len(changes)>=2:
            result[flag]=max(sum(v>=threshold-1e-8 for v in changes),sum(v<=-threshold+1e-8 for v in changes))/len(changes)>=.75
    return result


def characterize(env,intersections,start,end,baseline,deviation,zone,bounds,rate):
    summary={'version':VERSION,'status':'insufficient_data','rooms':{},
             'policy':{'clock_window_minutes':60,'minimum_actual_span_minutes':45,
                 'room_gap_minutes':ROOM_MATCH/60000,'outdoor_freshness_minutes':90,
                 'minimum_meter_coverage_pct':MIN_METER_COVERAGE,
                 'low_variation_temperature_range_c':.2,'low_variation_moisture_range_g_m3':.3,
                 'recovery_confirmation_samples':2,'regime_minimum_window_hours':48,
                 'regime_min_windows_per_half_stratum':4,'regime_min_days_per_half_stratum':2,
                 'temperature_candidate_shift_c_h':.1,'moisture_candidate_shift_g_m3_h':.2,
                 'regime_agreement_fraction':.75,'regime_duty_bin_pct':20,'regime_fan_power_bin_w':4,
                 'regime_indoor_temperature_bin_c':1,'regime_indoor_ah_bin_g_m3':1,
                 'regime_outdoor_temperature_bin_c':2,'regime_moisture_gradient_bin_g_m3':2},
             'limitations':['Descriptive rates, not equipment effects or predictions. Low variation is not proof of equilibrium.',
               'Recovery is first observed return followed by another in-band observation, not a known continuous crossing.',
               'Common energy excludes AC and other unmetered loads; missing evidence is not OFF.',
               'Matched chronological differences are exploratory candidates, not verified building changes or statistical significance.']}
    detail={}
    common=list(intersections());index=(common,[b for _,b,_ in common])
    for role in ROOMS:
        tl=env.get(role,Timeline([]))
        rows,coverage=hourly_windows(tl,env.get('outdoor'),start,end,baseline,deviation,zone)
        attach_exposure(rows,index,bounds,rate)
        qualified=[r for r in rows if r['equipment']['qualified']]
        days=defaultdict(list)
        for r in rows:days[r['local_day']].append(r)
        regime=regime_comparison(rows,start,end);strata=regime.pop('strata')
        recoveries={};episodes={}
        for dimension in DIMENSIONS:
            e=excursions(tl,start,end,baseline,deviation,dimension)
            attach_exposure(e,index,bounds,rate)
            recoveries[dimension]=recovery_summary(e);episodes[dimension]=e
        summary['rooms'][role]={'coverage':{**coverage,'qualified_room_windows':len(rows),
               'meter_qualified_windows':len(qualified),'weather_qualified_windows':sum(bool(r['outdoor']) for r in rows)},
             'response':response_summary(rows),'operating_profiles':operating_profiles(rows,role),
             'daily':[{'date':d,**response_summary(g)} for d,g in sorted(days.items())],
             'recoveries':recoveries,'regime_comparison':regime}
        detail[role]={'hourly_windows':rows,'recovery_episodes':episodes,'matched_strata':strata}
        if rows or any(episodes.values()):summary['status']='observed'
    return summary,detail
