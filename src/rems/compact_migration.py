"""Offline candidate migration; never changes the source or activates the result."""
import argparse
import itertools
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from contextlib import closing
from .compact_schema import initialize, encode_timestamp, decode_timestamp

COLUMNS = ('id','device_id','room','metric','value','unit','observed_at','received_at','source','quality')
STREAM = ('device_id','room','metric','unit','source')

def check(db):
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('integrity check failed')
    if db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('foreign key check failed')

def schema(db):
    return db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()

def quote(name):
    return '"'+name.replace('"','""')+'"'

def migrate(source, destination):
    start = time.monotonic()
    source, destination = Path(source).resolve(), Path(destination).absolute()
    report = destination.with_name(destination.name+'.migration.json')
    if not source.is_file():
        raise FileNotFoundError(source)
    if os.path.lexists(destination) or os.path.lexists(report):
        raise FileExistsError('destination or report already exists')
    # Temporary files are on the destination filesystem; publication uses exclusive hard links.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.rems-migration-') as tmp:
        snap, candidate = Path(tmp)/'snapshot.db', Path(tmp)/'candidate.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as src, closing(sqlite3.connect(snap)) as old:
            src.backup(old)
            check(old)
            if tuple(r[1] for r in old.execute('PRAGMA table_info(samples)')) != COLUMNS:
                raise ValueError('unsupported samples schema')
            original = schema(old)
            if any(r[0] in ('trigger','view') for r in original):
                raise ValueError('views/triggers require explicit migration review')
            tables = [r[1] for r in original if r[0]=='table' and r[1]!='samples']
            for table in tables:
                if any(r[2]=='samples' for r in old.execute('PRAGMA foreign_key_list('+quote(table)+')')):
                    raise ValueError('foreign key references samples')
            with closing(sqlite3.connect(candidate)) as new:
                old.backup(new)
                new.execute('PRAGMA journal_mode=DELETE')
                new.execute('DROP TABLE samples'); new.commit()
                initialize(new)
                streams, qualities = {}, {}
                count = 0
                with new:
                    for row in old.execute('SELECT * FROM samples ORDER BY id'):
                        i,d,r,m,v,u,o,t,s,q = row
                        key = (d,r,m,u,s)
                        if key not in streams:
                            streams[key] = new.execute('INSERT INTO measurement_streams(device_id,room,metric,unit,source) VALUES (?,?,?,?,?)',key).lastrowid
                        if q not in qualities:
                            qualities[q] = new.execute('INSERT INTO observation_quality(label) VALUES (?)',(q,)).lastrowid
                        new.execute('INSERT INTO observations VALUES (?,?,?,?,?,?)',(i,streams[key],encode_timestamp(o),encode_timestamp(t),v,qualities[q]))
                        count += 1
                new.execute('VACUUM')
                check(new)
                rows = new.execute('''SELECT observation_id,device_id,room,metric,value,unit,observed_at_ms,received_at_ms,source,label FROM observations JOIN measurement_streams USING(stream_id) JOIN observation_quality USING(quality_id) ORDER BY observation_id''')
                reconstructed = ((i,d,r,m,v,u,decode_timestamp(o),decode_timestamp(t),s,q) for i,d,r,m,v,u,o,t,s,q in rows)
                sentinel = object()
                for a,b in itertools.zip_longest(old.execute('SELECT * FROM samples ORDER BY id'),reconstructed,fillvalue=sentinel):
                    if a != b: raise ValueError('measurement equivalence failed')
                if not set(r for r in original if r[2]!='samples').issubset(schema(new)):
                    raise ValueError('operational schema mismatch')
                for table in tables:
                    sql = 'SELECT * FROM '+quote(table)+' ORDER BY rowid'
                    for a,b in itertools.zip_longest(old.execute(sql),new.execute(sql),fillvalue=sentinel):
                        if a != b: raise ValueError('operational data mismatch: '+table)
            result = dict(status='validated_candidate_not_activated',measurements=count,streams=len(streams),operational_tables=len(tables),snapshot_bytes=snap.stat().st_size,candidate_bytes=candidate.stat().st_size,elapsed_seconds=round(time.monotonic()-start,3),measurement_mismatches=0,source=str(source),destination=str(destination))
        audit = Path(tmp)/'report.json'
        audit.write_text(json.dumps(result,indent=2)+'\n')
        # Publish audit first; a failed publication cannot leave an unreported candidate.
        os.link(audit,report)
        try:
            os.link(candidate,destination)
        except BaseException:
            report.unlink()
            raise
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source'); parser.add_argument('destination')
    args=parser.parse_args()
    print(json.dumps(migrate(args.source,args.destination),indent=2))

if __name__=='__main__': main()
