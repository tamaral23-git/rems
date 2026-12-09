import sqlite3
from datetime import datetime, timedelta, timezone
from rems.app import init_db
from rems.health_events import init_health_events
from rems.notification_rules import init_notifications, evaluate_notifications
from rems.telegram_delivery import init_delivery, init_activation, enqueue_decisions, deliver_due

BASE=datetime(2026,11,20,tzinfo=timezone.utc)
def setup(tmp_path):
 p=tmp_path/'x.sqlite';init_db(p);init_health_events(p);init_notifications(p);init_delivery(p);return p

def test_baseline_bad_state_becomes_warning_and_deduplicates(tmp_path):
 p=setup(tmp_path)
 with sqlite3.connect(p) as db:db.execute('INSERT INTO reporting_state VALUES (?,?,?)',('plug','stale',BASE.isoformat()))
 c={'notifications':{'warning_after_seconds':300,'critical_after_seconds':1800,'cooldown_seconds':0}}
 assert evaluate_notifications(p,c,BASE)==[]
 assert evaluate_notifications(p,c,BASE+timedelta(seconds=299))==[]
 assert len(evaluate_notifications(p,c,BASE+timedelta(seconds=300)))==1
 assert evaluate_notifications(p,c,BASE+timedelta(seconds=301))==[]
 assert len(evaluate_notifications(p,c,BASE+timedelta(seconds=1801)))==1

def test_activation_excludes_history_and_recovers_only_delivered(tmp_path):
 p=setup(tmp_path)
 with sqlite3.connect(p) as db:
  db.execute("INSERT INTO notification_decisions(at,device_id,severity,kind,message) VALUES (?,?,?,?,?)",(BASE.isoformat(),'plug','warning','problem','old'))
 assert init_activation(p,BASE)==2
 assert enqueue_decisions(p,BASE)==0
 with sqlite3.connect(p) as db:
  db.execute("INSERT INTO notification_decisions(at,device_id,severity,kind,message) VALUES (?,?,?,?,?)",(BASE.isoformat(),'plug','warning','problem','new'))
 assert enqueue_decisions(p,BASE)==1
 sent=[]
 assert deliver_due(p,'token','chat',BASE,sender=lambda t,c,m:sent.append(m))==[(2,'delivered')]
 assert len(sent)==1 and 'new' in sent[0]
 assert init_activation(p,BASE)==2

def test_recovery_without_delivered_problem_not_enqueued(tmp_path):
 p=setup(tmp_path);init_activation(p,BASE)
 with sqlite3.connect(p) as db:
  db.execute("INSERT INTO notification_decisions(at,device_id,severity,kind,message) VALUES (?,?,?,?,?)",(BASE.isoformat(),'plug','recovery','recovery','ok'))
 assert enqueue_decisions(p,BASE)==0
