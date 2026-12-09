import sqlite3
from datetime import datetime, timedelta, timezone
from rems.app import init_db, create_app
from rems.health_events import init_health_events
from rems.notification_rules import init_notifications
from rems.telegram_delivery import init_delivery, init_activation, enqueue_decisions, deliver_due, recent_deliveries


def setup(tmp_path):
    path = tmp_path/'test.sqlite3'
    init_db(path)
    init_health_events(path)
    init_notifications(path)
    init_delivery(path)
    init_activation(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO notification_decisions(at,device_id,severity,kind,message) VALUES (?,?,?,?,?)",
                   ('2026-11-20T00:00:00+00:00','sensor','warning','problem','sensor stale'))
    return path


def test_delivery_deduplicated_persistent_and_endpoint(tmp_path):
    db = setup(tmp_path)
    now = datetime(2026,11,20,tzinfo=timezone.utc)
    assert enqueue_decisions(db,now) == 1
    assert enqueue_decisions(db,now) == 0
    sent=[]
    assert deliver_due(db,'token','chat',now, sender=lambda t,c,m: sent.append(m)) == [(1,'delivered')]
    assert len(sent)==1 and 'sensor stale' in sent[0]
    assert deliver_due(db,'token','chat',now+timedelta(hours=1), sender=lambda *args: sent.append('duplicate')) == []
    assert len(sent)==1
    init_delivery(db)
    assert recent_deliveries(db)[0]['status']=='delivered'
    result=create_app({'devices':[]},db).test_client().get('/api/telegram-deliveries')
    assert result.status_code==200 and result.json['deliveries'][0]['status']=='delivered'


def test_retry_after_failure(tmp_path):
    db=setup(tmp_path)
    now=datetime(2026,11,20,tzinfo=timezone.utc)
    enqueue_decisions(db,now)
    def fail(*args):
        raise TimeoutError('private details must not be stored')
    assert deliver_due(db,'token','chat',now,sender=fail)==[(1,'retry')]
    assert recent_deliveries(db)[0]['last_error']=='TimeoutError'
    assert deliver_due(db,'token','chat',now+timedelta(seconds=29),sender=fail)==[]
    assert deliver_due(db,'token','chat',now+timedelta(seconds=30),sender=lambda *args: None)==[(1,'delivered')]
    assert recent_deliveries(db)[0]['attempts']==2
