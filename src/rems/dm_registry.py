"""Read-only adapter descriptors; never confer command authorization."""
from dataclasses import dataclass
from types import MappingProxyType

@dataclass(frozen=True)
class AdapterDescriptor:
    kind: str
    manufacturer: str
    interface: str
    identity_namespace: str | None
    measurements: tuple[str, ...]
    inspection: str
    candidate_operations: tuple[str, ...] = ()
    implemented_operations: tuple[str, ...] = ()

class AdapterRegistry:
    def __init__(self, descriptors):
        entries = {}
        for item in descriptors:
            if item.kind in entries:
                raise ValueError('Duplicate adapter kind')
            entries[item.kind] = item
        self.entries = MappingProxyType(entries)

    def get(self, kind):
        return self.entries.get(kind)

    def describe(self, kind, observed=(), *, passive=False):
        item = self.get(kind)
        return {'manufacturer': item.manufacturer if item else None,
                'interface': ('MQTT' if passive and kind == 'shelly_ht_gen3' else item.interface) if item else 'unknown',
                'identity_namespace': item.identity_namespace if item else None,
                'inspection': item.inspection if item else 'unsupported',
                'configured_capabilities': list(item.measurements) if item else [],
                'observed_capabilities': sorted(set(observed)),
                'candidate_operations': list(item.candidate_operations) if item else [],
                'implemented_operations': list(item.implemented_operations) if item else [],
                'authorization': 'separate operation-specific policy; registry grants none'}

DEFAULT_REGISTRY = AdapterRegistry((
    AdapterDescriptor('shelly_plug_gen4', 'Shelly', 'HTTP RPC', 'shelly:hardware-id',
        ('power_w','energy_wh_counter','switch_output'), 'active read-only',
        ('switch','configuration_write'), ('reboot','restricted_router_power_cycle')),
    AdapterDescriptor('shelly_ht_gen3', 'Shelly', 'HTTP RPC', 'shelly:hardware-id',
        ('temperature_c','relative_humidity_pct'), 'passive MQTT evidence'),
    AdapterDescriptor('frigidaire_cloud', 'Frigidaire', 'vendor cloud', None,
        ('internal_temperature_c','internal_humidity_pct','target_humidity_pct','waterTankFull'),
        'cloud properties only', ('power','mode','fan_speed','target_humidity')),
))
