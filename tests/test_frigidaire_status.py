from datetime import datetime, timezone, timedelta
from rems.frigidaire_status import property_view

NOW = datetime(2026,12,5,tzinfo=timezone.utc)
AT = NOW.isoformat()

def test_reported_filter_preserves_raw_value():
    result=property_view({'filterState':{'value':'Dirty','at':AT}}, {'last_success':AT}, now=NOW)
    assert result['filterState']=={'value':'Dirty','at':AT,'quality':'reported'}
    assert result['waterTankFull']['quality']=='unavailable'

def test_omitted_filter_not_current():
    old=(NOW-timedelta(seconds=60)).isoformat()
    result=property_view({'filterState':{'value':'Clean','at':old}}, {'last_success':AT}, now=NOW)
    assert result['filterState']['quality']=='not reported in latest poll'
    assert result['filterState']['value']=='Clean'

def test_failed_poll_and_expired_state():
    states={'filterState':{'value':'Clean','at':AT}}
    assert property_view(states,{'last_success':AT,'error':'offline'},now=NOW)['filterState']['quality']=='stale'
    assert property_view(states,{'last_success':AT},60,now=NOW+timedelta(seconds=181))['filterState']['quality']=='stale'

def test_invalid_timestamp():
    assert property_view({'filterState':{'value':'Clean','at':'bad'}},{},now=NOW)['filterState']['quality']=='unavailable'
