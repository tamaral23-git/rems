import sqlite3
from datetime import datetime, timedelta, timezone
from rems.app import init_db, create_app
from rems.health_events import init_health_events
from rems.notification_rules import init_notifications, evaluate_notifications, recent_notification_decisions


def test_delayed_warning_critical_recovery_and_restart(tmp_path):
    db = tmp_path / 'test.sqlite3'
    init_db(db); init_health_events(db); init_notifications(db)
    base = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    stamp = lambda n: (base + timedelta(seconds=n)).isoformat(timespec='seconds')
    config = {'devices': [], 'notifications': {'warning_after_seconds': 120,
              'critical_after_seconds': 300, 'cooldown_seconds': 60}}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO reporting_state VALUES ('plug','stale',?)", (stamp(0),))
        conn.execute("INSERT INTO health_events(at,device_id,label,previous_state,state,event_type,reason) VALUES (?,?,?,?,?,?,?)",
                     (stamp(0),'plug','Plug','reporting','stale','problem','test'))
    assert evaluate_notifications(db, config, base + timedelta(seconds=119)) == []
    warning = evaluate_notifications(db, config, base + timedelta(seconds=120))
    assert len(warning) == 1 and warning[0]['severity'] == 'warning'
    assert evaluate_notifications(db, config, base + timedelta(seconds=200)) == []
    critical = evaluate_notifications(db, config, base + timedelta(seconds=301))
    assert len(critical) == 1 and critical[0]['severity'] == 'critical'
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE reporting_state SET state='reporting',observed_at=? WHERE device_id='plug'", (stamp(320),))
        conn.execute("INSERT INTO health_events(at,device_id,label,previous_state,state,event_type,reason) VALUES (?,?,?,?,?,?,?)",
                     (stamp(320),'plug','Plug','stale','reporting','recovered','test'))
    recovery = evaluate_notifications(db, config, base + timedelta(seconds=321))
    assert len(recovery) == 1 and recovery[0]['kind'] == 'recovery'
    init_notifications(db)
    assert evaluate_notifications(db, config, base + timedelta(seconds=322)) == []
    assert len(recent_notification_decisions(db)) == 3
    response = create_app(config, db).test_client().get('/api/notification-decisions')
    assert response.status_code == 200 and response.json['delivery_enabled'] is False


def test_no_alert_for_baseline_or_brief_failure(tmp_path):
    db = tmp_path / 'test.sqlite3'
    init_db(db); init_health_events(db); init_notifications(db)
    now = datetime(2026,11,20,tzinfo=timezone.utc)
    config = {'notifications': {'warning_after_seconds': 300}}
    with sqlite3.connect(db) as conn:
        conn.execute('INSERT INTO reporting_state VALUES (?,?,?)', ('plug','stale',now.isoformat()))
    assert evaluate_notifications(db, config, now) == []
    assert len(evaluate_notifications(db, config, now + timedelta(hours=1))) == 1
    assert evaluate_notifications(db, {'notifications': {'enabled': False}}, now) == []
