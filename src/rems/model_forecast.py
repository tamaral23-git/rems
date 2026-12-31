"""E4.5a: prospective, observation-only hourly room forecasts.

Separate append-only ledger. No schedules, command dispatch, web server or
production writes. Historical training is not a prospective prediction.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import resource
import sqlite3
import time
import zlib

from . import model_adaptive as a, model_conditions as c, model_multivariable as m
from .joint_analysis import policy, MAX_ROWS
from . import observation_pairing as pairing
from . import environmental_objectives as objectives
from .production_repository import validate

VERSION = 'shadow-forecast-v1'  # persisted protocol identity; do not rename
DEFAULT_LEDGER = 'data/investigations/E4/environmental_forecasts.sqlite3'
LEGACY_LEDGER = 'data/investigations/E4/shadow_forecasts.sqlite3'
TRAIN_HOURS = 672
REFRESH = 24*m.HOUR
MAX_MODEL_AGE = 26*m.HOUR
GRACE = 15*m.MINUTE
MAX_DELAY = 30_000
MAX_CATCHUP = 48*m.HOUR
LIVE_ROWS = 100_000
MAX_PENDING_BATCH = 512
RETRY = 15*m.MINUTE
MARKER = 'rems-shadow-v1'


class Cancelled(Exception):
    """Cooperative cancellation requested by the owning REMS application."""


def check_stop(stop):
    if stop is not None and stop.is_set():
        raise Cancelled()
SCHEMA = """
CREATE TABLE metadata(marker TEXT PRIMARY KEY, source_identity TEXT NOT NULL);
CREATE TABLE revision(
 id TEXT PRIMARY KEY, cutoff_ms INTEGER NOT NULL, trained_ms INTEGER NOT NULL,
 spec_hash TEXT NOT NULL, payload BLOB NOT NULL);
CREATE TABLE issue(
 id INTEGER PRIMARY KEY, room TEXT NOT NULL, hour_ms INTEGER NOT NULL,
 asof_ms INTEGER NOT NULL, issued_ms INTEGER NOT NULL, revision_id TEXT NOT NULL REFERENCES revision(id),
 evidence BLOB NOT NULL, UNIQUE(room,hour_ms),
 CHECK(hour_ms<=asof_ms AND asof_ms<=issued_ms));
CREATE TABLE forecast(
 issue_id INTEGER NOT NULL REFERENCES issue(id),
 horizon INTEGER NOT NULL CHECK(horizon IN(30,60,120,240)),
 due_ms INTEGER NOT NULL, close_ms INTEGER NOT NULL, prediction TEXT NOT NULL,
 PRIMARY KEY(issue_id,horizon));
CREATE INDEX forecast_close ON forecast(close_ms);
CREATE TABLE outcome(
 issue_id INTEGER NOT NULL, horizon INTEGER NOT NULL, scored_ms INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN('qualified','unavailable','expired')),
 detail TEXT NOT NULL, PRIMARY KEY(issue_id,horizon),
 FOREIGN KEY(issue_id,horizon) REFERENCES forecast(issue_id,horizon));
