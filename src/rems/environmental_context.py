"""E3: operator-recorded environmental context, independent of device control.

Immutable revisions preserve original evidence and distinguish occurrence time
from recording time. No measurement changes, inference, or device commands.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import uuid
from zoneinfo import ZoneInfo

CATEGORIES = ('building','equipment','activity','experiment','network','other')
KINDS = ('event','interval','state')
PRECISIONS = ('exact','approximate','date')
SOURCES = ('operator','documented')
UTC = timezone.utc

class ContextError(ValueError):
    pass

class ContextConflict(ContextError):
    pass

def iso(value):
    return value.astimezone(UTC).isoformat(timespec='seconds')

def instant(value):
    return datetime.fromisoformat(value).astimezone(UTC)

def now():
    return datetime.now(UTC)

def text(value, limit, field, required=True):
    if not isinstance(value,str) or len(value.strip())>limit or (required and not value.strip()):
        raise ContextError(f'Invalid {field}')
    return value.strip()

def occurrence(value, precision, zone):
    """Interpret offset-free wall time in configured zone, reject DST ambiguity."""
    if not isinstance(value,str) or len(value)>40 or precision not in PRECISIONS:
        raise ContextError('Invalid occurrence time or precision')
    try:
        if precision=='date':
            if not re.fullmatch(r'\d{4}-\d\d-\d\d',value): raise ValueError()
            local=datetime.fromisoformat(value)
        else:
            if 'T' not in value: raise ValueError()
            local=datetime.fromisoformat(value.replace('Z','+00:00'))
        if local.tzinfo is None:
            first=local.replace(tzinfo=zone,fold=0); second=local.replace(tzinfo=zone,fold=1)
            if first.utcoffset()!=second.utcoffset() or first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)!=local:
                raise ValueError()
            local=first
        upper=local+timedelta(days=1) if precision=='date' else local
        return iso(local),iso(upper)
    except (ValueError,OverflowError):
        raise ContextError('Enter a valid date or unambiguous timestamp') from None

FIELDS={'kind','category','scope','subject','value','start','end','precision','end_precision','notes'}

def validate(record, zone, scopes, clock):
    if not isinstance(record,dict) or set(record)!=FIELDS:
        raise ContextError('Invalid context fields')
    kind=record['kind']; cat=record['category']; precision=record['precision']
    if kind not in KINDS or cat not in CATEGORIES or precision not in PRECISIONS:
        raise ContextError('Invalid context type, category or precision')
    scope=text(record['scope'],80,'scope')
    if scope not in scopes: raise ContextError('Unknown room or apartment scope')
    subject=text(record['subject'],100,'subject')
    value=text(record['value'],180,'description or value')
    notes=text(record['notes'],1000,'notes',False)
    start,upper=occurrence(record['start'],precision,zone)
    if instant(start)>clock: raise ContextError('Occurrence cannot be in the future')
    end=end_upper=None
    if record['end'] is not None:
        if kind!='interval': raise ContextError('End time is only for an activity interval')
        if precision=='date' or record['end_precision'] not in ('exact','approximate'):
            raise ContextError('Activity intervals require a time, not just a date')
        end,end_upper=occurrence(record['end'],record['end_precision'],zone)
        if end<=start or instant(end)>clock: raise ContextError('End must be after start and not in the future')
    elif record['end_precision'] is not None:
        raise ContextError('End precision requires an end time')
    if kind=='interval' and precision=='date':
        raise ContextError('Activity intervals require a start time')
    return dict(kind=kind,category=cat,scope=scope,subject=subject,value=value,
                start_at=start,start_upper=upper,end_at=end,precision=precision,
                end_precision=record['end_precision'],notes=notes)

def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS environmental_context (
        record_id TEXT NOT NULL, revision INTEGER NOT NULL, recorded_at TEXT NOT NULL,
        source TEXT NOT NULL, voided INTEGER NOT NULL CHECK(voided IN (0,1)),
        payload TEXT NOT NULL, PRIMARY KEY(record_id,revision))''')

def current(db):
    return [unpack(row) for row in db.execute('''SELECT c.record_id,c.revision,c.recorded_at,c.source,c.voided,c.payload
       FROM environmental_context c JOIN
         (SELECT record_id,MAX(revision) AS revision FROM environmental_context GROUP BY record_id) latest
       USING(record_id,revision)''')]

def unpack(row):
    rid,rev,recorded,source,voided,payload=row
    return dict(record_id=rid,revision=rev,recorded_at=recorded,source=source,voided=bool(voided),**json.loads(payload))

def key(r):
    return r['category'],r['scope'].casefold(),r['subject'].casefold()

def effective(records):
    """States supersede only the same subject/category/scope.

    Date-only onset spans the entire local day; preserve that uncertainty
    rather than ascribing an exact transition at midnight.
    """
    states={}
    for r in records:
        r['effective_end']=r['end_at']
        r['effective_end_upper']=r['end_at']
        r['effective_end_precision']=r['end_precision']
        if r['kind']=='state':
            states.setdefault(key(r),[]).append(r)
    for rows in states.values():
        rows.sort(key=lambda r:r['start_at'])
        for a,b in zip(rows,rows[1:]):
            a['effective_end']=b['start_at']
            a['effective_end_upper']=b['start_upper']
            a['effective_end_precision']=b['precision']
    return records

def applies(r, at):
    """Match an observed time; events are markers, not enduring conditions."""
    if r['kind']=='event':
        return False
    if at<r['start_at'] or (r['effective_end_upper'] is not None and at>=r['effective_end_upper']):
        return False
    if at<r['start_upper'] or (r['effective_end'] is not None and at>=r['effective_end']):
        return 'uncertain'
    return 'active'

class Registry:
    def __init__(self,path,zone='Pacific/Saipan',scopes=('Apartment','Living Room','Bedroom'),clock=now):
        self.path=Path(path)
        self.zone=ZoneInfo(zone)
        self.scopes=tuple(dict.fromkeys(('Apartment',*scopes)))
        self.clock=clock

    def connect(self):
        return sqlite3.connect(self.path,timeout=5)

    def put(self,record,record_id=None,revision=None,source='operator',void=False):
        if source not in SOURCES: raise ContextError('Invalid evidence source')
        with closing(self.connect()) as db, db:
            schema(db);db.execute('BEGIN IMMEDIATE')
            return self._put(db,record,record_id,revision,source,void)

    def _put(self,db,record,record_id,revision,source,void):
        stamp=self.clock()
        rows=current(db)
        old=next((r for r in rows if r['record_id']==record_id),None)
        if record_id is not None:
            if not old or type(revision) is not int or old['revision']!=revision or old['voided']:
                raise ContextConflict('Record changed or was withdrawn; refresh first')
        elif revision is not None or void:
            raise ContextError('Invalid revision')
        if void:
            if record is not None: raise ContextError('Withdrawal does not accept replacement data')
            payload={k:old[k] for k in ('kind','category','scope','subject','value','start_at','start_upper','end_at','precision','end_precision','notes')}
        else:
            payload=validate(record,self.zone,self.scopes,stamp)
            if payload['kind']=='state' and any(not r['voided'] and r['record_id']!=record_id and r['kind']=='state'
              and key(r)==key(payload) and r['start_at']==payload['start_at'] for r in rows):
                raise ContextConflict('Condition already recorded at this time; revise that record')
        rid=record_id or uuid.uuid4().hex
        rev=old['revision']+1 if old else 1
        db.execute('INSERT INTO environmental_context VALUES(?,?,?,?,?,?)',
                   (rid,rev,iso(stamp),source,int(void),json.dumps(payload,ensure_ascii=False)))
        return dict(record_id=rid,revision=rev,recorded_at=iso(stamp),source=source,voided=void,**payload)

    def records_for_window(self,start,end):
        """Scientific consumers can query arbitrary UTC windows without UI caps."""
        if (not isinstance(start,datetime) or not isinstance(end,datetime) or
                start.tzinfo is None or end.tzinfo is None or start>end):
            raise ContextError('An ordered, offset-aware analysis window is required')
        begin,finish=iso(start),iso(end)
        with closing(self.connect()) as db, db:
            schema(db)
            rows=effective([r for r in current(db) if not r['voided']])
        return sorted([r for r in rows if r['start_at']<=finish and
                       (r['start_upper']>=begin if r['kind']=='event' else
                        r['effective_end_upper'] is None or r['effective_end_upper']>begin)],
                      key=lambda r:(r['start_at'],r['record_id']))

    def at(self,when):
        """Only enduring conditions/intervals; events remain separate markers."""
        rows=self.records_for_window(when,when); stamp=iso(when)
        return [{**r,'applicability':applies(r,stamp)} for r in rows if applies(r,stamp)]

    def query(self,hours=168):
        if type(hours) is not int or not 1<=hours<=2160: raise ContextError('hours must be 1..2160')
        end=iso(self.clock());start=iso(instant(end)-timedelta(hours=hours))
        with closing(self.connect()) as db, db:
            schema(db)
            all_records=current(db)
            rows=effective([r for r in all_records if not r['voided']])
        withdrawn=sorted([r for r in all_records if r['voided'] and r['recorded_at']>=start],key=lambda r:r['recorded_at'],reverse=True)
        active=[{**r,'applicability':applies(r,end)} for r in rows if applies(r,end)]
        relevant=[]
        for r in rows:
            if r['start_at']>end: continue
            if r['kind']=='event':
                if r['start_upper']>=start: relevant.append(r)
            elif r['effective_end_upper'] is None or r['effective_end_upper']>start:
                relevant.append(r)
        relevant.sort(key=lambda r:(r['start_at'],r['record_id']),reverse=True)
        active.sort(key=lambda r:(r['scope'],r['category'],r['subject']))
        return dict(generated_at=end,window_start=start,timezone=self.zone.key,scopes=self.scopes,
                    categories=CATEGORIES,kinds=KINDS,records=relevant[:500],truncated=len(relevant)>500,
                    active=active,withdrawn=withdrawn[:100],semantics='Operator context; correlation is not causation.')

    def revisions(self,rid):
        if not isinstance(rid,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',rid): raise ContextError('Invalid record ID')
        with closing(self.connect()) as db, db:
            schema(db)
            return [unpack(row) for row in db.execute('SELECT * FROM environmental_context WHERE record_id=? ORDER BY revision DESC',(rid,))]

    def import_documented(self,entries):
        """Explicit idempotent, atomic import; never overwrite operator edits."""
        if not isinstance(entries,list) or len(entries)>100: raise ContextError('Expected at most 100 documented records')
        inserted=skipped=0
        with closing(self.connect()) as db, db:
            schema(db);db.execute('BEGIN IMMEDIATE')
            for entry in entries:
                if not isinstance(entry,dict) or set(entry)!={'id','record'} or not isinstance(entry['id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',entry['id']):
                    raise ContextError('Invalid documented record ID')
                rid=entry['id']
                if db.execute('SELECT 1 FROM environmental_context WHERE record_id=?',(rid,)).fetchone():
                    skipped+=1;continue
                stamp=self.clock(); payload=validate(entry['record'],self.zone,self.scopes,stamp)
                if payload['kind']=='state' and any(not r['voided'] and r['kind']=='state' and key(r)==key(payload) and r['start_at']==payload['start_at'] for r in current(db)):
                    raise ContextConflict('Documented condition conflicts with existing record; review before import')
                db.execute('INSERT INTO environmental_context VALUES(?,?,?,?,?,?)',(rid,1,iso(stamp),'documented',0,json.dumps(payload,ensure_ascii=False)))
                inserted+=1
        return dict(inserted=inserted,skipped=skipped)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True);p.add_argument('--config',default='config/config.json')
    p.add_argument('action',choices=('import','status'));p.add_argument('file',nargs='?')
    args=p.parse_args()
    if not Path(args.db).is_file(): p.error('Existing production database required')
    if args.action=='import':
        p.error('Environmental context tracking is retired; historical records are preserved')
    # Read-only archived status; no schema or new database is created.
    with closing(sqlite3.connect(Path(args.db).resolve().as_uri()+'?mode=ro',uri=True)) as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='environmental_context'").fetchone()
        records=effective([r for r in current(db) if not r['voided']]) if exists else []
    print(json.dumps({'status':'retired','records':records},indent=2,ensure_ascii=False))

if __name__=='__main__': main()
