"""Read-only projection of recorded prospective forecasts for the dashboard.

No raw observations, model fitting, forecasting, or device access. One bounded
ledger read per period/cache lifetime. Comparisons use the same qualified
room/horizon/target pairs as the prospective verification ledger.
"""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
import threading
import time
from zoneinfo import ZoneInfo

from . import model_forecast as forecast, model_adaptive as adaptive
from .model_multivariable import ROOMS, FIELDS, HOUR
from .environmental_analytics import psychrometrics
from . import observation_pairing as pairing

PERIODS = (24, 168, 672)
MAX_RECORDS = (max(PERIODS) + 1) * len(ROOMS) * 4
ZONE = ZoneInfo('Pacific/Saipan')


def _empty(hours, now):
    return {'authority': 'observation_only', 'status': 'pending',
            'hours': hours, 'start_ms': now-hours*HOUR, 'end_ms': now,
            'latest': {}, 'counts': {k: 0 for k in ('pending','qualified','unavailable','expired')},
            'metrics': [], 'daily': [], 'reasons': {}, 'active_pairing':None, 'cohorts':{}}


class _Stats:
    def __init__(self):
        self.n = self.learned = self.band_n = self.hits = 0
        self.error = self.base = self.width = 0.0
        self.routes = Counter()

    def add(self, pred, actual, policy, k):
        self.n += 1
        self.error += abs(pred['predictions'][policy][k]-actual[k])
        self.base += abs(pred['predictions']['persistence'][k]-actual[k])
        route = pred['routes'][policy][k]['effective']
        self.routes[route] += 1
        self.learned += route != 'persistence'
        band = pred['intervals'][policy][k]
        if band is not None:
            self.band_n += 1
            self.hits += band['lower'] <= actual[k] <= band['upper']
            self.width += band['upper']-band['lower']

    def result(self):
        return {'qualified': self.n, 'learned': self.learned,
                'mae': self.error/self.n, 'persistence_mae': self.base/self.n,
                'skill': adaptive.skill(self.base, self.error),
                'interval_n': self.band_n,
                'coverage_pct': 100*self.hits/self.band_n if self.band_n else None,
                'mean_width': self.width/self.band_n if self.band_n else None,
                'effective_models': dict(self.routes)}


def _revision(row):
    payload = forecast.unpack(row['payload'])
    baseline = payload['baseline']
    mid = sum(baseline['temperature_c'])/2
    return {'id': row['id'], 'cutoff_ms': row['cutoff_ms'],
            'trained_ms': row['trained_ms'], 'baseline': baseline,
            'objective_revision':payload.get('objective_revision'),
            'room_pairing':payload.get('room_pairing',pairing.LEGACY),
            'ah_reference_temperature_c': mid,
            'ah_reference': [psychrometrics(mid, rh)['absolute_humidity_g_m3']
                             for rh in baseline['relative_humidity_pct']]}


