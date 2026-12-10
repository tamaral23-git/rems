from rems.adapters.shelly_diagnostics import assess


def status(clock=1796871359, power=0, current=0):
    return {'sys':{'unixtime':clock,'last_sync_ts':1796874970},'switch:0':{'output':True,'apower':power,'current':current,'timer_started_at':1796871622.47,'aenergy':{'total':4083.603,'minute_ts':1796876040}}}


def test_incident():
    result=assess(status(),1796886883)
    assert result['state']=='warning'
    assert set(result['issues'])=={'clock_offset','sync_timestamp_ahead','energy_timestamp_ahead','timer_timestamp_ahead','zero_meter_with_time_fault'}
    assert not result['recovery_authorized']


def test_recovered():
    s=status(1796887828,11.4,.154)
    s['sys']['last_sync_ts']=1796887709
    s['switch:0']['timer_started_at']=1796887705.56
    s['switch:0']['aenergy']['minute_ts']=1796887800
    assert assess(s,1796887828)['state']=='no_anomaly_detected'


def test_idle_not_fault():
    s=status(1796887828)
    assert assess(s,1796887828)['state']=='no_anomaly_detected'


def test_missing_required():
    s=status(); del s['switch:0']['apower']
    assert 'required_measurements_missing' in assess(s,1796871359)['issues']


def test_missing_clock():
    s=status(); del s['sys']['unixtime']
    assert assess(s,1796871359)['state']=='unknown'


def test_adapter_evidence_without_extra_rpc(monkeypatch):
    from rems.adapters import shelly
    class Response:
        def raise_for_status(self): pass
        def json(self): return status()
    calls=[]
    def get(*args, **kwargs):
        calls.append(args)
        return Response()
    monkeypatch.setattr(shelly.requests,'get',get)
    samples=shelly.read_device({'host':'192.168.1.108','type':'shelly_plug_gen4'})
    assert len(calls)==1
    assert samples==[('power_w',0.,'W'),('energy_wh_counter',4083.603,'Wh'),('switch_output',1,'bool')]
    assert samples.diagnostics['state']=='warning'


def test_cache_expiration(tmp_path, monkeypatch):
    from rems.device_management import DeviceManager
    m=DeviceManager({'devices':[], 'poll_seconds':60},tmp_path/'raw.db')
    m.record_diagnostics('plug',assess(status(),1796871359))
    monkeypatch.setattr('rems.device_management.time.time',lambda:1796871360)
    assert m.device_diagnostics('plug')['state']=='warning'
    monkeypatch.setattr('rems.device_management.time.time',lambda:1796871600)
    assert m.device_diagnostics('plug')['state']=='unknown'
    m.record_diagnostics('plug',None)
    assert m.device_diagnostics('plug')['state']=='unknown'
