"""Host-local physical-device dispatch exclusion and durable cooldown."""
import hashlib
import json
import sqlite3
import time
import fcntl
from pathlib import Path
from contextlib import contextmanager

class ArbitrationBlocked(RuntimeError):
    def __init__(self, message, retry_at=None):
        super().__init__(message)
        self.retry_at = retry_at

@contextmanager
def reserve(path, target, *, clock=time.time):
    sidecar = Path(str(Path(path).resolve()) + '.arbitration.sqlite3')
    key = json.dumps([target.namespace, target.vendor_id], separators=(',', ':'))
    lock = sidecar.with_name(sidecar.name + '.' + hashlib.sha256(key.encode()).hexdigest() + '.lock')
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArbitrationBlocked('Physical device command in progress') from exc
        with sqlite3.connect(sidecar, timeout=15) as db:
            db.execute('CREATE TABLE IF NOT EXISTS cooldown (identity TEXT PRIMARY KEY, reserved_at REAL NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT reserved_at FROM cooldown WHERE identity=?', (key,)).fetchone()
            now = clock()
            if previous and now - previous[0] < 300:
                raise ArbitrationBlocked('Physical device five-minute cooldown active', previous[0] + 300)
            db.execute('INSERT OR REPLACE INTO cooldown VALUES (?,?)', (key, now))
        # Commit before verification/dispatch; even a crash or uncertain RPC retains cooldown.
        yield
