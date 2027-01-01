"""E4.4b — bounded, offline, chronological as-of feature benchmarks.

All predictors require observation AND reception by issue time. Targets are
retrospective qualified room endpoints. No future equipment, future weather,
controller, network, new worker or cache publication.
"""
import argparse
from bisect import bisect_left, bisect_right
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import resource
import sqlite3
from statistics import mean
import time

from .environmental_analytics import psychrometrics
from . import observation_pairing as pairing
from . import environmental_objectives as objectives
from .frigidaire_analysis import GAP, HOUR, ROOM_MATCH, MAX_HOURS, QUALITY, millis, stamp
from .joint_analysis import MAX_ROWS, policy
from .model_benchmark import MIN_TRAIN, MIN_TEST, FIELDS, number, compare, window_count
from .production_repository import validate
from .response_characterization import MIN_SPAN, OUTDOOR_FRESH, ROOMS
from .frigidaire_analysis_service import cache_path
from .scientific_engine import writer_lock

VERSION = 'multivariable-benchmark-v2'
MINUTE = 60000
ISSUE_MAX_AGE = 5 * MINUTE
CLOUD_FRESH = 5 * MINUTE
PRIOR = HOUR
METER_COVERAGE = 95.0
RIDGE = 10.0
PAD = 2 * HOUR
GROUPS = {
    'weather': ('outdoor_minus_indoor_temperature_c', 'outdoor_minus_indoor_ah_g_m3'),
    'trend': ('indoor_temperature_rate_c_h', 'indoor_ah_rate_g_m3_h'),
    'fans': ('lv_prior_mean_w', 'lv_prior_duty_pct', 'br_prior_mean_w', 'br_prior_duty_pct'),
    'frig_meter': ('frig_prior_mean_w', 'frig_prior_compressor_duty_pct'),
    'frig_cloud': ('frig_internal_temperature_c', 'frig_internal_rh_pct', 'frig_target_rh_pct'),
}
# Fixed before replay, independent ablations plus incremental combinations.
CANDIDATES = {
    'indoor': (),
    'indoor_weather': ('weather',),
    'indoor_trend': ('trend',),
    'indoor_fans': ('fans',),
    'indoor_frig_meter': ('frig_meter',),
    'indoor_frig_cloud': ('frig_cloud',),
    'weather_trend': ('weather', 'trend'),
    'fans_frig_meter': ('fans', 'frig_meter'),
    'trend_equipment': ('trend', 'fans', 'frig_meter'),
    'weather_trend_equipment': ('weather', 'trend', 'fans', 'frig_meter'),
    'all_groups': tuple(GROUPS),
}


@dataclass(frozen=True, slots=True)
class Sample:
    at: int
    received: int
    ident: int
    value: float | None

    @property
    def available(self):
        return max(self.at, self.received)

    def receipt(self):
        return [self.ident, self.at, self.received]


class Stream:
    """Versioned observation timestamps; newest inserted eligible value wins,
    including invalid quality. Later-received corrections never time travel."""
    def __init__(self, samples=()):
        self.by_time = {}
        for s in samples:
            self.by_time.setdefault(s.at, []).append(s)
        self.times = sorted(self.by_time)

    def at(self, at, cutoff):
        return max((s for s in self.by_time.get(at, ()) if s.available <= cutoff),
                   key=lambda s:s.ident, default=None)

    def between(self, a, b):
        return self.times[bisect_left(self.times,a):bisect_right(self.times,b)]


