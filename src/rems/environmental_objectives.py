"""Revisioned, observation-only environmental objectives.

The separate SQLite ledger is append-only through this module. It does not
modify source observations, config.json, device schedules or commands.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

FIELDS = {'temperature_c': ((27.5,28.0),-40,60),
          'relative_humidity_pct': ((60.0,62.0),1,100)}
MARKER = 'rems-environmental-objectives-v1'
HISTORY_LIMIT = 30


class Conflict(ValueError):
    pass


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def validate(baseline, *, complete=True):
    if not isinstance(baseline,dict) or set(baseline)-set(FIELDS) or (complete and set(baseline)!=set(FIELDS)):
        raise ValueError('Expected temperature and relative humidity bounds')
    out={}
    for k,(default,lo,hi) in FIELDS.items():
        v=baseline.get(k,default)
        if (not isinstance(v,(list,tuple)) or len(v)!=2 or
            any(type(x) not in (float,int) or not lo<=x<=hi for x in v) or
            not lo<=v[0]<=v[1]<=hi):
            raise ValueError('Invalid '+k+' bounds')
        out[k]=[float(x) for x in v]
    return out


def configured(config):
    base=config.get('joint_analysis',{}).get('baseline',{})
    return validate(base,complete=False), 'configured' if base else 'proposed_reference'


def path(source):
    return Path(str(Path(source).resolve())+'.objectives.sqlite3')


def record(number, baseline, origin, effective_ms, parent):
    payload={'number':number,'baseline':baseline,'origin':origin,
             'effective_ms':effective_ms,'parent_id':parent}
    return {**payload,'id':sha256(encode(payload).encode()).hexdigest()}


def seed(config):
    b,origin=configured(config)
    # No fabricated effective date for the pre-existing reference.
    return record(1,b,origin,None,None)


def decode(row):
    try:
        number,ident,payload=row
        r=json.loads(payload)
        expected=record(r['number'],validate(r['baseline']),r['origin'],r['effective_ms'],r['parent_id'])
        if r!=expected or r['number']!=number or r['id']!=ident:
            raise ValueError('Objective revision integrity mismatch')
        return r
    except (KeyError,TypeError,OverflowError) as exc:
        raise ValueError('Invalid objective revision') from exc


def verify(db):
    row=db.execute('SELECT marker FROM objective_metadata').fetchone()
    if row!=(MARKER,):
        raise ValueError('Invalid environmental objective ledger')


def read(db):
    row=db.execute('SELECT number,id,payload FROM objective_revision ORDER BY number DESC LIMIT 1').fetchone()
    if row is None:
        raise ValueError('Empty environmental objective ledger')
    return decode(row)


def read_only(p):
    db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=3)
    db.execute('PRAGMA query_only=ON')
    return db


def current(source,config):
    p=path(source)
    if not p.exists():
        if config.get('_environmental_objective_store_required'):raise ValueError('Objective store missing')
        return seed(config)
    with closing(read_only(p)) as db:
        verify(db)
        return read(db)


def status(source,config):
    p=path(source)
    if not p.exists():
        if config.get('_environmental_objective_store_required'):raise ValueError('Objective store missing')
        r=seed(config)
        return {'current':r,'history':[r],'persisted':False,'authority':'observation_only'}
    with closing(read_only(p)) as db:
        db.execute('BEGIN')
        verify(db)
        rows=[decode(row) for row in db.execute('SELECT number,id,payload FROM objective_revision ORDER BY number DESC LIMIT ?', (HISTORY_LIMIT,))]
        if not rows:
            raise ValueError('Empty environmental objective ledger')
        return {'current':rows[0],'history':rows,'persisted':True,'authority':'observation_only',
                'history_has_more':rows[0]['number']>len(rows)}


def write(source,config,*,expected=None,baseline=None,clock=lambda:int(time.time()*1000)):
    # Never create beside an absent observation source.
    if not Path(source).is_file():
        raise ValueError('Observation source unavailable')
    p=path(source)
    existed=p.exists()
    if baseline is not None:
        if not existed and config.get('_environmental_objective_store_required'):
            raise ValueError('Objective store missing; operator recovery required')
        baseline=validate(baseline)
        if not isinstance(expected,str) or len(expected)!=64:
            raise ValueError('Expected objective revision is required')
        if not p.exists() and expected!=seed(config)['id']:
            raise Conflict('Objectives changed; reload before saving')
    with closing(sqlite3.connect(p,timeout=5)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                if existed:raise ValueError('Existing objective store is empty; operator recovery required')
                db.execute('CREATE TABLE objective_metadata(marker TEXT PRIMARY KEY)')
                db.execute('CREATE TABLE objective_revision(number INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)')
                for verb in ('UPDATE','DELETE'):
                    db.execute(f"CREATE TRIGGER objective_no_{verb.lower()} BEFORE {verb} ON objective_revision BEGIN SELECT RAISE(ABORT,'append-only objective history'); END")
                db.execute('INSERT INTO objective_metadata VALUES(?)',(MARKER,))
                r=seed(config)
                db.execute('INSERT INTO objective_revision VALUES(?,?,?)',(r['number'],r['id'],encode(r)))
            verify(db)
            r=read(db)
            if baseline is None:
                return r
            if r['id']!=expected:
                raise Conflict('Objectives changed; reload before saving')
            if baseline==r['baseline']:
                return r
            now=clock()
            if type(now) is not int or now<=0 or (r['effective_ms'] is not None and now<r['effective_ms']):
                raise ValueError('Objective clock moved backward')
            next_r=record(r['number']+1,baseline,'operator',now,r['id'])
            db.execute('INSERT INTO objective_revision VALUES(?,?,?)',(next_r['number'],next_r['id'],encode(next_r)))
            return next_r


@contextmanager
def publication_guard(source,expected_id):
    """Keep the current objective stable during the short forecast commit."""
    p=path(source)
    if not p.exists():
        yield expected_id is None
        return
    with closing(read_only(p)) as db:
        db.execute('BEGIN')
        verify(db)
        yield read(db)['id']==expected_id
        db.rollback()


def snapshot_config(source,config):
    """Resolve once per computation. An already pinned snapshot is immutable.

    Offline databases without an objective ledger keep the supplied config,
    preserving the pre-E5 benchmark/replay behavior.
    """
    if '_environmental_objective_snapshot' in config:
        return config
    if not path(source).exists() and not config.get('_environmental_objective_store_required'):
        return config
    r=current(source,config)
    return {**config,'_environmental_objective_snapshot':r,
            'joint_analysis':{**config.get('joint_analysis',{}),'baseline':r['baseline']}}
