import pytest
from rems.observation_contract import observation_batch

@pytest.mark.parametrize('source', ['shelly_plug_gen4','mqtt','frigidaire_cloud','simulated'])
def test_projection(source):
    stamp='2026-12-13T00:00:00+00:00'
    obs,=observation_batch({'id':'p','room':'LV'}, [('power_w',10.5,'W')],stamp,stamp,source)
    assert obs.validate().storage_row()==('p','LV','power_w',10.5,'W',stamp,stamp,source,'ok')

@pytest.mark.parametrize('metric,value,unit,stamp', [('power_w',float('nan'),'W','2026-12-13T00:00:00+00:00'),('power_w',1,'kW','2026-12-13T00:00:00+00:00'),('relative_humidity_pct',101,'%','2026-12-13T00:00:00+00:00'),('power_w',1,'W','2026-12-13T00:00:00')])
def test_invalid(metric,value,unit,stamp):
    obs,=observation_batch({'id':'p','room':'LV'},[(metric,value,unit)],stamp,stamp,'simulated')
    with pytest.raises(ValueError): obs.validate()
