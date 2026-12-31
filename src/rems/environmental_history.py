"""Read-only, quality-gated historical environmental analytics.

Derived samples are computed on paired observations; buckets aggregate derived
values and never change source samples. Missing periods are not interpolated.
"""
from . import production_repository as measurements_repo
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from statistics import median
import sqlite3
from .environmental_analytics import psychrometrics
from . import observation_pairing as pairing

METRICS = ('temperature_c', 'relative_humidity_pct', 'dew_point_c', 'absolute_humidity_g_m3')

def _dt(value):
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None

def _pair(rows):
    """Same-source, one-to-one timestamps; latest quality/value wins."""
    def points(items):
        out=defaultdict(dict)
        for stamp,value,quality,source in items:
            t=_dt(stamp)
            if t is not None:
                out[source][round(t.timestamp()*1000)]=(value,quality)
        return out
    temp=points(rows['temperature']);rh=points(rows['humidity'])
    result=[]
    for source in temp.keys() & rh.keys():
        t,h=temp[source],rh[source]
        for at,ta,ha in pairing.PairIndex(t,h,pairing.tolerance(source)).matches():
            v,tq=t[ta];r,hq=h[ha]
            if tq not in ('ok','good','valid') or hq not in ('ok','good','valid'):
                continue
            computed=psychrometrics(v,r)
            if computed:
                result.append({'at':datetime.fromtimestamp(at/1000,timezone.utc).isoformat(timespec='milliseconds' if at%1000 else 'seconds'),
                               'temperature_c':float(v),'relative_humidity_pct':float(r),**computed})
    # A device may have migrated from HTTP to MQTT. Never combine streams;
    # if sources overlap at the exact same pair time, leave it unqualified.
    counts=defaultdict(int)
    for item in result: counts[item['at']]+=1
    return sorted((item for item in result if counts[item['at']]==1),key=lambda x:_dt(x['at']))


def _bucket(points, minutes):
    groups=defaultdict(list)
    for p in points:
        t=_dt(p['at'])
        if t is None: continue
        epoch=int(t.timestamp()); start=epoch-epoch%(minutes*60)
        groups[start].append(p)
    out=[]
    for start,values in sorted(groups.items()):
        item={'at':datetime.fromtimestamp(start,timezone.utc).isoformat(timespec='seconds'),'count':len(values)}
        for metric in METRICS:
            item[metric]=round(median(p[metric] for p in values),3)
        out.append(item)
    return out

def _trend(points, metric, hours=3):
    """Median of first/last 60-minute windows; no extrapolation over large gaps."""
    if len(points)<4:return None
    end=_dt(points[-1]['at']); start=end-timedelta(hours=hours)
    subset=[p for p in points if _dt(p['at'])>=start]
    if len(subset)<4:return None
    first_t=_dt(subset[0]['at']); last_t=_dt(subset[-1]['at'])
    span=(last_t-first_t).total_seconds()/3600
    if span<max(1,hours*.6):return None
    first=[p[metric] for p in subset if (_dt(p['at'])-first_t).total_seconds()<=3600]
    last=[p[metric] for p in subset if (last_t-_dt(p['at'])).total_seconds()<=3600]
    if not first or not last:return None
    return round((median(last)-median(first))/span,3)

def outdoor_differentials(devices, outdoor):
    """Match actual outdoor timestamps to nearest indoor paired sample within 15 min."""
    from bisect import bisect_left
    result=[]
    for d in devices:
        if d['source']!='shelly_ht_gen3':continue
        points=d['samples']; times=[_dt(p['at']) for p in points]; samples=[]
        for o in outdoor:
            t=_dt(o['at']); i=bisect_left(times,t)
            candidates=[j for j in (i-1,i) if 0<=j<len(times)]
            if not candidates:continue
            j=min(candidates,key=lambda j:abs((times[j]-t).total_seconds()))
            offset=(times[j]-t).total_seconds()
            if abs(offset)>900:continue
            row={'at':o['at'],'indoor_at':points[j]['at'],'offset_seconds':offset}
            for m in METRICS:
                if m in o and m in points[j]:row[m]=round(points[j][m]-o[m],3)
            samples.append(row)
        result.append({'device_id':d['device_id'],'label':d['label'],'samples':samples})
    return result

def historical_environment(db_path, config, hours=24, aggregation_minutes=15, now=None):
    if not 1<=hours<=168:raise ValueError('hours out of range')
    if aggregation_minutes not in (0,15):raise ValueError('unsupported aggregation')
    now=now or datetime.now(timezone.utc)
    cutoff=(now-timedelta(hours=hours)).isoformat(timespec='seconds')
    devices=list(config.get('devices',[]))
    if config.get('frigidaire',{}).get('enabled'):devices.append(config['frigidaire'])
    output=[]; raw_devices=[]
    with sqlite3.connect(db_path) as db:
        for d in devices:
            if d.get('type') not in ('shelly_ht_gen3','frigidaire_cloud'):continue
            names=('internal_temperature_c','internal_humidity_pct') if d['type']=='frigidaire_cloud' else ('temperature_c','relative_humidity_pct')
            data={}
            for key,metric in zip(('temperature','humidity'),names):
                data[key]=measurements_repo.environment_history(db, d['id'],metric,cutoff,now.isoformat(timespec='seconds'),include_source=True)
            raw=_pair(data)
            values=_bucket(raw,aggregation_minutes) if aggregation_minutes else raw
            raw_devices.append({"device_id":d["id"],"label":d.get("label",d["id"]),"source":d["type"],"samples":raw})
            output.append({'device_id':d['id'],'label':d.get('label',d['id']),'room':d.get('room'), 'source':d['type'], 'paired_count':len(raw),'samples':values,'trend_3h':{'temperature_c_per_h':_trend(raw,'temperature_c'), 'absolute_humidity_g_m3_per_h':_trend(raw,'absolute_humidity_g_m3')}})
    # Differential uses only matched, independently observed room-sensor buckets.
    rooms={str(d.get('room','')).strip().lower():d for d in output if d['source']=='shelly_ht_gen3'}
    diffs=[]
    if 'bedroom' in rooms and 'living room' in rooms:
        a={p['at']:p for p in rooms['bedroom']['samples']}; b={p['at']:p for p in rooms['living room']['samples']}
        for at in sorted(a.keys() & b.keys()):
            diffs.append({'at':at,'temperature_c':round(a[at]['temperature_c']-b[at]['temperature_c'],3),'absolute_humidity_g_m3':round(a[at]['absolute_humidity_g_m3']-b[at]['absolute_humidity_g_m3'],3)})
    from .outdoor_environment import history
    # Older databases may not have a device health table in isolated analytics fixtures.
    with sqlite3.connect(db_path) as db:
        has_health=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_health'").fetchone()
    outdoor=history(db_path,hours,now)['samples'] if has_health else []
    return {'indoor_minus_outdoor':outdoor_differentials(raw_devices,outdoor),'generated_at':now.isoformat(timespec='seconds'),'hours':hours,'aggregation_minutes':aggregation_minutes,'devices':output,'bedroom_minus_living_room':diffs,'method':'Same-source MQTT observations <=15 s apart, synchronized sources exact; optional 15-minute median of derived samples; matched buckets for room differences. No interpolation.','limitations':'Sensor offsets, time alignment, sparse sampling and equipment operating context limit causal interpretation.'}
