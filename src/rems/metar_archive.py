"""Explicit, preview-first historical PGSN import from IEM ASOS archive."""
import argparse,csv,io,json,sqlite3,math
from datetime import datetime,timezone,timedelta
from pathlib import Path
import requests
from .outdoor_environment import store,normalize,STATION
URL='https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py'

def parse_csv(text):
    reader=csv.DictReader(io.StringIO(text))
    if not {'station','valid','tmpf','dwpf'}.issubset(reader.fieldnames or []): raise ValueError('Unexpected archive CSV schema')
    records=[]
    for row in reader:
        if row['station']!=STATION: raise ValueError('Unexpected archive station')
        at=datetime.fromisoformat(row['valid']).replace(tzinfo=timezone.utc)
        r={'icaoId':STATION,'obsTime':at.timestamp()}
        for src,dst,scale,offset in [('tmpf','temp',5/9,-32),('dwpf','dewp',5/9,-32),('alti','altim',33.8638866667,0),('sknt','wspd',1,0),('drct','wdir',1,0),('gust','wgst',1,0)]:
            try: v=(float(row.get(src,''))+offset)*scale
            except (ValueError,TypeError): continue
            if math.isfinite(v): r[dst]=v
        records.append(r)
    return records

def fetch(start,end):
    params=[('station',STATION),('data','all'),('tz','Etc/UTC'),('format','onlycomma'),('missing','M'),('report_type',3),('report_type',4)]
    for suffix,d in [('1',start),('2',end)]:
        params.extend((k+suffix,getattr(d,k)) for k in ('year','month','day'))
    r=requests.get(URL,params=params,timeout=(10,90));r.raise_for_status();return r.text

def main():
    p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--output',required=True);p.add_argument('--apply',action='store_true');p.add_argument('--csv');a=p.parse_args()
    if not Path(a.db).is_file():p.error('existing database required')
    now=datetime.now(timezone.utc)
    with sqlite3.connect(a.db) as db:
        first=db.execute("SELECT min(observed_at_ms) FROM observations JOIN measurement_streams USING(stream_id) WHERE lower(trim(room)) IN ('living room','bedroom') AND metric='temperature_c'").fetchone()[0]
    if first is None:p.error('no indoor temperature observations')
    start=datetime.fromtimestamp(first/1000,timezone.utc);end=now
    out=Path(a.output);out.mkdir(parents=True,exist_ok=True)
    text=Path(a.csv).read_text() if a.csv else fetch(start.date(),end.date()+timedelta(days=1))
    records=[r for r in parse_csv(text) if start.timestamp()<=r['obsTime']<=end.timestamp()]
    times=sorted({r['obsTime'] for r in records if (n:=normalize(r,now)) and n[1]})
    if not times:raise ValueError('No usable PGSN archive observations')
    stamp=lambda t:datetime.fromtimestamp(t,timezone.utc).isoformat()
    report={'source':URL,'requested_start':start.isoformat(),'requested_end':end.isoformat(),'first':stamp(times[0]),'last':stamp(times[-1]),'observations':len(times),'gaps_over_90_minutes':[[stamp(x),stamp(y)] for x,y in zip([start.timestamp()]+times,times+[end.timestamp()]) if y-x>5400],'applied':a.apply}
    (out/'pgsn.csv').write_text(text)
    if a.apply:report['inserted_measurements']=store(a.db,records,now)
    (out/'coverage.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
if __name__=='__main__':main()
