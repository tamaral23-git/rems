"""E4.4c: receipt-aware condition-dependent fixed-horizon offline replay.

Uses E4.4b stream/pair/meter primitives. No controller, cache publication,
scheduler, device commands, database writes or new third-party dependencies.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import resource
import sqlite3
from statistics import mean
import time

from . import model_multivariable as m
from . import observation_pairing as pairing
from . import environmental_objectives as objectives
from .environmental_analytics import psychrometrics
from .model_benchmark import compare, number
from .joint_analysis import policy, MAX_ROWS
from .production_repository import validate

VERSION = 'condition-horizon-benchmark-v2'
HORIZONS = (30, 60, 120, 240)
TOL = 5 * m.MINUTE
MIN_TRAIN, MIN_TEST = m.MIN_TRAIN, m.MIN_TEST
PRIMARY = ('stable', 'approaching_baseline', 'warming_and_moistening',
           'warming', 'moistening', 'other_change', 'history_unavailable')
TAGS = ('stable', 'warming', 'moistening', 'cooling', 'drying',
        'approaching_baseline', 'high_outdoor_moisture', 'changing_equipment')
SPECS = {
    'trend': (('trend',), False, 1.0),
    'weather_trend': (('weather','trend'), False, 1.0),
    'trend_equipment': (('trend','fans','frig_meter'), False, 1.0),
    'multivariable': (('weather','trend','fans','frig_meter','frig_cloud'), False, 1.0),
    'condition_trend': (('trend',), True, 1.0),
    'condition_multivariable': (('weather','trend','fans','frig_meter','frig_cloud'), True, 1.0),
    'condition_trend_half': (('trend',), True, 0.5),
    'condition_multivariable_half': (('weather','trend','fans','frig_meter','frig_cloud'), True, 0.5),
}


def history(series, issue, initial):
    """Contiguous qualified past-room suffix, all versions as of issue."""
    pts = [initial]
    for at in reversed(series.between(initial['at']-m.HOUR,initial['at']-1)):
        p=series.at(at,issue)
        if p is None:
            continue
        if pts[-1]['at']-at>m.ROOM_MATCH:
            break
        pts.append(p)
    span=initial['at']-pts[-1]['at']
    if span<m.MIN_SPAN:
        return None
    v=list(zip(*(p['values'] for p in pts)))
    return {'from':pts[-1],'to':initial,'observed_minutes':span/m.MINUTE,
            'range':[max(x)-min(x) for x in v],
            'point_count':len(pts),
            'receipts':[p['receipts'] for p in pts],
            'rates':[(a-b)*m.HOUR/span for a,b in zip(initial['values'],pts[-1]['values'])]}


def distances(p, baseline):
    t,ah=p['values']
    tl,th=baseline['temperature_c']
    rl,rh=baseline['relative_humidity_pct']
    al,au=(psychrometrics(t,r)['absolute_humidity_g_m3'] for r in (rl,rh))
    return [max(tl-t,0,t-th),max(al-ah,0,ah-au)]


def conditions(initial, hist, weather, current_meters, earlier_meters, baseline):
    """Only issue-time evidence; unknown is distinct from false."""
    tags={k:None for k in TAGS}
    d=distances(initial,baseline)
    if hist is not None:
        tr,ar=hist['rates']
        tags.update(stable=hist['range'][0]<=0.2000001 and hist['range'][1]<=0.3000001,
                    warming=tr>=0.15, moistening=ar>=0.20,
                    cooling=tr<=-0.15, drying=ar<=-0.20)
        old=distances(hist['from'],baseline)
        # Evidence of moving closer to at least one objective with no material
        # worsening of the other; not an asserted completed recovery/AC event.
        tags['approaching_baseline']=(any(a-b>=eps for a,b,eps in zip(old,d,(.10,.15)))
                                      and all(b-a<=eps for a,b,eps in zip(old,d,(.10,.15))))
    if weather is not None:
        tags['high_outdoor_moisture']=weather['values'][1]>=2.0
    changes=[]
    for role in (*m.ROOMS,'frigidaire'):
        a,b=current_meters.get(role),earlier_meters.get(role)
        if a is not None and b is not None:
            changes.append(abs(a['values'][1]-b['values'][1])>=25.0)
    tags['changing_equipment']=True if any(changes) else False if len(changes)==3 else None
    if hist is None:
        primary='history_unavailable'
    elif tags['stable']:
        primary='stable'
    elif tags['approaching_baseline']:
        primary='approaching_baseline'
    elif tags['warming'] and tags['moistening']:
        primary='warming_and_moistening'
    elif tags['warming']:
        primary='warming'
    elif tags['moistening']:
        primary='moistening'
    else:
        primary='other_change'
    return {'primary':primary,'tags':tags,'distance_to_baseline':d,
            'equipment_comparable_devices':len(changes)}


def issue_record(series,weather,meters,cloud,clock,baseline):
    p=series.initial(clock)
    if p is None:
        return None
    issue, initial=p
    return issue_features(series,weather,meters,cloud,clock,issue,initial,baseline)


def issue_features(series,weather,meters,cloud,clock,issue,initial,baseline):
    """Build features at a stated causal receipt cutoff; also used by live shadow."""
    hist=history(series,issue,initial)
    w=m.weather_feature(weather,issue,initial)
    cur={r:x.summarize(issue) for r,x in meters.items()}
    # Prior preceding hour is itself reconstructed as known at its end,
    # strictly no future readings or later revisions.
    prev={r:x.summarize(issue-m.HOUR) for r,x in meters.items()}
    a,b=(cur[r] for r in m.ROOMS)
    fans=m.feature(a['values']+b['values'],{'living_room':a['evidence'],
                                            'bedroom':b['evidence']}) if a and b else None
    return {'clock_start_ms':clock,'issue_ms':issue,'start_ms':initial['at'],
            'initial':initial['values'],'initial_pair':initial,
            'conditions':conditions(initial,hist,w,cur,prev,baseline),
            'features':{'trend':m.feature(hist['rates'],hist) if hist else None,
                        'weather':w,'fans':fans,'frig_meter':cur['frigidaire'],
                        'frig_cloud':m.cloud_feature(cloud,issue)},
            'previous_meter_profiles':prev,'current_meter_profiles':cur}


def label(series, row, horizon, cutoff):
    """Fixed issue+H target, nearest paired observation within +/-5 minutes.
    Entire matching interval must precede cutoff. No interpolated labels.
    Exclude gaps >15 min; label versions known by the evaluation cutoff."""
    due=row['issue_ms']+horizon*m.MINUTE
    if due+TOL>cutoff:
        return None,'boundary'
    candidates=[]
    for at in series.between(due-TOL,due+TOL):
        p=series.at(at,cutoff)
        if p is not None and at>row['issue_ms']:
            candidates.append(p)
    if not candidates:
        return None,'no_target'
    p=min(candidates,key=lambda p:(abs(p['at']-due),p['at']))
    last=row['start_ms']
    for at in series.between(last+1,p['at']):
        q=series.at(at,cutoff)
        if q is None:
            continue
        if at-last>m.ROOM_MATCH:
            return None,'gap'
        last=at
    if last!=p['at']:
        return None,'gap'
    return {'end_ms':p['at'],'actual':p['values'],'target_pair':p,
            'target_due_ms':due,'target_label_cutoff_ms':cutoff,
            'horizon_offset_seconds':(p['at']-due)/1000},None


def field_names(groups, conditional):
    fields=list(m.FIELDS)+[f for g in groups for f in m.GROUPS[g]]
    if conditional:
        # Baseline/reference category is other_change. Indicators and
        # trend interactions allow separate slopes without tiny local fits.
        labels=[p for p in PRIMARY if p not in ('other_change','history_unavailable')]
        fields += [f'regime_{x}' for x in labels]
        fields += [f'{x}_{k}_rate' for x in labels for k in ('temperature','moisture')]
        if 'weather' in groups:
            fields += ['high_outdoor_moisture','changing_equipment','equipment_change_unknown']
    return fields


def vector(row, groups, conditional):
    x=m.vector(row,groups)
    if x is None or not conditional:
        return x
    c=row['conditions']
    labels=[p for p in PRIMARY if p not in ('other_change','history_unavailable')]
    flags=[float(c['primary']==p) for p in labels]
    x+=flags
    x += [f*z for f in flags for z in row['features']['trend']['values']]
    if 'weather' in groups:
        t=c['tags']
        x += [float(t['high_outdoor_moisture'] is True),
              float(t['changing_equipment'] is True),
              float(t['changing_equipment'] is None)]
    return x


def fit(rows,groups,conditional):
    inputs=[vector(r,groups,conditional) for r in rows]
    if len(inputs)<MIN_TRAIN or any(v is None for v in inputs):
        return None
    center=[mean(c) for c in zip(*inputs)]
    scale=[math.sqrt(mean((v-c)**2 for v in col)) for c,col in zip(center,zip(*inputs))]
    scale=[x if x>1e-9 else 1.0 for x in scale]
    z=[[1.]+[(v-c)/s for v,c,s in zip(x,center,scale)] for x in inputs]
    n=len(center)+1
    a=[[sum(v[i]*v[j] for v in z)+(m.RIDGE if i==j and i else 0)
        for j in range(n)] for i in range(n)]
    coef=[]
    for k in range(2):
        y=[r['actual'][k]-r['initial'][k] for r in rows]
        coef.append(m.solve(a,[sum(v[i]*t for v,t in zip(z,y)) for i in range(n)]))
    return {'fields':field_names(groups,conditional),'center':center,'scale':scale,
            'coefficients':coef,'ridge':m.RIDGE,
            'training_regimes':dict(Counter(r['conditions']['primary'] for r in rows))}


def predict(model,row,groups,conditional,weight):
    x=vector(row,groups,conditional)
    if model is None or x is None:
        return list(row['initial']),False
    # Novel regime: do not use an interaction model in an unseen category.
    if conditional and not model['training_regimes'].get(row['conditions']['primary']):
        return list(row['initial']),False
    z=[1.]+[(v-c)/s for v,c,s in zip(x,model['center'],model['scale'])]
    p=[v+weight*sum(a*b for a,b in zip(coef,z)) for v,coef in zip(row['initial'],model['coefficients'])]
    if not all(number(x) for x in p):
        raise ValueError('Nonfinite forecast')
    p[1]=max(0.,p[1])
    return p,True


def groups_report(rows):
    return {**{p:sum(r['conditions']['primary']==p for r in rows) for p in PRIMARY},
            'tags':{t:{'true':sum(r['conditions']['tags'][t] is True for r in rows),
                       'false':sum(r['conditions']['tags'][t] is False for r in rows),
                       'unknown':sum(r['conditions']['tags'][t] is None for r in rows)}
                    for t in TAGS}}


def evaluate(train,test):
    """Holdout never used for fitting, parameter or candidate selection."""
    candidates={}
    for r in test:
        r['predictions']={'persistence':list(r['initial'])}
        r['supported']={}
    fits={}
    for name,(groups,conditional,weight) in SPECS.items():
        eligible=[r for r in train if vector(r,groups,conditional) is not None]
        key=(groups,conditional)
        if key not in fits:
            fits[key]=fit(eligible,groups,conditional)
        model=fits[key]
        supported=[]
        for r in test:
            p,ok=predict(model,r,groups,conditional,weight)
            r['predictions'][name]=p
            r['supported'][name]=ok
            if ok:
                supported.append(r)
        names=('persistence',name)
        matched=compare(supported,names) if supported else None
        candidates[name]={'status':'benchmark_ready' if model and len(supported)>=MIN_TEST else
                          'insufficient_training' if model is None else 'insufficient_supported_validation',
                          'train_complete_windows':len(eligible),'supported_validation_windows':len(supported),
                          'fallback_windows':len(test)-len(supported),'model':model,
                          'groups':list(groups),'conditional':conditional,'prediction_weight':weight,
                          'all_validation_metrics':compare(test,names),'supported_metrics':matched}
        if conditional:
            basekey=(groups,False)
            if basekey not in fits:
                fits[basekey]=fit(eligible,groups,False)
            # Same features, same train eligibility, same supported holdout.
            matched_rows=[]
            for r in supported:
                q,_=predict(fits[basekey],r,groups,False,1.0)
                matched_rows.append({**r,'predictions':{**r['predictions'],'matched_global':q}})
            candidates[name]['matched_global_metrics']=compare(matched_rows,(*names,'matched_global')) if matched_rows else None
    all_names=('persistence',*SPECS)
    strata={}
    for label,predicate in [(p,lambda r,p=p:r['conditions']['primary']==p) for p in PRIMARY]+[
        ('tag_'+t,lambda r,t=t:r['conditions']['tags'][t] is True) for t in TAGS]:
        a=[r for r in train if predicate(r)]
        b=[r for r in test if predicate(r)]
        strata[label]={'train_windows':len(a),'validation_windows':len(b),
                       'evaluation_adequate':len(b)>=MIN_TEST,
                       'support':{n:sum(r['supported'][n] for r in b) for n in SPECS},
                       'metrics':compare(b,all_names)}
    return {'status':'benchmark_ready' if len(train)>=MIN_TRAIN and len(test)>=MIN_TEST else 'insufficient_evidence',
            'training_windows':len(train),'validation_windows':len(test),
            'training_conditions':groups_report(train),'validation_conditions':groups_report(test),
            'persistence_metrics':compare(test,('persistence',))['persistence'],
            'candidates':candidates,'strata':strata}


def compact_row(r):
    keys=('clock_start_ms','issue_ms','end_ms','actual','target_pair','target_due_ms',
          'target_label_cutoff_ms','horizon_offset_seconds','predictions','supported')
    return {k:r[k] for k in keys if k in r}


def room_benchmark(series,weather,meters,cloud,start,end,split,baseline):
    clocks=range(((start+m.HOUR-1)//m.HOUR)*m.HOUR,end+1,m.HOUR)
    issues=[]; missing=0
    for clock in clocks:
        if clock+m.ROOM_MATCH>end:
            break
        r=issue_record(series,weather,meters,cloud,clock,baseline)
        if r is None:
            missing+=1
        else:
            issues.append(r)
    results={}
    for h in HORIZONS:
        train,test=[],[]
        rejects={'training':Counter(),'validation':Counter()}
        for r in issues:
            partition='training' if r['clock_start_ms']<split else 'validation'
            cutoff=split-1 if partition=='training' else end
            y,reason=label(series,r,h,cutoff)
            if y is None:
                rejects[partition][reason]+=1
                continue
            (train if partition=='training' else test).append({**r,**y})
        result=evaluate(train,test)
        result['rejected_targets']={k:dict(v) for k,v in rejects.items()}
        result['training_rows']=[compact_row(r) for r in train]
        result['validation_rows']=[compact_row(r) for r in test]
        results[str(h)]=result
    return {'issue_count':len(issues),'missing_issue_count':missing,'issues':issues,'horizons':results}


def read_inputs(db,config,start,end,row_limit,*,room_pairing=pairing.METHOD):
    spec=policy(config); frig=spec['frigidaire']
    reader=m.Reader(db,start,end,row_limit)
    read=reader.stream
    indoor={r:m.Pairs(read(v['device_id'],'temperature_c','C',v['source']),
                      read(v['device_id'],'relative_humidity_pct','%',v['source']),
                      tolerance_ms=pairing.tolerance(v['source'],room_pairing))
            for r,v in frig['room_sensors'].items()}
    if set(indoor)!=set(m.ROOMS):
        raise ValueError('Both room sensors required')
    d=frig['outdoor_device_id']
    weather=m.Pairs(read(d,'temperature_c','C','metar'),
                    read(d,'relative_humidity_pct','%','metar-derived'),
                    ah=read(d,'absolute_humidity_g_m3','g/m3','metar-derived'))
    d=frig['device_id']
    cloud=m.Pairs(read(d,'internal_temperature_c','C','frigidaire_cloud'),
                  read(d,'internal_humidity_pct','%','frigidaire_cloud'),
                  target=read(d,'target_humidity_pct','%','frigidaire_cloud'))
    meters={}
    for r,f in spec['fans'].items():
        d=f['device_id']
        meters[r]=m.Meter(read(d,'power_w','W','shelly_plug_gen4'),
                          read(d,'switch_output','bool','shelly_plug_gen4'),
                          (f['effective_from_ms'],f['effective_until_ms']))
    d=frig['meter_device_id']
    meters['frigidaire']=m.Meter(read(d,'power_w','W','shelly_plug_gen4'),
        read(d,'switch_output','bool','shelly_plug_gen4'),
        (frig['mapping_declared_effective_from_ms'],frig['mapping_declared_effective_until_ms']),compressor=True)
    return spec,reader,indoor,weather,meters,cloud


def build(db_path,config,hours=672,*,end_ms=None,row_limit=MAX_ROWS):
    config=objectives.snapshot_config(db_path,config)
    if type(hours) is not int or not 24<=hours<=m.MAX_HOURS:
        raise ValueError('Hours must be 24..672')
    if type(row_limit) is not int or not 1<=row_limit<=MAX_ROWS:
        raise ValueError('Invalid row budget')
    end=m.millis(datetime.now(timezone.utc)) if end_ms is None else end_ms
    if type(end) is not int or end<=hours*m.HOUR:
        raise ValueError('Invalid end timestamp')
    start=end-hours*m.HOUR
    split=((start+3*(end-start)//4)//m.HOUR)*m.HOUR
    tic=time.monotonic()
    with closing(sqlite3.connect(Path(db_path).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+20
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        db.execute('BEGIN');validate(db,'compact')
        spec,reader,indoor,weather,meters,cloud=read_inputs(db,config,start,end,row_limit)
        db.rollback()
    extraction=time.monotonic()-tic
    rooms={role:room_benchmark(indoor[role],weather,meters,cloud,start,end,split,spec['baseline'])
           for role in m.ROOMS}
    # Digest immutable evidence only, not model predictions or elapsed time.
    digest_src={role:{'issues':r['issues'],'horizons':{
        h:{part:[{k:v for k,v in row.items() if k not in ('predictions','supported')}
                 for row in hr[part]] for part in ('training_rows','validation_rows')}
        for h,hr in r['horizons'].items()}} for role,r in rooms.items()}
    digest=hashlib.sha256(json.dumps(digest_src,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    return {'version':VERSION,'authority':'offline_observation_only',
            'status':'benchmark_ready' if all(h['status']=='benchmark_ready' for r in rooms.values()
                                             for h in r['horizons'].values()) else 'insufficient_evidence',
            'source':{'start_ms':start,'end_ms':end,'hours':hours,'source_rows':reader.rows,
                      'row_budget':row_limit,'stream_receipts':reader.receipts,'qualified_dataset_sha256':digest,
                      'room_sensors':spec['frigidaire']['room_sensors'],'fan_mappings':spec['fans'],
                      'frigidaire_meter':spec['frigidaire']['meter_device_id'],
                      'frigidaire_mapping_bounds':[spec['frigidaire']['mapping_declared_effective_from_ms'],
                                                  spec['frigidaire']['mapping_declared_effective_until_ms']]},
            'split':{'training_start':m.stamp(start),'validation_start':m.stamp(split),
                     'validation_end':m.stamp(end),'validation_start_ms':split,
                     'method':'75/25 chronological; purge entire target tolerance crossing split; training label received before split'},
            'policy':{'room_pairing':pairing.METHOD,'horizons_minutes':HORIZONS,'target_tolerance_minutes':TOL/m.MINUTE,
                      'issue':'hourly first timely paired arrival, within first 15m, <=5m measurement age',
                      'target':'nearest actual good pair to issue+horizon within +/-5min, ties earlier, no gap >15min',
                      'baseline':spec['baseline'],'baseline_origin':spec['baseline_origin'],
                      'objective_revision':spec.get('objective_revision'),
                      'temperature_stable_range_c':.2,'moisture_stable_range_g_m3':.3,
                      'temperature_drift_c_h':.15,'moisture_drift_g_m3_h':.20,
                      'approach_thresholds':[.10,.15],'high_outdoor_moisture_g_m3':2.,
                      'equipment_duty_change_pp':25.,'primary_regimes':PRIMARY,'tags':TAGS,
                      'minimum_training_windows':MIN_TRAIN,'minimum_supported_validation_windows':MIN_TEST,
                      'ridge_penalty':m.RIDGE,'candidate_specs':SPECS},
            'rooms':rooms,'resource_usage':{'extraction_seconds':round(extraction,4),
                'total_elapsed_seconds':round(time.monotonic()-tic,4),
                'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss},
            'limitations':[
                'Overlapping hourly origins at 2h and 4h imply correlated errors, not independent samples. No significance claim.',
                'A target is an actual observation within tolerance, not interpolated or an exact fixed-horizon truth. Offsets retained.',
                'Conditions use past observations at issue, not causal labels. Approaching baseline does not establish recovery cause or completion.',
                'Unknown weather or operation change is not false. Condition features add regime intercepts and trend interactions to pooled ridge, not independent local fitted models.',
                'Half-weight variants fixed before replay; no holdout tuning or model selection. Unsupported predictions use persistence.',
                'Matched global comparison uses identical training eligibility and supported validation windows; regime counts below minimum are descriptive.',
                'Past equipment and observed weather cannot establish counterfactual future schedules or costs; no future observations as features.',
                'Archive overlaps prior experiments and must not be treated as independent evidence; validate later untouched periods.']}


def compact_report(r):
    """Compact machine-readable terminal evidence; full JSON is on disk."""
    def maes(metrics):
        return [round(metrics[f]['mae'],6) if metrics[f]['mae'] is not None else None for f in m.FIELDS]
    def skill(metrics):
        return [round(100*metrics[f]['mae_skill_vs_persistence'],2)
                if metrics[f]['mae_skill_vs_persistence'] is not None else None for f in m.FIELDS]
    out={k:v for k,v in r.items() if k not in ('rooms','policy')}
    out['source']={k:v for k,v in r['source'].items() if k not in ('stream_receipts','room_sensors','fan_mappings')}
    out['candidate_columns']=['status','train','supported_validation','fallback',
        'all_mae_T','all_mae_AH','all_skill_pct_T','all_skill_pct_AH',
        'supported_mae_T','supported_mae_AH','matched_global_mae_T','matched_global_mae_AH']
    out['stratum_columns']=['train','validation','adequate',
        'condition_trend_half_supported','condition_trend_half_skill_pct_T','condition_trend_half_skill_pct_AH',
        'condition_multivariable_half_supported','condition_multivariable_half_skill_pct_T','condition_multivariable_half_skill_pct_AH']
    out['tag_counts_columns']=['true','false','unknown']
    out['rooms']={}
    for role,room in r['rooms'].items():
        h_out={}
        for h,v in room['horizons'].items():
            cs={}
            for name,c in v['candidates'].items():
                full=c['all_validation_metrics'][name]
                mg=c.get('matched_global_metrics')
                matched=c['supported_metrics']
                cs[name]=[c['status'],c['train_complete_windows'],c['supported_validation_windows'],
                          c['fallback_windows'],*maes(full),*skill(full),
                          *(maes(matched[name]) if matched else [None,None]),
                          *(maes(mg['matched_global']) if mg else [None,None])]
            strata={}
            for tag,s in v['strata'].items():
                a,b='condition_trend_half','condition_multivariable_half'
                strata[tag]=[s['train_windows'],s['validation_windows'],s['evaluation_adequate'],
                             s['support'][a],*skill(s['metrics'][a]),s['support'][b],*skill(s['metrics'][b])]
            tags={part:{k:[counts['true'],counts['false'],counts['unknown']]
                        for k,counts in v[part+'_conditions']['tags'].items()} for part in ('training','validation')}
            h_out[h]={'status':v['status'],'training_windows':v['training_windows'],'validation_windows':v['validation_windows'],
                      'persistence_mae_T_AH':maes(v['persistence_metrics']),'tag_counts':tags,
                      'rejected_targets':v['rejected_targets'],'candidates':cs,'strata':strata}
        out['rooms'][role]={'issue_count':room['issue_count'],'missing_issue_count':room['missing_issue_count'],'horizons':h_out}
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=672)
    p.add_argument('--end',help='ISO timestamp with timezone, archive cutoff')
    p.add_argument('--output',required=True)
    a=p.parse_args()
    dest=Path(a.output)
    if dest.exists():
        p.error('Output already exists; choose a new run filename')
    config=json.loads(Path(a.config).read_text())
    end=m.millis(datetime.fromisoformat(a.end.replace('Z','+00:00'))) if a.end else None
    try:
        with m.writer_lock(m.cache_path(a.db)):
            result=build(a.db,config,a.hours,end_ms=end)
    except BlockingIOError:
        p.error('Another scientific analysis is active; try again later. No output written.')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open('x') as f:
        json.dump(result,f,indent=2,allow_nan=False)
    # Keep scalar-array rows on a single line so the VM terminal output can
    # be pasted without requiring the larger detailed on-disk report.
    def display(x,level=0):
        if isinstance(x,dict):
            if not x:
                return '{}'
            return '{'+'\n'+',\n'.join('  '*(level+1)+json.dumps(k)+': '+display(v,level+1)
                for k,v in x.items())+'\n'+'  '*level+'}'
        return json.dumps(x,separators=(',',':'),allow_nan=False)
    print(display(compact_report(result)))


if __name__=='__main__':
    main()
