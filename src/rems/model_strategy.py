"""E5.2c: bounded, conditional candidate comparisons and ranking. No actuator imports."""
from collections import defaultdict
import math
from statistics import median
from . import model_response as r, model_forecast as f, model_multivariable as m, model_conditions as c
from . import environmental_objectives as objectives
from . import model_strategy_ranking as ranking

VERSION='operating-strategy-v3'
AUTHORITY='observation_only'
MINUTES=(15,30,45,55)  # one cycle per hour; both phases >= five minutes
DEVICE_IDS={'living_room':'shelly-vornado-lv','bedroom':'shelly-vornado-br'}
LIMITATIONS=[
    'The reference repeats the measured previous hour as an assumption, not a forecast of the active schedule.',
    'Fan candidates describe nominal complete one-hour cycles at recently measured running power, conditional on actually realizing the stated running duty, not transition-aware device commands.',
    'Relay-on low-power intervals remain ambiguous: they are excluded from running and relay-off power means, not treated as running or off. A measured running-power profile does not establish relay-to-running reliability.',
    'Frigidaire power and compressor duty are conditional exposures, not controllable setpoints or a predicted reaction to fan changes.',
    'Historical Frigidaire scenarios are sensitivity studies only; no compressor switching, humidity setting or fan speed change is authorized.',
    'Both room predictions require independent historical incremental evidence and local analog support; empirical marginal intervals are not joint guarantees.',
    'Starting room observations may precede the issue clock by up to five minutes; the endpoint is a nominal one-hour conditional estimate from that fresh state.',
    'Energy and cost are conditional nominal one-hour values for the three meters only; no savings claim or recovery duration estimate.',
    'Interval-separated Pareto tiers compare energy and four individual room departures only within one assumed Frigidaire exposure; no scalar preference, joint coverage, or cross-scenario ranking.',
    'Historical compressor sensitivities do not establish which compressor exposure would result from a fan change. Front membership is not a recommendation and excluded candidates remain unknown.',
    'No action, recommendation, or autonomous control is authorized. Current schedules and overrides remain unchanged.'
]


def configured_fans(spec,config):
    opts=config.get('authoritative_schedule',{})
    devices={d['id']:d.get('type') for d in config.get('devices',[])}
    return (opts.get('enabled') is True and opts.get('device_id')==DEVICE_IDS['living_room']
            and all(spec['fans'][role]['device_id']==dev and devices.get(dev)=='shelly_plug_gen4'
                    for role,dev in DEVICE_IDS.items()))


def current_context(indoor,weather,meters,issue):
    """One common as-of clock for both rooms and all three meters."""
    prior={role:meters[role].summarize_interval(issue-m.HOUR,issue,issue,
            power_components=role!='frigidaire') for role in r.ROLES}
    if any(x is None for x in prior.values()):
        return None,'incomplete_recent_meter_exposure'
    contexts={}
    for role,series in indoor.items():
        p=series.latest(issue,m.ISSUE_MAX_AGE)
        if p is None:
            return None,'stale_or_missing_room_pair'
        w=m.weather_feature(weather,issue,p)
        trend=m.trend_feature(series,issue,p)
        if not w or not trend:
            return None,'incomplete_weather_or_trend'
        contexts[role]={'issue_ms':issue,'start_ms':p['at'],'initial':p['values'],
            'initial_pair':p,'context':p['values']+w['values']+trend['values']+r._flat(prior),
            'context_receipts':{'weather':w,'trend':trend},'duration_hours':1.}
    return {'rooms':contexts,'prior':prior},None


def fan_profile(prior):
    e=prior['evidence']
    # Only measured active time supplies running watts. Ambiguous relay-on
    # low-power time cannot invalidate those independent measurements, but
    # neither may it be relabeled as active/off. Candidate duty represents
    # hypothetical *realized* operation, not a guaranteed relay command.
    if e['active_minutes']<5:
        return None
    on=e['active_mean_w']
    off=e['relay_off_mean_w']
    if on is None or not math.isfinite(on) or on<2:
        return None
    return {'on_w':on,'off_w':off if off is not None else 0.,
            'off_w_assumed':off is None,'active_minutes':e['active_minutes'],
            'off_minutes':e['relay_off_minutes'],'ambiguous_minutes':e['ambiguous_minutes'],
            'relay_duty_guaranteed':False}