def read_report(root, source, hours, *, clock=forecast.utc_ms):
    if hours not in PERIODS:
        raise ValueError('Unsupported forecast analysis period')
    now = clock()
    report = _empty(hours, now)
    source, ledger = forecast.verify_paths(source, forecast.default_ledger(root))
    if not ledger.exists():
        return report
    with closing(forecast.open_ledger(ledger, forecast.path_identity(source), readonly=True)) as db:
        # A short, consistent snapshot of the separate ledger. No writer
        # transaction or model execution. Release the read lock before aggregation.
        db.execute('PRAGMA busy_timeout=750')
        deadline = time.monotonic()+2
        db.set_progress_handler(lambda: int(time.monotonic()>deadline), 1000)
        db.execute('BEGIN')
        rows = db.execute("""SELECT f.*,i.room,i.issued_ms,i.revision_id,o.status,o.detail,o.scored_ms
            FROM issue i JOIN forecast f ON i.id=f.issue_id
            LEFT JOIN outcome o ON o.issue_id=f.issue_id AND o.horizon=f.horizon AND o.scored_ms<=?
            WHERE i.issued_ms>=? AND i.issued_ms<=?
            ORDER BY i.issued_ms DESC,i.id DESC,f.horizon
            LIMIT ?""", (now,report['start_ms'],now,MAX_RECORDS+1)).fetchall()
        if len(rows)>MAX_RECORDS:
            raise ValueError('Forecast report exceeds bounded hourly ledger size')
        latest = {}
        revisions = {}
        for row in rows:
            room = row['room']
            if room in latest:
                continue
            issue = db.execute('SELECT * FROM issue WHERE id=?',(row['issue_id'],)).fetchone()
            evidence = forecast.unpack(issue['evidence'])
            rev_id = issue['revision_id']
            if rev_id not in revisions:
                revisions[rev_id] = _revision(db.execute('SELECT * FROM revision WHERE id=?',(rev_id,)).fetchone())
            latest[room] = {'issue_id': issue['id'], 'issued_ms': issue['issued_ms'],
                            'asof_ms': issue['asof_ms'], 'initial_ms': evidence['start_ms'],
                            'initial': evidence['initial'], 'condition': evidence['conditions']['primary'],
                            'revision': revisions[rev_id], 'room_pairing':evidence.get('room_pairing',pairing.LEGACY), 'forecasts': []}
        db.rollback()
    report['latest'] = latest
    report['status'] = 'observed' if rows else 'pending'
    reasons = Counter()
    groups = defaultdict(_Stats)
    daily = defaultdict(_Stats)
    for row in rows:
        room, h = row['room'], row['horizon']
        status = row['status'] or 'pending'
        report['counts'][status] += 1
        pred = json.loads(row['prediction'])
        method=pred.get('room_pairing',pairing.LEGACY)
        if report['active_pairing'] is None:
            report['active_pairing']=method
        cohort=report['cohorts'].setdefault(method,{'counts':{k:0 for k in report['counts']},
                                                  'metrics':[],'daily':[],'reasons':{}})
        cohort['counts'][status]+=1
        detail = json.loads(row['detail']) if row['detail'] else {}
        if row['issue_id'] == latest[room]['issue_id']:
            latest[room]['forecasts'].append({
                'horizon_minutes': h, 'due_ms': row['due_ms'], 'close_ms': row['close_ms'],
                'status': status, 'scored_ms': row['scored_ms'],
                'actual': detail.get('actual'), 'actual_ms': detail.get('end_ms'),
                'reason': detail.get('reason'), **pred})
        if status in ('unavailable','expired'):
            reasons[detail['reason']] += 1
            cr=cohort['reasons']
            cr[detail['reason']]=cr.get(detail['reason'],0)+1
        if status != 'qualified':
            continue
        day = datetime.fromtimestamp(row['issued_ms']/1000, timezone.utc).astimezone(ZONE).date().isoformat()
        for k, metric in enumerate(FIELDS):
            for policy in adaptive.POLICIES:
                key = (method,room,h,metric,policy)
                groups[key].add(pred,detail['actual'],policy,k)
                daily[(*key,day)].add(pred,detail['actual'],policy,k)
    for key, stats in sorted(groups.items()):
        method,room,h,metric,policy = key
        report['cohorts'][method]['metrics'].append(dict(room=room,horizon_minutes=h,metric=metric,policy=policy,**stats.result()))
    for key, stats in sorted(daily.items()):
        method,room,h,metric,policy,day = key
        result = stats.result()
        report['cohorts'][method]['daily'].append(dict(room=room,horizon_minutes=h,metric=metric,policy=policy,date=day,
                                    qualified=result['qualified'],mae=result['mae'],
                                    persistence_mae=result['persistence_mae'],skill=result['skill']))
    report['reasons'] = dict(reasons)
    active=report['active_pairing']
    if active:
        report['metrics']=report['cohorts'][active]['metrics']
        report['daily']=report['cohorts'][active]['daily']
    return report


class ForecastAnalysisReader:
    """Three bounded in-memory cache slots, shared by concurrent requests."""
    def __init__(self, root, source, ttl=45):
        self.root, self.source, self.ttl = root, source, ttl
        self._cache = {}
        self._lock = threading.Lock()

    def get(self, hours):
        if hours not in PERIODS:
            raise ValueError('Unsupported forecast analysis period')
        with self._lock:
            entry = self._cache.get(hours)
            if entry and time.monotonic()-entry[0] < self.ttl:
                return entry[1]
            report = read_report(self.root,self.source,hours)
            self._cache[hours] = time.monotonic(), report
            return report
