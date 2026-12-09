"""Read-only production storage assessment; no checkpoints or maintenance writes."""
import argparse
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from .production_cutover import startup
from .production_repository import validate, COMPACT_TABLES
from .compact_schema import decode_timestamp


def active(root):
    root = Path(root).resolve()
    startup(root)
    state = root/'data/production-storage.json'
    if state.exists():
        record = json.loads(state.read_text())
        return Path(record['database']).resolve(), record['repository']
    return Path(os.environ.get('REMS_DB_PATH', root/'data/rems.sqlite3')).resolve(), os.environ.get('REMS_REPOSITORY','legacy')


def quote(name):
    return '"'+name.replace('"','""')+'"'


def assess(root, mode='quick'):
    if mode not in ('quick','detailed','integrity'): raise ValueError('invalid mode')
    path, repo = active(root)
    if not path.is_file(): raise FileNotFoundError(path)
    started = time.monotonic()
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        validate(db,repo)
        now = datetime.now(timezone.utc)
        def scalar(sql,args=()): return db.execute(sql,args).fetchone()[0]
        def size(p):
            try: return p.stat().st_size
            except FileNotFoundError: return 0
        page = scalar('PRAGMA page_size'); pages = scalar('PRAGMA page_count'); free = scalar('PRAGMA freelist_count')
        table = 'observations' if repo=='compact' else 'samples'
        r = dict(version=1, mode=mode, database=str(path), repository=repo, utc=now.isoformat(), journal_mode=scalar('PRAGMA journal_mode'), page_size=page, pages=pages, free_pages=free, logical_bytes=page*pages, reusable_bytes=page*free, database_bytes=size(path), wal_bytes=size(Path(str(path)+'-wal')), observations=scalar(f'SELECT count(*) FROM {table}'), streams=[])
        if repo=='compact':
            for sid,*identity in db.execute('SELECT stream_id,device_id,room,metric,unit,source,valid_from_ms,valid_to_ms FROM measurement_streams ORDER BY stream_id'):
                args=(sid,)
                latest=scalar('SELECT max(observed_at_ms) FROM observations WHERE stream_id=?',args)
                received=scalar('SELECT max(received_at_ms) FROM observations WHERE stream_id=?',args)
                first=scalar('SELECT min(observed_at_ms) FROM observations WHERE stream_id=?',args) if mode=='detailed' else None
                s=dict(zip(('device_id','room','metric','unit','source','valid_from_ms','valid_to_ms'),identity)); s['stream_id']=sid
                s.update(latest_observed=decode_timestamp(latest) if latest is not None else None,latest_received=decode_timestamp(received) if received is not None else None)
                if mode=='detailed':
                    s.update(count=scalar('SELECT count(*) FROM observations WHERE stream_id=?',args),first_observed=decode_timestamp(first) if first is not None else None,quality=dict(db.execute('SELECT q.label,count(*) FROM observations o JOIN observation_quality q USING(quality_id) WHERE stream_id=? GROUP BY q.label',args)))
                r['streams'].append(s)
        else:
            for row in db.execute('SELECT device_id,room,metric,unit,source,max(observed_at),max(received_at),count(*),min(observed_at) FROM samples GROUP BY device_id,room,metric,unit,source'):
                s=dict(zip(('device_id','room','metric','unit','source','latest_observed','latest_received'),row[:7]))
                if mode=='detailed': s.update(count=row[7],first_observed=row[8])
                r['streams'].append(s)
        for s in r['streams']:
            for field in ('observed','received'):
                value=s['latest_'+field]
                s[field+'_age_seconds']=(now-datetime.fromisoformat(value)).total_seconds() if value else None
        if mode=='detailed':
            excluded=COMPACT_TABLES|{'samples'}
            r['operational_tables']={name:scalar('SELECT count(*) FROM '+quote(name)) for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'") if name not in excluded}
            r['indexes']=[dict(name=n,table=t,sql=sql) for n,t,sql in db.execute("SELECT name,tbl_name,sql FROM sqlite_master WHERE type='index' ORDER BY name")]
        if mode=='integrity':
            checks=[x[0] for x in db.execute('PRAGMA integrity_check')]; violations=list(db.execute('PRAGMA foreign_key_check'))
            r['integrity']=dict(passed=checks==['ok'] and not violations, messages=checks,foreign_key_violations=violations)
        db.rollback()
    r['elapsed_seconds']=time.monotonic()-started
    return r


def compare(a,b):
    if any(a.get(k)!=b.get(k) for k in ('version','database','repository')): raise ValueError('reports must describe the same database and schema')
    seconds=(datetime.fromisoformat(b['utc'])-datetime.fromisoformat(a['utc'])).total_seconds()
    if seconds<=0: raise ValueError('reports must be chronological')
    delta={k:b[k]-a[k] for k in ('observations','database_bytes','wal_bytes','logical_bytes','reusable_bytes')}
    def key(s): return tuple(s.get(k) for k in ('stream_id','device_id','room','metric','unit','source','valid_from_ms','valid_to_ms'))
    old={key(s):s for s in a['streams']}; streams=[]
    for s in b['streams']:
        prev=old.pop(key(s),None); item={k:v for k,v in s.items() if k not in ('quality','count')}
        item['change']='new' if prev is None else 'existing'
        item['count_delta']=s['count']-prev['count'] if prev is not None and 'count' in s and 'count' in prev else None
        item['reception_advanced']=bool(s['latest_received'] and (not prev['latest_received'] or datetime.fromisoformat(s['latest_received'])>datetime.fromisoformat(prev['latest_received']))) if prev is not None else None
        streams.append(item)
    return dict(version=1,mode='compare',database=b['database'],repository=b['repository'],utc=b['utc'],interval_seconds=seconds,delta=delta,net_observations_per_day=delta['observations']*86400/seconds,streams=streams,missing_streams=list(old.values()),operational_table_delta={k:b['operational_tables'][k]-a['operational_tables'][k] for k in a.get('operational_tables',{}) if k in b.get('operational_tables',{})})


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('mode',choices=['quick','detailed','integrity','compare']); p.add_argument('reports',nargs='*'); p.add_argument('--root',default='.'); p.add_argument('--output',type=Path); a=p.parse_args()
    if a.mode=='compare':
        if len(a.reports)!=2: p.error('compare requires two reports')
        r=compare(*(json.loads(Path(x).read_text()) for x in a.reports))
    else:
        if a.reports: p.error('unexpected reports')
        r=assess(a.root,a.mode)
    content=json.dumps(r,indent=2)+'\n'
    if a.output:
        try:
            a.output.parent.mkdir(parents=True, exist_ok=True)
            with a.output.open('x') as f: f.write(content)
        except OSError as exc:
            p.exit(2, f'Cannot write assessment report {a.output}: {exc}\n')
    print(content,end='')
    if r.get('integrity',{}).get('passed') is False: raise SystemExit(1)

if __name__=='__main__': main()
