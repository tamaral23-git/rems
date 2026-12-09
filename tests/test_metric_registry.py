import pytest
from rems.metric_registry import METRICS, Kind, resolve, classify_stream

@pytest.mark.parametrize('name,unit', [('temperature_c','C'),('relative_humidity_pct','%'),('internal_temperature_c','C'),('internal_humidity_pct','%'),('power_w','W'),('energy_wh_counter','Wh'),('switch_output','bool'),('target_humidity_pct','%')])
def test_current_contract(name,unit):
    assert resolve(name,unit).outputs
    with pytest.raises(ValueError): resolve(name,'wrong')

def test_semantics():
    assert resolve('power_w','W').kind == Kind.POWER
    assert resolve('energy_wh_counter','Wh').kind == Kind.COUNTER
    assert resolve('target_humidity_pct','%').kind == Kind.SETPOINT
    assert resolve('relative_humidity_pct','%').pairing == 'temperature_c'
    assert resolve('internal_humidity_pct','%').pairing == 'internal_temperature_c'
    assert not resolve('switch_output','bool').accepts(.5)
    assert resolve('switch_output','bool').accepts(1)
    assert not resolve('relative_humidity_pct','%').accepts(101)
    assert not resolve('temperature_c','C').accepts(float('nan'))
    assert not resolve('energy_wh_counter','Wh').accepts(-1)
    assert resolve('power_w','W').accepts(-1)

def test_future_and_unknown():
    for m in METRICS.values():
        if m.future:
            with pytest.raises(ValueError): resolve(m.name,m.unit)
            assert resolve(m.name,m.unit,allow_future=True) == m
    assert not resolve('wind_direction_deg','deg',allow_future=True).accepts(360)
    with pytest.raises(ValueError): resolve('unknown','W')

def test_lifecycle():
    s=dict(device_id='d',metric='temperature_c',source='mqtt',valid_to_ms=None)
    assert classify_stream(s)=='unclassified'
    assert classify_stream(s,expected_sources={('d','temperature_c','mqtt')})=='expected'
    assert classify_stream(s,expected_sources=set())=='not_expected'
    assert classify_stream(dict(s,valid_to_ms=100))=='bounded'
