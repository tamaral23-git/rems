from rems.metar_archive import parse_csv
from rems.environmental_history import outdoor_differentials
import pytest

def test_archive():
    r=parse_csv('station,valid,tmpf,dwpf,alti,sknt,drct,gust\nPGSN,2026-12-01 00:00,82.4,75.2,30,10,90,M\n')[0]
    assert r['temp']==pytest.approx(28);assert r['dewp']==pytest.approx(24);assert r['altim']==pytest.approx(1015.9166);assert 'wgst' not in r
    with pytest.raises(ValueError):parse_csv('station,valid,tmpf,dwpf\nPGUM,2026-12-01 00:00,80,70\n')

def test_differential():
    d={'source':'shelly_ht_gen3','device_id':'a','label':'A','samples':[{'at':'2026-12-01T00:10:00+00:00','temperature_c':27,'absolute_humidity_g_m3':17}]}
    o=[{'at':'2026-12-01T00:00:00+00:00','temperature_c':28,'absolute_humidity_g_m3':20},{'at':'2026-12-01T01:00:00+00:00','temperature_c':30}]
    s=outdoor_differentials([d],o)[0]['samples'];assert len(s)==1;assert s[0]['temperature_c']==-1;assert s[0]['absolute_humidity_g_m3']==-3;assert s[0]['offset_seconds']==600
