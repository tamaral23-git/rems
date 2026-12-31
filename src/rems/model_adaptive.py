"""E4.4d: historical-only adaptive model selection and fixed-horizon replay.

Reuse E4.4c causal feature/target construction; expanding selection folds,
separate calibration, then a frozen policy on outer chronological validation.
No operational control, model publication, cache or DB writes.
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
import time

from . import model_conditions as c
from . import observation_pairing as pairing
from . import environmental_objectives as objectives
from . import model_multivariable as m
from .model_benchmark import compare
from .production_repository import validate
from .joint_analysis import MAX_ROWS

VERSION='adaptive-selection-benchmark-v2'
POLICIES=('adaptive_global','adaptive_condition')
NAMES=('persistence',*c.SPECS)
MIN_SUPPORT=24
MIN_COVERAGE=.50
MIN_FOLD_SUPPORT=8
MIN_POSITIVE_FOLDS=2
MIN_SKILL=.05
MAX_FOLD_DEGRADATION=.10
CAL_MIN=24
CAL_LEVEL=.90
# Fractions of outer TRAINING time. Three expanding-origin selection folds,
# followed by a disjoint calibration period. Boundaries rounded down to hours.
FRACTIONS=(35,50,65,80)


def boundaries(start,split):
    cut=[((start+(split-start)*x//100)//m.HOUR)*m.HOUR for x in FRACTIONS]
    if not start<cut[0]<cut[1]<cut[2]<cut[3]<split:
        raise ValueError('Training interval too short for chronological selection/calibration')
    return cut


def labels(series,issues,h,begin,stop,cutoff):
    """Reconstruct outcome versions independently at EACH partition cutoff."""
    rows=[]; rejected=Counter()
    for issue in issues:
        if not begin<=issue['clock_start_ms']<stop:
            continue
        y,why=c.label(series,issue,h,cutoff)
        if y is None:
            rejected[why]+=1
        else:
            rows.append({**issue,**y})
    return rows,dict(rejected)


def fit_bank(train):
    """Only partition-qualified training labels; reuse full/half fit pairs."""
    bank={}; cache={}
    for name,(groups,conditional,_) in c.SPECS.items():
        key=groups,conditional
        if key not in cache:
            rows=[r for r in train if c.vector(r,groups,conditional) is not None]
            cache[key]={'count':len(rows),'model':c.fit(rows,groups,conditional)}
        bank[name]=cache[key]
    return bank


def predict_bank(bank,rows):
    for r in rows:
        r['predictions']={'persistence':list(r['initial'])}
        r['supported']={}
        for name,(groups,conditional,weight) in c.SPECS.items():
            p,ok=c.predict(bank[name]['model'],r,groups,conditional,weight)
            r['predictions'][name]=p
            r['supported'][name]=ok


def error(r,name,k):
    return abs(r['predictions'][name][k]-r['actual'][k])


def skill(base,model):
    return 1-model/base if base>0 else None


def stats(rows,name,k):
    supported=[r for r in rows if r['supported'][name]]
    b=sum(error(r,'persistence',k) for r in rows)
    a=sum(error(r,name,k) for r in rows)
    bs=sum(error(r,'persistence',k) for r in supported)
    a_s=sum(error(r,name,k) for r in supported)
    return {'windows':len(rows),'supported':len(supported),
            'support_fraction':len(supported)/len(rows) if rows else 0.,
            'mae':a/len(rows) if rows else None,
            'persistence_mae':b/len(rows) if rows else None,
            'skill':skill(b,a),'supported_skill':skill(bs,a_s)}


def choose(folds,k,regime=None):
    """Select on *earlier* out-of-fold predictions only, never outer holdout.

    All-row MAE is compared on identical eligible outcomes; missing features
    have already predicted persistence. Require separate supported-sample
    skill, coverage, fold replication and no material adequately supported
    fold degradation. A sparse regime explicitly retains persistence.
    """
    cohorts=[[r for r in f if regime is None or r['conditions']['primary']==regime]
             for f in folds]
    pooled=[r for f in cohorts for r in f]
    evidence={}
    eligible=[]
    for name in c.SPECS:
        total=stats(pooled,name,k)
        fs=[stats(f,name,k) for f in cohorts]
        qualified=[s for s in fs if s['supported']>=MIN_FOLD_SUPPORT and
                   s['supported_skill'] is not None]
        positive=sum(s['supported_skill']>0 for s in qualified)
        adverse=sum(s['supported_skill'] < -MAX_FOLD_DEGRADATION for s in qualified)
        reasons=[]
        if total['supported']<MIN_SUPPORT:
            reasons.append('insufficient_supported_windows')
        if total['support_fraction']<MIN_COVERAGE:
            reasons.append('insufficient_support_fraction')
        if total['skill'] is None or total['skill']<MIN_SKILL:
            reasons.append('insufficient_whole_cohort_skill')
        if total['supported_skill'] is None or total['supported_skill']<MIN_SKILL:
            reasons.append('insufficient_matched_skill')
        if positive<MIN_POSITIVE_FOLDS:
            reasons.append('insufficient_positive_folds')
        if adverse:
            reasons.append('adverse_fold')
        evidence[name]={**total,'folds':fs,'positive_folds':positive,
                        'adverse_folds':adverse,'eligible':not reasons,'rejections':reasons}
        if not reasons:
            eligible.append(name)
    # Exact ties prefer the earlier fixed E4.4c specification order.
    selected=min(eligible,key=lambda n:evidence[n]['mae']) if eligible else 'persistence'
    return {'selected':selected,'selection_windows':len(pooled),
            'reason':'historical_gate_passed' if eligible else 'no_candidate_passed_gate',
            'selected_evidence':evidence.get(selected),'candidates':evidence}


def select(folds):
    return {'global':{f:choose(folds,k) for k,f in enumerate(m.FIELDS)},
            'conditions':{r:{f:choose(folds,k,r) for k,f in enumerate(m.FIELDS)}
                          for r in c.PRIMARY}}


def route(row,selection):
    """One route per outcome. Never switch to another learned model using
    target labels or holdout performance; unsupported chosen model -> persistence."""
    regime=row['conditions']['primary']
    row['routes']={}
    for policy in POLICIES:
        choices=selection['global'] if policy=='adaptive_global' else selection['conditions'][regime]
        p=[]; routes=[]
        for k,f in enumerate(m.FIELDS):
            requested=choices[f]['selected']
            effective=(requested if requested!='persistence' and row['supported'].get(requested)
                       else 'persistence')
            why=('historical_gate_retained_persistence' if requested=='persistence' else
                 'selected_model_unavailable' if effective=='persistence' else 'learned_model_supported')
            routes.append({'requested':requested,'effective':effective,'reason':why})
            p.append(row['predictions'][effective][k])
        row['predictions'][policy]=p
        row['routes'][policy]=routes


def quantile(errors):
    """Finite-sample rank for empirical error band, not a coverage guarantee."""
    if len(errors)<CAL_MIN:
        return None
    ordered=sorted(errors)
    rank=min(len(ordered),math.ceil((len(ordered)+1)*CAL_LEVEL))
    return {'samples':len(ordered),'absolute_error_radius':ordered[rank-1],'rank':rank}


def calibration(rows):
    """Separate calibration outcomes, no changes to selection. Never mix
    residuals of different effective models in a fallback interval."""
    out={}
    for p in POLICIES:
        out[p]={}
        for k,f in enumerate(m.FIELDS):
            groups={}
            for r in rows:
                route=r['routes'][p][k]
                name=route['effective']
                regime=r['conditions']['primary']
                e=error(r,p,k)
                groups.setdefault(name,{'pooled':[],'regimes':{}})
                groups[name]['pooled'].append(e)
                groups[name]['regimes'].setdefault(regime,[]).append(e)
            out[p][f]={n:{'pooled':quantile(v['pooled']),
                           'regimes':{reg:quantile(es) for reg,es in v['regimes'].items()},
                           'samples':len(v['pooled']),
                           'regime_samples':{reg:len(es) for reg,es in v['regimes'].items()}}
                        for n,v in groups.items()}
    return out


def intervals(row,cal):
    row['intervals']={}
    for p in POLICIES:
        values=[]
        for k,f in enumerate(m.FIELDS):
            effective=row['routes'][p][k]['effective']
            model=cal[p][f].get(effective,{})
            q=model.get('regimes',{}).get(row['conditions']['primary'])
            scope='same_regime_and_effective_model'
            if q is None:
                q=model.get('pooled')
                scope='same_effective_model_pooled_regimes'
            if q is None:
                values.append(None)
                continue
            center=row['predictions'][p][k]
            radius=q['absolute_error_radius']
            lo=center-radius
            if k==1:
                lo=max(0.,lo)
            values.append({'lower':lo,'upper':center+radius,
                           'calibration_samples':q['samples'],'scope':scope})
        row['intervals'][p]=values


def interval_metrics(rows,p,k):
    x=[(r['intervals'][p][k],r['actual'][k]) for r in rows if r['intervals'][p][k] is not None]
    hit=sum(a['lower']<=y<=a['upper'] for a,y in x)
    return {'interval_windows':len(x),'unavailable_windows':len(rows)-len(x),
            'empirical_coverage_pct':100*hit/len(x) if x else None,
            'mean_interval_width':sum(a['upper']-a['lower'] for a,_ in x)/len(x) if x else None}


def summarize(rows):
    metrics=compare(rows,(*NAMES,*POLICIES))
    adaptive={}
    for p in POLICIES:
        adaptive[p]={}
        for k,f in enumerate(m.FIELDS):
            count=Counter(r['routes'][p][k]['effective'] for r in rows)
            selected=Counter(r['routes'][p][k]['requested'] for r in rows)
            why=Counter(r['routes'][p][k]['reason'] for r in rows)
            active=[r for r in rows if r['routes'][p][k]['effective']!='persistence']
            active_metrics=compare(active,('persistence',p))
            adaptive[p][f]={'effective_models':dict(count),'requested_models':dict(selected),
                            'route_reasons':dict(why),'learned_windows':len(active),
                            'persistence_windows':len(rows)-len(active),
                            'learned_subset_skill':active_metrics[p][f]['mae_skill_vs_persistence'],
                            'learned_subset_mae':active_metrics[p][f]['mae'],
                            'learned_subset_persistence_mae':active_metrics['persistence'][f]['mae'],
                            'uncertainty':interval_metrics(rows,p,k)}
    return {'windows':len(rows),'metrics':metrics,'adaptive':adaptive}


def partition_record(rows,rejected,bank=None):
    result={'windows':len(rows),'rejected_targets':rejected,
            'rows':[c.compact_row(r) for r in rows]}
    if bank is not None:
        result['fit_bank']=bank
    return result


def horizon_benchmark(series,issues,h,start,split,end,cut):
    folds=[]; fold_reports=[]
    # In each fold all training labels resolved as of that fold's start;
    # validation labels resolved as of fold end. Rebuild from observations,
    # never reuse outer-training labels or later corrections.
    for a,b in zip(cut[:-1],cut[1:]):
        train,rt=labels(series,issues,h,start,a,a-1)
        val,rv=labels(series,issues,h,a,b,b-1)
        bank=fit_bank(train)
        predict_bank(bank,val)
        folds.append(val)
        fold_reports.append({'train_start_ms':start,'validation_start_ms':a,'validation_end_exclusive_ms':b,
                             'training':partition_record(train,rt,bank),
                             'validation':partition_record(val,rv)})
    selection=select(folds)
    # Selection is frozen BEFORE calibration. Calibration partition cannot
    # influence selection, even if observed interval coverage is unattractive.
    cal_start=cut[-1]
    cal_train,crt=labels(series,issues,h,start,cal_start,cal_start-1)
    cal_val,crv=labels(series,issues,h,cal_start,split,split-1)
    cal_bank=fit_bank(cal_train)
    predict_bank(cal_bank,cal_val)
    for row in cal_val:
        route(row,selection)
    cal=calibration(cal_val)
    # Final refit as-of outer boundary, no model or threshold selection on
    # the outer holdout; one frozen policy for entire evaluation.
    train,rt=labels(series,issues,h,start,split,split-1)
    test,rv=labels(series,issues,h,split,end+1,end)
    bank=fit_bank(train)
    predict_bank(bank,test)
    for r in test:
        route(r,selection)
        intervals(r,cal)
    metrics=summarize(test)
    strata={}
    for regime in c.PRIMARY:
        subset=[r for r in test if r['conditions']['primary']==regime]
        strata[regime]={'evaluation_adequate':len(subset)>=c.MIN_TEST,**summarize(subset)}
    return {'status':'benchmark_ready' if len(train)>=c.MIN_TRAIN and len(test)>=c.MIN_TEST else 'insufficient_evidence',
            'horizon_minutes':h,'selection_folds':fold_reports,'selection':selection,
            'calibration':{'start_ms':cal_start,'end_exclusive_ms':split,
                           'training':partition_record(cal_train,crt,cal_bank),
                           'validation':{'windows':len(cal_val),'rejected_targets':crv,
                               'rows':[{**c.compact_row(r),'routes':r['routes']} for r in cal_val]},
                           'bands':cal},
            'training':partition_record(train,rt,bank),
            'validation':{'rejected_targets':rv,**metrics,
                          'rows':[{**c.compact_row(r),'routes':r['routes'],'intervals':r['intervals']} for r in test]},
            'validation_strata':strata}


def room(series,weather,meters,cloud,start,split,end,baseline,cut):
    issues=[]; missing=0
    for clock in range(((start+m.HOUR-1)//m.HOUR)*m.HOUR,end+1,m.HOUR):
        if clock+m.ROOM_MATCH>end:
            break
        row=c.issue_record(series,weather,meters,cloud,clock,baseline)
        if row is None:
            missing+=1
        else:
            issues.append(row)
    return {'issues':issues,'issue_count':len(issues),'missing_issue_count':missing,
            'horizons':{str(h):horizon_benchmark(series,issues,h,start,split,end,cut) for h in c.HORIZONS}}


def evidence_digest(rooms):
    """Hash issue-time evidence and label versions, excluding fit/route outputs."""
    def clean(rows):
        return [{k:v for k,v in r.items() if k not in ('predictions','supported','routes','intervals')} for r in rows]
    h=hashlib.sha256()
    def add(x):
        h.update(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
        h.update(b'\n')
    for role,r in rooms.items():
        add([role,r['issues']])
        for horizon,v in r['horizons'].items():
            add(horizon)
            for fold in v['selection_folds']:
                for part in ('training','validation'):
                    add(clean(fold[part]['rows']))
            for part in ('training','validation'):
                add(clean(v['calibration'][part]['rows']))
                add(clean(v[part]['rows']))
    return h.hexdigest()


def build(db_path,config,hours=672,*,end_ms=None,validation_start_ms=None,row_limit=MAX_ROWS):
    config=objectives.snapshot_config(db_path,config)
    if type(hours) is not int or not 24<=hours<=m.MAX_HOURS:
        raise ValueError('Hours must be 24..672')
    if type(row_limit) is not int or not 1<=row_limit<=MAX_ROWS:
        raise ValueError('Invalid row budget')
    end=m.millis(datetime.now(timezone.utc)) if end_ms is None else end_ms
    if type(end) is not int or end<=hours*m.HOUR:
        raise ValueError('Invalid end timestamp')
    start=end-hours*m.HOUR
    split=((start+3*(end-start)//4)//m.HOUR)*m.HOUR if validation_start_ms is None else validation_start_ms
    if type(split) is not int or split%m.HOUR or not start<split<end:
        raise ValueError('Validation start must be a whole clock hour inside requested period')
    cut=boundaries(start,split)
    tic=time.monotonic()
    with closing(sqlite3.connect(Path(db_path).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+20
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        db.execute('BEGIN');validate(db,'compact')
        spec,reader,indoor,weather,meters,cloud=c.read_inputs(db,config,start,end,row_limit)
        db.rollback()
    extraction=time.monotonic()-tic
    rooms={role:room(indoor[role],weather,meters,cloud,start,split,end,spec['baseline'],cut)
           for role in m.ROOMS}
    digest=evidence_digest(rooms)
    return {'version':VERSION,'authority':'offline_observation_only',
            'status':'benchmark_ready' if all(h['status']=='benchmark_ready' for r in rooms.values()
                                             for h in r['horizons'].values()) else 'insufficient_evidence',
            'source':{'start_ms':start,'end_ms':end,'hours':hours,'source_rows':reader.rows,'row_budget':row_limit,
                      'stream_receipts':reader.receipts,'qualified_dataset_sha256':digest,
                      'room_sensors':spec['frigidaire']['room_sensors'],'fan_mappings':spec['fans'],
                      'frigidaire_meter':spec['frigidaire']['meter_device_id'],
                      'frigidaire_mapping_bounds':[spec['frigidaire']['mapping_declared_effective_from_ms'],
                                                  spec['frigidaire']['mapping_declared_effective_until_ms']]},
            'split':{'training_start':m.stamp(start),'validation_start':m.stamp(split),
                     'validation_end':m.stamp(end),'validation_start_ms':split,
                     'selection_fold_boundaries':[m.stamp(t) for t in cut],
                     'calibration_start':m.stamp(cut[-1]),
                     'method':'three expanding chronological selection folds; separate calibration; final refit before frozen outer holdout',
                     'outer_split':'default 75/25' if validation_start_ms is None else 'explicit whole-hour boundary'},
            'policy':{'room_pairing':pairing.METHOD,'baseline':spec['baseline'],'baseline_origin':spec['baseline_origin'],
                      'objective_revision':spec.get('objective_revision'),
                      'horizons_minutes':c.HORIZONS,'candidate_specs':c.SPECS,'primary_regimes':c.PRIMARY,
                      'selection_fraction_boundaries_pct':FRACTIONS,'min_supported_windows':MIN_SUPPORT,
                      'min_support_fraction':MIN_COVERAGE,'min_fold_support':MIN_FOLD_SUPPORT,
                      'min_positive_folds':MIN_POSITIVE_FOLDS,'min_skill':MIN_SKILL,
                      'max_fold_degradation':MAX_FOLD_DEGRADATION,'calibration_min_windows':CAL_MIN,
                      'empirical_interval_nominal_level':CAL_LEVEL,'minimum_final_fit_windows':c.MIN_TRAIN,
                      'minimum_outer_validation_windows':c.MIN_TEST},
            'rooms':rooms,'resource_usage':{'extraction_seconds':round(extraction,4),
                'total_elapsed_seconds':round(time.monotonic()-tic,4),
                'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss},
            'limitations':[
                'Benchmark readiness is evidence availability, not operational approval. No policy selection by outer holdout.',
                'Default rolling holdout may overlap earlier experiments; for confirmatory work specify a later untouched validation start and adequate run end.',
                'Whole matching tolerance purged at each cutoff; labels reconstructed independently as received by each partition end. Predictor evidence is as-of issue.',
                'Same primary regimes and candidate model definitions as E4.4c. Rare or unsupported regimes retain persistence in the condition selector; global selector is separate comparator.',
                'Selection frozen before calibration and outer validation; final fit updated using only pre-holdout labels. No actual future device/weather input or cost/control inference.',
                'Empirical absolute-residual bands from separate pre-holdout predictions, never mix effective-model residuals; no interval if insufficient samples. Refit and serial dependence preclude coverage guarantee.',
                'Adjacent multi-hour horizons overlap; counts are not independent samples. No causal conclusions, recovery-duration estimates, or prospective schedule optimization.']}


def compact_report(r):
    def rounded(x,d=6):return round(x,d) if x is not None else None
    def metric(v):
        return [rounded(v['mae']),rounded(100*v['mae_skill_vs_persistence'],2) if v['mae_skill_vs_persistence'] is not None else None]
    def chosen(x):
        e=x['selected_evidence']
        return [x['selected'],x['selection_windows'],e['supported'] if e else 0,
                rounded(100*e['skill'],2) if e and e['skill'] is not None else None,
                e['positive_folds'] if e else 0]
    out={k:v for k,v in r.items() if k not in ('rooms','policy')}
    out['objective_revision']=r['policy'].get('objective_revision')
    out['baseline']=r['policy'].get('baseline')
    out['source']={k:v for k,v in r['source'].items() if k not in ('stream_receipts','room_sensors','fan_mappings')}
    out['selection_columns']=['model','historical_windows','selected_model_supported','historical_skill_pct','positive_folds']
    out['outer_metric_columns']=['temperature_mae','temperature_skill_pct','ah_mae','ah_skill_pct']
    out['static_support_columns']=['final_training_windows','outer_supported_windows','status']
    out['route_columns']=['learned_windows','persistence_windows','learned_subset_skill_pct','interval_windows','interval_coverage_pct','mean_interval_width']
    out['rooms']={}
    for role,room in r['rooms'].items():
        hs={}
        for h,v in room['horizons'].items():
            a=v['validation']
            decisions={label:[chosen(byfield[f]) for f in m.FIELDS]
                       for label,byfield in [('global',v['selection']['global']),*v['selection']['conditions'].items()]}
            learned={}
            for p in POLICIES:
                learned[p]={}
                for f in m.FIELDS:
                    a_f=a['adaptive'][p][f]; u=a_f['uncertainty']
                    sk=a_f['learned_subset_skill']
                    learned[p][f]={'counts':[a_f['learned_windows'],a_f['persistence_windows'],
                                         rounded(100*sk,2) if sk is not None else None,
                                         u['interval_windows'],rounded(u['empirical_coverage_pct'],2),
                                         rounded(u['mean_interval_width'])],
                                   'effective_models':a_f['effective_models']}
            static={}
            for n,b in v['training']['fit_bank'].items():
                support=sum(r['supported'][n] for r in a['rows'])
                status=('insufficient_training' if b['model'] is None else
                        'benchmark_ready' if support>=c.MIN_TEST else 'insufficient_supported_validation')
                static[n]=[b['count'],support,status]
            hs[h]={'status':v['status'],'train':v['training']['windows'],
                   'selection_fold_windows':[f['validation']['windows'] for f in v['selection_folds']],
                   'calibration':v['calibration']['validation']['windows'],'validation':a['windows'],
                   'selected_T_AH':decisions,
                   'outer_metrics':{n:[x for f in m.FIELDS for x in metric(vv[f])]
                                    for n,vv in a['metrics'].items()},
                   'static_support':static,'routes':learned}
        out['rooms'][role]={'issue_count':room['issue_count'],'missing_issue_count':room['missing_issue_count'],'horizons':hs}
    return out


def display(x,level=0):
    if isinstance(x,dict):
        if not x:
            return '{}'
        return '{'+'\n'+',\n'.join('  '*(level+1)+json.dumps(k)+': '+display(v,level+1)
                for k,v in x.items())+'\n'+'  '*level+'}'
    return json.dumps(x,separators=(',',':'),allow_nan=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=672)
    p.add_argument('--end',help='ISO timestamp with timezone, archive cutoff')
    p.add_argument('--validation-start',help='Explicit whole-hour ISO timestamp with timezone for later untouched holdout')
    p.add_argument('--output',required=True)
    a=p.parse_args()
    dest=Path(a.output)
    if dest.exists():
        p.error('Output already exists; choose a new run filename')
    config=json.loads(Path(a.config).read_text())
    def timestamp(x):
        if x is None:
            return None
        dt=datetime.fromisoformat(x.replace('Z','+00:00'))
        if dt.tzinfo is None:
            raise ValueError('Timestamp must include timezone')
        return m.millis(dt)
    try:
        with m.writer_lock(m.cache_path(a.db)):
            result=build(a.db,config,a.hours,end_ms=timestamp(a.end),
                         validation_start_ms=timestamp(a.validation_start))
    except BlockingIOError:
        p.error('Another scientific analysis is active; try again later. No output written.')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open('x') as f:
        json.dump(result,f,indent=2,allow_nan=False)
    print(display(compact_report(result)))


if __name__=='__main__':
    main()
