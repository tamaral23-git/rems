"""Merge complete adjacent partitions of one stream and one input revision."""
from collections import Counter
from math import fsum, sqrt
from .metric_registry import resolve, Kind
from .metric_aggregation import VERSION, REGISTRY_VERSION, WINDOW_VERSION

SIZES={'5m':300000,'1h':3600000,'1d':86400000}
KEYS=('metric','unit','version','registry_version','window_version','max_gap_ms','valid_from_ms','valid_to_ms')

def rollup(children, resolution):
    rows=list(children)
    if resolution not in ('1h','1d'): raise ValueError('invalid parent resolution')
    step=SIZES['5m' if resolution=='1h' else '1h']; size=SIZES[resolution]
    if len(rows)!=size//step: raise ValueError('incomplete partition')
    first=rows[0]; start=first['start_ms']; end=start+size
    if (start+(36000000 if resolution=='1d' else 0))%size: raise ValueError('unaligned parent')
    identity={k:first[k] for k in KEYS}
    if tuple(identity[k] for k in ('version','registry_version','window_version'))!=(VERSION,REGISTRY_VERSION,WINDOW_VERSION): raise ValueError('unsupported summary version')
    metric=resolve(first['metric'],first['unit']); quality=Counter(); edges=Counter(); stats=[]
    for i,r in enumerate(rows):
        if any(r[k]!=v for k,v in identity.items()) or (r['start_ms'],r['end_ms'])!=(start+i*step,start+(i+1)*step): raise ValueError('incompatible partition')
        if not 0<=r['covered_ms']<=r['adjacency_ms']<=step: raise ValueError('invalid coverage')
        s=r['statistics']; stats.append(s); quality.update(r['quality_counts']); edges.update(map(tuple,s['gap_edges']))
    # Every spanning gap is counted once per intersected child. Remove repeats.
    if edges: quality['excessive_gap']-=sum(n-1 for n in edges.values())
    covered=sum(r['covered_ms'] for r in rows); adjacency=sum(r['adjacency_ms'] for r in rows)
    n=sum(s['count'] for s in stats); out={'count':n,'gap_edges':[list(e) for e in sorted(edges) if e[0]<start or e[1]>end]}
    def total(k): return fsum(s[k] for s in stats if s[k] is not None)
    def extreme(k,fn): return fn((s[k] for s in stats if s[k] is not None),default=None)
    if metric.kind in (Kind.CONTINUOUS,Kind.POWER):
        mean=fsum(s['mean']*s['count'] for s in stats if s['count'])/n if n else None
        m2=fsum(s['sample_m2']+s['count']*(s['mean']-mean)**2 for s in stats if s['count']) if n else None
        area=total('time_integral_value_ms') if covered else None; change=total('supported_change') if covered else None
        out.update(mean=mean,sample_m2=m2,variance=m2/n if n else None,standard_deviation=sqrt(m2/n) if n else None,minimum=extreme('minimum',min),maximum=extreme('maximum',max),time_integral_value_ms=area,supported_change=change,time_weighted_mean=area/covered if covered else None,trend_per_hour=change*3600000/covered if covered else None,supported_minimum=extreme('supported_minimum',min),supported_maximum=extreme('supported_maximum',max))
        if metric.kind==Kind.POWER: out.update(integrated_wh=area/3600000 if covered else None,peak=extreme('peak',max))
    elif metric.kind==Kind.COUNTER:
        out.update(increment_wh=total('increment_wh') if covered else None,**{k:sum(s[k] for s in stats) for k in ('reset_candidates','reversals','excluded_counter_ms')})
    else:
        durations=Counter()
        for s in stats: durations.update(s['duration_by_value_ms'])
        out.update(duration_by_value_ms=dict(durations),transitions=sum(s['transitions'] for s in stats))
        if metric.kind==Kind.STATE: out.update(on_ms=durations['1.0'],off_ms=durations['0.0'],duty_cycle=durations['1.0']/covered if covered else None)
    return dict(identity,start_ms=start,end_ms=end,quality_counts=dict(quality),adjacency_ms=adjacency,covered_ms=covered,coverage=covered/size,statistics=out)
