"""E5.2a: conditional one-hour environmental response evidence.

This is a retrospective conditional-response model, NOT a causal estimator or
prospective forecast. Only initial context is known at issue. Interval exposure
is measured after issue and used as a conditional input. The separate holdout
evaluates how well the response can be reconstructed GIVEN that exposure.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import math
from statistics import mean, median
import time

from . import environmental_objectives as objectives
from . import model_conditions as c, model_forecast as forecast, model_multivariable as m
from . import observation_pairing as pairing

VERSION = 'conditional-response-v1'
AUTHORITY = 'observation_only'
ROLES = (*m.ROOMS, 'frigidaire')
HORIZON = 60
WINDOW_HOURS = 672
MIN_TRAIN, MIN_EVAL = 48, 24
MIN_ANALOGS, MIN_DAYS, MAX_ANALOGS = 8, 3, 24
MAX_PER_DAY = 6
HALF_LIFE_DAYS = 7
INTERVAL_LEVEL = .80
MIN_GAIN = (.02, .05)  # °C and g/m³; practical evidence thresholds, not causal proof
MIN_RELATIVE_GAIN = .05
# Explicit physical scales fixed before replay; not fit on test data.
# Start temp/AH, outdoor differences, recent rates, then prior watts/duty.
CONTEXT_FIELDS = (*m.FIELDS, *m.GROUPS['weather'], *m.GROUPS['trend'],
                  *m.GROUPS['fans'], *m.GROUPS['frig_meter'])
CONTEXT_SCALE = (.5, .8, 2., 2., .35, .6, 8., 40., 8., 40., 100., 40.)
EXPOSURE_FIELDS = ('lv_mean_w','lv_duty_pct','br_mean_w','br_duty_pct',
                   'frig_mean_w','frig_compressor_duty_pct')
EXPOSURE_SCALE = (5., 25., 5., 25., 75., 25.)
MAX_COMPONENT_DISTANCE, MAX_CONTEXT_RMS = 2.5, 1.25


def spec_id(spec):
    # Price is not part of the environmental response fit. Include it for
    # the cost receipt; a tariff edit must not silently relabel this revision.
    return forecast.digest([VERSION, forecast.spec_hash(spec), spec['rate_usd_per_kwh']])


def bounds(start, end):
    span=end-start
    return (start, (start+span*60//100)//m.HOUR*m.HOUR,
            (start+span*80//100)//m.HOUR*m.HOUR, end)


def operation_bin(exposure):
    """Coarse measured duty regimes; continuous power and duty also matched."""
    def fan(x): return 'low' if x<10 else 'high' if x>=90 else 'mixed'
    def compressor(x): return 'low' if x<20 else 'high' if x>=60 else 'mixed'
    return '/'.join((fan(exposure[1]),fan(exposure[3]),compressor(exposure[5])))


def _flat(profiles):
    return [x for role in ROLES for x in profiles[role]['values']]


def _context(series, weather, meters, clock):
    initial=series.initial(clock)
    if initial is None:
        return None,'no_initial'
    issue,p=initial
    w=m.weather_feature(weather,issue,p)
    trend=m.trend_feature(series,issue,p)
    prior={r:meters[r].summarize(issue) for r in ROLES}
    if not w or not trend or any(x is None for x in prior.values()):
        return None,'incomplete_initial_context'
    return {'clock_start_ms':clock,'issue_ms':issue,'start_ms':p['at'],
            'initial_pair':p,'initial':p['values'],
            'context':p['values']+w['values']+trend['values']+_flat(prior),
            'context_receipts':{'weather':w,'trend':trend,'prior':prior}},None


def collect(series,weather,meters,begin,end,*,stop=None):
    """All labels and exposures must be received strictly before partition end.
    The label's complete tolerance window cannot cross the partition boundary.
    Retain a non-overlapping set of intervals within each partition."""
    rows=[]; rejected=Counter(); windows=0; last_end=None
    for clock in range(begin,end,m.HOUR):
        forecast.check_stop(stop)
        windows+=1
        row,why=_context(series,weather,meters,clock)
        if row is None:
            rejected[why]+=1; continue
        label,why=c.label(series,row,HORIZON,end-1)
        if label is None:
            rejected[why]+=1; continue
        a,b=row['start_ms'],label['end_ms']
        if a<begin or (last_end is not None and a<last_end):
            rejected['overlap_or_partition_start']+=1; continue
        # No meter sample observed AFTER the environmental label is used.
        measured={r:meters[r].summarize_interval(a,b,end-1) for r in ROLES}
        if any(v is None for v in measured.values()):
            rejected['incomplete_measured_exposure']+=1; continue
        exposure=_flat(measured)
        duration=(b-a)/m.HOUR
        energy={r:x['values'][0]*duration*x['evidence']['coverage_pct']/100/1000
                for r,x in measured.items()}
        rows.append({**row,**label,'exposure':exposure,'exposure_receipts':measured,
                     'operation_bin':operation_bin(exposure),'duration_hours':duration,
                     'rates':[(v-u)/duration for u,v in zip(row['initial'],label['actual'])],
                     'meter_observed_kwh':energy})
        last_end=b
    return rows,{'begin_ms':begin,'end_ms':end,'clock_windows':windows,
                 'qualified':len(rows),'rejected':dict(rejected)}


def _distance(a,b,scale):
    ds=[abs(x-y)/s for x,y,s in zip(a,b,scale)]
    if not ds or max(ds)>MAX_COMPONENT_DISTANCE:
        return None
    rms=math.sqrt(mean(x*x for x in ds))
    return rms if rms<=MAX_CONTEXT_RMS else None


def estimate(rows, query, *, equipment):
    """Local, recency-weighted analogs, strict no-extrapolation support gate.
    query context known at issue; conditional exposure supplied separately.
    A daily refit updates the analog library; no future labels can be peers."""
    if len(rows)<MIN_TRAIN:
        return None
    nearby=[]
    for r in rows:
        if r['end_ms']>=query['issue_ms'] or r['target_label_cutoff_ms']>=query['issue_ms']:
            continue
        dc=_distance(r['context'],query['context'],CONTEXT_SCALE)
        if dc is None:
            continue
        distance=dc
        if equipment:
            if r['operation_bin']!=query['operation_bin']:
                continue
            de=_distance(r['exposure'],query['exposure'],EXPOSURE_SCALE)
            if de is None:
                continue
            distance=math.sqrt((dc*dc+de*de)/2)
        nearby.append((distance,-r['end_ms'],r))
    nearby.sort(key=lambda x:(x[0],x[1]))
    selected=[]; per_day=Counter()
    for item in nearby:
        day=item[2]['clock_start_ms']//(24*m.HOUR)
        if per_day[day]>=MAX_PER_DAY:
            continue
        selected.append(item);per_day[day]+=1
        if len(selected)>=MAX_ANALOGS:break
    days=len(per_day)
    if len(selected)<MIN_ANALOGS or days<MIN_DAYS:
        return None
    weights=[2**(-(query['issue_ms']-r['end_ms'])/(HALF_LIFE_DAYS*24*m.HOUR))/(.25+d*d)
             for d,_,r in selected]
    rates=[sum(w*r['rates'][k] for w,(_,_,r) in zip(weights,selected))/sum(weights) for k in range(2)]
    prediction=[v+rate*query['duration_hours'] for v,rate in zip(query['initial'],rates)]
    # Impossible values are not silently clipped into a favorable forecast.
    if not all(math.isfinite(x) for x in prediction) or not -40<=prediction[0]<=60 or prediction[1]<0:
        return None
    return {'prediction':prediction,'rates':rates,'neighbor_count':len(selected),
            'distinct_utc_days':days,'max_distance':selected[-1][0],
            'neighbor_clocks_ms':[r['clock_start_ms'] for _,_,r in selected]}


def matched_predictions(train, queries, *, stop=None):
    supported=[]; reasons=Counter()
    for q in queries:
        forecast.check_stop(stop)
        context=estimate(train,q,equipment=False)
        conditioned=estimate(train,q,equipment=True)
        if context is None or conditioned is None:
            reasons['context_unsupported' if context is None else 'exposure_unsupported']+=1
            continue
        supported.append({'clock_start_ms':q['clock_start_ms'],'issue_ms':q['issue_ms'],
                          'end_ms':q['end_ms'],'operation_bin':q['operation_bin'],
                          'actual':q['actual'],'persistence':q['initial'],
                          'context':context,'equipment':conditioned})
    return supported,dict(reasons)


def _q80(errors):
    if len(errors)<MIN_EVAL:
        return None
    # Split conformal order statistic, descriptive empirical interval. Serial
    # dependence / shift means there is no guaranteed nominal coverage.
    return sorted(errors)[min(len(errors),math.ceil((len(errors)+1)*INTERVAL_LEVEL))-1]


def _summary(rows,calibration,baseline):
    out={}
    for k,name in enumerate(m.FIELDS):
        n=len(rows)
        errors={p:[abs((r[p] if p=='persistence' else r[p]['prediction'])[k]-r['actual'][k])
                    for r in rows] for p in ('persistence','context','equipment')}
        mae={p:mean(x) if x else None for p,x in errors.items()}
        radius=calibration[k]
        coverage=100*sum(x<=radius for x in errors['equipment'])/n if radius is not None and n else None
        skill=lambda p:1-mae['equipment']/mae[p] if mae[p] and mae['equipment'] is not None else None
        gate=(n>=MIN_EVAL and radius is not None and all(
            mae[p]-mae['equipment']>=MIN_GAIN[k] and skill(p) is not None and skill(p)>=MIN_RELATIVE_GAIN
            for p in ('persistence','context')))
        out[name]={'matched_validation':n,'mae':mae,'skill_vs_context':skill('context'),
                   'skill_vs_persistence':skill('persistence'),'interval_radius':radius,
                   'empirical_coverage_pct':coverage,'incremental_evidence':bool(gate)}
    def in_band(values):
        return all(x<=1e-9 for x in c.distances({'values':values},baseline))
    return {'metrics':out,'actual_in_objective_pct':100*mean(in_band(r['actual']) for r in rows) if rows else None,
            'estimated_in_objective_pct':100*mean(in_band(r['equipment']['prediction']) for r in rows) if rows else None}


def _energy_and_regimes(train,rate):
    grouped=defaultdict(list)
    for r in train:grouped[r['operation_bin']].append(r)
    return [{'operation_bin':key,'windows':len(rows),
             'distinct_utc_days':len({r['clock_start_ms']//(24*m.HOUR) for r in rows}),
             'mean_observed_kwh':mean(sum(r['meter_observed_kwh'].values()) for r in rows),
             'estimated_cost_usd':mean(sum(r['meter_observed_kwh'].values()) for r in rows)*rate if rate is not None else None,
             'mean_exposure':list(map(mean,zip(*(r['exposure'] for r in rows)))),
             'median_observed_rates':list(map(median,zip(*(r['rates'] for r in rows))))}
            for key,rows in sorted(grouped.items())]


def evaluate(train,cal,test,baseline,rate,*,stop=None):
    cp,cr=matched_predictions(train,cal,stop=stop)
    vp,vr=matched_predictions(train,test,stop=stop)
    radius=[_q80([abs(r['equipment']['prediction'][k]-r['actual'][k]) for r in cp]) for k in range(2)]
    summary=_summary(vp,radius,baseline)
    eligible=len(train)>=MIN_TRAIN and len(cp)>=MIN_EVAL and len(vp)>=MIN_EVAL
    gate=eligible and all(x['incremental_evidence'] for x in summary['metrics'].values())
    return {'status':'incremental_evidence' if gate else 'no_incremental_evidence' if eligible else 'insufficient_evidence',
            'train_windows':len(train),'calibration_windows':len(cal),'validation_windows':len(test),
            'matched_calibration':len(cp),'matched_validation':len(vp),
            'calibration_rejected':cr,'validation_rejected':vr,
            'regimes':_energy_and_regimes(train,rate),**summary,
            'calibration_predictions':cp,'validation_predictions':vp}


def build(source,config,cutoff,*,hours=WINDOW_HOURS,stop=None):
    if type(hours) is not int or not 24<=hours<=WINDOW_HOURS or type(cutoff) is not int or cutoff%m.HOUR:
        raise ValueError('Invalid response training interval')
    tic=time.monotonic(); cpu=time.thread_time()
    config=objectives.snapshot_config(source,config)
    start=cutoff-hours*m.HOUR
    spec,reader,indoor,weather,meters,_=forecast.read_source(source,config,start,cutoff-1,forecast.MAX_ROWS,stop=stop)
    # Do not spend the training partition on a known ineligible mapping
    # epoch. Restrict to the intersection of declared meter mappings plus
    # one prior hour, before inspecting response outcomes.
    lower=max([start]+[lo+m.HOUR for lo,_ in (x.bounds for x in meters.values()) if lo is not None])
    upper=min([cutoff]+[hi for _,hi in (x.bounds for x in meters.values()) if hi is not None])
    lower=((lower+m.HOUR-1)//m.HOUR)*m.HOUR
    upper=upper//m.HOUR*m.HOUR
    if lower>=upper:
        lower=upper
    cuts=bounds(lower,upper)
    rooms={}; artifacts={}
    for role,series in indoor.items():
        parts=[]; meta=[]
        for left,right in zip(cuts,cuts[1:]):
            rows,receipt=collect(series,weather,meters,left,right,stop=stop)
            parts.append(rows);meta.append(receipt)
        result=evaluate(*parts,spec['baseline'],spec['rate_usd_per_kwh'],stop=stop)
        evidence={'training':parts[0],'calibration':parts[1],'validation':parts[2],
                  'calibration_predictions':result.pop('calibration_predictions'),
                  'validation_predictions':result.pop('validation_predictions')}
        # Frozen training peers and exact feature/receipt provenance stored
        # separately from the bounded UI summary.
        digest=forecast.digest(evidence)
        artifacts[role]=evidence
        rooms[role]={**result,'partitions':meta,'evidence_sha256':digest}
    return {'version':VERSION,'authority':AUTHORITY,'mode':'retrospective_conditional',
            'spec_id':spec_id(spec),'objective_revision':spec.get('objective_revision'),
            'baseline':spec['baseline'],'room_pairing':pairing.METHOD,'hours':hours,
            'horizon_minutes':HORIZON,'start_ms':start,'cutoff_ms':cutoff,
            'partition_ms':cuts,'mapping_qualified_start_ms':lower,'mapping_qualified_end_ms':upper,'source_rows':reader.rows,'source_receipts':reader.receipts,
            'rate_usd_per_kwh':spec['rate_usd_per_kwh'],'rooms':rooms,
            'policy':{'min_train':MIN_TRAIN,'min_evaluation':MIN_EVAL,'min_analogs':MIN_ANALOGS,
                      'min_distinct_utc_days':MIN_DAYS,'max_analogs':MAX_ANALOGS,'max_analogs_per_utc_day':MAX_PER_DAY,
                      'half_life_days':HALF_LIFE_DAYS,'interval_nominal_pct':100*INTERVAL_LEVEL,
                      'context_fields':CONTEXT_FIELDS,'context_scale':CONTEXT_SCALE,
                      'exposure_fields':EXPOSURE_FIELDS,'exposure_scale':EXPOSURE_SCALE,
                      'max_component_distance':MAX_COMPONENT_DISTANCE,'max_rms_distance':MAX_CONTEXT_RMS,
                      'minimum_mae_gain':MIN_GAIN,'minimum_relative_gain':MIN_RELATIVE_GAIN},
            'elapsed_seconds':round(time.monotonic()-tic,3),'worker_cpu_seconds':round(time.thread_time()-cpu,3),
            'limitations':['Measured interval operation is hindsight input, not an issue-time forecast or feasible command.',
                           'Historical association is not causal; unobserved occupancy, building changes and equipment feedback may confound response.',
                           'Fan and compressor duty inferred from meter power; no controllable fan speed or Frigidaire setpoint effect is estimated.',
                           'Energy is power-integrated over observed meter coverage only, not a predicted schedule cost; room rows overlap and must not be summed.',
                           'Intervals are calibrated on earlier matched residuals; nominal coverage is not guaranteed under dependence or drift.',
                           'No recommendation is authorized by this evidence gate.']},artifacts