class Reader:
    def __init__(self, db, start, end, row_limit):
        self.db, self.start, self.end, self.limit = db, start, end, row_limit
        self.rows = 0
        self.receipts = []

    def stream(self, device, metric, unit, source):
        rows = self.db.execute('''SELECT stream_id,valid_from_ms,valid_to_ms
          FROM measurement_streams WHERE device_id=? AND metric=? AND unit=? AND source=?
          AND (valid_from_ms IS NULL OR valid_from_ms<?)
          AND (valid_to_ms IS NULL OR valid_to_ms>?)''',
          (device,metric,unit,source,self.end,self.start-PAD)).fetchall()
        if len(rows)>1 or any(lo is not None or hi is not None for _,lo,hi in rows):
            raise ValueError('Ambiguous or versioned analysis stream')
        samples=[]
        if rows:
            for ident,at,received,value,quality in self.db.execute('''SELECT o.observation_id,
               o.observed_at_ms,o.received_at_ms,o.value,q.label FROM observations o
               LEFT JOIN observation_quality q USING(quality_id)
               WHERE o.stream_id=? AND o.observed_at_ms>=? AND o.observed_at_ms<=?
               ORDER BY o.observed_at_ms,o.observation_id LIMIT ?''',
               (rows[0][0],self.start-PAD,self.end,self.limit-self.rows+1)):
                self.rows+=1
                if self.rows>self.limit:
                    raise ValueError('Analysis row budget exceeded; no partial publication')
                if type(at) is not int or type(received) is not int:
                    raise ValueError('Invalid observation/receipt time')
                samples.append(Sample(at,received,ident,float(value) if quality in QUALITY and number(value) else None))
        self.receipts.append({'device_id':device,'metric':metric,'source':source,
            'stream_id':rows[0][0] if rows else None,'rows':len(samples),
            'received_after_report_end':sum(s.available>self.end for s in samples)})
        return Stream(samples)


class Pairs:
    def __init__(self,t,rh,*,ah=None,target=None,tolerance_ms=0):
        self.streams=[t,rh]+([ah] if ah is not None else [])+([target] if target is not None else [])
        if tolerance_ms and (ah is not None or target is not None):
            raise ValueError('Tolerant matching is limited to the two room measurements')
        self.index=pairing.PairIndex(t.times,rh.times,tolerance_ms) if tolerance_ms else None
        self.times=self.index.times if self.index else sorted(set.intersection(*(set(s.times) for s in self.streams)))
        self.has_ah=ah is not None
        self.has_target=target is not None

    def at(self,at,cutoff):
        if self.index:
            # Check the availability of every candidate at this cutoff,
            # not at construction time (causal matching under late receipts).
            observed={}
            def present(side,t):
                key=(side,t)
                if key not in observed:
                    observed[key]=self.streams[side].at(t,cutoff)
                return observed[key] is not None
            match=self.index.match(at,present)
            if match is None:
                return None
            samples=[observed[(side,t)] for side,t in enumerate(match)]
        else:
            samples=[s.at(at,cutoff) for s in self.streams]
        if any(s is None or s.value is None for s in samples):
            return None
        temp,rh=samples[0].value,samples[1].value
        psy=psychrometrics(temp,rh)
        if not psy:
            return None
        ah=samples[2].value if self.has_ah else psy['absolute_humidity_g_m3']
        if not number(ah) or ah<0:
            return None
        target=samples[-1].value if self.has_target else None
        if self.has_target and not 0<target<=100:
            return None
        return {'at':at,'values':[temp,ah],'rh':rh,'target':target,
                'available':max(s.available for s in samples),'receipts':[s.receipt() for s in samples]}

    def between(self,a,b):
        return self.times[bisect_left(self.times,a):bisect_right(self.times,b)]

    def latest(self,cutoff,max_age):
        for at in reversed(self.between(cutoff-max_age,cutoff)):
            p=self.at(at,cutoff)
            if p is not None and cutoff-at<max_age:
                return p
        return None

    def initial(self,clock):
        """Earliest actual valid arrival in first 15 min; no hindsight choice
        of a later-inserted value. Max five minutes observation age."""
        candidates=[]
        for at in self.between(clock,clock+ROOM_MATCH):
            endpoints=({(side,t) for pair in self.index.endpoints(at) for side,t in enumerate(pair)}
                       if self.index else {(side,at) for side in range(len(self.streams))})
            issues=sorted({s.available for side,t in endpoints for s in self.streams[side].by_time[t]})
            for issue in issues:
                if issue>clock+ROOM_MATCH or issue-at>ISSUE_MAX_AGE:
                    break
                point=self.at(at,issue)
                if point:
                    candidates.append((issue,-at,point))
                    break
        if not candidates:
            return None
        issue,_,point=min(candidates,key=lambda x:(x[0],x[1]))
        return issue,point


