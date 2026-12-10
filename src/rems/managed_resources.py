"""Read-only resource projection. No control authority or measurement migration."""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from types import MappingProxyType
from .resource_relationships import Relationship, RelationshipGraph, instant

@dataclass(frozen=True)
class Resource:
    id: str
    category: str
    label: str
    adapter_kind: str | None = None
    configured: bool = True
    responsibilities: tuple[str, ...] = ()

class ManagedResources:
    def __init__(self, config, inventory, registry):
        entries = {}
        spec = config.get('managed_resources', {})
        roles = spec.get('responsibilities', {})
        allowed = {'observe', 'maintain', 'coordinate', 'optimize'}
        def responsibilities(resource_id):
            values = roles.get(resource_id, [])
            if not isinstance(values, list) or any(not isinstance(v, str) or v not in allowed for v in values) or len(set(values)) != len(values):
                raise ValueError('Invalid resource responsibilities')
            return tuple(values)
        def add(resource):
            if not isinstance(resource.id, str) or not resource.id.strip() or resource.id in entries:
                raise ValueError('Invalid or duplicate resource ID')
            entries[resource.id] = resource
        for d in inventory.devices.values():
            add(Resource(d['id'], 'device', d.get('label', d['id']), d.get('type'), responsibilities=responsibilities(d['id'])))
        for d in spec.get('resources', []):
            category = d['category']
            if category not in ('appliance', 'service', 'data', 'zone'):
                raise ValueError('Unsupported supplemental resource category')
            add(Resource(d['id'], category, d.get('label', d['id']), responsibilities=responsibilities(d['id'])))
        if set(roles) - set(entries):
            raise ValueError('Responsibilities reference unknown resource')
        self.resources = MappingProxyType(entries)
        self.graph = RelationshipGraph(entries, registry, spec.get('relationships', []))
        self.relationships = self.graph.relationships
        self.registry = registry

    def snapshot(self, inventory_evidence=None, *, at=None):
        at = datetime.now(timezone.utc) if at is None else instant(at)
        evidence = inventory_evidence or {}
        rows = {row['device_id']: row for row in evidence.get('devices', [])}
        resources = []
        for r in self.resources.values():
            row = rows.get(r.id, {})
            inspection = row.get('inspection') or {}
            operational = row.get('operational_status') or {}
            identity = None
            conflict = bool(row.get('identity_conflict') or operational.get('identity_conflict') or 'conflict' in row.get('enrollment_status', ''))
            if r.adapter_kind == 'shelly_plug_gen4':
                identity = inspection.get('identity')
            elif r.adapter_kind == 'shelly_ht_gen3':
                identity = operational.get('identity')
            status = 'conflict' if conflict else 'retained_evidence' if identity else 'unverified' if r.category == 'device' else 'not_applicable'
            resources.append({**asdict(r), 'responsibilities': list(r.responsibilities),
                'adapter_descriptor': row.get('adapter_descriptor') or self.registry.describe(r.adapter_kind),
                'identity': {'status': status, 'vendor_id': identity,
                    'source': row.get('identity_evidence'), 'fresh_verification': False},
                'availability': {'reporting_state': row.get('state', 'unknown'),
                    'last_sample_at': row.get('last_sample_at')},
                'control_class': row.get('control_class', 'not established'),
                'device_diagnostics': row.get('device_diagnostics'),
                'authorization': 'not evaluated; no authority granted'})
        return {'resources': resources, 'relationships': [r.serialize() for r in self.graph.active(at)],
                'relationship_history': [r.serialize() for r in self.relationships],
                'relationships_as_of': at.isoformat(),
                'dependency_graph': {r.id: {'upstream': self.graph.related(r.id, at=at),
                    'downstream': self.graph.related(r.id, downstream=True, at=at)} for r in self.resources.values()},
                'evidence_generated_at': evidence.get('generated_at'),
                'authority': 'descriptive only; grants no control authority'}