CREATE INDEX issue_issued ON issue(issued_ms);
"""


def utc_ms():
    return m.millis(datetime.now(timezone.utc))


def encode(x):
    return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)


def digest(x):
    return hashlib.sha256(encode(x).encode()).hexdigest()


def pack(x):
    return zlib.compress(encode(x).encode(),6)


def unpack(x):
    return json.loads(zlib.decompress(x))


def path_identity(path):
    p=Path(path).resolve(strict=True)
    st=p.stat()
    return digest([str(p),st.st_dev,st.st_ino])


def default_ledger(root='.'):
    """Keep any pre-rename scientific history; never silently fork a ledger."""
    new=Path(root)/DEFAULT_LEDGER
    old=Path(root)/LEGACY_LEDGER
    present=lambda path:path.exists() or path.is_symlink()
    if present(old) and present(new):
        raise ValueError('Both previous and current forecast ledgers exist; review paths before collecting')
    return old if present(old) else new


def verify_paths(source,ledger):
    source=Path(source).resolve(strict=True)
    ledger=Path(ledger).resolve()
    if source==ledger or (ledger.exists() and source.samefile(ledger)):
        raise ValueError('Forecast ledger must be separate from production source')
    if any(str(ledger)==str(source)+suffix for suffix in ('-wal','-shm','-journal')):
        raise ValueError('Forecast ledger cannot be a production SQLite sidecar')
    return source,ledger


def open_ledger(path, identity, readonly=False):
    """Refuse non-ledger databases before writing; bind to a single source."""
    path=Path(path)
    if readonly:
        db=sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=5)
    else:
        path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(path,timeout=5)
    try:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA recursive_triggers=ON')
        if readonly:
            db.execute('PRAGMA query_only=ON')
        names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        expected={'metadata','revision','issue','forecast','outcome'}
        if not names and not readonly:
            # All schema and marker created atomically.
            db.executescript('BEGIN IMMEDIATE;'+SCHEMA)
            db.execute('INSERT INTO metadata VALUES (?,?)',(MARKER,identity))
            for table in expected:
                for operation in ('UPDATE','DELETE'):
                    db.execute(f"""CREATE TRIGGER protect_{table}_{operation.lower()}
                        BEFORE {operation} ON {table} BEGIN
                        SELECT RAISE(ABORT,'shadow records are append-only'); END""")
            db.commit()
        elif names not in (expected,expected|{'worker_sample'}):
            raise ValueError('Not a supported forecast ledger; refusing to modify it')
        if [tuple(r) for r in db.execute('SELECT * FROM metadata')]!=[(MARKER,identity)]:
            raise ValueError('Forecast ledger source identity mismatch; use a new ledger')
        return db
    except Exception:
        db.close()
        raise


def read_source(source,config,start,end,limit,*,stop=None):
    check_stop(stop)
    with closing(sqlite3.connect(Path(source).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+20
        db.set_progress_handler(lambda:int(time.monotonic()>deadline or (stop is not None and stop.is_set())),10000)
        db.execute('BEGIN')
        validate(db,'compact')
        spec,reader,indoor,weather,meters,cloud=c.read_inputs(db,config,start,end,limit)
        db.rollback()
    return spec,reader,indoor,weather,meters,cloud


def spec_hash(spec):
    # Price and other unrelated UI settings do not change the forecast.
    f=spec['frigidaire']
    return digest({'baseline':spec['baseline'],'fans':spec['fans'],
        'room_sensors':f['room_sensors'],'outdoor_device_id':f['outdoor_device_id'],
        'frigidaire_device':f['device_id'],'frigidaire_meter':f['meter_device_id'],
        'meter_bounds':[f['mapping_declared_effective_from_ms'],f['mapping_declared_effective_until_ms']],
        'version':VERSION,'candidate_version':a.VERSION,'room_pairing':pairing.METHOD,
        **({'objective_revision':spec['objective_revision']['id']} if spec.get('objective_revision') else {})})


def room_streams(spec,reader,room):
    sensor=spec['frigidaire']['room_sensors'][room]
    result={r['metric']:r['stream_id'] for r in reader.receipts
            if r['device_id']==sensor['device_id'] and r['source']==sensor['source']
            and r['metric'] in ('temperature_c','relative_humidity_pct')}
    return {'sensor':sensor,'streams':result}


def training_horizon(series,issues,h,start,cutoff,cuts,*,stop=None):
    """E4.4d gate and calibration without a retroactively invented holdout."""
    folds=[]; evidence=hashlib.sha256(); partitions=[]
    def collect(begin,end,asof):
        check_stop(stop)
        rows,rejected=a.labels(series,issues,h,begin,end,asof)
        for r in rows:
            evidence.update(encode([r['clock_start_ms'],r['issue_ms'],r['initial_pair'],
                                    r['target_pair'],r['features'],r['conditions']]).encode())
            evidence.update(b'\n')
        partitions.append({'begin_ms':begin,'end_ms':end,'asof_ms':asof,
                           'windows':len(rows),'rejected':rejected})
        return rows
    for left,right in zip(cuts[:-1],cuts[1:]):
        train=collect(start,left,left-1); val=collect(left,right,right-1)
        a.predict_bank(a.fit_bank(train),val); folds.append(val)
    selection=a.select(folds)
    train=collect(start,cuts[-1],cuts[-1]-1)
    cal=collect(cuts[-1],cutoff,cutoff-1)
    a.predict_bank(a.fit_bank(train),cal)
    for r in cal:
        a.route(r,selection)
    bands=a.calibration(cal)
    final=collect(start,cutoff,cutoff-1)
    return {'bank':a.fit_bank(final),'selection':selection,'calibration':bands,
            'partitions':partitions,'qualified_rows_sha256':evidence.hexdigest()}


def train_revision(source,config,cutoff,*,stop=None):
    config=objectives.snapshot_config(source,config)
    start=cutoff-TRAIN_HOURS*m.HOUR
    tic=time.monotonic()
    spec,reader,indoor,weather,meters,cloud=read_source(source,config,start,cutoff-1,MAX_ROWS,stop=stop)
    cuts=a.boundaries(start,cutoff)
    rooms={}
    for room,series in indoor.items():
        issues=[]
        for clock in range(start,cutoff-m.ROOM_MATCH,m.HOUR):
            check_stop(stop)
            r=c.issue_record(series,weather,meters,cloud,clock,spec['baseline'])
            if r is not None:
                issues.append(r)
        rooms[room]={'sensor':room_streams(spec,reader,room),'historical_issues':len(issues),
                     'horizons':{str(h):training_horizon(series,issues,h,start,cutoff,cuts,stop=stop)
                                 for h in c.HORIZONS}}
    return {'version':VERSION,'start_ms':start,'cutoff_ms':cutoff,'spec_hash':spec_hash(spec),
            'baseline':spec['baseline'],'room_pairing':pairing.METHOD,
            'objective_revision':spec.get('objective_revision'),'fold_boundaries_ms':cuts,'source_rows':reader.rows,
            'source_receipts':reader.receipts,'rooms':rooms,
            'elapsed_seconds':round(time.monotonic()-tic,3),
            'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def live_row(series,weather,meters,cloud,asof,baseline):
    hour=asof//m.HOUR*m.HOUR
    if asof-hour>=m.ROOM_MATCH:
        return None
    initial=series.latest(asof,m.ISSUE_MAX_AGE)
    if initial is None or initial['at']<hour:
        return None
    return c.issue_features(series,weather,meters,cloud,hour,asof,initial,baseline)


def produce(row,horizon):
    r=dict(row)
    a.predict_bank(horizon['bank'],[r]); a.route(r,horizon['selection'])
    a.intervals(r,horizon['calibration'])
    return {'predictions':{p:r['predictions'][p] for p in ('persistence',*a.POLICIES)},
            'routes':r['routes'],'intervals':r['intervals']}


def pending(db,now):
    return db.execute("""SELECT f.*,i.room,i.issued_ms,i.evidence FROM forecast f
      JOIN issue i ON i.id=f.issue_id LEFT JOIN outcome o USING(issue_id,horizon)
      WHERE o.issue_id IS NULL AND f.close_ms<=? ORDER BY f.close_ms LIMIT ?""",
      (now,MAX_PENDING_BATCH)).fetchall()


def score(db,source,config,clock,*,stop=None):
    check_stop(stop)
    now=clock()
    rows=pending(db,now)
    if not rows:
        return Counter()
    expired=[r for r in rows if r['close_ms']<now-MAX_CATCHUP]
    ready=[r for r in rows if r['close_ms']>=now-MAX_CATCHUP]
    results=[]
    # No unbounded read during recovery from a long VM outage.
    for r in expired:
        results.append((r,'expired',{'reason':'evaluation_catchup_limit'}))
    if ready:
        start=min(unpack(r['evidence'])['start_ms'] for r in ready)
        spec,reader,indoor,*_=read_source(source,config,start,now,LIVE_ROWS,stop=stop)
        # Old issues keep their frozen exact-timestamp evaluation protocol.
        # Reuse the same receipt-aware source streams, not another DB scan.
        legacy={}
        for r in ready:
            check_stop(stop)
            evid=unpack(r['evidence'])
            method=evid.get('room_pairing',pairing.LEGACY)
            room=r['room']
            if method==pairing.LEGACY and room not in legacy:
                legacy[room]=m.Pairs(*indoor[room].streams)
            if method not in (pairing.LEGACY,pairing.METHOD):
                raise ValueError('Unknown issue pairing protocol')
            if evid['sensor']!=room_streams(spec,reader,r['room']):
                y,why=None,'sensor_mapping_changed'
            else:
                y,why=c.label(legacy[room] if method==pairing.LEGACY else indoor[room],{'issue_ms':r['issued_ms'],
                    'start_ms':evid['start_ms']},r['horizon'],r['close_ms'])
            results.append((r,'qualified' if y else 'unavailable',y or {'reason':why}))
    check_stop(stop)
    scored=clock()
    if scored<now:
        raise ValueError('Clock moved backward during outcome evaluation')
    with db:
        for r,status,detail in results:
            db.execute('INSERT INTO outcome VALUES(?,?,?,?,?)',
                       (r['issue_id'],r['horizon'],scored,status,encode(detail)))
    return Counter(s for _,s,_ in results)


def latest_revision(db):
    return db.execute('SELECT * FROM revision ORDER BY cutoff_ms DESC,trained_ms DESC LIMIT 1').fetchone()


def issue(db,source,config,revision,clock,*,stop=None):
    config=objectives.snapshot_config(source,config)
    check_stop(stop)
    asof=clock()
    hour=asof//m.HOUR*m.HOUR
    if asof-hour>=m.ROOM_MATCH or revision['trained_ms']>asof or asof-revision['cutoff_ms']>MAX_MODEL_AGE:
        return 0
    already={r[0] for r in db.execute('SELECT room FROM issue WHERE hour_ms=?',(hour,))}
    if already==set(m.ROOMS):
        return 0
    last=db.execute('SELECT MAX(issued_ms) FROM issue').fetchone()[0]
    if last is not None and asof<last:
        return 0
    spec,reader,indoor,weather,meters,cloud=read_source(source,config,asof-m.HOUR,asof,LIVE_ROWS,stop=stop)
    if spec_hash(spec)!=revision['spec_hash']:
        return 0
    trained=unpack(revision['payload'])
    candidates=[]
    for room in m.ROOMS:
        if room in already:
            continue
        sensor=room_streams(spec,reader,room)
        if sensor!=trained['rooms'][room]['sensor']:
            continue
        row=live_row(indoor[room],weather,meters,cloud,asof,spec['baseline'])
        if row is None:
            continue
        predictions={h:{**produce(row,trained['rooms'][room]['horizons'][str(h)]),
                        'room_pairing':pairing.METHOD,
                        'objective_revision_id':(spec.get('objective_revision') or {}).get('id')} for h in c.HORIZONS}
        candidates.append((room,row['start_ms'],pack({**row,'sensor':sensor,'room_pairing':pairing.METHOD,'objective_revision':spec.get('objective_revision')}),
                           {h:encode(p) for h,p in predictions.items()}))
    check_stop(stop)
    with objectives.publication_guard(source,(spec.get('objective_revision') or {}).get('id')) as still_current:
        if not still_current:
            return 0
        published=clock()
        effective=(spec.get('objective_revision') or {}).get('effective_ms')
        if effective is not None and published<effective:return 0
        if not asof<=published<=asof+MAX_DELAY or published>=hour+m.ROOM_MATCH:
            return 0
        count=0
        with db:
            for room,start,evidence,predictions in candidates:
                if published-start>m.ISSUE_MAX_AGE:
                    continue
                # issue_ms in the feature evidence is the previously declared
                # receipt cutoff. Target times use actual publication time.
                ident=db.execute('INSERT INTO issue(room,hour_ms,asof_ms,issued_ms,revision_id,evidence) VALUES(?,?,?,?,?,?)',
                    (room,hour,asof,published,revision['id'],evidence)).lastrowid
                for h,p in predictions.items():
                    due=published+h*m.MINUTE
                    db.execute('INSERT INTO forecast VALUES(?,?,?,?,?)',
                               (ident,h,due,due+c.TOL+GRACE,p))
                    count+=1
        return count


def tick(db,source,config,clock=utc_ms,*,train=True,stop=None):
    tic=time.monotonic()
    results={'outcomes':dict(score(db,source,config,clock,stop=stop)),'issued':0,'trained':False}
    rev=latest_revision(db); now=clock(); cutoff=now//m.HOUR*m.HOUR
    config=objectives.snapshot_config(source,config)
    spec=spec_hash(policy(config))
    stale=(rev is None or rev['spec_hash']!=spec or now-rev['cutoff_ms']>=REFRESH)
    if stale and train:
        check_stop(stop)
        # Existing scientific engine single-writer lock prevents concurrent
        # expensive benchmark/cache work. Not held during normal live ticks.
        try:
            with m.writer_lock(m.cache_path(source)):
                payload=train_revision(source,config,cutoff,stop=stop)
            check_stop(stop)
            trained=clock()
            if trained<now:
                raise ValueError('Clock moved backward during training')
            revision_id=digest(payload)
            with db:
                db.execute('INSERT INTO revision VALUES(?,?,?,?,?)',
                           (revision_id,cutoff,trained,spec,pack(payload)))
            rev=latest_revision(db); results['trained']=True
            results['source_rows']=payload['source_rows']
            results['training_elapsed_seconds']=payload['elapsed_seconds']
        except BlockingIOError:
            results['training_deferred']='scientific_worker_busy'
    if rev is not None and rev['spec_hash']==spec:
        results['issued']=issue(db,source,config,rev,clock,stop=stop)
    results['revision_id']=rev['id'] if rev else None
    results['elapsed_seconds']=round(time.monotonic()-tic,3)
    results['peak_rss_kib']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return results


def summary(db,hours=168,clock=utc_ms):
    now=clock(); start=now-hours*m.HOUR
    rows=db.execute("""SELECT f.*,i.room,i.issued_ms,i.revision_id,o.status,o.detail
       FROM issue i JOIN forecast f ON i.id=f.issue_id
       LEFT JOIN outcome o USING(issue_id,horizon)
       WHERE i.issued_ms>=? AND i.issued_ms<=? ORDER BY i.issued_ms DESC""",(start,now))
    counts=Counter(); reasons=Counter(); groups=defaultdict(list); latest={}
    cohorts={}; active=None
    for r in rows:
        status=r['status'] or 'pending'
        counts[status]+=1
        key=r['room'],r['horizon']
        pred=json.loads(r['prediction'])
        method=pred.get('room_pairing',pairing.LEGACY)
        if active is None: active=method
        cohort=cohorts.setdefault(method,{'counts':Counter(),'reasons':Counter(),'metrics':[]})
        cohort['counts'][status]+=1
        if key not in latest:
            latest[key]={'room':key[0],'horizon_minutes':key[1],
                         'issued_ms':r['issued_ms'],'due_ms':r['due_ms'],'status':status,
                         'revision_id':r['revision_id'],**pred}
        if status in ('unavailable','expired'):
            reason=json.loads(r['detail'])['reason']
            reasons[reason]+=1
            cohort['reasons'][reason]+=1
        if status=='qualified':
            actual=json.loads(r['detail'])['actual']
            groups[(method,*key)].append((pred,actual))
    for (method,room,h),pairs in sorted(groups.items()):
        for k,field in enumerate(m.FIELDS):
            baseline=sum(abs(p['predictions']['persistence'][k]-y[k]) for p,y in pairs)/len(pairs)
            for p in a.POLICIES:
                error=sum(abs(x['predictions'][p][k]-y[k]) for x,y in pairs)/len(pairs)
                learned=sum(x['routes'][p][k]['effective']!='persistence' for x,_ in pairs)
                intervals=[(x['intervals'][p][k],y[k]) for x,y in pairs if x['intervals'][p][k] is not None]
                cohorts[method]['metrics'].append({'room':room,'horizon_minutes':h,'metric':field,'policy':p,
                    'qualified':len(pairs),'learned':learned,'mae':error,
                    'persistence_mae':baseline,'skill':a.skill(baseline,error),
                    'interval_n':len(intervals),
                    'coverage_pct':100*sum(i['lower']<=y<=i['upper'] for i,y in intervals)/len(intervals) if intervals else None,
                    'mean_width':sum(i['upper']-i['lower'] for i,_ in intervals)/len(intervals) if intervals else None})
    rev=latest_revision(db)
    revision={k:rev[k] for k in ('id','cutoff_ms','trained_ms','spec_hash')} if rev else None
    if rev:
        p=unpack(rev['payload'])
        revision.update(historical_issues={k:v['historical_issues'] for k,v in p['rooms'].items()},
                        source_rows=p['source_rows'],baseline=p['baseline'],room_pairing=p.get('room_pairing',pairing.LEGACY),
                        objective_revision=p.get('objective_revision'))
    return {'version':VERSION,'authority':'observation_only','period_hours':hours,
            'issued_room_horizons':sum(counts.values()),'outcome_counts':dict(counts),
            'unavailable_or_expired_reasons':dict(reasons),'latest_revision':revision,
            'latest_forecasts':list(latest.values()),'active_pairing':active,'cohorts':cohorts,
            'metrics':cohorts[active]['metrics'] if active else []}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True)
    parser.add_argument('--config',default='config/config.json')
    parser.add_argument('--ledger',help='Explicit forecast ledger; defaults to existing prior ledger or new environmental_forecasts.sqlite3')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--watch',action='store_true',help='Check every minute; foreground, Ctrl-C to stop')
    mode.add_argument('--status',action='store_true',help='Read-only recent forecast verification')
    parser.add_argument('--hours',type=int,default=168,choices=(24,168,672),help='Status period')
    args=parser.parse_args()
    try:
        source,ledger=verify_paths(args.db,args.ledger or default_ledger())
        identity=path_identity(source)
        if args.status:
            if not ledger.exists():
                print(encode({'status':'not_started','authority':'observation_only'}))
                return
            with closing(open_ledger(ledger,identity,readonly=True)) as db:
                print(json.dumps(summary(db,args.hours),indent=2,allow_nan=False))
            return
        ledger.parent.mkdir(parents=True,exist_ok=True)
        with m.writer_lock(ledger),closing(open_ledger(ledger,identity)) as db:
            next_training=0
            if args.watch:
                print(encode({'status':'watch_started','authority':'observation_only',
                              'timestamp':m.stamp(utc_ms()),'poll_seconds':60}),flush=True)
            while True:
                if path_identity(source)!=identity:
                    raise ValueError('Source replaced; restart with a new ledger after review')
                try:
                    now=utc_ms()
                    config=json.loads(Path(args.config).read_text())
                    attempt=now>=next_training
                    result=tick(db,source,config,train=attempt)
                    if attempt:
                        next_training=now+RETRY
                    if not args.watch or result['trained'] or result['issued'] or result['outcomes'] or result.get('training_deferred'):
                        print(encode({'timestamp':m.stamp(utc_ms()),**result}),flush=True)
                except (ValueError,sqlite3.Error,OSError) as exc:
                    if not args.watch:
                        raise
                    next_training=utc_ms()+RETRY
                    print(encode({'timestamp':m.stamp(utc_ms()),'status':'tick_failed','reason':str(exc)}),flush=True)
                if not args.watch:
                    break
                time.sleep(60)
    except KeyboardInterrupt:
        print('Forecast collector stopped',flush=True)
    except BlockingIOError:
        parser.error('Another forecast collector is active for this ledger')
    except (ValueError,sqlite3.Error,OSError) as exc:
        parser.error(str(exc))


if __name__=='__main__':
    main()
