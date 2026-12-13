from dataclasses import replace, FrozenInstanceError
import pytest
from rems.operational_contract import Action, ActionRequest, ActionEvidence, Outcome

STAMP = '2026-12-13T07:00:00+00:00'


def request(action=Action.REBOOT, **kwargs):
    return ActionRequest('r1', 'plug', action, STAMP, 'test', 'simulation', **kwargs)


def test_distinct_actions():
    assert request().relay_on is None
    assert request(Action.SET_RELAY, relay_on=False).relay_on is False
    assert request(Action.TIMED_CYCLE, restore_after_seconds=15).restore_after_seconds == 15


@pytest.mark.parametrize('action,kwargs', [(Action.REBOOT, {'relay_on': False}), (Action.SET_RELAY, {'relay_on': 1}), (Action.SET_RELAY, {}), (Action.TIMED_CYCLE, {}), (Action.TIMED_CYCLE, {'restore_after_seconds': True}), (Action.TIMED_CYCLE, {'restore_after_seconds': 31}), (Action.TIMED_CYCLE, {'restore_after_seconds': 4}), ('reboot_device', {})])
def test_invalid_action(action, kwargs):
    with pytest.raises(ValueError):
        request(action, **kwargs)


def test_metadata_and_immutability():
    r = request()
    with pytest.raises(FrozenInstanceError):
        r.target_id = 'other'
    for kwargs in ({'target_id': ''}, {'requested_at': '2026-12-13T07:00:00'}):
        with pytest.raises(ValueError):
            replace(r, **kwargs)


def test_evidence_distinguishes_acknowledgement():
    r = request()
    e = ActionEvidence(r, Outcome.ACKNOWLEDGED, STAMP, 'RPC accepted', 'test', 'physical')
    with pytest.raises(ValueError):
        replace(e, outcome=Outcome.VERIFIED)
    assert replace(e, outcome=Outcome.VERIFIED, verification_reference='sample:42').outcome is Outcome.VERIFIED
    assert replace(e, outcome=Outcome.UNCERTAIN).outcome is Outcome.UNCERTAIN


def test_evidence_guards():
    r = request()
    e = ActionEvidence(r, Outcome.BLOCKED, STAMP, 'not authorized')
    for kwargs in ({'outcome': Outcome.UNCERTAIN}, {'recorded_at': '2026-12-13T06:00:00+00:00'}, {'physical_id': 'x'}, {'verification_reference': 'sample:1'}):
        with pytest.raises(ValueError):
            replace(e, **kwargs)
