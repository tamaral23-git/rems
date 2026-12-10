"""Read-only inventory evidence adapters. Logical IDs are not hardware proof."""
from typing import Protocol
from .dm_observations import IDENTITY, mdns_hosts, mqtt_hint

class InspectionAdapter(Protocol):
    def inspect(self, host: str) -> dict: ...

class MDNSDiscovery:
    def discover(self):
        return mdns_hosts()

class MQTTDiscovery:
    def announcement(self, topic, payload):
        return mqtt_hint(topic, payload)

    def measurement(self, topic, payload, devices):
        from .adapters.mqtt import parse_measurements
        parsed = parse_measurements(topic, payload, devices)
        return parsed[0]['id'] if parsed else None

class ConfiguredInventory:
    def __init__(self, config):
        self.devices = {}
        devices = list(config['devices'])
        if config.get('frigidaire', {}).get('enabled'):
            devices.append(config['frigidaire'])
        for device in devices:
            key = device.get('id')
            if not isinstance(key, str) or not key.strip() or key in self.devices:
                raise ValueError('Invalid or duplicate configured device ID')
            self.devices[key] = device

    def hardware_hint(self, device):
        value = device.get('hardware_identity') or device.get('id', '')
        # Only explicit hardware IDs or recognizable H&T factory IDs, not aliases.
        if isinstance(value, str) and IDENTITY.fullmatch(value) and (device.get('hardware_identity') or (device.get('type') == 'shelly_ht_gen3' and value.lower().startswith('shellyhtg3-') and len(value)==23)):
            return value.lower()
        return None

    def evidence(self, device, row, inspection, mqtt_seen, attempt):
        kind = row['type']
        return {'source': 'configured inventory', 'measurement_reporting': row['state'],
                'collection_protocol': 'MQTT' if kind=='shelly_ht_gen3' and device.get('mqtt_topic') else 'vendor cloud' if kind=='frigidaire_cloud' else 'HTTP RPC',
                'mqtt_last_observed': mqtt_seen, 'configured_hardware_hint': self.hardware_hint(device),
                'http_reachability': 'not applicable to passive MQTT' if kind=='shelly_ht_gen3' else 'not applicable to cloud adapter' if kind=='frigidaire_cloud' else attempt['reachability'] if attempt else 'unknown',
                'last_inspection_attempt': attempt['observed_at'] if attempt else None,
                'configuration_inspection': ('not applicable to passive MQTT' if kind=='shelly_ht_gen3' else 'unavailable at last attempt; previous snapshot retained' if attempt and attempt.get('reachability')=='unavailable at last attempt' else 'available at last inspection' if inspection and inspection.get('configuration_available') and not inspection.get('errors') else 'partial or unavailable at last inspection' if inspection else 'not exposed by current cloud adapter' if kind=='frigidaire_cloud' else 'not yet inspected'),
                'inspection_error': attempt.get('error') if attempt else None}
