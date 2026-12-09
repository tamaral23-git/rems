"""Read-only comparison of legacy and exact parent lookup on synthetic stores."""
import argparse
import json
import sqlite3
import time
from pathlib import Path
from .derived_repository import parent_start


def probe(path, repeats=1000):
    if repeats < 1: raise ValueError('positive repeats required')
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True) as c:
        c.execute('PRAGMA query_only=ON')
        if c.execute("SELECT count(*) FROM derived_streams WHERE origin!='synthetic'").fetchone()[0]:
            raise ValueError('synthetic store required')
        s,p=c.execute('SELECT stream_id,policy_id FROM derived_windows LIMIT 1').fetchone()
        first,last=c.execute("SELECT min(start_ms),max(start_ms) FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution='5m'",(s,p)).fetchone()
        results=[]
        for label,start in [('first',first),('last',last),('append',last+300000)]:
            for parent in ('1h','1d'):
                prefix='SELECT start_ms FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND '
                variants=[('legacy',prefix+'start_ms<? AND end_ms>?',(s,p,parent,start+300000,start)),('exact',prefix+'start_ms=?',(s,p,parent,parent_start(parent,start)))]
                expected=None
                for name,sql,args in variants:
                    rows=c.execute(sql,args).fetchall()
                    if expected is None: expected=rows
                    elif rows!=expected: raise RuntimeError('lookup mismatch')
                    plan=c.execute('EXPLAIN QUERY PLAN '+sql,args).fetchall()
                    t=time.perf_counter()
                    for _ in range(repeats): c.execute(sql,args).fetchall()
                    results.append(dict(position=label,parent=parent,method=name,mean_ms=(time.perf_counter()-t)*1000/repeats,rows=rows,plan=plan))
        return dict(status='passed',repeats=repeats,results=results)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('database'); p.add_argument('--repeats',type=int,default=1000); p.add_argument('--output',required=True); a=p.parse_args()
    report=probe(a.database,a.repeats)
    with open(a.output,'x') as f: json.dump(report,f,indent=2)
    print(json.dumps(report,indent=2))
