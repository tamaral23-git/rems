"""B.2 reporting profiles: preserve existing cadence and freshness policy."""
from dataclasses import dataclass
from types import MappingProxyType

DEFAULT_THRESHOLDS = MappingProxyType({'shelly_plug_gen4': 180, 'shelly_ht_gen3': 1800, 'frigidaire_cloud': 240})

@dataclass(frozen=True)
class ReportingProfile:
    active: bool
    sources: tuple[str, ...]
    poll_seconds: int | None
    stale_seconds: int


def reporting_profile(device, config):
    kind = device['type']
    polling = bool(device.get('enabled'))
    passive = kind == 'shelly_ht_gen3' and bool(device.get('mqtt_topic'))
    sources = ((kind,) if polling else ()) + (('mqtt',) if passive else ())
    interval = (int(device.get('poll_seconds', 300)) if kind == 'frigidaire_cloud'
                else int(config.get('poll_seconds', 60))) if polling else None
    threshold = config.get('reporting_monitoring', {}).get('stale_seconds_by_type', {}).get(kind, DEFAULT_THRESHOLDS.get(kind, 900))
    return ReportingProfile(polling or passive, sources, interval, int(threshold))
