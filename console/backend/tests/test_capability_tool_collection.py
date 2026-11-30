"""Initial authoring uses explicit collection role, never a future creator."""

import pytest
from agent_console.authority_contracts import AuthorityError, ExactGrant
from agent_console.capability_tool_maintenance import (
    MaintenanceAccess,
    PrepareAccess,
    ProbeAccess,
    targets,
)
from pydantic import ValidationError
from test_capability_tool_maintenance import CTX, NOW, policy, prepared_manager


def collection(kind="TOOL", action="IMPORT", **change):
    data = dict(
        kind=kind,
        action=action,
        identity="tool:collection"
        if kind == "TOOL"
        else "business-capability:collection",
        commandKey="collection-intent-1",
    )
    data.update(change)
    return PrepareAccess.model_validate(data)


@pytest.mark.parametrize(
    "kind,action,owner,identity",
    [
        ("TOOL", "IMPORT", "TOOL", "tool:collection"),
        (
            "CAPABILITY",
            "CREATE",
            "BUSINESS_CAPABILITY",
            "business-capability:collection",
        ),
    ],
)
def test_real_collection_target_and_no_fake_revision(kind, action, owner, identity):
    cmd = collection(kind, action)
    assert targets(cmd) == (ExactGrant(owner, action, identity),)
    probe = ProbeAccess.model_validate(cmd.model_dump(exclude={"commandKey"}))
    assert probe.revision is probe.digest is probe.expectedVersion is None


@pytest.mark.parametrize(
    "change",
    [
        {"identity": "tool:some-object"},
        {"identity": None},
        {"revision": "fake"},
        {"digest": "0" * 64},
        {"expectedVersion": 1},
        {"kind": "TOOL", "action": "CREATE"},
        {"kind": "CAPABILITY", "action": "IMPORT"},
    ],
)
def test_no_identity_guess_creator_or_exact_tuple_for_collection(change):
    with pytest.raises(ValidationError):
        collection(**change)


def test_explicit_role_flag_is_required_even_if_prefix_and_action_match():
    scope = policy().workScopes[0].model_copy(update={"actions": ("IMPORT",)})
    p = policy(workScopes=[scope])
    with pytest.raises(AuthorityError):
        p.work(
            CTX,
            "TOOL",
            "IMPORT",
            NOW,
            identity="tool:collection",
            creator=CTX.principal_id,
            original_name="C-CAP-any",
        )
    p = policy(
        workScopes=[
            scope.model_copy(update={"collectionAuthoringActions": ("IMPORT",)})
        ]
    )
    assert (
        p.work(
            CTX, "TOOL", "IMPORT", NOW, identity="tool:collection", creator=None
        ).subject
        == CTX.principal_id
    )
    with pytest.raises(AuthorityError):
        p.work(CTX, "TOOL", "IMPORT", NOW, identity="tool:wrong")


def test_new_collection_preparation_uses_normal_issuer_without_owner_repo(monkeypatch):
    manager, call, requests, decisions, _ = prepared_manager(monkeypatch)
    scope = manager.policy.workScopes[0].model_copy(
        update={"actions": ("IMPORT",), "collectionAuthoringActions": ("IMPORT",)}
    )
    manager.policy = policy(workScopes=[scope])
    manager.selected = MaintenanceAccess.selected.__get__(manager)
    call.payload = collection().model_dump(mode="json")
    result = manager.prepare(call)
    assert manager.tools is manager.capabilities is None
    assert result["selection"]["identity"] == "tool:collection"
    assert requests[0].purpose == "F3_ORDINARY_RESOURCE_MAINTENANCE"
    assert requests[0].requested_grants == (
        ExactGrant("TOOL", "IMPORT", "tool:collection"),
    )
    assert len(decisions) == 1 and not result["executionAuthorized"]