def feature(values, evidence):
    return {'values':values,'evidence':evidence} if all(number(x) for x in values) else None


def weather_feature(weather,issue,initial):
    p=weather.latest(issue,OUTDOOR_FRESH)
    return feature([x-y for x,y in zip(p['values'],initial['values'])],p) if p else None


def trend_feature(series,issue,initial):
    at=initial['at']
    # Walk backward through the contiguous, actually available suffix.
    # Invalid/unreceived samples are never themselves features.
    oldest=initial
    for t in reversed(series.between(at-PRIOR,at-1)):
        p=series.at(t,issue)
        if not p:
            continue
        if oldest['at']-t>ROOM_MATCH:
            break
        oldest=p
    span=at-oldest['at']
    return feature([(x-y)*HOUR/span for x,y in zip(initial['values'],oldest['values'])],
                   {'from':oldest,'to':initial,'observed_minutes':span/MINUTE}) if span>=MIN_SPAN else None


class Meter:
    def __init__(self,power,relay,bounds,*,compressor=False):
        self.power,self.relay=power,relay
        self.bounds,self.compressor=bounds,compressor
        self.times=sorted(set(power.times)|set(relay.times))

    def point(self,at,issue):
        p,r=self.power.at(at,issue),self.relay.at(at,issue)
        if p is None or r is None or p.value is None or p.value<0 or r.value not in (0,1):
            return None
        if r.value==0 and p.value>=(10 if self.compressor else 2):
            return None
        return p,r

    def summarize(self,issue):
        return self.summarize_interval(issue-PRIOR,issue,issue)

    def summarize_interval(self,a,b,cutoff,*,power_components=False):
        """Qualified measured exposure, using only samples received by cutoff
        and observed no later than the interval end. Never extrapolate edges."""
        if not a<b<=cutoff:
            return None
        issue=cutoff
        lo,hi=self.bounds
        if (lo is not None and a<lo) or (hi is not None and b>hi):
            return None
        # Need a preceding endpoint for left-edge clipping; never use a
        # sample after issue, even to estimate a midpoint/energy transition.
        times=self.times[bisect_left(self.times,a-GAP):bisect_right(self.times,b)]
        # A delayed sample must not even introduce a gap before it arrives.
        times=[t for t in times if (lo is None or t>=lo) and (hi is None or t<hi)
               and (self.power.at(t,issue) is not None or self.relay.at(t,issue) is not None)]
        pts=[self.point(t,issue) for t in times]
        covered=active=weighted=0.0
        on_weight=off_weight=off_duration=ambiguous=0.0
        used={}
        for x,y,p,q in zip(times,times[1:],pts,pts[1:]):
            if y-x>GAP or p is None or q is None:
                continue
            l,h=max(a,x),min(b,y)
            if h<=l:
                continue
            # Prior power-duration profile only. State change at midpoint;
            # both endpoints are known by issue. No inferred future duration.
            midpoint=(x+y)/2
            for s,t,pair in ((l,min(h,midpoint),p),(max(l,midpoint),h,q)):
                if t<=s:
                    continue
                dur=t-s; w,relay=pair[0].value,pair[1].value
                covered+=dur; weighted+=dur*w
                if relay and w>=(150 if self.compressor else 2):
                    active+=dur
                    on_weight+=dur*w
                elif not relay:
                    off_duration+=dur;off_weight+=dur*w
                else:
                    ambiguous+=dur
            for sample in (*p,*q):
                used[sample.ident]=sample.receipt()
        pct=100*covered/(b-a)
        if pct+1e-8<METER_COVERAGE:
            return None
        receipts=sorted(used.values())
        return feature([weighted/covered,100*active/covered],
            {'window_start_ms':a,'window_end_ms':b,'coverage_pct':min(100,pct),
             'first_observed_ms':min(r[1] for r in receipts),
             'last_observed_ms':max(r[1] for r in receipts),
             'last_received_ms':max(r[2] for r in receipts),'samples':len(receipts),
             'receipt_sha256':hashlib.sha256(json.dumps(receipts,separators=(',',':')).encode()).hexdigest(),
             **({'active_minutes':active/MINUTE,'active_mean_w':on_weight/active if active else None,
                 'relay_off_minutes':off_duration/MINUTE,'relay_off_mean_w':off_weight/off_duration if off_duration else None,
                 'ambiguous_minutes':ambiguous/MINUTE} if power_components else {})})


