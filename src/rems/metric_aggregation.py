"""Deterministic single-stream aggregation; no I/O or persistence."""
from math import fsum, sqrt
from .metric_registry import resolve, Kind, VERSION as REGISTRY_VERSION
from .processing_windows import prepare, Window, VERSION as WINDOW_VERSION

VERSION = 2


def aggregate(name, unit, observations, window, *, max_gap_ms,
              valid_from_ms=None, valid_to_ms=None):
    observations = tuple(observations)
    metric = resolve(name, unit)
    p = prepare(name, unit, observations, window, max_gap_ms=max_gap_ms,
                valid_from_ms=valid_from_ms, valid_to_ms=valid_to_ms)
    values = [r.value for r in p.points]
    n = len(values)
    mean = fsum(values)/n if n else None
    m2 = fsum((v-mean)**2 for v in values) if n else None
    result = dict(count=n, minimum=min(values) if n else None,
                  maximum=max(values) if n else None, mean=mean,
                  variance=m2/n if n else None, standard_deviation=sqrt(m2/n) if n else None,
                  sample_m2=m2)
    supported = p.covered_ms
    if metric.kind in (Kind.CONTINUOUS, Kind.POWER):
        areas, changes, extrema = [], [], list(values)
        for i in p.intervals:
            a,b = i.left,i.right
            span = b.observed_ms-a.observed_ms
            def value(t):
                return a.value+(b.value-a.value)*(t-a.observed_ms)/span
            x,y = value(i.start_ms),value(i.end_ms)
            areas.append((x+y)/2*(i.end_ms-i.start_ms))
            changes.append(y-x)
            extrema.extend((x,y))
        area = fsum(areas) if supported else None
        result.update(time_integral_value_ms=area,
                      supported_change=fsum(changes) if supported else None,
                      time_weighted_mean=area/supported if supported else None,
                      trend_per_hour=fsum(changes)*3600000/supported if supported else None,
                      supported_minimum=min(extrema) if extrema else None,
                      supported_maximum=max(extrema) if extrema else None)
        if metric.kind == Kind.POWER:
            result.update(integrated_wh=area/3600000 if supported else None,
                          peak=max(extrema) if extrema else None)
    elif metric.kind == Kind.COUNTER:
        increments=[]; resets=0; reversals=0; excluded=0
        for i in p.intervals:
            delta=i.right.value-i.left.value
            if delta<0:
                excluded+=i.end_ms-i.start_ms
                # Zero endpoint is a reset candidate, not proof of reset.
                if window.start_ms <= i.right.observed_ms < window.end_ms:
                    if i.right.value==0: resets+=1
                    else: reversals+=1
                continue
            increments.append(delta*(i.end_ms-i.start_ms)/(i.right.observed_ms-i.left.observed_ms))
        before=prepare(name,unit,observations,Window(window.start_ms-1,window.start_ms),max_gap_ms=max_gap_ms,valid_from_ms=valid_from_ms,valid_to_ms=valid_to_ms)
        for i in before.intervals:
            if i.right.observed_ms==window.start_ms and i.right.value<i.left.value:
                if i.right.value==0: resets+=1
                else: reversals+=1
        supported-=excluded
        result=dict(count=n, increment_wh=fsum(increments) if supported else None,
                    reset_candidates=resets, reversals=reversals, excluded_counter_ms=excluded)
    elif metric.kind in (Kind.STATE, Kind.SETPOINT):
        durations={}; transitions=0
        for i in p.intervals:
            key=str(float(i.left.value))
            durations[key]=durations.get(key,0)+i.end_ms-i.start_ms
            if window.start_ms <= i.right.observed_ms < window.end_ms and i.left.value!=i.right.value:
                transitions+=1
        # A transition exactly at start has no positive interval inside this window.
        # Count it separately only if the preceding adjacency is supported.
        if any(r.observed_ms==window.start_ms for r in p.points):
            before=prepare(name,unit,observations,Window(window.start_ms-1,window.start_ms),max_gap_ms=max_gap_ms,valid_from_ms=valid_from_ms,valid_to_ms=valid_to_ms)
            transitions+=sum(i.right.observed_ms==window.start_ms and i.left.value!=i.right.value for i in before.intervals)
        result=dict(count=n, duration_by_value_ms=durations, transitions=transitions)
        if metric.kind==Kind.STATE:
            result.update(on_ms=durations.get('1.0',0),off_ms=durations.get('0.0',0),duty_cycle=durations.get('1.0',0)/supported if supported else None)
    result['gap_edges']=[list(e) for e in p.gap_edges]
    return dict(metric=name,unit=unit,version=VERSION,registry_version=REGISTRY_VERSION,
                window_version=WINDOW_VERSION,start_ms=window.start_ms,end_ms=window.end_ms,
                max_gap_ms=max_gap_ms,valid_from_ms=valid_from_ms,valid_to_ms=valid_to_ms,
                quality_counts=dict(p.quality_counts),adjacency_ms=p.covered_ms,
                covered_ms=supported,coverage=supported/(window.end_ms-window.start_ms),
                statistics=result)
