"""B.1: immutable observation envelope; existing storage projection unchanged."""
from dataclasses import dataclass
from datetime import datetime
from .metric_registry import resolve

@dataclass(frozen=True)
class Observation:
    device_id: str
    room: str
    metric: str
    value: float
    unit: str
    observed_at: str
    received_at: str
    source: str
    quality: str = 'ok'

    def validate(self):
        for field in (self.device_id, self.room, self.source, self.quality):
            if not isinstance(field, str) or not field.strip():
                raise ValueError('missing observation metadata')
        for stamp in (self.observed_at, self.received_at):
            if datetime.fromisoformat(stamp).utcoffset() is None:
                raise ValueError('timestamp requires offset')
        if not resolve(self.metric, self.unit).accepts(self.value):
            raise ValueError('invalid metric value')
        return self

    def storage_row(self):
        return (self.device_id, self.room, self.metric, self.value, self.unit,
                self.observed_at, self.received_at, self.source, self.quality)


def observation_batch(device, metrics, observed_at, received_at, source):
    """Compatibility projection; strict validation is opt-in during B.1 shadow testing."""
    return tuple(Observation(device['id'], device['room'], metric, value, unit,
                             observed_at, received_at, source) for metric, value, unit in metrics)


def storage_batch(device, metrics, observed_at, received_at, source):
    """Project through the contract without changing legacy ingestion policy.

    Strict scientific validation remains available via Observation.validate;
    existing adapters and downstream quality handling retain their authority.
    """
    return [item.storage_row() for item in observation_batch(
        device, metrics, observed_at, received_at, source)]