def fan_feature(meters,issue):
    a,b=(meters[r].summarize(issue) for r in ROOMS)
    return feature(a['values']+b['values'],{'living_room':a['evidence'],'bedroom':b['evidence']}) if a and b else None


def cloud_feature(cloud,issue):
    p=cloud.latest(issue,CLOUD_FRESH)
    return feature([p['values'][0],p['rh'],p['target']],p) if p else None


def qualified_rows(series,weather,meters,cloud,start,end,split):
    """Separate causal issue construction from retrospective label resolution.
    Training labels/corrections must be received strictly before the split."""
    rows=[]
    rejected={'no_causal_initial':0,'unqualified_target':0,'boundary_target':0}
    for clock in range(((start+HOUR-1)//HOUR)*HOUR,end-HOUR+1,HOUR):
        pair=series.initial(clock)
        if not pair:
            rejected['no_causal_initial']+=1
            continue
        issue,initial=pair
        cutoff=split-1 if clock<split else end
        later=[p for t in series.between(initial['at']+1,clock+HOUR)
               if (p:=series.at(t,cutoff)) is not None]
        if not later or later[-1]['at']-initial['at']<MIN_SPAN or later[-1]['at']<=issue:
            rejected['unqualified_target']+=1
            continue
        points=[initial,*later]
        if any(y['at']-x['at']>ROOM_MATCH for x,y in zip(points,points[1:])):
            rejected['unqualified_target']+=1
            continue
        target=later[-1]
        if clock<split and target['at']>=split:
            rejected['boundary_target']+=1
            continue
        rows.append({'clock_start_ms':clock,'start_ms':initial['at'],'issue_ms':issue,
                     'end_ms':target['at'],'initial':initial['values'],'actual':target['values'],
                     'initial_receipts':initial['receipts'],'target_receipts':target['receipts'],
                     'target_label_cutoff_ms':cutoff,
                     'features':{'weather':weather_feature(weather,issue,initial),
                                 'trend':trend_feature(series,issue,initial),
                                 'fans':fan_feature(meters,issue),
                                 'frig_meter':meters['frigidaire'].summarize(issue),
                                 'frig_cloud':cloud_feature(cloud,issue)}})
    return rows,rejected


def vector(row,groups):
    x=list(row['initial'])
    for g in groups:
        f=row['features'].get(g)
        if f is None:
            return None
        x.extend(f['values'])
    return x


def solve(a,b):
    """Small dense regularized normal equations, no third-party dependency."""
    n=len(b)
    mat=[list(row)+[y] for row,y in zip(a,b)]
    for i in range(n):
        k=max(range(i,n),key=lambda k:abs(mat[k][i]))
        mat[i],mat[k]=mat[k],mat[i]
        pivot=mat[i][i]
        if abs(pivot)<1e-12:
            raise ValueError('Singular regularized system')
        mat[i]=[v/pivot for v in mat[i]]
        for k in range(n):
            if k!=i:
                scale=mat[k][i]
                mat[k]=[v-scale*w for v,w in zip(mat[k],mat[i])]
    return [row[-1] for row in mat]


def fit(rows,groups):
    inputs=[vector(r,groups) for r in rows]
    if len(rows)<MIN_TRAIN or any(x is None for x in inputs):
        return None
    center=[mean(col) for col in zip(*inputs)]
    scale=[math.sqrt(mean((v-c)**2 for v in col)) for c,col in zip(center,zip(*inputs))]
    scale=[s if s>1e-9 else 1.0 for s in scale]
    # Constant features become zero; no divide by zero. Standardization uses
    # strictly training evidence. Intercept is unpenalized.
    z=[[1.]+[(v-c)/s for v,c,s in zip(x,center,scale)] for x in inputs]
    n=len(center)+1
    a=[[sum(v[i]*v[j] for v in z)+(RIDGE if i==j and i else 0)
        for j in range(n)] for i in range(n)]
    coef=[]
    for k in range(2):
        y=[r['actual'][k]-r['initial'][k] for r in rows]
        coef.append(solve(a,[sum(v[i]*t for v,t in zip(z,y)) for i in range(n)]))
    return {'fields':list(FIELDS)+[f for g in groups for f in GROUPS[g]],
            'center':center,'scale':scale,'coefficients':coef,'ridge':RIDGE}


def predict(model,row,groups):
    x=vector(row,groups)
    if model is None or x is None:
        return list(row['initial'])
    z=[1.]+[(v-c)/s for v,c,s in zip(x,model['center'],model['scale'])]
    p=[v+sum(a*b for a,b in zip(coef,z)) for v,coef in zip(row['initial'],model['coefficients'])]
    # Keep a physically nonnegative AH and finite output.
    if not all(number(v) for v in p):
        raise ValueError('Nonfinite forecast')
    p[1]=max(0.,p[1])
    return p


def summarize_cohort(rows,expected):
    return {'qualified_windows':len(rows),'eligible_clock_windows':expected,
            'coverage_pct':100*len(rows)/expected if expected else None,
            'observed_span_hours':sum(r['end_ms']-r['start_ms'] for r in rows)/HOUR,
            'feature_available_windows':{g:sum(r['features'][g] is not None for r in rows) for g in GROUPS}}


def evaluate(rows,start,end,split):
    train=[r for r in rows if r['clock_start_ms']<split and r['end_ms']<split]
    test=[r for r in rows if r['clock_start_ms']>=split]
    candidates={}
    for name,groups in CANDIDATES.items():
        eligible=[r for r in train if vector(r,groups) is not None]
        model=fit(eligible,groups)
        # Matched indoor-only fit on the SAME training cohort, so a candidate
        # is not credited for differences in sample eligibility.
        matched=fit(eligible,())
        supported=[]
        all_records=[]
        for r in test:
            support=model is not None and vector(r,groups) is not None
            p=predict(model,r,groups) if support else list(r['initial'])
            r.setdefault('predictions',{})[name]=p
            r.setdefault('supported',{})[name]=support
            pred={'persistence':r['initial'],'candidate':p}
            all_records.append({**r,'predictions':pred})
            if support:
                supported.append({**r,'predictions':{**pred,'matched_indoor':predict(matched,r,())}})
        metrics=compare(all_records,('persistence','candidate'))
        subset=compare(supported,('persistence','matched_indoor','candidate')) if supported else None
        incremental={}
        if subset:
            for field in FIELDS:
                m=subset['matched_indoor'][field]['mae']
                n=subset['candidate'][field]['mae']
                incremental[field]=1-n/m if m>0 else None
        candidates[name]={'groups':list(groups),'status':'benchmark_ready' if model and len(supported)>=MIN_TEST else
                          'insufficient_training' if model is None else 'insufficient_supported_validation',
                          'train_complete_windows':len(eligible),
                          'validation_feature_complete_windows':sum(vector(r,groups) is not None for r in test),
                          'supported_validation_windows':len(supported),'fallback_windows':len(test)-len(supported),
                          'model':model,'matched_indoor_model':matched,
                          'all_validation_metrics':metrics,
                          'matched_validation_metrics':subset,
                          'mae_skill_vs_matched_indoor':incremental}
    return {'training':summarize_cohort(train,window_count(start,split)),
            'validation':summarize_cohort(test,window_count(split,end)),
            'candidates':candidates,'training_rows':train,'validation_rows':test}


def build(db_path,config,hours=672,*,end_ms=None,row_limit=MAX_ROWS):
    config=objectives.snapshot_config(db_path,config)
    if type(hours) is not int or not 24<=hours<=MAX_HOURS:
        raise ValueError('Hours must be 24..672')
    if type(row_limit) is not int or not 1<=row_limit<=MAX_ROWS:
        raise ValueError('Invalid row budget')
    end=millis(datetime.now(timezone.utc)) if end_ms is None else end_ms
    if type(end) is not int or end<=hours*HOUR:
        raise ValueError('Invalid end timestamp')
    start=end-hours*HOUR
    split=((start+3*(end-start)//4)//HOUR)*HOUR
    spec=policy(config);frig=spec['frigidaire'];tic=time.monotonic()
    path=Path(db_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+20
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        db.execute('BEGIN');validate(db,'compact')
        reader=Reader(db,start,end,row_limit)
        m=reader.stream
        indoor={r:Pairs(m(rspec['device_id'],'temperature_c','C',rspec['source']),
                        m(rspec['device_id'],'relative_humidity_pct','%',rspec['source']),
                        tolerance_ms=pairing.tolerance(rspec['source']))
                for r,rspec in frig['room_sensors'].items()}
        if set(indoor)!=set(ROOMS):
            raise ValueError('Two configured room sensors are required')
        outdoor=frig['outdoor_device_id']
        weather=Pairs(m(outdoor,'temperature_c','C','metar'),
                      m(outdoor,'relative_humidity_pct','%','metar-derived'),
                      ah=m(outdoor,'absolute_humidity_g_m3','g/m3','metar-derived'))
        cloud=Pairs(m(frig['device_id'],'internal_temperature_c','C','frigidaire_cloud'),
                    m(frig['device_id'],'internal_humidity_pct','%','frigidaire_cloud'),
                    target=m(frig['device_id'],'target_humidity_pct','%','frigidaire_cloud'))
        meters={}
        for r,f in spec['fans'].items():
            d=f['device_id']
            meters[r]=Meter(m(d,'power_w','W','shelly_plug_gen4'),m(d,'switch_output','bool','shelly_plug_gen4'),
                            (f['effective_from_ms'],f['effective_until_ms']))
        d=frig['meter_device_id']
        meters['frigidaire']=Meter(m(d,'power_w','W','shelly_plug_gen4'),m(d,'switch_output','bool','shelly_plug_gen4'),
                                  (frig['mapping_declared_effective_from_ms'],frig['mapping_declared_effective_until_ms']),compressor=True)
        db.rollback()
    extraction=time.monotonic()-tic
    built={}
    for role in ROOMS:
        rows,rejected=qualified_rows(indoor[role],weather,meters,cloud,start,end,split)
        built[role]=(rows,rejected)
    dataset_elapsed=time.monotonic()-tic-extraction
    digest=hashlib.sha256(json.dumps({role:r for role,(r,_) in built.items()},
                         sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    rooms={}
    for role,(rows,rejected) in built.items():
        rooms[role]=evaluate(rows,start,end,split)
        rooms[role]['rejected_windows']=rejected
    return {'version':VERSION,'authority':'offline_observation_only',
            'status':'benchmark_ready' if all(r['candidates']['indoor']['status']=='benchmark_ready' for r in rooms.values()) else 'insufficient_evidence',
            'source':{'start_ms':start,'end_ms':end,'hours':hours,'rooms':frig['room_sensors'],
                      'meter_policy':{'fans':spec['fans'],'frigidaire_meter':frig['meter_device_id'],
                                      'frigidaire_effective_from_ms':frig['mapping_declared_effective_from_ms'],
                                      'frigidaire_effective_until_ms':frig['mapping_declared_effective_until_ms']},
                      'source_rows':reader.rows,'row_budget':row_limit,'stream_receipts':reader.receipts,
                      'qualified_dataset_sha256':digest},
            'split':{'training_start':stamp(start),'validation_start':stamp(split),'validation_end':stamp(end),
                     'validation_start_ms':split,'method':'first ~75% clock time training, last ~25% holdout; training targets/receipts strictly before split'},
            'policy':{'room_pairing':pairing.METHOD,'minimum_training_windows':MIN_TRAIN,'minimum_supported_validation_windows':MIN_TEST,
                      'ridge_penalty':RIDGE,'groups':GROUPS,'candidates':CANDIDATES,
                      'issue':'first valid paired arrival in first 15 min; initial age <=5 min',
                      'target':'last valid actual pair in same clock hour, 45–60 min observed span, strictly after issue; no gap >15 min',
                      'feature_availability':'observed_at and received_at <= issue; latest eligible insertion wins',
                      'weather_freshness_min':90,'cloud_freshness_min':5,'trend_prior_min':60,
                      'meter_prior_min':60,'minimum_prior_meter_coverage_pct':METER_COVERAGE},
            'rooms':rooms,'resource_usage':{'extraction_seconds':round(extraction,4),
                      'feature_construction_seconds':round(dataset_elapsed,4),
                      'total_elapsed_seconds':round(time.monotonic()-tic,4),
                      'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss},
            'limitations':[
                'E4.4b uses receipt-aware issue/target qualification; its cohort may differ from E4.4a. Compare only matched E4.4b windows.',
                'Backfilled or delayed weather is not available before reception. Archive reception timestamps are taken as recorded.',
                'Prior equipment profiles use qualified past power and relay samples, not counter energy or future run exposures. Intervals outside declared mapping bounds excluded; an undated configured mapping is assumed.',
                'Frigidaire compressor is a power regime, not a direct hardware signal. Cloud mode/fan setting transition records lack independent receipt timestamps; only measured cloud temperature/RH/target considered.',
                'Candidates are standardized ridge fits of endpoint change; no holdout tuning. Missing feature support or insufficient training falls back to persistence.',
                'Matched indoor comparator trained on identical candidate training cohort and scored on identical supported validation windows.',
                'This is not a fixed-horizon forecast, causal action model, cost estimate, or production controller. Data selection and overlapping earlier experiments limit generalization; later untouched holdout required.']}


def compact_report(result):
    output={k:v for k,v in result.items() if k not in ('rooms','policy')}
    output['source']={k:v for k,v in result['source'].items() if k not in ('stream_receipts','meter_policy','rooms')}
    output['rooms']={}
    for role,r in result['rooms'].items():
        d={k:r[k] for k in ('training','validation','rejected_windows')}
        d['candidates']={}
        for name,c in r['candidates'].items():
            def maes(m,model):
                return {f:m[model][f]['mae'] for f in FIELDS} if m else None
            subset=c['matched_validation_metrics']
            d['candidates'][name]={
                **{k:c[k] for k in ('status','train_complete_windows','validation_feature_complete_windows','supported_validation_windows','fallback_windows')},
                'all_mae':maes(c['all_validation_metrics'],'candidate'),
                'all_persistence_mae':maes(c['all_validation_metrics'],'persistence'),
                'matched_mae':maes(subset,'candidate'),
                'matched_persistence_mae':maes(subset,'persistence'),
                'matched_indoor_mae':maes(subset,'matched_indoor'),
                'mae_skill_vs_matched_indoor':c['mae_skill_vs_matched_indoor']}
        output['rooms'][role]=d
    return output


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=672)
    p.add_argument('--end',help='ISO timestamp with timezone, archive cutoff')
    p.add_argument('--output',required=True,help='New JSON file under data/investigations/E4/')
    a=p.parse_args()
    dest=Path(a.output)
    if dest.exists():
        p.error('Output already exists; choose a new run filename')
    cfg=json.loads(Path(a.config).read_text())
    end=millis(datetime.fromisoformat(a.end.replace('Z','+00:00'))) if a.end else None
    try:
        with writer_lock(cache_path(a.db)):
            result=build(a.db,cfg,a.hours,end_ms=end)
    except BlockingIOError:
        p.error('Another scientific analysis is active; try again later. No output written.')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open('x') as f:
        json.dump(result,f,indent=2,allow_nan=False)
    print(json.dumps(compact_report(result),indent=2,allow_nan=False))


if __name__=='__main__':
    main()
