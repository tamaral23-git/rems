"""Resolve registered physical identities before control; no command execution."""
from dataclasses import dataclass
from typing import Protocol
import ipaddress
from .adapters.shelly import verify_identity, ShellyError

class IdentityError(ValueError):
    pass

@dataclass(frozen=True)
class VerifiedTarget:
    logical_id: str
    namespace: str
    vendor_id: str
    endpoint: str

class IdentityAdapter(Protocol):
    namespace: str
    def verify(self, endpoint: str, vendor_id: str) -> None: ...

class ShellyIdentityAdapter:
    namespace = 'shelly:hardware-id'
    def verify(self, endpoint, vendor_id):
        verify_identity(endpoint, vendor_id)

class IdentityService:
    def __init__(self, manager, adapters=None):
        self.manager = manager
        self.adapters = {'shelly_plug_gen4': ShellyIdentityAdapter()} if adapters is None else dict(adapters)

    def verify(self, logical_id):
        """Fresh verification only; caller must separately authorize operation.

        No auto-binding, cached success, or fallback to configured address.
        """
        device = self.manager.configured.devices.get(logical_id)
        if not device:
            raise IdentityError('Unknown registered device')
        adapter = self.adapters.get(device.get('type'))
        if adapter is None:
            raise IdentityError('No validated active identity adapter')
        try:
            target = self.manager.collection_target(device)
            identity = target['expected_identity']
            endpoint = target['host']
            hint = self.manager.configured.hardware_hint(device)
            if not isinstance(identity, str) or not identity or (hint and hint != identity):
                raise IdentityError('Registered hardware identity conflict')
            address = ipaddress.IPv4Address(endpoint)
            if not any(address in ipaddress.IPv4Network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
                raise IdentityError('Endpoint outside private device networks')
            adapter.verify(endpoint, identity)
        except (ValueError, KeyError, TypeError, ShellyError) as exc:
            raise IdentityError('Physical identity verification blocked') from exc
        return VerifiedTarget(logical_id, adapter.namespace, identity, endpoint)
