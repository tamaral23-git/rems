"""Explicit initialization of an isolated, versioned derived SQLite store."""
import sqlite3

VERSION = 1
DDL = (
'''CREATE TABLE derived_schema_version(version INTEGER PRIMARY KEY CHECK(version=1))''',
'''CREATE TABLE derived_streams(
 id INTEGER PRIMARY KEY, origin TEXT NOT NULL, identity TEXT NOT NULL,
 metric TEXT NOT NULL, unit TEXT NOT NULL, provenance_json TEXT NOT NULL,
 UNIQUE(origin,identity,metric,unit))''',
'''CREATE TABLE derived_policies(
 id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE,
 registry_version INTEGER NOT NULL CHECK(registry_version>0),
 window_version INTEGER NOT NULL CHECK(window_version>0),
 aggregation_version INTEGER NOT NULL CHECK(aggregation_version>0),
 policy_json TEXT NOT NULL)''',
'''CREATE TABLE derived_windows(
 stream_id INTEGER NOT NULL REFERENCES derived_streams(id),
 policy_id INTEGER NOT NULL REFERENCES derived_policies(id),
 resolution TEXT NOT NULL CHECK(resolution IN ('5m','1h','1d')),
 start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL CHECK(end_ms>start_ms),
 sample_count INTEGER NOT NULL CHECK(sample_count>=0),
 adjacency_ms INTEGER NOT NULL CHECK(adjacency_ms BETWEEN 0 AND end_ms-start_ms),
 covered_ms INTEGER NOT NULL CHECK(covered_ms BETWEEN 0 AND adjacency_ms),
 statistics_json TEXT NOT NULL, quality_json TEXT NOT NULL,
 input_provenance_json TEXT NOT NULL, computed_ms INTEGER NOT NULL,
 PRIMARY KEY(stream_id,policy_id,resolution,start_ms),
 CHECK((resolution='5m' AND end_ms-start_ms=300000 AND start_ms%300000=0)
 OR (resolution='1h' AND end_ms-start_ms=3600000 AND start_ms%3600000=0)
 OR (resolution='1d' AND end_ms-start_ms=86400000 AND (start_ms+36000000)%86400000=0))) WITHOUT ROWID''',
'''CREATE TABLE derived_jobs(
 id INTEGER PRIMARY KEY, stream_id INTEGER NOT NULL REFERENCES derived_streams(id),
 policy_id INTEGER NOT NULL REFERENCES derived_policies(id),
 resolution TEXT NOT NULL CHECK(resolution IN ('5m','1h','1d')),
 start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL CHECK(end_ms>start_ms),
 status TEXT NOT NULL CHECK(status IN ('pending','running','complete','failed','stale')),
 updated_ms INTEGER NOT NULL, detail TEXT,
 UNIQUE(stream_id,policy_id,resolution,start_ms,end_ms))''',
'''CREATE INDEX derived_jobs_status ON derived_jobs(status,updated_ms)''',
)
TABLES = {'derived_schema_version','derived_streams','derived_policies','derived_windows','derived_jobs'}

def initialize(conn: sqlite3.Connection):
    """Only empty or matching derived stores; never initialize a raw database."""
    if conn.in_transaction:
        raise ValueError('initialization requires no active transaction')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('BEGIN IMMEDIATE')
    try:
        objects = dict(conn.execute("SELECT name,type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        if not objects:
            for sql in DDL: conn.execute(sql)
            conn.execute('INSERT INTO derived_schema_version VALUES (?)',(VERSION,))
        else:
            expected = TABLES | {'derived_jobs_status'}
            if set(objects)!=expected or any(objects[t]!='table' for t in TABLES):
                raise ValueError('not a compatible isolated derived store')
            if conn.execute('SELECT version FROM derived_schema_version').fetchall()!=[(VERSION,)]:
                raise ValueError('unsupported derived schema version')
            # Compare canonical SQLite schema against a freshly initialized reference.
            with sqlite3.connect(':memory:') as ref:
                for sql in DDL: ref.execute(sql)
                query="SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
                if conn.execute(query).fetchall()!=ref.execute(query).fetchall():
                    raise ValueError('derived schema mismatch')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
