"""Explicit current role may maintain its real created objects without prefix."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.capability_tool_maintenance_policy import MaintenanceScope
from test_capability_tool_maintenance import CTX, NOW, command, policy, prepared_manager


@pytest.mark.parametrize(
    "kind,action",
    [
        ("TOOL", "READ"),
        ("TOOL", "TEST"),
        ("TOOL", "PUBLISH"),
        ("CAPABILITY", "READ"),
        ("CAPABILITY", "REVISE"),
        ("CAPABILITY", "REVIEW_PUBLISH"),
    ],
)
def test_explicit_flag_allows_only_real_creator_with_current_action(kind, action):
    scope = (
        policy()
        .workScopes[0]
        .model_copy(
            update={
                "kind": kind,
                "actions": (action,),
                "allowCreatedResourceMaintenance": True,
            }
        )
    )
    p = policy(workScopes=[scope])
    assert (
        p.work(
            CTX,
            kind,
            action,
            NOW,
            identity="random:owner-id",
            creator=CTX.principal_id,
            original_name="日常合法名称",
        )
        is scope
    )
    with pytest.raises(AuthorityError):
        p.work(
            CTX,
            kind,
            action,
            NOW,
            identity="random:owner-id",
            creator="human:other",
            original_name="日常合法名称",
            published=True,
        )


@pytest.mark.parametrize(
    "fault", ["default", "expired", "foreign-scope", "missing-action"]
)
def test_flag_does_not_derive_role_from_old_collection_or_expand_scope(fault):
    assert (
        MaintenanceScope.model_fields["allowCreatedResourceMaintenance"].default
        is False
    )
    scope = (
        policy()
        .workScopes[0]
        .model_copy(update={"allowCreatedResourceMaintenance": True})
    )
    ctx = CTX
    if fault == "default":
        scope = scope.model_copy(update={"allowCreatedResourceMaintenance": False})
    elif fault == "expired":
        scope = scope.model_copy(update={"expiresAt": NOW})
    elif fault == "foreign-scope":
        ctx = NS(
            principal_id=CTX.principal_id,
            scope=NS(tenant_id="foreign", security_domain="test"),
        )
    elif fault == "missing-action":
        scope = scope.model_copy(update={"actions": ("READ",)})
    with pytest.raises(AuthorityError):
        policy(workScopes=[scope]).work(
            ctx,
            "TOOL",
            "PUBLISH",
            NOW,
            identity="tool:random",
            creator=CTX.principal_id,
            original_name="普通名称",
        )


def test_created_flag_cannot_override_prior_denial(monkeypatch):
    from agent_console import capability_tool_maintenance as module

    m, call, requests, _decisions, _granted = prepared_manager(monkeypatch)
    scope = m.policy.workScopes[0].model_copy(
        update={"creatorNamePrefixes": (), "allowCreatedResourceMaintenance": True}
    )
    m.policy = policy(workScopes=[scope])
    m.selected = Mock(
        return_value=dict(
            identity="tool:fixed",
            creator=CTX.principal_id,
            original_name="普通名称",
            published=False,
        )
    )
    call.payload = command(action="PUBLISH").model_dump(mode="json")
    monkeypatch.setattr(module, "was_denied", lambda *_: True)
    with pytest.raises(AuthorityError, match="MAINTENANCE_ACCESS_DENIED"):
        m.prepare(call)
    assert requests == []
