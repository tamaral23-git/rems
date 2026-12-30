"""E4.4a: strictly chronological evaluation and evidence integrity."""
from copy import deepcopy
import json
from pathlib import Path
import pytest

from rems.model_benchmark import (
    HOUR, MIN_TRAIN, MIN_TEST, ROOMS, VERSION, benchmark, main
)
from rems.joint_analysis import VERSION as JOINT_VERSION
from rems.response_characterization import VERSION as RESPONSE_VERSION

START = 500000 * HOUR


def fixture(hours=120):
    data = []
    for i in range(hours):
        a = START + i*HOUR
        # Alternating known changes, exact adjacent boundary sample deliberately
        # present to exercise chronological exclusion.
        temp, ah = 27.5, 16.0
        data.append({'clock_start_ms':a,'start_ms':a,'end_ms':a+HOUR,
                     'start_temperature_c':temp,'end_temperature_c':temp+.2,
                     'start_absolute_humidity_g_m3':ah,'end_absolute_humidity_g_m3':ah-.1,
                     'outdoor':{'start_temperature_c':29,'end_temperature_c':30},
                     'equipment':{'qualified':True,'provisional_mapping_minutes':0,
                         'observed_energy_wh':20,'observed_cost_usd':.01}})
    return {'version':JOINT_VERSION,'hours':hours,'start_ms':START,'end_ms':START+hours*HOUR,
            'environmental_response':{'version':RESPONSE_VERSION},
            'response_detail':{role:{'hourly_windows':deepcopy(data)} for role in ROOMS},
            'combined':{'total':{'observed_hours':100,'energy_kwh':0,'cost_usd':0}}}


def test_chronological_holdout_and_scores():
    out = benchmark(fixture())
    split = out['split']['validation_start_ms']
    assert split == START+90*HOUR
    assert out['version'] == VERSION and out['status'] == 'benchmark_ready'
    for room in out['rooms'].values():
        assert room['training']['qualified_windows'] == 89
        assert room['validation']['qualified_windows'] == 30
        assert room['boundary_excluded_windows'] == 1
        assert max(r['end_ms'] for r in room['training_rows']) < split
        assert min(r['start_ms'] for r in room['validation_rows']) >= split
        assert room['metrics']['persistence']['temperature_c']['mae'] == pytest.approx(.2)
        assert room['metrics']['persistence']['absolute_humidity_g_m3']['mae'] == pytest.approx(.1)
        for model in ('median_change','indoor_analogue'):
            assert room['metrics'][model]['temperature_c']['mae'] == pytest.approx(0)
            assert room['metrics'][model]['absolute_humidity_g_m3']['mae'] == pytest.approx(0)
        assert room['analogue_supported_windows']==30 and room['analogue_fallback_windows']==0
        assert room['validation']['meter_weather_nonprovisional_windows']==30
    assert out['observed_common_meter_totals']['energy_kwh']==0
    assert out['observed_common_meter_totals']['estimated_cost_usd']==0


def test_validation_labels_and_future_exposure_never_affect_predictions():
    report = fixture()
    a = benchmark(report)
    for role in ROOMS:
        for r in report['response_detail'][role]['hourly_windows'][90:]:
            r['end_temperature_c'] += 3
            r['end_absolute_humidity_g_m3'] += 5
            r['outdoor'] = None
            r['equipment'] = {'qualified': False, 'provisional_mapping_minutes':90}
    b = benchmark(report)
    for role in ROOMS:
        assert a['rooms'][role]['trained_median_change']==b['rooms'][role]['trained_median_change']
        assert [r['predictions'] for r in a['rooms'][role]['validation_rows']]==[
                r['predictions'] for r in b['rooms'][role]['validation_rows']]
        assert a['rooms'][role]['metrics']!=b['rooms'][role]['metrics']
        assert b['rooms'][role]['validation']['meter_weather_nonprovisional_windows']==0
    assert a['source']['qualified_dataset_sha256']!=b['source']['qualified_dataset_sha256']


