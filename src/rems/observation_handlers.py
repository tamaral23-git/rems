"""Registered read-only observation handlers, independent of command authority."""
from types import MappingProxyType
from dataclasses import dataclass
from .observation_contract import observation_batch

@dataclass(frozen=True)
class Handler:
    kind: str
    mode: str
    read: object

class ObservationHandlers:
    def __init__(self, handlers):
        entries = {}
        for handler in handlers:
            key = (handler.kind, handler.mode)
            if not handler.kind or handler.mode not in ('poll', 'cloud', 'passive') or not callable(handler.read):
                raise ValueError('Invalid observation handler')
            if key in entries:
                raise ValueError('Duplicate observation handler')
            entries[key] = handler
        self.entries = MappingProxyType(entries)

    def invoke(self, kind, mode, *args):
        handler = self.entries.get((kind, mode))
        if handler is None:
            raise ValueError(f'Unsupported observation handler: {kind}/{mode}')
        return handler.read(*args)


def project(device, metrics, now, source):
    return [o.storage_row() for o in observation_batch(device, metrics, now, now, source)]
