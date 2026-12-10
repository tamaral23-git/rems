"""Descriptive, time-aware relationships; no operational authority."""
from dataclasses import dataclass
from datetime import datetime, timezone


def instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Relationship timestamps require a timezone')
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Relationship:
    source: str
    target: str
    kind: str
    effective_from: datetime | None = None
    effective_until: datetime | None = None

    def active(self, at):
        return (self.effective_from is None or self.effective_from <= at) and (self.effective_until is None or at < self.effective_until)

    def serialize(self):
        result = dict(source=self.source, target=self.target, kind=self.kind)
        for key in ('effective_from', 'effective_until'):
            value = getattr(self, key)
            if value is not None:
                result[key] = value.isoformat()
        return result


class RelationshipGraph:
    def __init__(self, entries, registry, specs):
        self.resource_ids = frozenset(entries)
        relations = []
        for spec in specs:
            r = Relationship(spec['source'], spec['target'], spec['kind'],
                instant(spec['effective_from']) if spec.get('effective_from') is not None else None,
                instant(spec['effective_until']) if spec.get('effective_until') is not None else None)
            if r.source not in entries or r.target not in entries or r.source == r.target:
                raise ValueError('Invalid relationship endpoints')
            if r.kind not in ('supplies', 'depends_on', 'observes'):
                raise ValueError('Invalid relationship kind')
            if r.effective_from is not None and r.effective_until is not None and r.effective_from >= r.effective_until:
                raise ValueError('Invalid relationship period')
            source, target = entries[r.source], entries[r.target]
            descriptor = registry.get(source.adapter_kind)
            if r.kind == 'supplies' and (source.category != 'device' or target.category not in ('device', 'appliance') or not descriptor or 'switch_output' not in descriptor.measurements):
                raise ValueError('Invalid supply capability')
            if r.kind == 'observes' and (source.category != 'device' or not descriptor or not descriptor.measurements):
                raise ValueError('Invalid observation capability')
            relations.append(r)
        self.relationships = tuple(relations)
        # Every active graph is constant between consecutive boundaries.
        boundaries = sorted({v for r in relations for v in (r.effective_from, r.effective_until) if v is not None})
        self._validate([r for r in relations if r.effective_from is None])
        for at in boundaries:
            self._validate(self.active(at))

    def active(self, at=None):
        at = datetime.now(timezone.utc) if at is None else instant(at)
        return tuple(r for r in self.relationships if r.active(at))

    @staticmethod
    def _edges(relations):
        # Edges point from dependent to prerequisite, regardless of relation spelling.
        edges = {}
        for r in relations:
            if r.kind == 'observes':
                continue
            a, b = (r.target, r.source) if r.kind == 'supplies' else (r.source, r.target)
            edges.setdefault(a, set()).add(b)
        return edges

    @classmethod
    def _validate(cls, relations):
        keys = [(r.source, r.target, r.kind) for r in relations]
        if len(keys) != len(set(keys)):
            raise ValueError('Overlapping duplicate relationship')
        edges = cls._edges(relations)
        # Iterative topological elimination avoids recursion limits.
        pending = {a: set(b) for a, b in edges.items()}
        while pending:
            leaves = {b for values in pending.values() for b in values} - pending.keys()
            leaves |= {a for a, values in pending.items() if not values}
            if not leaves:
                raise ValueError('Circular resource dependency')
            pending = {a: values - leaves for a, values in pending.items() if a not in leaves}

    def related(self, resource_id, *, downstream=False, at=None):
        if resource_id not in self.resource_ids:
            raise ValueError('Unknown resource')
        edges = self._edges(self.active(at))
        if downstream:
            reverse = {}
            for a, values in edges.items():
                for b in values:
                    reverse.setdefault(b, set()).add(a)
            edges = reverse
        visited = {resource_id}
        todo = [resource_id]
        while todo:
            for item in edges.get(todo.pop(), ()):
                if item not in visited:
                    visited.add(item)
                    todo.append(item)
        return sorted(visited - {resource_id})
