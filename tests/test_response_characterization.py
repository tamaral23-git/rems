"""E4.3 actual paired observations, coverage and censoring, no command path."""
from datetime import timezone
from math import isclose

from rems.response_characterization import (
    hourly_windows, excursions, attach_exposure, recovery_summary,
    regime_comparison, characterize, weather_at, operating_profiles,
)
from rems.frigidaire_analysis import Timeline,HOUR
from rems.joint_analysis import Segment, overlap, baseline_point

M=60000
START=100*HOUR
BASE={'temperature_c':[27.5,28.0],'relative_humidity_pct':[60.,62.]}
# Indoor AH 16.3 at 27.75 is in the baseline; high AH/T outside.
def point(at,t=27.75,ah=16.3):
    return at,{'at_ms':at,'temperature_c':t,'relative_humidity_pct':61.,'absolute_humidity_g_m3':ah}
def tl(rows):
    return Timeline([point(START+m*M,t,ah) for m,t,ah in rows])
def station():
    return tl([(-10,27,21),(50,27,21),(110,27,21)])
def index(series):
    common=list(overlap(series))
    return common,[b for _,b,_ in common]
def meters(a,b):
    return [[Segment(a,b,'on',12*(b-a)/HOUR)],
            [Segment(a,b,'off',0)],
            [Segment(a,b,'compressor',200*(b-a)/HOUR,setting='dry / low / 60%')]]


def test_actual_hourly_rates_and_weather_matching():
    t=tl([(m,27.6+m/100,16.0+m/100) for m in range(5,56,10)])
    rows,cov=hourly_windows(t,station(),START,START+HOUR,BASE,baseline_point,timezone.utc)
    assert cov=={'clock_hours':1,'rejected_room_windows':0}
    r=rows[0]
    assert r['start_ms']==START+5*M and r['end_ms']==START+55*M
    assert isclose(r['temperature_rate_c_h'],.6)
    assert isclose(r['moisture_rate_g_m3_h'],.6)
    assert r['outdoor']['start_at_ms']==START-10*M
    assert isclose(r['outdoor']['moisture_gradient_g_m3'],4.95)
    attach_exposure(rows,index(meters(START,START+HOUR)),(None,None),.5)
    assert r['equipment']['qualified']
    assert isclose(r['equipment']['observed_energy_wh'],212*50/60)
    assert r['equipment']['active_pct']['bedroom']==0
    assert r['equipment']['active_mean_power_w']['living_room']==12
    assert len(operating_profiles(rows,'living_room'))==1


def test_sensor_gap_rejected_and_weather_not_bridged():
    t=tl([(0,28,17),(10,28,17),(30,28,17),(45,28,17),(60,28,17)])
    rows,cov=hourly_windows(t,station(),START,START+HOUR,BASE,baseline_point,timezone.utc)
    assert not rows and cov['rejected_room_windows']==1
    assert weather_at(tl([(-90,27,21)]),START,START+M) is None
    assert weather_at(tl([(-50,27,21),(55,27,21)]),START,START+HOUR) is None
    assert weather_at(tl([(1,27,21)]),START,START+HOUR) is None


def test_partial_meter_evidence_never_assumed_off():
    t=tl([(m,27.75,16.3) for m in range(0,61,10)])
    rows,_=hourly_windows(t,station(),START,START+HOUR,BASE,baseline_point,timezone.utc)
    attach_exposure(rows,index(meters(START,START+30*M)),(None,None),.5)
    assert rows[0]['equipment']['coverage_pct']==50
    assert not rows[0]['equipment']['qualified']
    assert rows[0]['equipment']['observed_energy_wh']==106
    assert not operating_profiles(rows,'living_room')
    attach_exposure(rows,([],[]),(None,None),.5)
    assert rows[0]['equipment']['observed_energy_wh'] is None
    assert rows[0]['equipment']['active_pct']['living_room'] is None


