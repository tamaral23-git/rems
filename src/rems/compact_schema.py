"""Experimental E1.5.2a schema; never initialized by the live application."""
import sqlite3
from datetime import datetime, timezone, timedelta

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DDL = (
    '''CREATE TABLE IF NOT EXISTS compact_schema_version (
       version INTEGER PRIMARY KEY CHECK(version=1))''',
    '''CREATE TABLE IF NOT EXISTS measurement_streams (
       stream_id INTEGER PRIMARY KEY, device_id TEXT NOT NULL,
       room TEXT NOT NULL, metric TEXT NOT NULL, unit TEXT NOT NULL,
       source TEXT NOT NULL, valid_from_ms INTEGER, valid_to_ms INTEGER,
       CHECK(valid_to_ms IS NULL OR (valid_from_ms IS NOT NULL AND valid_to_ms>valid_from_ms)))''',
    '''CREATE UNIQUE INDEX IF NOT EXISTS stream_identity ON measurement_streams
       (device_id,room,metric,unit,source,COALESCE(valid_from_ms,-9223372036854775808))''',
    '''CREATE TABLE IF NOT EXISTS observation_quality (
       quality_id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE)''',
    '''CREATE TABLE IF NOT EXISTS observations (
       observation_id INTEGER PRIMARY KEY, stream_id INTEGER NOT NULL REFERENCES measurement_streams,
       observed_at_ms INTEGER NOT NULL CHECK(typeof(observed_at_ms)='integer'),
       received_at_ms INTEGER NOT NULL CHECK(typeof(received_at_ms)='integer'),
       value REAL NOT NULL, quality_id INTEGER NOT NULL REFERENCES observation_quality)''',
    "CREATE INDEX IF NOT EXISTS observations_stream_id ON observations(stream_id,observation_id)",
    "CREATE INDEX IF NOT EXISTS observations_stream_reception ON observations(stream_id,received_at_ms)",
    '''CREATE INDEX IF NOT EXISTS observations_stream_time ON observations(stream_id,observed_at_ms)''',
)

def initialize(db):
    """Initialize a dedicated experimental database, not a legacy database."""
    if db.in_transaction:
        raise ValueError('initialize requires an idle connection')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
        raise ValueError('legacy database refused')
    db.execute('PRAGMA foreign_keys=ON')
    with db:
        db.execute('BEGIN')
        for sql in DDL:
            db.execute(sql)
        db.execute('INSERT OR IGNORE INTO compact_schema_version VALUES (1)')

def encode_timestamp(text):
    """Accept only canonical UTC timestamps that can be reconstructed exactly."""
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0) or dt.microsecond % 1000:
        raise ValueError('unsupported timestamp precision or timezone')
    delta = dt - EPOCH
    ms = delta.days*86400000 + delta.seconds*1000 + delta.microseconds//1000
    if decode_timestamp(ms) != text:
        raise ValueError('noncanonical timestamp')
    return ms

def decode_timestamp(ms):
    dt = EPOCH + timedelta(milliseconds=ms)
    return dt.isoformat(timespec='milliseconds' if dt.microsecond else 'seconds')
