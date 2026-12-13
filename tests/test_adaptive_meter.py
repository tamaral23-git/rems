import sqlite3
from datetime import datetime, timezone, timedelta
from rems.meter_health import detect_frozen_meters

def test_adaptive_meter(tmp_path):
    path=tmp_path/'meter.db'
    now=datetime.now(timezone.utc).replace(microsecond=0)
    device={'id':'p','enabled':True,'type':'shelly_plug_gen4'}
    cfg={'adaptive':True,'min_samples':6}
    def check(power, minutes, changing=False, off=False, gap=False):
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY,device_id TEXT,metric TEXT,value REAL,observed_at TEXT)')
            db.execute('DELETE FROM samples')
            for i in range(minutes+1):
                if gap and i in (minutes-2,minutes-3): continue
                at=(now-timedelta(minutes=minutes-i)).isoformat()
                for metric,value in [('power_w',power),('energy_wh_counter',100+i*.1 if changing else 100),('switch_output',0 if off else 1)]:
                    db.execute('INSERT INTO samples(device_id,metric,value,observed_at) VALUES(?,?,?,?)',('p',metric,value,at))
        result=detect_frozen_meters(path,[device],cfg,now)[0]
        if changing and not off and not gap: assert result['reason']=='changing_readings'
        return result['suspected_frozen']
    assert not check(4.4,5)
    assert not check(4.4,6)
    assert check(4.4,7)
    assert check(100,5)
    assert not check(100,4)
    assert not check(100,8,changing=True)
    assert not check(100,8,off=True)
    assert not check(100,8,gap=True)