def frig_scenarios(reference,evidence,issue):
    """Use one actual historical power/duty pair per alternative regime.
    Choose by exposure only (no environmental outcomes), training partition
    only, and use LV rows once to avoid double counting overlapping meters.
    """
    regime=r.operation_bin(reference).split('/')[-1]
    scenarios=[{'id':'recent','kind':'recent_assumption','exposure':reference[4:6],
                'regime':regime,'source_clock_ms':None}]
    groups=defaultdict(list)
    for row in evidence['living_room']['training']:
        if row['end_ms']<issue and row['target_label_cutoff_ms']<issue:
            groups[row['operation_bin'].split('/')[-1]].append(row)
    for key in ('low','mixed','high'):
        rows=groups[key]
        if key==regime or len(rows)<r.MIN_ANALOGS or len({x['clock_start_ms']//(24*m.HOUR) for x in rows})<r.MIN_DAYS:
            continue
        centers=[median(x['exposure'][k] for x in rows) for k in (4,5)]
        chosen=min(rows,key=lambda x:(sum(((x['exposure'][k]-v)/s)**2 for k,v,s in zip((4,5),centers,r.EXPOSURE_SCALE[4:])), -x['clock_start_ms']))
        scenarios.append({'id':'historical-'+key,'kind':'historical_sensitivity','regime':key,
                          'exposure':chosen['exposure'][4:6],'source_clock_ms':chosen['clock_start_ms']})
    return scenarios


def room_result(train,context,exposure,summary,baseline):
    query={**context,'exposure':exposure,'operation_bin':r.operation_bin(exposure)}
    result=r.estimate(train,query,equipment=True) if r.estimate(train,query,equipment=False) is not None else None
    support=None if result is None else {k:v for k,v in result.items() if k not in ('prediction','rates')}
    why=None
    if result is None:why='local_exposure_or_context_unsupported'
    elif summary['status']!='incremental_evidence':why='model_skill_gate_not_met'
    radii=[summary['metrics'][k]['interval_radius'] for k in m.FIELDS]
    if why is None and any(x is None or not math.isfinite(x) or x<0 for x in radii):
        why='uncertainty_unavailable'
    prediction=None if why else result['prediction']
    return {'state':'conditional_estimate' if why is None else 'withheld','reason':why,'support':support,
            'initial_distance':c.distances({'values':context['initial']},baseline),
            'prediction':prediction,'distance':c.distances({'values':prediction},baseline) if prediction else None,
            'marginal_intervals':[[v-s,v+s] for v,s in zip(prediction,radii)] if prediction else None}


def compare(report,evidence,live,issue,*,schedule_supported,stop=None):
    reference=r._flat(live['prior'])
    profiles={role:fan_profile(live['prior'][role]) for role in m.ROOMS}
    feasible=schedule_supported and all(x is not None for x in profiles.values())
    candidate_reason=None if feasible else ('fan_schedule_mapping_unavailable' if not schedule_supported else 'recent_fan_running_power_unavailable')
    scenarios=frig_scenarios(reference,evidence,issue)
    rate=report['rate_usd_per_kwh']
    def evaluate(name,exp,scenario,minutes=None):
        f.check_stop(stop)
        energy=sum(exp[::2])/1000 # one nominal hour, not observed interval energy
        room={role:room_result(evidence[role]['training'],live['rooms'][role],exp,report['rooms'][role],report['baseline']) for role in m.ROOMS}
        return {'id':name,'scenario_id':scenario,'fan_minutes':minutes,'exposure':exp,
                'conditional_kwh':energy,'conditional_cost_usd':energy*rate if rate is not None else None,
                'rooms':room,'both_room_estimates':all(x['state']=='conditional_estimate' for x in room.values())}
    ref=evaluate('recent-reference',reference,'recent')
    candidates=[]
    if feasible:
        for s in scenarios:
            for lv in MINUTES:
                for br in MINUTES:
                    mins=dict(zip(m.ROOMS,(lv,br)))
                    exp=[]
                    for role in m.ROOMS:
                        p=profiles[role]; q=mins[role]/60
                        exp.extend([q*p['on_w']+(1-q)*p['off_w'],q*100])
                    exp+=s['exposure']
                    candidates.append(evaluate(f"{s['id']}-{lv}-{br}",exp,s['id'],mins))
    comparison={'reference':ref,'fan_profiles':profiles,'scenarios':scenarios,'candidates':candidates,
            'candidate_generation_reason':candidate_reason,
            'counts':{'candidates':len(candidates),'recent_candidates':sum(x['scenario_id']=='recent' for x in candidates),
                      'local_support_both':sum(all(v['support'] is not None for v in x['rooms'].values()) for x in candidates),
                      'conditional_estimates_both':sum(x['both_room_estimates'] for x in candidates)},
            'recommendation':None}
    return {**comparison,'ranking':ranking.rank(comparison,report['baseline'])}


def build(source,config,report,evidence,issue,*,stop=None):
    config=objectives.snapshot_config(source,config)
    spec,reader,indoor,weather,meters,_=f.read_source(source,config,issue-3*m.HOUR,issue,f.LIVE_ROWS,stop=stop)
    if r.spec_id(spec)!=report['spec_id'] or report['trained_ms']>issue:
        raise ValueError('Strategy model/objective mismatch')
    live,reason=current_context(indoor,weather,meters,issue)
    result={'version':VERSION,'authority':AUTHORITY,'model_revision_id':report['id'],'spec_id':report['spec_id'],
            'objective_revision':report['objective_revision'],'baseline':report['baseline'],'rate_usd_per_kwh':report['rate_usd_per_kwh'],
            'issued_ms':issue,'target_ms':issue+m.HOUR,'horizon_minutes':60,'source_rows':reader.rows,
            'source_receipts':reader.receipts,'model_room_states':{role:x['status'] for role,x in report['rooms'].items()},
            'limitations':LIMITATIONS,'recommendation':None,'context':live,'reason':reason}
    if live is None:
        return {**result,'state':'awaiting_context','reference':None,'candidates':[],'scenarios':[],
                'counts':dict(candidates=0,recent_candidates=0,local_support_both=0,conditional_estimates_both=0),
                'ranking':ranking.rank({},report['baseline'])}
    return {**result,'state':'evaluated',**compare(report,evidence,live,issue,schedule_supported=configured_fans(spec,config),stop=stop)}