def test_confirmed_recovery_brackets_and_cost():
    # First single excursion is noise; one in-band sample later is not return.
    t=tl([(0,27.75,16.3),(5,28.5,18),(10,27.75,16.3),
          (15,28.5,18),(20,28.5,18),(25,27.75,16.3),(30,28.5,18),
          (35,27.75,16.3),(40,27.75,16.3)])
    rows=excursions(t,START,START+HOUR,BASE,baseline_point,'combined')
    assert len(rows)==1
    r=rows[0]
    assert r['start_ms']==START+15*M and r['start_bracket_ms']==[START+10*M,START+15*M]
    assert r['complete'] and r['observed_minutes']==20
    assert r['return_confirmed_ms']==START+40*M
    attach_exposure(rows,index(meters(START,START+HOUR)),(None,None),.5)
    result=recovery_summary(rows)
    assert result['complete_recoveries']==1 and result['energy_qualified_recoveries']==1
    assert isclose(result['median_common_energy_wh'],212/3)


def test_censored_recovery_is_not_complete_and_no_gap_bridge():
    t=tl([(0,28.5,18),(5,28.5,18),(10,27.75,16.3),(15,27.75,16.3),
          (20,28.5,18),(25,28.5,18),(50,27.75,16.3),(55,27.75,16.3),
          (60,28.5,18),(65,28.5,18)])
    rows=excursions(t,START,START+70*M,BASE,baseline_point,'combined')
    assert len(rows)==3
    assert [r['end_reason'] for r in rows]==['recovered','sensor_gap','window_end']
    assert rows[0]['left_censored'] and not any(r['complete'] for r in rows)
    attach_exposure(rows,([],[]),(None,None),.5)
    result=recovery_summary(rows)
    assert result['median_recovery_minutes'] is None and result['median_common_energy_wh'] is None
    assert result['gap_censored']==1 and result['window_end_censored']==1


def test_moisture_and_temperature_independent_and_no_meter_data():
    t=tl([(m,27.75,18 if m<30 else 16.3) for m in range(0,61,5)])
    summary,detail=characterize({'living_room':t,'bedroom':t,'outdoor':station()},lambda:iter(()),
          START,START+HOUR,BASE,baseline_point,timezone.utc,(None,None),None)
    assert summary['status']=='observed'
    room=summary['rooms']['living_room']
    assert room['coverage']['qualified_room_windows']==1
    assert room['coverage']['meter_qualified_windows']==0
    assert room['recoveries']['temperature']['confirmed_excursions']==0
    assert room['recoveries']['moisture']['confirmed_excursions']==1
    assert room['recoveries']['moisture']['complete_recoveries']==0 # left censored
    assert detail['living_room']['hourly_windows'][0]['equipment']['observed_energy_wh'] is None


def regime_rows():
    rows=[]
    for half in range(2):
        for n in range(2):
            for h in range(2):
                for band in range(2):
                    t=START+(half*72+n*24+h*2+band)*HOUR
                    rows.append({'start_ms':t,'end_ms':t+HOUR,'local_day':str(half*2+n),
                        'start_temperature_c':27.7,'start_absolute_humidity_g_m3':16.2+band,
                        'temperature_rate_c_h':.2-.15*half,'moisture_rate_g_m3_h':.3-.3*half,
                        'equipment':{'qualified':True,'provisional_mapping_minutes':0,'setting':'low 60%',
                          'active_pct':{'living_room':100,'bedroom':100,'frigidaire':50},
                          'active_mean_power_w':{'living_room':12,'bedroom':8,'frigidaire':200}},
                        'outdoor':{'start_temperature_c':27,'moisture_gradient_g_m3':4.0}})
    return rows


def test_matched_regime_candidate_and_insufficient_evidence():
    rows=regime_rows()
    r=regime_comparison(rows,START,START+144*HOUR)
    assert r['status']=='observed' and r['matched_strata']==2
    assert r['early_windows']==8 and r['recent_windows']==8
    assert r['temperature_candidate'] and r['moisture_candidate']
    assert isclose(r['moisture_shift_g_m3_h'],-.3)
    assert regime_comparison(rows,START,START+24*HOUR)['status']=='insufficient_window'
    for x in rows:x['equipment']['provisional_mapping_minutes']=1
    assert regime_comparison(rows,START,START+144*HOUR)['status']=='insufficient_matched_evidence'


def test_regime_does_not_compare_changed_equipment_or_one_day():
    rows=regime_rows()
    for r in rows:
        if r['start_ms']>=START+72*HOUR:r['equipment']['setting']='medium 60%'
    assert regime_comparison(rows,START,START+144*HOUR)['matched_strata']==0
    rows=regime_rows()
    for r in rows:r['local_day']='same day'
    assert regime_comparison(rows,START,START+144*HOUR)['matched_strata']==0
