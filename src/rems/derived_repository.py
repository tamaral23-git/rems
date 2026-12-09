"""Explicit, isolated derived-store repository. No production integration."""
import json
import hashlib
from .derived_schema import initialize
from .metric_registry import resolve
from .metric_aggregation import VERSION, REGISTRY_VERSION, WINDOW_VERSION


def encode(value):
    if not isinstance(value, dict):
        raise ValueError('expected JSON object')
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError('invalid integer')
    return value


def parent_start(resolution, start):
    size, offset = {'1h': (3600000, 0), '1d': (86400000, 36000000)}[resolution]
    return ((start + offset) // size) * size - offset


class Repository:
    def __init__(self, conn):
        initialize(conn)
        self.conn = conn

    def _write(self, operation):
        if self.conn.in_transaction or not self.conn.execute('PRAGMA foreign_keys').fetchone()[0]:
            raise ValueError('repository requires idle connection with foreign keys')
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            result = operation()
            self.conn.commit()
            return result
        except BaseException:
            self.conn.rollback()
            raise

    def register_stream(self, origin, identity, metric, unit, provenance):
        resolve(metric, unit)
        if any(not isinstance(v,str) or not v.strip() for v in (origin,identity)):
            raise ValueError('missing stream identity')
        key=(origin,identity,metric,unit); payload=encode(provenance)
        def op():
            self.conn.execute('INSERT INTO derived_streams(origin,identity,metric,unit,provenance_json) VALUES (?,?,?,?,?) ON CONFLICT(origin,identity,metric,unit) DO NOTHING', (*key,payload))
            row=self.conn.execute('SELECT id,provenance_json FROM derived_streams WHERE origin=? AND identity=? AND metric=? AND unit=?',key).fetchone()
            if row[1]!=payload: raise ValueError('stream provenance conflict')
            return row[0]
        return self._write(op)

    def register_policy(self, policy):
        integer(policy['max_gap_ms'],1)
        payload=encode(policy); versions=(REGISTRY_VERSION,WINDOW_VERSION,VERSION)
        fingerprint=hashlib.sha256(encode(dict(versions=list(versions),policy=policy)).encode()).hexdigest()
        def op():
            self.conn.execute('INSERT INTO derived_policies(fingerprint,registry_version,window_version,aggregation_version,policy_json) VALUES (?,?,?,?,?) ON CONFLICT(fingerprint) DO NOTHING',(fingerprint,*versions,payload))
            return self.conn.execute('SELECT id FROM derived_policies WHERE fingerprint=?',(fingerprint,)).fetchone()[0]
        return self._write(op)

    def _put(self, stream, policy, resolution, result, provenance, computed_ms, replace):
        identity=self.conn.execute('SELECT metric,unit FROM derived_streams WHERE id=?',(stream,)).fetchone()
        p=self.conn.execute('SELECT registry_version,window_version,aggregation_version,policy_json FROM derived_policies WHERE id=?',(policy,)).fetchone()
        if identity!=(result['metric'],result['unit']) or p is None or tuple(p[:3])!=(result['registry_version'],result['window_version'],result['version']):
            raise ValueError('aggregation identity/version mismatch')
        if json.loads(p[3])['max_gap_ms']!=result['max_gap_ms']:
            raise ValueError('gap policy mismatch')
        stats=result['statistics']; quality=result['quality_counts']
        for v in quality.values(): integer(v)
        count=integer(stats['count']); adjacency=integer(result['adjacency_ms']); covered=integer(result['covered_ms'])
        if count!=quality.get('accepted',0): raise ValueError('sample count mismatch')
        start=integer(result['start_ms']); end=integer(result['end_ms']); integer(computed_ms)
        if not 0<=covered<=adjacency<=end-start: raise ValueError('invalid coverage')
        if result['coverage']!=covered/(end-start): raise ValueError('coverage mismatch')
        provenance=dict(provenance,valid_from_ms=result['valid_from_ms'],valid_to_ms=result['valid_to_ms'])
        key=(stream,policy,resolution,start)
        payload=(end,count,adjacency,covered,encode(stats),encode(quality),encode(provenance))
        old=self.conn.execute('SELECT end_ms,sample_count,adjacency_ms,covered_ms,statistics_json,quality_json,input_provenance_json,computed_ms FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms=?',key).fetchone()
        if old is not None:
            if tuple(old[:7])==payload: return False
            if not replace or computed_ms<=old[7]: raise ValueError('conflicting or older summary')
            self.conn.execute('DELETE FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms=?',key)
        # Any changed child invalidates overlapping coarser summaries and jobs.
        parents={'5m':('1h','1d'),'1h':('1d',),'1d':()}[resolution]
        for parent in parents:
            self.conn.execute('DELETE FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms=?',(stream,policy,parent,parent_start(parent,start)))
            self.conn.execute("UPDATE derived_jobs SET status='stale',updated_ms=MAX(updated_ms,?),detail='child changed' WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms<? AND end_ms>? AND status IN ('running','complete')",(computed_ms,stream,policy,parent,end,start))
        self.conn.execute('INSERT INTO derived_windows VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',(*key,*payload,computed_ms))
        return True

    def put_batch(self, rows, *, replace=False):
        """Rows are (stream_id, policy_id, resolution, aggregate, provenance, computed_ms)."""
        return self._write(lambda: sum(self._put(*row,replace) for row in rows))

    def query(self, stream, policy, resolution, start_ms, end_ms):
        if end_ms<=start_ms: raise ValueError('invalid range')
        cursor=self.conn.execute('SELECT * FROM derived_windows WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms>=? AND start_ms<? ORDER BY start_ms',(stream,policy,resolution,start_ms,end_ms))
        names=[d[0] for d in cursor.description]
        for row in cursor:
            record=dict(zip(names,row))
            for key in ('statistics_json','quality_json','input_provenance_json'):
                record[key[:-5]]=json.loads(record.pop(key))
            yield record

    def job(self, stream, policy, resolution, start, end, now):
        integer(start); integer(end); integer(now)
        def op():
            key=(stream,policy,resolution,start,end)
            self.conn.execute("INSERT INTO derived_jobs(stream_id,policy_id,resolution,start_ms,end_ms,status,updated_ms) VALUES (?,?,?,?,?,'pending',?) ON CONFLICT(stream_id,policy_id,resolution,start_ms,end_ms) DO NOTHING",(*key,now))
            return self.conn.execute('SELECT id FROM derived_jobs WHERE stream_id=? AND policy_id=? AND resolution=? AND start_ms=? AND end_ms=?',key).fetchone()[0]
        return self._write(op)

    def transition(self, job, expected, target, now, detail=None):
        allowed={'pending':{'running'},'running':{'failed','complete','stale'},'failed':{'pending'},'stale':{'pending'},'complete':{'stale'}}
        if target not in allowed.get(expected,set()): raise ValueError('invalid job transition')
        integer(now)
        def op():
            cur=self.conn.execute('UPDATE derived_jobs SET status=?,updated_ms=?,detail=? WHERE id=? AND status=? AND updated_ms<=?',(target,now,detail,job,expected,now))
            if cur.rowcount!=1: raise ValueError('job state conflict')
        self._write(op)

    def publish_rollup(self, stream, policy, resolution, start, computed_ms, *, replace=False):
        from .summary_rollups import rollup, SIZES
        if resolution not in ('1h','1d'): raise ValueError('invalid parent resolution')
        def op():
            child='5m' if resolution=='1h' else '1h'
            records=list(self.query(stream,policy,child,start,start+SIZES[resolution]))
            metric,unit=self.conn.execute('SELECT metric,unit FROM derived_streams WHERE id=?',(stream,)).fetchone()
            rv,wv,av,payload=self.conn.execute('SELECT registry_version,window_version,aggregation_version,policy_json FROM derived_policies WHERE id=?',(policy,)).fetchone()
            rows=[]; revisions=set(); fingerprints=[]
            for r in records:
                prov=r['input_provenance']; revision=prov.get('snapshot')
                if not isinstance(revision,str) or not revision: raise ValueError('explicit common snapshot required')
                revisions.add(revision)
                fingerprints.append(hashlib.sha256(encode(r).encode()).hexdigest())
                rows.append(dict(metric=metric,unit=unit,registry_version=rv,window_version=wv,version=av,max_gap_ms=json.loads(payload)['max_gap_ms'],valid_from_ms=prov['valid_from_ms'],valid_to_ms=prov['valid_to_ms'],start_ms=r['start_ms'],end_ms=r['end_ms'],statistics=r['statistics'],quality_counts=r['quality'],adjacency_ms=r['adjacency_ms'],covered_ms=r['covered_ms']))
            if len(revisions)!=1: raise ValueError('mixed or missing input snapshot')
            result=rollup(rows,resolution)
            return self._put(stream,policy,resolution,result,dict(snapshot=revisions.pop(),child_resolution=child,child_fingerprints=fingerprints),computed_ms,replace)
        return self._write(op)
