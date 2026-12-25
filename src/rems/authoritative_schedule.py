"""DM2-P1: durable, fail-closed single-device schedule; no catch-up dispatch."""
import argparse
import fcntl
import logging
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .operational_contract import Action, ActionRequest, Outcome

DEVICE = 'shelly-vornado-lv'
LOG = logging.getLogger(__name__)
TEMPORARY = {"Physical device five-minute cooldown active", "Physical device command in progress"}
DEFERRED = "deferred_arbitration"

class Schedule:
    def __init__(self, path, service=None, clock=time.time, device_id=DEVICE):
        if device_id not in (DEVICE, 'shelly-vornado-br'):
            raise ValueError('Unsupported schedule device')
        self.device_id = device_id
        self.path = Path(str(Path(path).resolve()) + ('.schedule.sqlite3' if device_id == DEVICE else '.' + device_id + '.schedule.sqlite3'))
        self.service, self.clock = service, clock
        self.reconciled = False
        self.retry_after = 0
        self.defer_started = None
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS schedule (id INTEGER PRIMARY KEY CHECK(id=1), anchor INTEGER, suspended INTEGER NOT NULL, last_phase INTEGER, outcome TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO schedule VALUES(1,NULL,1,NULL,'not armed')")
            db.execute('CREATE TABLE IF NOT EXISTS recovery_attempts (request_id TEXT PRIMARY KEY, phase INTEGER, desired INTEGER, outcome TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS recovery_events (at REAL, event TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS attempts (phase INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, desired INTEGER NOT NULL, outcome TEXT NOT NULL)')

            db.execute('CREATE TABLE IF NOT EXISTS schedule_configs (revision INTEGER PRIMARY KEY, effective_at REAL, anchor INTEGER, phase_base INTEGER NOT NULL, on_seconds INTEGER NOT NULL, off_seconds INTEGER NOT NULL)')
            db.execute('INSERT OR IGNORE INTO schedule_configs VALUES(1,NULL,NULL,0,3600,3600)')

            db.execute("CREATE TABLE IF NOT EXISTS override_state (id INTEGER PRIMARY KEY CHECK(id=1), desired INTEGER, expires REAL, started REAL, outcome TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS override_history (at REAL, event TEXT, desired INTEGER, expires REAL, outcome TEXT, request_id TEXT)")

            db.execute("CREATE TABLE IF NOT EXISTS authority_status (id INTEGER PRIMARY KEY CHECK(id=1), resume_pending INTEGER NOT NULL, wait_reason TEXT, retry_at REAL, wait_since REAL)")
            if 'wait_since' not in {row[1] for row in db.execute('PRAGMA table_info(authority_status)')}:
                db.execute('ALTER TABLE authority_status ADD COLUMN wait_since REAL')
            db.execute("INSERT OR IGNORE INTO authority_status VALUES(1,0,NULL,NULL,NULL)")

    def _wait(self, db, evidence=None):
        db.execute('UPDATE authority_status SET wait_reason=?,retry_at=?,wait_since=CASE WHEN ?=0 THEN NULL ELSE COALESCE(wait_since,?) END WHERE id=1',
                   (getattr(evidence,'detail',None),getattr(evidence,'retry_at',None),int(evidence is not None),self.clock()))

    def _resume_finished(self, db, desired, outcome, rid=None):
        self._wait(db)
        if db.execute('SELECT resume_pending FROM authority_status WHERE id=1').fetchone()[0]:
            db.execute('INSERT INTO override_history VALUES(?,?,?,?,?,?)',
                       (self.clock(),'resume',int(desired),None,outcome,rid))
            db.execute('UPDATE authority_status SET resume_pending=0 WHERE id=1')

    def override(self, mode, desired=None, minutes=None):
        if not isinstance(mode,str) or (mode != 'override' and (desired is not None or minutes is not None)) or mode not in ('override','resume','suspend') or (mode == 'override' and (type(desired) is not bool or (minutes is not None and (type(minutes) is not int or not 5 <= minutes <= 1440)))):
            raise ValueError('Invalid override')
        with self.lock(), self.connect() as db:
            anchor,suspended,last,state = db.execute('SELECT anchor,suspended,last_phase,outcome FROM schedule WHERE id=1').fetchone()
            if db.execute("SELECT 1 FROM attempts WHERE outcome='pending' UNION ALL SELECT 1 FROM recovery_attempts WHERE outcome='pending'").fetchone(): return False
            active = db.execute('SELECT outcome FROM override_state').fetchone()
            if anchor is None or (suspended and state != 'manual suspension') or (active and active[0] in ('pending','failed')):
                return False
            if mode == 'resume' and not active and state != 'manual suspension':
                return False
            if mode == 'suspend' and state == 'manual suspension':
                return False
            now=self.clock()
            expires=now+minutes*60 if minutes is not None else None
            if db.execute('SELECT resume_pending FROM authority_status WHERE id=1').fetchone()[0]:
                db.execute("INSERT INTO override_history VALUES(?, 'resume',NULL,NULL,'superseded',NULL)",(now,))
            db.execute('DELETE FROM override_state')
            if mode == 'override':
                db.execute("INSERT INTO override_state VALUES(1,?,?,?,'requested')",(int(desired),expires,now))
            db.execute('INSERT INTO override_history VALUES(?,?,?,?,?,NULL)',(now,mode,desired,expires,'requested'))
            db.execute('UPDATE schedule SET suspended=?,outcome=? WHERE id=1',(int(mode=='suspend'),'manual suspension' if mode=='suspend' else 'recovery_requested'))
            db.execute('UPDATE authority_status SET resume_pending=?,wait_reason=NULL,retry_at=NULL,wait_since=NULL WHERE id=1',(int(mode=='resume'),))
            if mode == 'suspend':
                db.execute("INSERT INTO override_history VALUES(?, 'suspend', NULL,NULL,'effective',NULL)",(now,))
            self.retry_after=0; self.defer_started=None; self.reconciled=False
            return True

    def _override_tick(self):
        # Called under the same per-device lock as scheduled dispatch.
        with self.connect() as db:
            row=db.execute('SELECT desired,expires,started,outcome FROM override_state').fetchone()
            if not row: return False
            desired,expires,started,state=row
            now=self.clock()
            if state in ('pending','failed') or now < started:
                if state!='failed':
                    db.execute('INSERT INTO override_history VALUES(?,?,?,?,?,NULL)',(now,'reconciliation',desired,expires,'failed'))
                    db.execute("UPDATE override_history SET outcome='restart_unresolved' WHERE outcome='pending'")
                    db.execute("UPDATE override_state SET outcome='failed'")
                    db.execute("UPDATE schedule SET suspended=1,outcome='override unresolved'")
                    self._wait(db)
                return True
            if expires is not None and now>=expires:
                db.execute('DELETE FROM override_state')
                db.execute("INSERT INTO override_history VALUES(?,?,?,?,?,NULL)",(now,'expired',desired,expires,'resume requested'))
                db.execute("UPDATE schedule SET suspended=0,outcome='recovery_requested'")
                db.execute("UPDATE authority_status SET resume_pending=1,wait_reason=NULL,retry_at=NULL,wait_since=NULL WHERE id=1")
                self.retry_after=0; self.defer_started=None; self.reconciled=False
                return False
            if now < self.retry_after: return True
            self.retry_after=now+30
        try: observed=self.service.observe_relay(self.device_id)
        except Exception: observed=None
        if observed is None:
            with self.connect() as db:
                since=db.execute('SELECT wait_since FROM authority_status WHERE id=1').fetchone()[0]
                if since is None:
                    since=now
                if now-since>=900:
                    db.execute("UPDATE override_state SET outcome='failed'")
                    db.execute("UPDATE schedule SET suspended=1,outcome='override unresolved'")
                    self._wait(db)
                    db.execute("INSERT INTO override_history VALUES(?,?,?,?,?,NULL)",(now,'observation',desired,expires,'failed'))
                elif state!='unavailable':
                    db.execute("UPDATE override_state SET outcome='unavailable'")
                    db.execute("UPDATE authority_status SET wait_reason='Device observation unavailable',retry_at=NULL,wait_since=? WHERE id=1",(since,))
                    db.execute("INSERT INTO override_history VALUES(?,?,?,?,?,NULL)",(now,'observation',desired,expires,'unavailable'))
            return True
        if observed == bool(desired):
            if state!='verified':
                with self.connect() as db:
                    db.execute("UPDATE override_state SET outcome='verified'")
                    self._wait(db)
                    db.execute('INSERT INTO override_history VALUES(?,?,?,?,?,NULL)',(now,'observation',desired,expires,'verified'))
            return True
        with self.connect() as db:
            deadline,since=db.execute('SELECT retry_at,wait_since FROM authority_status WHERE id=1').fetchone()
        if deadline is not None and now<deadline:
            return True
        rid='DM2.3:'+self.device_id+':'+uuid.uuid4().hex
        with self.connect() as db:
            db.execute("UPDATE override_state SET outcome='pending'")
            db.execute('INSERT INTO override_history VALUES(?,?,?,?,?,?)',(now,'dispatch',desired,expires,'pending',rid))
        evidence=None
        try:
            evidence=self.service.execute(ActionRequest(rid,self.device_id,Action.SET_RELAY,datetime.now(timezone.utc).isoformat(),'rems-schedule','DM2.3 manual override',relay_on=bool(desired)))
            result=evidence.outcome
            temporary=result is Outcome.BLOCKED and getattr(evidence,'detail',None) in TEMPORARY
            outcome='deferred' if temporary and (since is None or now-since<900) else 'verified' if result is Outcome.VERIFIED else 'failed'
        except Exception:
            LOG.exception('Override execution interrupted'); outcome='failed'
        with self.connect() as db:
            db.execute('UPDATE override_state SET outcome=?',(outcome,))
            db.execute('UPDATE override_history SET outcome=? WHERE request_id=?',(outcome,rid))
            self._wait(db, evidence if outcome=='deferred' else None)
            if outcome=='failed': db.execute("UPDATE schedule SET suspended=1,outcome='override unresolved'")
        return True

    def configuration(self, db):
        return db.execute('SELECT revision,effective_at,anchor,phase_base,on_seconds,off_seconds FROM schedule_configs ORDER BY revision DESC LIMIT 1').fetchone()

    @staticmethod
    def phase_at(now, anchor, base, on, off):
        cycles, remainder = divmod(int(now)-anchor, on+off)
        phase = base+2*cycles+int(remainder>=on)
        end = anchor+cycles*(on+off)+(on if remainder<on else on+off)
        return phase,end

    def details(self):
        with self.connect() as db:
            anchor,suspended,last,outcome = db.execute('SELECT anchor,suspended,last_phase,outcome FROM schedule WHERE id=1').fetchone()
            revision, effective, _, base, on, off = self.configuration(db)
            phase,end = self.phase_at(self.clock(),anchor,base,on,off) if anchor is not None else (None,None)
            override=db.execute("SELECT desired,expires,started,outcome FROM override_state").fetchone()
            history=db.execute("SELECT at,event,desired,expires,outcome,request_id FROM override_history ORDER BY rowid DESC LIMIT 50").fetchall()
            resume_pending,wait_reason,retry_at=db.execute('SELECT resume_pending,wait_reason,retry_at FROM authority_status').fetchone()
            return dict(resume_pending=bool(resume_pending),wait_reason=wait_reason,retry_at=retry_at,override=dict(desired_on=bool(override[0]),expires=override[1],started=override[2],outcome=override[3]) if override else None,override_history=history,anchor=anchor,suspended=bool(suspended),phase=last,outcome=outcome,revision=revision,on_seconds=on,off_seconds=off,effective_at=effective,desired_on=phase%2==0 if phase is not None else None,next_transition=end if not override and not suspended and phase is not None and phase==last and outcome in ('verified','recovery_observed_compliant') else None,server_time=self.clock())

    def configure(self, on, off, revision):
        if any(type(v) is not int for v in (on,off,revision)) or not all(300<=v<=86400 for v in (on,off)):
            raise ValueError('Durations must be whole seconds between 5 minutes and 24 hours')
        with self.lock(), self.connect() as db:
            current, _, _, base, old_on, old_off = self.configuration(db)
            anchor,suspended,last,outcome = db.execute('SELECT anchor,suspended,last_phase,outcome FROM schedule WHERE id=1').fetchone()
            if db.execute("SELECT 1 FROM override_state").fetchone(): return False
            if revision != current or suspended or anchor is None or outcome not in ('verified','recovery_observed_compliant'):
                return False
            if db.execute("SELECT 1 FROM attempts WHERE outcome='pending' UNION ALL SELECT 1 FROM recovery_attempts WHERE outcome='pending'").fetchone():
                return False
            if (on,off)==(old_on,old_off):
                return True
            now=int(self.clock())
            phase,end=self.phase_at(now,anchor,base,old_on,old_off)
            if phase != last:
                return False
            # Preserve elapsed time in the active phase. If already expired,
            # begin exactly one opposite interval now; never replay cycles.
            running = phase % 2 == 0
            start = end - (old_on if running else old_off)
            if now - start >= (on if running else off):
                running = not running
                start = now
            new_base=2*(max(last,base)//2+1)
            new_anchor=start if running else start-on
            db.execute('UPDATE schedule_configs SET anchor=COALESCE(anchor,?) WHERE revision=?',(anchor,current))
            db.execute('INSERT INTO schedule_configs VALUES(?,?,?,?,?,?)',(current+1,now,new_anchor,new_base,on,off))
            db.execute("UPDATE schedule SET anchor=?,last_phase=NULL,outcome='recovery_requested' WHERE id=1",(new_anchor,))
            self._wait(db)
            self.defer_started=None
            self.retry_after=0
            self.reconciled=False
            return True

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
            db.execute("DELETE FROM override_state")
            db.execute("UPDATE schedule SET suspended=1,outcome='manual suspension' WHERE id=1")
            db.execute("UPDATE authority_status SET resume_pending=0,wait_reason=NULL,retry_at=NULL,wait_since=NULL WHERE id=1")

    def resume(self):
        # Preserve phase and never erase prior attempts, including uncertain ones.
        with self.lock(), self.connect() as db:
            db.execute("UPDATE schedule SET anchor=COALESCE(anchor,?),suspended=0,outcome='armed' WHERE id=1", (int(self.clock()),))

    def activate(self, on, off, revision):
        if any(type(v) is not int for v in (on,off,revision)) or not all(300<=v<=86400 for v in (on,off)):
            raise ValueError('Invalid schedule durations')
        with self.lock(), self.connect() as db:
            anchor,suspended,last,outcome = db.execute('SELECT anchor,suspended,last_phase,outcome FROM schedule WHERE id=1').fetchone()
            if anchor is not None or outcome != 'not armed' or self.configuration(db)[0] != revision:
                return False
            now=int(self.clock())
            db.execute('INSERT INTO schedule_configs VALUES(?,?,?,?,?,?)',(revision+1,now,now,0,on,off))
            db.execute("UPDATE schedule SET anchor=?,suspended=0,outcome='recovery_requested' WHERE id=1",(now,))
            return True

    def recover(self):
        """Explicit operator request; never arm an unconfigured schedule."""
        with self.lock(), self.connect() as db:
            anchor, suspended, last, outcome = self.status()
            if db.execute("SELECT 1 FROM override_state WHERE outcome NOT IN ('failed','pending')").fetchone(): return False
            if anchor is None or outcome == 'manual suspension':
                return False
            if db.execute("SELECT 1 FROM attempts WHERE outcome='pending' UNION ALL SELECT 1 FROM recovery_attempts WHERE outcome='pending'").fetchone():
                return False
            if not suspended:
                return False
            db.execute("DELETE FROM override_state")
            db.execute("UPDATE schedule SET suspended=0,outcome='recovery_requested' WHERE id=1")
            db.execute('INSERT INTO recovery_events VALUES (?,?)', (self.clock(), 'manual recovery requested'))
            self._wait(db)
            self.defer_started = None
            self.retry_after = 0
            return True

    def tick(self):
        with self.lock():
            anchor, suspended, last, state = self.status()
            if anchor is None:
                return
            with self.connect() as db:
                _, _, _, base, on, off = self.configuration(db)
                phase, _ = self.phase_at(self.clock(),anchor,base,on,off)
                pending = db.execute("SELECT phase,desired FROM attempts WHERE outcome='pending'").fetchone()
                recovery_pending = db.execute("SELECT request_id,desired FROM recovery_attempts WHERE outcome='pending'").fetchone()
            if recovery_pending:
                with self.connect() as db:
                    db.execute("UPDATE recovery_attempts SET outcome='restart_unresolved' WHERE request_id=?", (recovery_pending[0],))
                    db.execute("UPDATE schedule SET suspended=1,outcome='restart_unresolved' WHERE id=1")
                    self._resume_finished(db,recovery_pending[1],'failed',recovery_pending[0])
                return
            if pending:
                # A crash may have occurred before or after dispatch. Observe only.
                try:
                    observed = self.service.observe_relay(self.device_id)
                except Exception:
                    observed = None
                result = 'restart_observed_compliant' if observed is not None and observed == bool(pending[1]) else 'restart_unresolved'
                with self.connect() as db:
                    db.execute('UPDATE attempts SET outcome=? WHERE phase=?', (result,pending[0]))
                    db.execute('UPDATE schedule SET suspended=1,outcome=? WHERE id=1', (result,))
                return
            if self._override_tick():
                return
            anchor, suspended, last, state = self.status()
            if suspended:
                return
            if phase < base or (last is not None and phase < last):
                with self.connect() as db:
                    db.execute("UPDATE schedule SET suspended=1,outcome='clock regression' WHERE id=1")
                    self._resume_finished(db,phase%2==0,'failed')
                return
            recovering = state in (DEFERRED, 'recovery_requested')
            if recovering:
                if self.defer_started is None:
                    self.defer_started = self.clock()
                if self.clock() - self.defer_started >= 900:
                    with self.connect() as db:
                        db.execute("UPDATE schedule SET suspended=1,outcome='recovery timeout' WHERE id=1")
                        self._resume_finished(db,phase%2==0,'failed')
                    self.defer_started = None
                    return
                if self.clock() < self.retry_after:
                    return
                self.retry_after = self.clock() + 30
                try:
                    observed = self.service.observe_relay(self.device_id)
                except Exception:
                    observed = None
                if observed is None:
                    return
                if observed == (phase % 2 == 0):
                    with self.connect() as db:
                        db.execute("UPDATE schedule SET last_phase=?,outcome='recovery_observed_compliant' WHERE id=1", (phase,))
                        db.execute('INSERT INTO recovery_events VALUES (?,?)', (self.clock(), f'phase {phase} observed compliant'))
                        self._resume_finished(db,phase%2==0,'verified')
                    self.reconciled = True
                    self.defer_started = None
                    return
            if phase == last and not recovering:
                if not self.reconciled:
                    try:
                        observed = self.service.observe_relay(self.device_id)
                    except Exception:
                        observed = None
                    if observed is None or observed != (phase % 2 == 0):
                        with self.connect() as db:
                            db.execute("UPDATE schedule SET suspended=1,outcome='restart state mismatch or unavailable' WHERE id=1")
                    self.reconciled = True
                return
            self.reconciled = True
            desired = phase % 2 == 0
            request_id = f'DM2-P1:{anchor}:{phase}' if self.device_id == DEVICE else f'DM2:{self.device_id}:{anchor}:{phase}'
            if recovering:
                with self.connect() as db:
                    deadline=db.execute('SELECT retry_at FROM authority_status WHERE id=1').fetchone()[0]
                if deadline is not None and self.clock()<deadline:
                    return
                request_id += ':recovery:' + uuid.uuid4().hex
            with self.connect() as db:
                if recovering:
                    db.execute('CREATE TABLE IF NOT EXISTS recovery_attempts (request_id TEXT PRIMARY KEY, phase INTEGER, desired INTEGER, outcome TEXT)')
                    db.execute('INSERT INTO recovery_attempts VALUES(?,?,?,?)', (request_id,phase,int(desired),'pending'))
                else:
                    db.execute('INSERT INTO attempts VALUES(?,?,?,?)', (phase,request_id,int(desired),'pending'))
                db.execute("UPDATE schedule SET last_phase=?,outcome='pending' WHERE id=1", (phase,))
            request = ActionRequest(request_id,self.device_id,Action.SET_RELAY,datetime.now(timezone.utc).isoformat(),'rems-schedule','DM2-P1 phase',relay_on=desired)
            try:
                evidence = self.service.execute(request)
                result = evidence.outcome
            except Exception:
                LOG.exception('Schedule execution interrupted; suspending')
                # Leave pending evidence for explicit restart reconciliation.
                with self.connect() as db:
                    db.execute("UPDATE schedule SET suspended=1,outcome='execution interrupted' WHERE id=1")
                    self._resume_finished(db,desired,'failed',request_id)
                return
            with self.connect() as db:
                temporary = result is Outcome.BLOCKED and getattr(evidence,'detail',None) in TEMPORARY
                if recovering:
                    db.execute('UPDATE recovery_attempts SET outcome=? WHERE request_id=?', (result.value,request_id))
                else:
                    db.execute('UPDATE attempts SET outcome=? WHERE phase=?', (result.value,phase))
                db.execute('UPDATE schedule SET outcome=?,suspended=? WHERE id=1', (DEFERRED if temporary else result.value,int(not temporary and result is not Outcome.VERIFIED)))
                if temporary:
                    self._wait(db,evidence)
                else:
                    self._resume_finished(db,desired,'verified' if result is Outcome.VERIFIED else 'failed',request_id)
                    self.defer_started = None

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
