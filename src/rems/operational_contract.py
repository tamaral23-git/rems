"""C.1 value contracts only: no authority, dispatch, persistence or retries."""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Action(str, Enum):
    REBOOT = 'reboot_device'
    SET_RELAY = 'set_relay'
    TIMED_CYCLE = 'timed_power_cycle'


class Outcome(str, Enum):
    BLOCKED = 'blocked_before_dispatch'
    ACKNOWLEDGED = 'acknowledged_unverified'
    UNCERTAIN = 'dispatch_uncertain'
    VERIFIED = 'verified'
    UNVERIFIED = 'verification_inconclusive'
    FAILED = 'verification_failed'


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Nonempty text required')


def _time(value):
    _text(value)
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Offset-aware timestamp required')
    return stamp


@dataclass(frozen=True)
class ActionRequest:
    request_id: str
    target_id: str
    action: Action
    requested_at: str
    requester: str
    reason: str
    relay_on: bool | None = None
    restore_after_seconds: int | None = None

    def __post_init__(self):
        for value in (self.request_id, self.target_id, self.requester, self.reason):
            _text(value)
        _time(self.requested_at)
        if not isinstance(self.action, Action):
            raise ValueError('Unknown action')
        if self.action is Action.SET_RELAY:
            if type(self.relay_on) is not bool or self.restore_after_seconds is not None:
                raise ValueError('Explicit relay state required')
        elif self.action is Action.TIMED_CYCLE:
            if self.relay_on is not None or type(self.restore_after_seconds) is not int or not 5 <= self.restore_after_seconds <= 30:
                raise ValueError('Independent restoration interval must be 5..30 seconds')
        elif self.relay_on is not None or self.restore_after_seconds is not None:
            raise ValueError('Reboot accepts no relay parameters')


@dataclass(frozen=True)
class ActionEvidence:
    request: ActionRequest
    outcome: Outcome
    recorded_at: str
    detail: str
    identity_namespace: str | None = None
    physical_id: str | None = None
    verification_reference: str | None = None
    retry_at: float | None = None

    def __post_init__(self):
        if not isinstance(self.request, ActionRequest) or not isinstance(self.outcome, Outcome):
            raise ValueError('Invalid request or outcome')
        if _time(self.recorded_at) < _time(self.request.requested_at):
            raise ValueError('Evidence precedes request')
        _text(self.detail)
        if self.outcome is not Outcome.BLOCKED or self.identity_namespace is not None or self.physical_id is not None:
            _text(self.identity_namespace)
            _text(self.physical_id)
        if self.outcome in (Outcome.VERIFIED, Outcome.FAILED):
            _text(self.verification_reference)
        elif self.verification_reference is not None:
            raise ValueError('Verification reference requires a verification result')
