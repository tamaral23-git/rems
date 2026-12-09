"""Offline cutover rehearsal. Never activates a database or contacts equipment."""
import argparse
import itertools
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from .compact_migration import migrate, check, schema, quote
from .compact_schema import decode_timestamp
from .production_repository import validate, COMPACT_TABLES


def snapshot(source, destination):
    source, destination = Path(source).resolve(), Path(destination)
    if not source.is_file():
        raise FileNotFoundError(source)
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        candidate = Path(tmp)/'snapshot.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as a, closing(sqlite3.connect(candidate)) as b:
            a.backup(b)
            b.execute('PRAGMA journal_mode=DELETE')
            check(b)
        os.link(candidate, destination)


def observations(db):
    for i,d,r,m,v,u,o,t,s,q in db.execute('''SELECT observation_id,device_id,room,metric,value,unit,observed_at_ms,received_at_ms,source,label FROM observations JOIN measurement_streams USING(stream_id) JOIN observation_quality USING(quality_id) ORDER BY observation_id'''):
        yield i,d,r,m,v,u,decode_timestamp(o),decode_timestamp(t),s,q


def equal(a,b):
    sentinel=object()
    return all(x==y for x,y in itertools.zip_longest(a,b,fillvalue=sentinel))


def rollback(source, template, destination):
    """Reconstruct from compact snapshot; template supplies original samples DDL only."""
    destination=Path(destination).absolute()
    report=destination.with_name(destination.name+'.rollback.json')
    if any(os.path.lexists(p) for p in (destination,report)):
        raise FileExistsError('destination or report exists')
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        snap,new=Path(tmp)/'compact.db',Path(tmp)/'legacy.db'
        snapshot(source,snap)
        with closing(sqlite3.connect(Path(template).resolve().as_uri()+'?mode=ro',uri=True)) as original, closing(sqlite3.connect(snap)) as a, closing(sqlite3.connect(new)) as b:
            validate(original,'legacy'); validate(a,'compact')
            ddl=[r for r in schema(original) if r[2]=='samples']
            if any(r[0] not in ('table','index') for r in ddl):
                raise ValueError('unsupported legacy measurement schema')
            operational=[r for r in schema(a) if r[2] not in COMPACT_TABLES]
            if any(r[0] in ('trigger','view') for r in schema(a)):
                raise ValueError('views/triggers require review')
            tables=[r[1] for r in operational if r[0]=='table']
            for table in tables:
                if any(r[2] in COMPACT_TABLES for r in a.execute('PRAGMA foreign_key_list('+quote(table)+')')):
                    raise ValueError('operational foreign key references compact tables')
            a.backup(b)
            with b:
                for table in ('observations','measurement_streams','observation_quality','compact_schema_version'):
                    b.execute('DROP TABLE '+quote(table))
                for r in sorted(ddl,key=lambda r:r[0]!='table'):
                    b.execute(r[3])
                b.executemany('INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)',observations(a))
            b.execute('VACUUM'); check(b); validate(b,'legacy')
            if not equal(observations(a),b.execute('SELECT * FROM samples ORDER BY id')):
                raise ValueError('rollback measurement mismatch')
            count=b.execute('SELECT count(*) FROM samples').fetchone()[0]
            if set(schema(b)) != set(operational+ddl):
                raise ValueError('rollback schema mismatch')
            for table in tables:
                sql='SELECT * FROM '+quote(table)+' ORDER BY rowid'
                if not equal(a.execute(sql),b.execute(sql)):
                    raise ValueError('rollback operational mismatch: '+table)
            result=dict(status='validated_rollback_not_activated',measurements=count,operational_tables=len(tables),measurement_mismatches=0,operational_mismatches=0)
        audit=Path(tmp)/'audit.json'; audit.write_text(json.dumps(result,indent=2)+'\n')
        os.link(audit,report)
        try: os.link(new,destination)
        except BaseException:
            report.unlink(); raise
    return result


def rehearse(source, directory):
    directory=Path(directory); directory.mkdir(exist_ok=False)
    old,new,restored=[directory/n for n in ('legacy-snapshot.db','compact.db','legacy-restored.db')]
    snapshot(source,old)
    forward=migrate(old,new)
    with closing(sqlite3.connect(new)) as db:
        validate(db,'compact'); db.execute('PRAGMA journal_mode=WAL'); db.execute('PRAGMA foreign_keys=ON')
        with db:
            row=db.execute('SELECT stream_id,observed_at_ms,received_at_ms,value,quality_id FROM observations ORDER BY observation_id DESC LIMIT 1').fetchone()
            if row is None: raise ValueError('empty source')
            db.execute('INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id) VALUES (?,?,?,?,?)',row)
            db.execute('CREATE TABLE rehearsal_audit (id INTEGER PRIMARY KEY, note TEXT NOT NULL)')
            db.execute("INSERT INTO rehearsal_audit VALUES (1,'simulated post-cutover record')")
        reverse=rollback(new,old,restored)
    if reverse['measurements']!=forward['measurements']+1: raise ValueError('post-cutover count mismatch')
    result=dict(status='passed',forward=forward,reverse=reverse,simulated_new_observations=1,simulated_operational_records=1)
    (directory/'rehearsal.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('source'); p.add_argument('new_rehearsal_directory'); args=p.parse_args()
    print(json.dumps(rehearse(args.source,args.new_rehearsal_directory),indent=2))

if __name__=='__main__': main()
