"""Append-only configuration observations, distinct from declared effective periods."""
import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from .resource_relationships import instant


def record(path, resources, *, observed_at=None):
    at = instant(observed_at or datetime.now(timezone.utc)).isoformat(timespec='microseconds')
    payload = json.dumps({'resources': sorted((asdict(r) for r in resources.resources.values()), key=lambda r:r['id']),
        'relationships': sorted((r.serialize() for r in resources.relationships), key=lambda r:json.dumps(r,sort_keys=True))}, sort_keys=True, separators=(',', ':'))
    with sqlite3.connect(path, timeout=15) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS relationship_revisions (revision INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, payload TEXT NOT NULL)')
        prior = db.execute('SELECT revision, observed_at, payload FROM relationship_revisions ORDER BY revision DESC LIMIT 1').fetchone()
        if prior and prior[2] == payload:
            return prior[0]
        if prior and at <= prior[1]:
            raise ValueError('Relationship revision observation time must advance')
        return db.execute('INSERT INTO relationship_revisions(observed_at,payload) VALUES (?,?)',(at,payload)).lastrowid


def history(path, *, limit=100, before=None):
    with sqlite3.connect(path, timeout=15) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relationship_revisions'").fetchone():
            return []
        rows=db.execute('SELECT revision, observed_at, payload FROM relationship_revisions WHERE (? IS NULL OR revision < ?) ORDER BY revision DESC LIMIT ?', (before,before,limit)).fetchall()
    return [dict(revision=r, observed_at=t, **json.loads(p)) for r,t,p in rows]
