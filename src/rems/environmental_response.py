"""Read-only, observation-based environmental response summaries.

No equipment causality is inferred from temperature excursions. Samples are
paired/quality gated by environmental_history and remain unmodified.
"""
from datetime import datetime, timezone, timedelta
from statistics import median
import sqlite3
import json
from .environmental_history import historical_environment, _dt


def _summarize(points, metric):
    valid = [( _dt(p['at']), float(p[metric])) for p in points if p.get(metric) is not None and _dt(p.get('at'))]
    valid.sort()
    if len(valid) < 3:
        return {'status': 'insufficient_data', 'sample_count': len(valid)}
    values = [v for _, v in valid]
    span_h = (valid[-1][0]-valid[0][0]).total_seconds()/3600
    if span_h <= 0:
        return {'status': 'insufficient_data', 'sample_count': len(valid)}
    # A robust, descriptive variability statistic; not a causal heat-gain estimate.
    deviations = [abs(v-median(values)) for v in values]
    return {'status':'observed', 'sample_count':len(valid), 'span_hours':round(span_h,2),
            'minimum':round(min(values),3), 'maximum':round(max(values),3),
            'range':round(max(values)-min(values),3),
            'median':round(median(values),3), 'median_absolute_deviation':round(median(deviations),3),
            'first_to_last_per_hour':round((values[-1]-values[0])/span_h,4)}


def _rebound_candidates(points, min_drop_c=0.35, max_gap_minutes=35):
    """Identify candidate cooling/rebound episodes, not proven AC operation.

    A peak followed by a trough and a subsequent rise is reported only when
    bounded by observed readings. No interpolation or runtime inference.
    """
    data = sorted([(_dt(p.get('at')),float(p['temperature_c'])) for p in points
                   if _dt(p.get('at')) and p.get('temperature_c') is not None])
    if len(data) < 4: return []
    max_gap = timedelta(minutes=max_gap_minutes)
    segments=[]; current=[]
    for point in data:
        if current and point[0]-current[-1][0] > max_gap:
            if len(current)>=4:segments.append(current)
            current=[]
        current.append(point)
    if len(current)>=4:segments.append(current)
    events=[]
    for segment in segments:
        # Choose a trough after a prior observed peak, with later observed recovery.
        for i in range(1,len(segment)-1):
            trough_t,trough_v=segment[i]
            before=[(j,t,v) for j,(t,v) in enumerate(segment[:i]) if trough_t-t<=timedelta(minutes=90)]
            after=[(j,t,v) for j,(t,v) in enumerate(segment[i+1:],i+1) if t-trough_t<=timedelta(minutes=90)]
            if not before or not after:continue
            peak=max(before,key=lambda x:x[2]); recovery=max(after,key=lambda x:x[2])
            drop=peak[2]-trough_v; rise=recovery[2]-trough_v
            if drop < min_drop_c or rise < min_drop_c/2:continue
            # Local minimum prevents reporting every sample in the same dip.
            if trough_v>segment[i-1][1] or trough_v>segment[i+1][1]:continue
            minutes=(recovery[1]-trough_t).total_seconds()/60
            if minutes<=0:continue
            events.append({'pre_drop_at':peak[1].isoformat(timespec='seconds'),
                           'minimum_at':trough_t.isoformat(timespec='seconds'),
                           'recovery_observed_at':recovery[1].isoformat(timespec='seconds'),
                           'observed_drop_c':round(drop,3),'observed_rebound_c':round(rise,3),
                           'rebound_elapsed_minutes':round(minutes,1),
                           'observed_rebound_c_per_hour':round(rise*60/minutes,3),
                           'interpretation':'candidate_only_not_attributed_to_ac'})
    return _consolidate_candidates(events)


def _consolidate_candidates(candidates, trough_tolerance_minutes=30):
    """Group nearby minima belonging to the same observed rebound.

    Keep a single strongest representative; retain the number and time bounds
    of its contributing candidates. Never merge merely because broad 90-minute
    search windows overlap: distinct troughs may represent distinct episodes.
    """
    ordered = sorted(candidates, key=lambda e: (e['minimum_at'], e['pre_drop_at']))
    groups = []
    for event in ordered:
        minimum = _dt(event['minimum_at'])
        if groups and (minimum - _dt(groups[-1][-1]['minimum_at'])).total_seconds() <= trough_tolerance_minutes * 60:
            groups[-1].append(event)
        else:
            groups.append([event])
    episodes = []
    for group in groups:
        # Strongest observed cooling first; break ties by rebound magnitude.
        best = max(group, key=lambda e: (e['observed_drop_c'], e['observed_rebound_c'], -e['rebound_elapsed_minutes']))
        episode = dict(best)
        episode['candidate_count'] = len(group)
        episode['candidate_minimum_first_at'] = min(e['minimum_at'] for e in group)
        episode['candidate_minimum_last_at'] = max(e['minimum_at'] for e in group)
        episode['recovery_status'] = 'partial_observed' if best['observed_rebound_c'] < best['observed_drop_c'] else 'observed_to_pre_drop_level'
        episode['cause'] = 'unknown'
        episodes.append(episode)
    return episodes[-12:]



def _event_annotations(db_path, cutoff, now):
    """Read explicitly recorded observations from existing annotations table.

    category=environment_event; note is JSON containing at, room, event_type,
    and optional detail. Unstructured or invalid entries are not inferred.
    """
    events=[]
    with sqlite3.connect(db_path) as db:
        rows=db.execute("SELECT id, created_at, note FROM annotations WHERE category='environment_event' ORDER BY id DESC LIMIT 500").fetchall()
    for annotation_id, created_at, note in rows:
        try:
            record=json.loads(note)
            if not isinstance(record,dict):continue
            at=_dt(record.get('at'))
            if at is None or not cutoff <= at <= now:continue
            if not isinstance(record.get('room'),str) or not isinstance(record.get('event_type'),str):continue
            events.append({'annotation_id':annotation_id,'at':at.isoformat(timespec='seconds'),
                           'room':record['room'][:80],'event_type':record['event_type'][:60],
                           'detail':str(record.get('detail',''))[:300],
                           'source':'user_annotation','causality':'not_established'})
        except (ValueError,TypeError,KeyError):continue
    return sorted(events,key=lambda e:e['at'])


def environmental_response(db_path, config, hours=24, now=None):
    if not isinstance(hours,int) or not 1<=hours<=168:raise ValueError('hours out of range')
    now=now or datetime.now(timezone.utc)
    history=historical_environment(db_path,config,hours=hours,aggregation_minutes=0,now=now)
    annotations=_event_annotations(db_path,now-timedelta(hours=hours),now)
    devices=[]
    for device in history['devices']:
        samples=device['samples']
        devices.append({'device_id':device['device_id'],'label':device['label'],
                        'room':device['room'],'source':device['source'],
                        'temperature':_summarize(samples,'temperature_c'),
                        'absolute_humidity':_summarize(samples,'absolute_humidity_g_m3'),
                        'trend_3h':device['trend_3h'],
                        'rebound_candidates':_rebound_candidates(samples) if device['source']=='shelly_ht_gen3' else []})
    return {'generated_at':now.isoformat(timespec='seconds'),'hours':hours,'devices':devices,'event_annotations':annotations,
            'method':'Observed quality-gated paired readings; descriptive variability and consolidated candidate temperature rebounds; no interpolation.',
            'limitations':'Candidate rebounds are not verified AC events. Sparse Shelly reporting may miss <5-minute cooling pulses; temperature sensor location, calibration, air mixing, and external conditions confound interpretation. No AC energy or runtime is estimated.'}
