"""Read-only capability offers cannot mint or renew authorization."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.capability_tool_maintenance import ProbeAccess, targets
from pydantic import ValidationError
from test_capability_tool_maintenance import command, prepared_manager


def subject(monkeypatch):
    manager, call, requests, decisions, granted = prepared_manager(monkeypatch)
    call.payload = command().model_dump(mode="json", exclude={"commandKey"})
    manager.grants.target_validator = Mock()
    manager.grants.target_validator.is_known_exact_target.return_value = True
    manager.grants._validate_requestable = Mock()
    return manager, call, requests, decisions, granted


def test_available_is_not_authorized_and_never_submits_or_records(monkeypatch):
    manager, call, requests, decisions, _ = subject(monkeypatch)
    value = manager.probe(call)
    assert value["available"] and not value["authorized"]
    assert value["selection"] == call.payload and value["intendedAction"] == "READ"
    assert value["actor"] == call.context.principal_id and value["generation"] == 38
    assert value["executionAuthorized"] is False
    assert requests == decisions == []
    manager.row.assert_not_called()


def test_existing_permission_is_distinct_from_policy_offer(monkeypatch):
    manager, call, requests, decisions, granted = subject(monkeypatch)
    granted.update(targets(command()))
    assert manager.probe(call)["authorized"]
    manager.policy = manager.policy.model_copy(update={"enabled": False})
    result = manager.probe(call)
    assert result["authorized"] and not result["available"]
    assert requests == decisions == []


@pytest.mark.parametrize(
    "fault", ["denied", "stale", "scope", "tuple", "requestability", "issuer"]
)
def test_negative_offer_never_calls_normal_issuer_writes(monkeypatch, fault):
    from agent_console import capability_tool_maintenance as module

    manager, call, requests, decisions, _ = subject(monkeypatch)
    if fault == "denied":
        monkeypatch.setattr(module, "was_denied", lambda *_: True)
    elif fault == "stale":
        call.policy_generation = 39
    elif fault == "scope":
        call.context = NS(principal_id="human:foreign", scope=call.context.scope)
    elif fault == "tuple":
        manager.selected = Mock(
            side_effect=AuthorityError("MAINTENANCE_EXACT_VERSION_CONFLICT")
        )
    elif fault == "requestability":
        manager.grants._validate_requestable.side_effect = AuthorityError(
            "GRANT_REQUEST_NOT_FOUND"
        )
    elif fault == "issuer":
        monkeypatch.setattr(
            type(manager.policy),
            "authenticate",
            lambda *_: (_ for _ in ()).throw(
                AuthorityError("RESOURCE_POLICY_SCOPE_DENIED")
            ),
        )
    assert not manager.probe(call)["available"]
    assert requests == decisions == []


def test_probe_dto_rejects_keys_unknown_fields_incomplete_and_create():
    payload = command().model_dump(mode="json", exclude={"commandKey"})
    assert ProbeAccess.model_validate(payload).identity == "tool:fixed"
    for change in [
        {"commandKey": "browser-key"},
        {"actor": "human:injected"},
        {"expectedVersion": None},
        {"action": "CREATE"},
    ]:
        with pytest.raises(ValidationError):
            ProbeAccess.model_validate({**payload, **change})
