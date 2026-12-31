"""E4.4a: chronological, offline observation-only model benchmark.

Use qualified E4.3 room windows, not dashboard means or inferred device actions.
No live model, worker, control path, forecast API, or production storage changes.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median
from datetime import datetime
import time
import resource

from .frigidaire_analysis import HOUR, MAX_HOURS, millis, stamp
from .response_characterization import MIN_SPAN, ROOMS, VERSION as RESPONSE_VERSION
from .joint_analysis import VERSION as JOINT_VERSION, analyze
from .frigidaire_analysis_service import cache_path
from .scientific_engine import writer_lock

VERSION = 'model-benchmark-v2'
MIN_TRAIN = 48
MIN_TEST = 24
NEIGHBORS = 12
# Fixed before holdout inspection, deliberately simple physical units.
SCALES = (0.5, 1.0)  # degrees C, grams/m^3
MAX_DISTANCE = 3.0
MAX_REPORT_BYTES = 64 * 1024 * 1024
FIELDS = ('temperature_c', 'absolute_humidity_g_m3')
MODELS = ('persistence', 'median_change', 'indoor_analogue')


def number(v):
    return type(v) in (float, int) and math.isfinite(v)


def rows_for(report, role):
    """Accept only actual, qualified full-clock-hour windows; reject malformed
    or duplicate exported evidence rather than silently training on it."""
    detail = report['response_detail'][role]
    rows = detail['hourly_windows']
    if not isinstance(rows, list) or len(rows) > MAX_HOURS:
        raise ValueError('Invalid or excessive hourly window data')
    result = []
    seen = set()
    start, end = report['start_ms'], report['end_ms']
    for r in rows:
        clock, a, b = (r[k] for k in ('clock_start_ms', 'start_ms', 'end_ms'))
        if (any(type(v) is not int for v in (clock, a, b))
                or clock % HOUR or not start <= clock <= a < b <= clock+HOUR <= end
                or b-a < MIN_SPAN or clock in seen):
            raise ValueError('Invalid or duplicate qualified window')
        initial = [r['start_'+k] for k in FIELDS]
        actual = [r['end_'+k] for k in FIELDS]
        if not all(number(v) for v in initial+actual):
            raise ValueError('Invalid observed temperature or moisture')
        if initial[1] < 0 or actual[1] < 0:
            raise ValueError('Negative observed moisture')
        seen.add(clock)
        e = r.get('equipment') or {}
        # For later model feasibility audits only, never prediction features:
        # these describe exposure over the outcome window, not known at issue.
        provisional = e.get('provisional_mapping_minutes')
        result.append({'clock_start_ms': clock, 'start_ms': a, 'end_ms': b,
                       'initial': initial, 'actual': actual,
                       'weather_qualified': bool(r.get('outdoor')),
                       'common_meter_qualified': e.get('qualified') is True,
                       'mapping_provisional': provisional > 0 if number(provisional) and provisional >= 0 else None,
                       'observed_common_energy_wh': e.get('observed_energy_wh'),
                       'observed_common_cost_usd': e.get('observed_cost_usd')})
    return sorted(result, key=lambda r:r['clock_start_ms'])


def window_count(start, end):
    return max(0, (end//HOUR)-((start+HOUR-1)//HOUR))


def cohort(rows, expected):
    return {'qualified_windows': len(rows), 'eligible_clock_windows': expected,
            'coverage_pct': 100*len(rows)/expected if expected else None,
            'observed_span_hours': sum(r['end_ms']-r['start_ms'] for r in rows)/HOUR,
            'weather_qualified_windows': sum(r['weather_qualified'] for r in rows),
            'common_meter_qualified_windows': sum(r['common_meter_qualified'] for r in rows),
            'meter_weather_nonprovisional_windows': sum(r['common_meter_qualified'] and
                r['weather_qualified'] and r['mapping_provisional'] is False for r in rows)}


def delta(r, i):
    return r['actual'][i] - r['initial'][i]


def analogues(train, initial):
    """Stable distance sort; only training initial state is used.
    No realized future weather, meter state, recovery or validation labels."""
    nearest = []
    for r in train:
        distance = math.hypot(*((x-y)/s for x,y,s in zip(r['initial'], initial, SCALES)))
        if distance <= MAX_DISTANCE:
            nearest.append((distance, r['clock_start_ms'], r))
    nearest.sort(key=lambda x:(x[0], x[1]))
    return [r for _,_,r in nearest[:NEIGHBORS]]


def score(records, name):
    result = {'windows':len(records)}
    for i,field in enumerate(FIELDS):
        residuals = [r['predictions'][name][i]-r['actual'][i] for r in records]
        result[field] = {'mae':sum(abs(x) for x in residuals)/len(residuals),
                         'rmse':math.sqrt(sum(x*x for x in residuals)/len(residuals)),
                         'bias':sum(residuals)/len(residuals)} if residuals else {
                             'mae':None, 'rmse':None, 'bias':None}
    return result


def compare(records, names):
    result = {name:score(records, name) for name in names}
    base = result['persistence']
    for name in names:
        for field in FIELDS:
            b, m = base[field]['mae'], result[name][field]['mae']
            result[name][field]['mae_skill_vs_persistence'] = (
                1-m/b if b is not None and b > 0 and m is not None else None)
    return result


def room_benchmark(rows, start, end, split):
    # A boundary observation can belong to adjacent clock-hours. Exclude any
    # training target at/after split, so the first validation reading never
    # appears as a training target. No random shuffle.
    train = [r for r in rows if r['end_ms'] < split]
    test = [r for r in rows if r['clock_start_ms'] >= split]
    enough_train = len(train) >= MIN_TRAIN
    change = [median(delta(r,i) for r in train) for i in range(2)] if enough_train else None
    names = MODELS if enough_train else ('persistence',)
    predictions = []
    for row in test:
        current = row['initial']
        pred = {'persistence': list(current)}
        used = 0
        fallback = None
        if enough_train:
            pred['median_change'] = [x+d for x,d in zip(current, change)]
            neighbors = analogues(train, current)
            used = len(neighbors)
            if used == NEIGHBORS:
                pred['indoor_analogue'] = [x+median(delta(r,i) for r in neighbors)
                                           for i,x in enumerate(current)]
            else:
                pred['indoor_analogue'] = list(current)
                fallback = 'persistence'
        predictions.append({**row, 'predictions':pred, 'analogue_neighbors':used,
                            'analogue_fallback':fallback})
    matched = [r for r in predictions if enough_train and r['analogue_fallback'] is None]
    status = ('benchmark_ready' if enough_train and len(test)>=MIN_TEST
              else 'insufficient_training' if not enough_train else 'insufficient_validation')
    return {'status':status, 'training':cohort(train,window_count(start,split)),
            'validation':cohort(test,window_count(split,end)),
            'boundary_excluded_windows':len(rows)-len(train)-len(test),
            'trained_median_change':change, 'metrics':compare(predictions,names),
            'analogue_supported_windows':len(matched),
            'analogue_fallback_windows':len(test)-len(matched) if enough_train else None,
            'analogue_supported_subset_metrics':compare(matched,names) if matched else None,
            # Include exact inputs and outcomes so the result can be checked.
            'training_rows':train, 'validation_rows':predictions}


def benchmark(report):
    """Produce a reproducible cohort, held-out errors and evidence limitations.
    The chronological cut is fixed by requested time, not by observed data."""
    tic = time.monotonic()
    if (report.get('version') != JOINT_VERSION or
        report.get('environmental_response',{}).get('version') != RESPONSE_VERSION):
        raise ValueError('Requires full E4.3 joint-analysis-v2 report, including response_detail')
    h, start, end = (report[k] for k in ('hours','start_ms','end_ms'))
    if (type(h) is not int or not 24 <= h <= MAX_HOURS or
        type(start) is not int or type(end) is not int or end-start != h*HOUR):
        raise ValueError('Invalid benchmark source interval (24–672 hours)')
    # Last quarter by chronological clock time, rounded to a UTC hour.
    split = ((start+(end-start)*3//4)//HOUR)*HOUR
    data = {role:rows_for(report, role) for role in ROOMS}
    digest = hashlib.sha256(json.dumps(
        {'start':start,'end':end,'rooms':data},sort_keys=True,
        separators=(',',':'),allow_nan=False).encode()).hexdigest()
    rooms = {role:room_benchmark(rows,start,end,split) for role,rows in data.items()}
    total = report.get('combined',{}).get('total',{})
    return {'version':VERSION, 'authority':'offline_observation_only',
            'status':'benchmark_ready' if all(v['status']=='benchmark_ready' for v in rooms.values())
                      else 'insufficient_evidence',
            'source':{'version':report['version'],'response_version':RESPONSE_VERSION,
                      'start_ms':start,'end_ms':end,'hours':h,'qualified_dataset_sha256':digest,
                      'source_rows':report.get('provenance',{}).get('source_rows'),
                      'stream_receipts':report.get('provenance',{}).get('stream_receipts'),
                      'extraction_elapsed_seconds':report.get('provenance',{}).get('elapsed_seconds'),
                      'policy':report.get('policy')},
            'split':{'training_start':stamp(start),'validation_start':stamp(split),
                     'validation_end':stamp(end),'validation_start_ms':split,
                     'method':'first ~75% chronological clock time, final ~25% held out; shared boundary target excluded'},
            'policy':{'minimum_training_windows':MIN_TRAIN,'minimum_validation_windows':MIN_TEST,
                      'analogue_neighbors':NEIGHBORS,'analogue_scales':dict(zip(FIELDS,SCALES)),
                      'analogue_max_distance':MAX_DISTANCE,
                      'prediction_target':'actual final paired reading in same qualified clock hour (45–60 minute observed span); not an exact 60-minute forecast',
                      'feature_policy':'only indoor paired measurements at window start; no future exposure, no future outdoor readings, no validation fitting'},
            'rooms':rooms,
            'observed_common_meter_totals':{'scope':'whole report; three common meters only; not attributable to model predictions',
                                            'coverage_hours':total.get('observed_hours'),
                                            'energy_kwh':total.get('energy_kwh'),
                                            'estimated_cost_usd':total.get('cost_usd')},
            'resource_usage':{'benchmark_elapsed_seconds':round(time.monotonic()-tic,4),
                              'max_qualified_windows_per_room':MAX_HOURS},
            'limitations':[
                'Retrospective evaluation of qualified room windows; future availability of a qualifying target is unknown.',
                'No fixed-horizon forecast, causal device effect, expected savings, or actuation.',
                'Median change and indoor analogues use only training outcomes and current indoor state; no realized future operation or weather.',
                'Analogue falls back to persistence when fewer than 12 training neighbors within fixed distance. All validation metrics include fallback.',
                'Temporal dependence, changing settings/building conditions, unmetered AC and other loads may affect error. No statistical significance or calibrated confidence asserted.',
                'One holdout is a feasibility benchmark, not a final independent test after model tuning.']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument('--db',help='Explicit one-time read-only analysis of compact source')
    source.add_argument('--report',help='Existing full E4.3 offline joint report (not dashboard summary)')
    p.add_argument('--config',default='config/config.json')
    p.add_argument('--hours',type=int,default=672)
    p.add_argument('--end',help='ISO timestamp with timezone; --db only')
    p.add_argument('--output',required=True,help='New JSON file under data/investigations/E4/')
    a = p.parse_args()
    tic = time.monotonic()
    dest = Path(a.output)
    if dest.exists():
        p.error('Output already exists; choose a new run filename')
    if a.report:
        if a.end:
            p.error('--end is only for --db')
        path = Path(a.report)
        if path.stat().st_size>MAX_REPORT_BYTES:
            p.error('Source report exceeds bounded size')
        report = json.loads(path.read_text())
    else:
        if not 24<=a.hours<=MAX_HOURS:
            p.error('--hours must be 24–672')
        cfg = json.loads(Path(a.config).read_text())
        end = millis(datetime.fromisoformat(a.end.replace('Z','+00:00'))) if a.end else None
        # Respect the same heavy-analysis lock as the existing analysis workers.
        # Explicitly invoked, no cached-report publication.
        try:
            with writer_lock(cache_path(a.db)):
                report = analyze(a.db,cfg,a.hours,end_ms=end)
        except BlockingIOError:
            p.error('Another scientific analysis is active; try again later. No output written.')
    out = benchmark(report)
    out['resource_usage'].update(cli_elapsed_seconds_before_output=round(time.monotonic()-tic,4),
                                 process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open('x') as f:
        json.dump(out,f,indent=2,allow_nan=False)
    compact = {**out,'rooms':{k:{a:b for a,b in v.items() if a not in
                               ('training_rows','validation_rows')} for k,v in out['rooms'].items()}}
    compact['source'] = {k:v for k,v in out['source'].items() if k not in ('policy','stream_receipts')}
    print(json.dumps(compact,indent=2,allow_nan=False))


if __name__ == '__main__':
    main()
