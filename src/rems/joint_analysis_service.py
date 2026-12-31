"""Cached E4.2b reports, independent of commands and live collection."""
import argparse
from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path
import time

from .frigidaire_analysis import MAX_RUNS, millis
from .frigidaire_analysis_service import (
    PRESETS, MAX_PAGE, cache_path as frig_cache_path, publish, failure, read_snapshot
)
from .joint_analysis import VERSION, analyze, policy
from .scientific_engine import writer_lock
from . import environmental_objectives as objectives
import sqlite3

LOG=logging.getLogger(__name__)


def enabled(config):
    return config.get('joint_analysis',{}).get('enabled',True) is True


def cache_path(db_path):
    return Path(str(Path(db_path).resolve())+'.joint-analysis.sqlite3')


def source_key(db_path,config):
    p=Path(db_path).resolve(strict=True);st=p.stat()
    info={'path':str(p),'dev':st.st_dev,'inode':st.st_ino,'policy':policy(objectives.snapshot_config(db_path,config))}
    return hashlib.sha256(json.dumps(info,sort_keys=True,allow_nan=False).encode()).hexdigest()


def cached(db_path,config,hours=24,*,offset=None,limit=100,revision=None,now_ms=None):
    if type(hours) is not int or hours not in PRESETS:raise ValueError('hours must be 24, 168 or 672')
    if offset is not None and (type(offset) is not int or not 0<=offset<=MAX_RUNS or type(limit) is not int or not 1<=limit<=MAX_PAGE):
        raise ValueError('invalid page')
    base={'hours':hours,'version':VERSION,'authority':'read_only_observational','refresh_seconds':PRESETS[hours]}
    if not enabled(config):return {**base,'status':'disabled'}
    try:
        pinned=objectives.snapshot_config(db_path,config)
        key=source_key(db_path,pinned)
        base['policy']=policy(pinned)
    except (OSError,ValueError,sqlite3.Error):return {**base,'status':'unavailable','reason':'Joint meter mapping or source unavailable'}
    return read_snapshot(cache_path(db_path),key,base,hours,offset=offset,limit=limit,revision=revision,now_ms=now_ms)


def refresh(db_path,config,hours):
    if hours not in PRESETS:raise ValueError('unsupported cache preset')
    if not enabled(config):raise ValueError('analysis disabled')
    pinned=objectives.snapshot_config(db_path,config)
    key=source_key(db_path,pinned);path=cache_path(db_path)
    # E4.2a uses the Frigidaire sidecar writer lock. Share that lock so two
    # heavy window jobs cannot contend; additionally protect the joint sidecar.
    with writer_lock(frig_cache_path(db_path)),writer_lock(path):
        try:
            result=analyze(db_path,pinned,hours)
            if key!=source_key(db_path,config):raise ValueError('source changed during analysis')
            rev=publish(path,key,result)
            LOG.info('Joint analysis %sh: %s, %.2fh common coverage, %.3fs',hours,result['status'],
                     result['coverage']['observed_hours'],result['provenance']['elapsed_seconds'])
            return rev
        except Exception as exc:
            failure(path,key,hours,exc)
            raise


def serve(db_path,config,stop,*,initial_delay=75,tick=60):
    if not enabled(config) or stop.wait(initial_delay):return
    try:source_key(db_path,config)
    except (OSError,ValueError,sqlite3.Error):
        LOG.info('Joint analysis unavailable; will retry after configuration or store recovery')
    last={};active_key=None
    while not stop.is_set():
        now=time.time()
        try:
            key=source_key(db_path,config)
            if key!=active_key:
                last.clear();active_key=key
            for hours,interval in PRESETS.items():
                snap=cached(db_path,config,hours,offset=0,limit=1)
                ts=max(last.get(hours,0),(snap.get('last_attempt_ms') or 0)/1000)
                if ts==0 or now-ts>=interval or now<ts:
                    try:refresh(db_path,config,hours)
                    except BlockingIOError:raise
                    except Exception:
                        last[hours]=now
                        raise
                    last[hours]=now
                    break
        except BlockingIOError:LOG.info('Scientific analysis already running; joint analysis deferred')
        except Exception:LOG.exception('Joint scientific analysis failed; collection/control independent')
        stop.wait(tick)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=24)
    p.add_argument('--end',help='ISO timestamp with timezone, offline analysis only')
    p.add_argument('--output',help='New full JSON report, use data/investigations/E4/')
    p.add_argument('--refresh',action='store_true')
    p.add_argument('--status',action='store_true')
    a=p.parse_args();cfg=json.loads(Path(a.config).read_text())
    if a.status:
        if a.refresh or a.end or a.output:p.error('--status is cache-only')
        print(json.dumps(cached(a.db,cfg,a.hours),indent=2,allow_nan=False));return
    if a.refresh:
        if a.end or a.output:p.error('--refresh only publishes current cached presets')
        print(json.dumps({'revision':refresh(a.db,cfg,a.hours),'hours':a.hours},indent=2));return
    end=millis(datetime.fromisoformat(a.end.replace('Z','+00:00'))) if a.end else None
    # Explicit offline computation also shares the E4.2a lock; no control.
    with writer_lock(frig_cache_path(a.db)):
        result=analyze(a.db,cfg,a.hours,end_ms=end)
    if a.output:
        dest=Path(a.output);dest.parent.mkdir(parents=True,exist_ok=True)
        with dest.open('x') as f:json.dump(result,f,indent=2,allow_nan=False)
    print(json.dumps({k:v for k,v in result.items() if k not in ('runs','response_detail')},indent=2,allow_nan=False))


if __name__=='__main__':main()
