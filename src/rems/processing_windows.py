"""Pure, versioned temporal preparation; no database or collector side effects."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from collections import Counter, defaultdict
from .metric_registry import resolve

VERSION = 2

@dataclass(frozen=True)
class Observation:
    observed_ms: int
    received_ms: int
    value: float
    quality: str = 'ok'

@dataclass(frozen=True)
class Window:
    start_ms: int
    end_ms: int
    def __post_init__(self):
        if type(self.start_ms) is not int or type(self.end_ms) is not int or self.end_ms <= self.start_ms:
            raise ValueError('invalid half-open window')

@dataclass(frozen=True)
class Interval:
    start_ms: int
    end_ms: int
    left: Observation
    right: Observation

@dataclass(frozen=True)
class Prepared:
    window: Window
    points: tuple[Observation, ...]
    intervals: tuple[Interval, ...]
    quality_counts: tuple[tuple[str,int], ...]
    covered_ms: int
    gap_edges: tuple = ()
    @property
    def coverage(self):
        return self.covered_ms / (self.window.end_ms-self.window.start_ms)


def calendar_day(day, zone='Pacific/Saipan'):
    tz = ZoneInfo(zone)
    def midnight(d):
        return int(datetime.combine(d, datetime.min.time(), tzinfo=tz).timestamp()*1000)
    return Window(midnight(day), midnight(day+timedelta(days=1)))


def prepare(name, unit, observations, window, *, max_gap_ms, valid_from_ms=None, valid_to_ms=None):
    """One stream only. Supply boundary neighbors; no extrapolation or gap bridging.

    Quality counts concern in-window raw rows except gap count (intersecting pairs).
    Conflicts and invalid-only timestamps are barriers. Identical valid duplicates
    retain earliest reception. Coverage is supported adjacency, not proof of state.
    """
    metric = resolve(name, unit)
    if type(max_gap_ms) is not int or max_gap_ms <= 0:
        raise ValueError('positive explicit max_gap_ms required')
    if valid_from_ms is not None and valid_to_ms is not None and valid_to_ms <= valid_from_ms:
        raise ValueError('invalid stream validity')
    groups = defaultdict(list)
    counts = Counter()
    for row in observations:
        if type(row.observed_ms) is not int or type(row.received_ms) is not int:
            raise ValueError('integer UTC milliseconds required')
        t = row.observed_ms
        inside = window.start_ms <= t < window.end_ms
        if (valid_from_ms is not None and t < valid_from_ms) or (valid_to_ms is not None and t >= valid_to_ms):
            if inside: counts['outside_validity'] += 1
            continue
        groups[t].append(row)
    timeline = []
    points = []
    for t, rows in sorted(groups.items()):
        inside = window.start_ms <= t < window.end_ms
        good = [r for r in rows if r.quality == 'ok' and metric.accepts(r.value)]
        if inside: counts['invalid'] += len(rows)-len(good)
        # Conservative: any invalid row at a timestamp prevents use of that timestamp.
        chosen = None
        if len({r.value for r in good}) > 1:
            if inside: counts['conflict'] += len(good)
        elif good and len(good)==len(rows):
            chosen = min(good, key=lambda r:r.received_ms)
            if inside:
                counts['duplicate'] += len(good)-1
                counts['accepted'] += 1
                points.append(chosen)
        elif inside:
            counts['blocked_valid'] += len(good)
        timeline.append((t,chosen))
    intervals = []
    gap_edges = []
    for (a,left),(b,right) in zip(timeline,timeline[1:]):
        start,end = max(a,window.start_ms),min(b,window.end_ms)
        if start>=end: continue
        if b-a>max_gap_ms:
            counts['excessive_gap'] += 1
            if a < window.start_ms or b > window.end_ms: gap_edges.append((a,b))
        elif left is not None and right is not None:
            intervals.append(Interval(start,end,left,right))
    return Prepared(window,tuple(points),tuple(intervals),tuple(sorted(counts.items())),sum(i.end_ms-i.start_ms for i in intervals),tuple(gap_edges))
