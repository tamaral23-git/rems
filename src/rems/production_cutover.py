"""Explicit offline production cutover. Operator must stop all writers first."""
import argparse
import json
import os
import shlex
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from .cutover_rehearsal import snapshot, rollback
from .compact_migration import migrate, check
from .production_repository import validate


def publish(path, content):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def cutover(root, action, stopped=False):
    if not stopped:
        raise ValueError('stop all REMS writers before proceeding')
    root = Path(root).resolve()
    data = root/'data'; config = root/'config'/'storage.env'
    state = data/'production-storage.json'
    old = data/'rems.sqlite3'
    # Exclusive maintenance lock also prevents concurrent cutover commands.
    lock = data/'production-cutover.lock'
    lock.mkdir()
    try:
        previous = json.loads(state.read_text()) if state.exists() else None
        if action == 'activate':
            if previous or config.exists():
                raise ValueError('existing activation state; review before another cutover')
            source = old
        elif action == 'rollback':
            if not previous or previous['repository'] != 'compact':
                raise ValueError('no recorded compact activation')
            source = Path(previous['database'])
            old = Path(previous['legacy_template'])
            if not config.exists() or config.read_text() != env_text('compact', source):
                raise ValueError('startup configuration differs from recorded activation')
        else:
            raise ValueError('unknown action')
        if not source.is_file(): raise FileNotFoundError(source)
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as db:
            validate(db, 'legacy' if action=='activate' else 'compact'); check(db)
        runs = data/'cutovers'; runs.mkdir(exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix=action+'-', dir=runs))
        snap = run/'source-snapshot.db'; snapshot(source,snap)
        destination = run/('compact.db' if action=='activate' else 'legacy-restored.db')
        result = migrate(snap,destination) if action=='activate' else rollback(snap,old,destination)
        repository = 'compact' if action=='activate' else 'legacy'
        with closing(sqlite3.connect(destination.as_uri()+'?mode=ro',uri=True)) as db:
            validate(db,repository); check(db)
        record = dict(status='configured_not_started', action=action, repository=repository,
                      database=str(destination), legacy_template=str(snap if action=='activate' else old),
                      source=str(source), snapshot=str(snap), utc=datetime.now(timezone.utc).isoformat(), validation=result)
        # Audit first. A partial publication fails closed in the startup script.
        publish(run/'activation.json',json.dumps(record,indent=2)+'\n')
        publish(state,json.dumps(record,indent=2)+'\n')
        publish(config,env_text(repository,destination))
        return record
    finally:
        lock.rmdir()


def env_text(repository, database):
    return 'REMS_REPOSITORY='+shlex.quote(repository)+'\nREMS_DB_PATH='+shlex.quote(str(database))+'\n'


def startup(root):
    root=Path(root); state=root/'data/production-storage.json'; config=root/'config/storage.env'
    if (root/'data/production-cutover.lock').exists(): raise ValueError('maintenance lock exists')
    if state.exists() != config.exists(): raise ValueError('incomplete cutover configuration')
    if state.exists():
        record=json.loads(state.read_text()); path=Path(record['database'])
        if config.read_text()!=env_text(record['repository'],path) or not path.is_file():
            raise ValueError('invalid persistent storage configuration')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['activate','rollback','check-startup']); p.add_argument('--root',default='.'); p.add_argument('--writers-stopped',action='store_true'); a=p.parse_args()
    if a.action=='check-startup': startup(a.root)
    else: print(json.dumps(cutover(a.root,a.action,a.writers_stopped),indent=2))

if __name__=='__main__': main()
