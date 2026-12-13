import pytest
from rems.observation_contract import storage_batch
from rems.reporting_profiles import reporting_profile

@pytest.mark.parametrize('source,metrics', [
    ('shelly_plug_gen4', [('power_w', 10.5, 'W'), ('energy_wh_counter', 20., 'Wh'), ('switch_output', 1, 'bool')]),
    ('shelly_ht_gen3', [('temperature_c', 28., 'C'), ('relative_humidity_pct', 61., '%')]),
    ('mqtt', [('relative_humidity_pct', 60., '%')]),
    ('frigidaire_cloud', [('internal_temperature_c', 27., 'C'), ('internal_humidity_pct', 60., '%'), ('target_humidity_pct', 60., '%')]),
    ('mqtt', [('temperature_c', -300., 'C')]), # preserve legacy ingestion, not scientific validity
    ('mqtt', []),
])
def test_exact_legacy_projection(source, metrics):
    device = {'id':'test', 'room':'Living Room'}
    now = '2026-12-13T00:00:00+00:00'
    expected = [('test','Living Room',m,v,u,now,now,source,'ok') for m,v,u in metrics]
    assert storage_batch(device, iter(metrics), now, now, source) == expected

@pytest.mark.parametrize('kind,enabled,mqtt,active,sources,interval,threshold', [
    ('shelly_plug_gen4',True,False,True,('shelly_plug_gen4',),61,180),
    ('shelly_ht_gen3',False,True,True,('mqtt',),None,1800),
    ('shelly_ht_gen3',True,True,True,('shelly_ht_gen3','mqtt'),61,1800),
    ('shelly_ht_gen3',False,False,False,(),None,1800),
    ('frigidaire_cloud',True,False,True,('frigidaire_cloud',),120,240),
])
def test_profile(kind,enabled,mqtt,active,sources,interval,threshold):
    device = dict(type=kind, enabled=enabled, mqtt_topic='sensor' if mqtt else None, poll_seconds=120)
    p = reporting_profile(device, {'poll_seconds':61})
    assert (p.active,p.sources,p.poll_seconds,p.stale_seconds)==(active,sources,interval,threshold)
    assert reporting_profile(device, {'reporting_monitoring':{'stale_seconds_by_type':{kind:333}}}).stale_seconds == 333
