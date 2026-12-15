"""DM2-P1: durable, fail-closed single-device schedule; no catch-up dispatch."""
import argparse
import fcntl
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .operational_contract import Action, ActionRequest, Outcome

DEVICE = 'shelly-vornado-lv'
LOG = logging.getLogger(__name__)

class Schedule:
    def __init__(self, path, service=None, clock=time.time):
        self.path = Path(str(Path(path).resolve()) + '.schedule.sqlite3')
        self.service, self.clock = service, clock
        self.reconciled = False
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS schedule (id INTEGER PRIMARY KEY CHECK(id=1), anchor INTEGER, suspended INTEGER NOT NULL, last_phase INTEGER, outcome TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO schedule VALUES(1,NULL,1,NULL,'not armed')")
            db.execute('CREATE TABLE IF NOT EXISTS attempts (phase INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, desired INTEGER NOT NULL, outcome TEXT NOT NULL)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    @contextmanager
    def lock(self):
        with self.path.with_suffix('.lock').open('a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def status(self):
        with self.connect() as db:
            return db.execute('SELECT anchor,suspended,last_phase,outcome FROM schedule WHERE id=1').fetchone()

    def suspend(self):
        with self.lock(), self.connect() as db:
            db.execute("UPDATE schedule SET suspended=1,outcome='manual suspension' WHERE id=1")

    def resume(self):
        # Preserve phase and never erase prior attempts, including uncertain ones.
        with self.lock(), self.connect() as db:
            db.execute("UPDATE schedule SET anchor=COALESCE(anchor,?),suspended=0,outcome='armed' WHERE id=1", (int(self.clock()),))

    def tick(self):
        with self.lock():
            anchor, suspended, last, _ = self.status()
            if anchor is None:
                return
            phase = (int(self.clock()) - anchor) // 3600
            with self.connect() as db:
                pending = db.execute("SELECT phase,desired FROM attempts WHERE outcome='pending'").fetchone()
            if pending:
                # A crash may have occurred before or after dispatch. Observe only.
                try:
                    observed = self.service.observe_relay(DEVICE)
                except Exception:
                    observed = None
                result = 'restart_observed_compliant' if observed is not None and observed == bool(pending[1]) else 'restart_unresolved'
                with self.connect() as db:
                    db.execute('UPDATE attempts SET outcome=? WHERE phase=?', (result,pending[0]))
                    db.execute('UPDATE schedule SET suspended=1,outcome=? WHERE id=1', (result,))
                return
            if suspended:
                return
            if phase < 0 or (last is not None and phase < last):
                with self.connect() as db:
                    db.execute("UPDATE schedule SET suspended=1,outcome='clock regression' WHERE id=1")
                return
            if phase == last:
                if not self.reconciled:
                    try:
                        observed = self.service.observe_relay(DEVICE)
                    except Exception:
                        observed = None
                    if observed is None or observed != (phase % 2 == 0):
                        with self.connect() as db:
                            db.execute("UPDATE schedule SET suspended=1,outcome='restart state mismatch or unavailable' WHERE id=1")
                    self.reconciled = True
                return
            self.reconciled = True
            desired = phase % 2 == 0
            request_id = f'DM2-P1:{anchor}:{phase}'
            with self.connect() as db:
                db.execute('INSERT INTO attempts VALUES(?,?,?,?)', (phase,request_id,int(desired),'pending'))
                db.execute("UPDATE schedule SET last_phase=?,outcome='pending' WHERE id=1", (phase,))
            request = ActionRequest(request_id,DEVICE,Action.SET_RELAY,datetime.now(timezone.utc).isoformat(),'rems-schedule','DM2-P1 phase',relay_on=desired)
            try:
                result = self.service.execute(request).outcome
            except Exception:
                LOG.exception('Schedule execution interrupted; suspending')
                # Leave pending evidence for explicit restart reconciliation.
                with self.connect() as db:
                    db.execute("UPDATE schedule SET suspended=1,outcome='execution interrupted' WHERE id=1")
                return
            with self.connect() as db:
                db.execute('UPDATE attempts SET outcome=? WHERE phase=?', (result.value,phase))
                db.execute('UPDATE schedule SET outcome=?,suspended=? WHERE id=1', (result.value,int(result is not Outcome.VERIFIED)))

    def serve(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                LOG.exception('Schedule worker stopped after persistence failure')
                return
            stop.wait(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('action', choices=['status','suspend','resume'])
    args = parser.parse_args()
    schedule = Schedule(args.db)
    if args.action != 'status':
        getattr(schedule,args.action)()
    print(schedule.status())

if __name__ == '__main__':
    main()
