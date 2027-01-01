"""E5.2c interval-separated Pareto comparison, not action selection.

All comparisons are conditional one-hour endpoints. No scalar comfort weights,
probability of recovery, cross-Frigidaire-scenario ranking or recommendation.
"""
import math
from .environmental_analytics import psychrometrics

VERSION='interval-pareto-v1'
ROOMS=('living_room','bedroom')
OBJECTIVES=('energy_kwh','lv_temperature_c','lv_moisture_g_m3',
            'br_temperature_c','br_moisture_g_m3')
EPS=1e-9  # numerical equality, not measurement precision


def finite(x):
    return type(x) in (int,float) and math.isfinite(x)


def valid_pair(x):
    return isinstance(x,(list,tuple)) and len(x)==2 and all(finite(v) for v in x) and x[0]<=x[1]


def gap(interval,band):
    """Exact minimum and maximum distance from an interval to a fixed band."""
    lo,hi=interval; a,b=band
    return [max(a-hi,lo-b,0.), max(a-lo,hi-b,0.)]


def envelope(room,baseline):
    """Bounds of T and temperature-adjusted AH departures over the rectangle.
    Saturation AH increases monotonically on the supported [-40,60] °C domain;
    extrema at T endpoints suffice. Same rounded psychrometrics as E4/E5.
    """
    if room.get('state')!='conditional_estimate':
        return None
    bounds=room.get('marginal_intervals')
    p=room.get('prediction')
    if not isinstance(bounds,(list,tuple)) or len(bounds)!=2 or not all(valid_pair(v) for v in bounds):
        return None
    if not isinstance(p,(list,tuple)) or len(p)!=2 or not all(finite(v) and a<=v<=b for v,(a,b) in zip(p,bounds)):
        return None
    (tl,th),(al,ah)=bounds
    if not -40<=tl<=th<=60 or al<0:
        return None
    rl,rh=baseline['relative_humidity_pct']
    amin=psychrometrics(tl,rl)['absolute_humidity_g_m3']
    amax=psychrometrics(th,rh)['absolute_humidity_g_m3']
    # All target AH bands across T union to [amin,amax]. The largest
    # departure uses the opposite corners, not the fixed midpoint AH target.
    upper_lower=psychrometrics(th,rl)['absolute_humidity_g_m3']
    lower_upper=psychrometrics(tl,rh)['absolute_humidity_g_m3']
    return [gap((tl,th),baseline['temperature_c']),
            [max(amin-ah,al-amax,0.),max(upper_lower-al,ah-lower_upper,0.)]]


def endpoint_progress(initial,bounds):
    if not finite(initial) or initial<0:return 'unknown'
    low,high=bounds
    if high<=EPS:return 'in_band_envelope'
    if high<initial-EPS:return 'closer_envelope'
    if low>initial+EPS:return 'farther_envelope'
    return 'uncertain'


def assessment(candidate,baseline):
    """Do not fit or promote withheld predictions or malformed evidence."""
    if not candidate.get('both_room_estimates'):
        return None,'both_room_estimates_required'
    energy=candidate.get('conditional_kwh')
    if not finite(energy) or energy<0:return None,'energy_unavailable'
    values=[[energy,energy]]
    rooms={}
    for role in ROOMS:
        room=candidate['rooms'].get(role,{})
        v=envelope(room,baseline)
        if v is None:return None,'invalid_or_unavailable_envelope'
        initial=room.get('initial_distance')
        initial=initial if isinstance(initial,(list,tuple)) and len(initial)==2 else [None,None]
        rooms[role]={'temperature_departure':v[0],'moisture_departure':v[1],
                     'temperature_progress':endpoint_progress(initial[0],v[0]),
                     'moisture_progress':endpoint_progress(initial[1],v[1])}
        values.extend(v)
    return {'objectives':values,'rooms':rooms},None


def dominates(a,b):
    """All A worst departures <= B best; at least one strictly smaller.
    Conditional energy is a point. No independence or joint coverage assumed.
    """
    return (all(x[1]<=y[0] for x,y in zip(a,b))
            and any(x[1]<y[0]-EPS for x,y in zip(a,b)))


def relation(a,b):
    if a is None or b is None:return 'not_comparable'
    if dominates(a,b):return 'dominates_reference'
    if dominates(b,a):return 'dominated_by_reference'
    return 'unresolved'


def group(rows,reference,baseline,recent):
    items=[]
    for c in rows:
        evidence,why=assessment(c,baseline)
        cost=c.get('conditional_cost_usd'); ref_cost=reference.get('conditional_cost_usd') if reference else None
        kwh=c.get('conditional_kwh'); ref_kwh=reference.get('conditional_kwh') if reference else None
        items.append({'candidate_id':c['id'],'tier':None,'reason':why,'assessment':evidence,
                      'reference_relation':'not_comparable',
                      'conditional_energy_delta_kwh':kwh-ref_kwh if recent and finite(kwh) and finite(ref_kwh) else None,
                      'conditional_cost_delta_usd':cost-ref_cost if recent and finite(cost) and finite(ref_cost) else None})
    ref,ref_reason=assessment(reference,baseline) if recent and reference else (None,'different_scenario')
    active={x['candidate_id']:x for x in items if x['assessment'] is not None}
    for x in active.values():
        x['reference_relation']=relation(x['assessment']['objectives'],ref['objectives'] if ref else None)
    # Interval dominance implies point-wise transitive dominance; retain every
    # unresolved alternative in the same Pareto front instead of selecting one.
    remaining=dict(active);fronts=[]
    while remaining:
        front=[key for key,x in remaining.items() if not any(
            dominates(y['assessment']['objectives'],x['assessment']['objectives'])
            for other,y in remaining.items() if key!=other)]
        if not front:raise ValueError('Invalid dominance relation')
        front.sort();fronts.append(front)
        for key in front:
            remaining.pop(key)['tier']=len(fronts)
    return {'state':'compared' if len(active)>=2 else 'limited' if active else 'withheld',
            'candidate_count':len(items),'eligible_count':len(active),
            'excluded_count':len(items)-len(active),'fronts':fronts,
            'reference_assessment':ref,'reference_reason':ref_reason,'items':items}


def rank(comparison,baseline):
    ref=comparison.get('reference')
    groups={s['id']:group([x for x in comparison.get('candidates',[]) if x['scenario_id']==s['id']],
                          ref,baseline,s['id']=='recent')
            for s in comparison.get('scenarios',[])}
    g=groups.get('recent')
    return {'version':VERSION,'state':g['state'] if g else 'pending',
            'objective_order':list(OBJECTIVES),'groups':groups,
            'recent_eligible_count':g['eligible_count'] if g else 0,
            'recent_front_count':len(g['fronts'][0]) if g and g['fronts'] else 0,
            'recent_tier_count':len(g['fronts']) if g else 0,
            'recommendation':None}
