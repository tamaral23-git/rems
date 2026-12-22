"""Versioned processing contracts; no collection or database side effects."""
from dataclasses import dataclass
from enum import Enum
from math import isfinite
from types import MappingProxyType

VERSION = 1

class Kind(str, Enum):
    CONTINUOUS = 'continuous'
    POWER = 'power'
    COUNTER = 'counter'
    STATE = 'state'
    SETPOINT = 'setpoint'
    CIRCULAR = 'circular'
    INTERVAL_TOTAL = 'interval_total'

@dataclass(frozen=True)
class Metric:
    name: str
    unit: str
    kind: Kind
    outputs: tuple[str, ...]
    minimum: float | None = None
    maximum: float | None = None
    maximum_exclusive: bool = False
    future: bool = False
    pairing: str | None = None

    def accepts(self, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            return False
        if self.minimum is not None and value < self.minimum:
            return False
        if self.maximum is not None and (value > self.maximum or (self.maximum_exclusive and value == self.maximum)):
            return False
        return self.kind != Kind.STATE or value in (0, 1)

STATS = ('count','minimum','maximum','mean','variance','trend')
DURATION = ('transitions','duration_by_value','covered_seconds')
METRICS = MappingProxyType({m.name:m for m in (
    Metric('temperature_c','C',Kind.CONTINUOUS,STATS,-273.15),
    Metric('relative_humidity_pct','%',Kind.CONTINUOUS,STATS,0,100,pairing='temperature_c'),
    Metric('internal_temperature_c','C',Kind.CONTINUOUS,STATS,-273.15),
    Metric('internal_humidity_pct','%',Kind.CONTINUOUS,STATS,0,100,pairing='internal_temperature_c'),
    Metric('power_w','W',Kind.POWER,('time_weighted_mean','peak','integrated_wh','covered_seconds')),
    Metric('energy_wh_counter','Wh',Kind.COUNTER,('increment_wh','resets','reversals','covered_seconds'),0),
    Metric('switch_output','bool',Kind.STATE,DURATION+('duty_cycle',),0,1),
    Metric('target_humidity_pct','%',Kind.SETPOINT,DURATION,0,100),
    Metric('dew_point_c','C',Kind.CONTINUOUS,STATS,-273.15),
    Metric('absolute_humidity_g_m3','g/m3',Kind.CONTINUOUS,STATS,0),
    Metric('altimeter_setting_hpa','hPa',Kind.CONTINUOUS,STATS,0),
    Metric('wind_gust_mps','m/s',Kind.CONTINUOUS,STATS,0),
    Metric('pressure_hpa','hPa',Kind.CONTINUOUS,STATS,0,future=True),
    Metric('wind_speed_mps','m/s',Kind.CONTINUOUS,STATS,0),
    Metric('wind_direction_deg','deg',Kind.CIRCULAR,('circular_mean','resultant_length','count'),0,360,True,True),
    Metric('precipitation_interval_mm','mm',Kind.INTERVAL_TOTAL,('accumulation_mm','intensity_mm_per_hour','covered_seconds'),0,future=True),
)})

def resolve(name, unit, *, allow_future=False):
    """Exact identity only; unknown units/metrics cannot silently aggregate."""
    metric = METRICS.get(name)
    if metric is None or metric.unit != unit or (metric.future and not allow_future):
        raise ValueError(f'unsupported metric contract: {name!r} / {unit!r}')
    return metric

def classify_stream(stream, *, expected_sources=None):
    """Descriptive lifecycle only; no inference of retirement from age.

    expected_sources is an explicit set of (device_id, metric, source) identities.
    A closed validity interval is not necessarily retired until its end is reached;
    this function intentionally labels it bounded rather than deciding current time.
    """
    if stream.get('valid_to_ms') is not None:
        return 'bounded'
    if expected_sources is None:
        return 'unclassified'
    identity = tuple(stream[k] for k in ('device_id','metric','source'))
    return 'expected' if identity in expected_sources else 'not_expected'