def test_analogue_fallback_and_comparable_support_subset():
    report = fixture()
    for role in ROOMS:
        r = report['response_detail'][role]['hourly_windows'][-1]
        r.update(start_temperature_c=35, end_temperature_c=35.2)
    room = benchmark(report)['rooms']['living_room']
    assert room['analogue_fallback_windows']==1
    assert room['analogue_supported_windows']==29
    row=room['validation_rows'][-1]
    assert row['predictions']['indoor_analogue']==row['predictions']['persistence']
    assert room['metrics']['indoor_analogue']['windows']==30
    assert room['analogue_supported_subset_metrics']['indoor_analogue']['windows']==29
    assert room['analogue_supported_subset_metrics']['persistence']['windows']==29


def test_insufficient_empty_and_zero_error():
    a=benchmark(fixture(24))
    assert a['status']=='insufficient_evidence'
    assert set(a['rooms']['living_room']['metrics'])=={'persistence'}
    report=fixture()
    report['response_detail']['bedroom']['hourly_windows']=[]
    for r in report['response_detail']['living_room']['hourly_windows']:
        r.update(end_temperature_c=r['start_temperature_c'],end_absolute_humidity_g_m3=r['start_absolute_humidity_g_m3'])
        r['equipment'].pop('provisional_mapping_minutes')
    b=benchmark(report)
    assert b['status']=='insufficient_evidence'
    assert b['rooms']['bedroom']['metrics']['persistence']['temperature_c']['mae'] is None
    assert b['rooms']['living_room']['metrics']['persistence']['temperature_c']['mae']==0
    assert b['rooms']['living_room']['metrics']['median_change']['temperature_c']['mae_skill_vs_persistence'] is None
    assert b['rooms']['living_room']['validation']['meter_weather_nonprovisional_windows']==0


@pytest.mark.parametrize('kind',['duplicate','short','invalid','wrong_version','bad_interval'])
def test_rejects_invalid_evidence(kind):
    report=fixture()
    rows=report['response_detail']['living_room']['hourly_windows']
    if kind=='duplicate': rows[1]=deepcopy(rows[0])
    if kind=='short': rows[0]['end_ms']=rows[0]['start_ms']+1000
    if kind=='invalid': rows[0]['start_absolute_humidity_g_m3']=float('nan')
    if kind=='wrong_version': report['version']='old'
    if kind=='bad_interval': report['end_ms']+=1
    with pytest.raises(ValueError): benchmark(report)


def test_cli_consumes_full_report_without_modifying_source(tmp_path,monkeypatch,capsys):
    p=tmp_path/'report.json';p.write_text(json.dumps(fixture()))
    original=p.read_bytes()
    output=tmp_path/'data/investigations/E4/benchmark.json'
    monkeypatch.setattr('sys.argv',['benchmark','--report',str(p),'--output',str(output)])
    main()
    assert p.read_bytes()==original
    result=json.loads(output.read_text())
    assert result['status']=='benchmark_ready'
    assert result['resource_usage']['process_peak_rss_kib']>0
    assert 'training_rows' not in json.loads(capsys.readouterr().out)['rooms']['living_room']
    with pytest.raises(SystemExit):main()


def test_cli_contention_does_not_analyze_or_publish(tmp_path,monkeypatch):
    from contextlib import contextmanager
    import rems.model_benchmark as module
    @contextmanager
    def locked(_):
        raise BlockingIOError('busy')
        yield
    def forbidden(*args,**kwargs):
        pytest.fail('analysis must not run under contention')
    cfg=tmp_path/'config.json'; cfg.write_text('{}')
    dest=tmp_path/'output.json'
    monkeypatch.setattr(module,'writer_lock',locked)
    monkeypatch.setattr(module,'analyze',forbidden)
    monkeypatch.setattr('sys.argv',['benchmark','--db',str(tmp_path/'source.db'),
                                   '--config',str(cfg),'--output',str(dest)])
    with pytest.raises(SystemExit): main()
    assert not dest.exists()
