"""Independent METAR acquisition; observation-only, no device control."""
import argparse
import math
import sqlite3
from datetime import datetime, timezone, timedelta
import requests
from . import production_repository as repo
from .compact_schema import encode_timestamp
from .environmental_analytics import psychrometrics

STATION='PGSN'
DEVICE='outdoor-metar-pgsn'
URL='https://aviationweather.gov/api/data/metar'
UNITS={'temperature_c':'C','relative_humidity_pct':'%','dew_point_c':'C','absolute_humidity_g_m3':'g/m3','altimeter_setting_hpa':'hPa','wind_speed_mps':'m/s','wind_direction_deg':'deg','wind_gust_mps':'m/s'}

def stamp(t): return t.astimezone(timezone.utc).isoformat(timespec='seconds')

def normalize(record, now):
    if not isinstance(record,dict) or record.get('icaoId')!=STATION: return None
    try: at=datetime.fromtimestamp(record['obsTime'],timezone.utc)
    except (KeyError,ValueError,TypeError,OverflowError,OSError): return None
    if at>now+timedelta(minutes=5): return None
    def number(key,lo,hi):
        v=record.get(key)
        return float(v) if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and lo<=v<=hi else None
    t=number('temp',-40,60); dew=number('dewp',-80,60)
    values={'temperature_c':t,'dew_point_c':dew,'altimeter_setting_hpa':number('altim',800,1100),'wind_direction_deg':number('wdir',0,360)}
    if values['wind_direction_deg']==360: values['wind_direction_deg']=0
    for key,metric in [('wspd','wind_speed_mps'),('wgst','wind_gust_mps')]:
        v=number(key,0,250); values[metric]=None if v is None else v*0.514444
    if t is not None and dew is not None and dew<=t:
        rh=100*math.exp(17.62*dew/(243.12+dew)-17.62*t/(243.12+t))
        p=psychrometrics(t,rh)
        if p: values.update(relative_humidity_pct=round(rh,3),absolute_humidity_g_m3=p['absolute_humidity_g_m3'])
    return stamp(at),{k:v for k,v in values.items() if v is not None}

class MetarProvider:
    def fetch(self,hours=3):
        r=requests.get(URL,params={'ids':STATION,'format':'json','hours':hours},timeout=(5,20))
        r.raise_for_status()
        if r.status_code==204:return []
        records=r.json()
        if not isinstance(records,list):raise ValueError('invalid METAR response')
        return records

def store(path, records, now=None):
    now=now or datetime.now(timezone.utc); inserted=0
    with sqlite3.connect(path,timeout=15) as db:
        db.execute('PRAGMA foreign_keys=ON'); db.execute('BEGIN IMMEDIATE')
        compact=repo.architecture(db)=='compact'
        for record in records:
            result=normalize(record,now)
            if not result:continue
            at,values=result
            for metric,value in values.items():
                source='metar-derived' if metric in ('relative_humidity_pct','absolute_humidity_g_m3') else 'metar'
                if compact:
                    exists=db.execute('SELECT 1 FROM observations JOIN measurement_streams USING(stream_id) WHERE device_id=? AND metric=? AND source=? AND observed_at_ms=?',(DEVICE,metric,source,encode_timestamp(at))).fetchone()
                else:
                    exists=db.execute('SELECT 1 FROM samples WHERE device_id=? AND metric=? AND source=? AND observed_at=?',(DEVICE,metric,source,at)).fetchone()
                if not exists:
                    repo.insert_many(db,[(DEVICE,'outdoor',metric,value,UNITS[metric],at,stamp(now),source,'ok')]); inserted+=1
    return inserted

def collect(path,provider=None,now=None):
    now=now or datetime.now(timezone.utc); error=None
    try:
        records=(provider or MetarProvider()).fetch(); count=store(path,records,now)
        if not any(normalize(r,now) and normalize(r,now)[1] for r in records): raise ValueError('no valid METAR observations')
    except Exception as exc: error=str(exc)[:250]; count=0
    with sqlite3.connect(path,timeout=15) as db:
        db.execute('INSERT INTO device_health VALUES (?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,last_success=COALESCE(excluded.last_success,device_health.last_success),error=excluded.error',(DEVICE,stamp(now),None if error else stamp(now),error))
    return count

def history(path,hours,now=None):
    now=now or datetime.now(timezone.utc); points={}
    with sqlite3.connect(path) as db:
        for metric in UNITS:
            for at,v,q in repo.environment_history(db,DEVICE,metric,stamp(now-timedelta(hours=hours)),stamp(now)):
                if q=='ok':points.setdefault(at,{'at':at})[metric]=v
        columns={row[1] for row in db.execute('PRAGMA table_info(device_health)')}
        health=db.execute('SELECT last_attempt,last_success,error FROM device_health WHERE device_id=?',(DEVICE,)).fetchone() if {'device_id','last_attempt','last_success','error'} <= columns else None
    samples=[points[k] for k in sorted(points)]; latest=samples[-1]['at'] if samples else None
    age=(now-datetime.fromisoformat(latest)).total_seconds() if latest else None
    return {'station':STATION,'samples':samples,'latest_observation':latest,'age_seconds':age,'state':'unavailable' if age is None else 'stale' if age>5400 else 'degraded' if health and health[2] else 'ok','last_attempt':health[0] if health else None,'last_success':health[1] if health else None,'error':health[2] if health else None}

def main():
    import json
    p=argparse.ArgumentParser(); p.add_argument('--db',required=True); p.add_argument('--json',required=True,help='Archived NOAA-format METAR JSON array'); a=p.parse_args()
    from pathlib import Path
    if not Path(a.db).is_file():p.error('existing database required')
    records=json.loads(Path(a.json).read_text()); now=datetime.now(timezone.utc)
    if not isinstance(records,list):p.error('expected JSON array')
    times=sorted({n[0] for r in records if (n:=normalize(r,now)) and n[1]})
    gaps=[(a,b) for a,b in zip(times,times[1:]) if (datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds()>5400]
    print(json.dumps({'inserted_measurements':store(a.db,records,now),'valid_observation_times':len(times),'first':times[0] if times else None,'last':times[-1] if times else None,'gaps_over_90_minutes':gaps},indent=2))

if __name__=='__main__':main()
