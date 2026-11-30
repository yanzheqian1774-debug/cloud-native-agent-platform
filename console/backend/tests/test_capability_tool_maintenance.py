"""Bounded creator/published eligibility and exact maintenance guard tests."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError, ExactGrant
from agent_console.capability_tool_maintenance import (
    MaintenanceAccess,
    PrepareAccess,
    targets,
)
from agent_console.capability_tool_maintenance_policy import MaintenancePolicy
from pydantic import ValidationError

NOW = datetime(2026, 11, 30, tzinfo=UTC)
CTX = NS(
    principal_id="human:creator",
    scope=NS(tenant_id="tenant:one", security_domain="test"),
)


def policy(**change):
    record = dict(
        enabled=True,
        policyId="bounded",
        policyVersion="v1",
        issuer="service:issuer",
        credentialPath="/private/issuer",
        readPurpose="F3_SYNTHETIC_EXPERIENCE_READ",
        maintenancePurpose="F3_ORDINARY_RESOURCE_MAINTENANCE",
        workScopes=[
            dict(
                namespace="tenant:one",
                securityDomain="test",
                subject="human:creator",
                kind="TOOL",
                actions=["LIST", "READ", "REVISE", "VALIDATE", "TEST", "PUBLISH"],
                creatorNamePrefixes=["C-CAP-"],
                expiresAt=NOW + timedelta(hours=1),
            )
        ],
    )
    record.update(change)
    return MaintenancePolicy.model_validate(record)


def command(kind="TOOL", action="READ", **changes):
    record = dict(
        kind=kind,
        action=action,
        commandKey="prepare-once",
        identity="tool:fixed",
        revision="revision:old",
        digest="a" * 64,
        expectedVersion=2,
    )
    record.update(changes)
    return PrepareAccess.model_validate(record)


@pytest.mark.parametrize("action", ["READ", "REVISE", "VALIDATE", "TEST", "PUBLISH"])
def test_original_creator_in_exact_subject_scope_has_bounded_action(action):
    work = policy().work(
        CTX,
        "TOOL",
        action,
        NOW,
        identity="tool:fixed",
        creator=CTX.principal_id,
        original_name="C-CAP-资料",
    )
    assert work.subject == CTX.principal_id and not work.allowPublishedRead


@pytest.mark.parametrize(
    "change",
    [
        "tenant",
        "domain",
        "subject",
        "creator",
        "prefix",
        "expired",
        "disabled",
        "overlap",
    ],
)
def test_qualification_does_not_borrow_role_prefix_or_other_scope(change):
    context = NS(
        principal_id=CTX.principal_id,
        scope=NS(tenant_id="tenant:one", security_domain="test"),
    )
    p = policy()
    facts = dict(
        identity="tool:fixed", creator=CTX.principal_id, original_name="C-CAP-资料"
    )
    now = NOW
    if change == "tenant":
        context.scope.tenant_id = "tenant:other"
    elif change == "domain":
        context.scope.security_domain = "other"
    elif change == "subject":
        context.principal_id = "human:other"
    elif change == "creator":
        facts["creator"] = "human:other"
    elif change == "prefix":
        facts["original_name"] = "not-authorized"
    elif change == "expired":
        now = NOW + timedelta(hours=2)
    elif change == "disabled":
        p = p.model_copy(update={"enabled": False})
    elif change == "overlap":
        p = p.model_copy(update={"workScopes": p.workScopes * 2})
    with pytest.raises(AuthorityError):
        p.work(context, "TOOL", "PUBLISH", now, **facts)


def test_published_read_is_explicit_and_never_maintenance_or_ontology_review():
    scope = policy().workScopes[0].model_copy(update={"allowPublishedRead": True})
    p = policy(workScopes=[scope])
    assert p.work(CTX, "TOOL", "READ", NOW, published=True).allowPublishedRead
    for action in ["PUBLISH", "TEST", "REVISE", "REVIEW_PUBLISH"]:
        with pytest.raises(AuthorityError):
            p.work(CTX, "TOOL", action, NOW, published=True)
    with pytest.raises(AuthorityError):
        p.work(CTX, "TOOL", "READ", NOW, published=False)


@pytest.mark.parametrize(
    "kind,action,resource",
    [
        ("TOOL", "PUBLISH", "tool:fixed:aggregate"),
        ("TOOL", "TEST", "tool:fixed:aggregate"),
        ("TOOL", "READ", "tool:fixed:revision:old"),
        ("CAPABILITY", "REVISE", "business-capability:tool:fixed:aggregate"),
        ("CAPABILITY", "REVIEW_PUBLISH", "business-capability:tool:fixed:revision:old"),
    ],
)
def test_targets_are_derived_not_browser_authority(kind, action, resource):
    assert targets(command(kind, action))[-1].exact_resource == resource
    with pytest.raises(ValidationError):
        PrepareAccess.model_validate(
            {**command(kind, action).model_dump(), "issuer": "service:browser"}
        )


def test_collection_listing_is_opt_in_and_cannot_hide_exact_selection():
    cmd = PrepareAccess(kind="TOOL", action="LIST", commandKey="list-once")
    assert targets(cmd) == (ExactGrant("TOOL", "LIST", "tool:collection"),)
    with pytest.raises(AuthorityError):
        policy().work(CTX, "TOOL", "LIST", NOW)
    with pytest.raises(ValidationError):
        command(action="LIST")
    with pytest.raises(ValidationError):
        command(revision=None)


def selected_tools(effect="read-only", source_kind="API", method="GET"):
    tools = Mock()
    value = {
        "toolId": "tool:fixed",
        "revisionId": "revision:old",
        "digest": "a" * 64,
        "aggregateVersion": 2,
        "sourceDigest": "b" * 64,
        "record": {
            "name": "C-CAP-资料",
            "operation": {
                "sideEffect": effect,
                "source": {"kind": source_kind, "method": method},
            },
        },
    }
    tools.read.return_value = value
    tools.was_published.return_value = True
    row = {
        "actor_id": CTX.principal_id,
        "result": {
            "sourceDigest": "b" * 64,
            "items": [
                {
                    "toolId": "tool:fixed",
                    "revisionId": "revision:old",
                    "digest": "a" * 64,
                }
            ],
        },
    }
    c = Mock()
    c.execute.return_value.fetchall.return_value = [row]
    call = NS(connection=c, context=CTX)
    return MaintenanceAccess(policy(), Mock(), tools, None), call, tools, row


def test_hash_tool_id_uses_real_original_import_tuple_not_id_prefix():
    m, call, tools, _row = selected_tools()
    facts = m.selected(call, command(action="PUBLISH"))
    assert (
        facts["creator"] == CTX.principal_id and facts["original_name"] == "C-CAP-资料"
    )
    assert tools.read.call_args.args[2:] == ("tool:fixed", "revision:old")
    assert "existing" in call.connection.execute.call_args.args[0]


@pytest.mark.parametrize(
    "fault",
    ["digest", "version", "source", "ambiguous", "external-write", "script", "post"],
)
def test_owner_proof_corruption_and_execution_sources_fail_closed(fault):
    m, call, tools, row = selected_tools()
    if fault == "digest":
        tools.read.return_value["digest"] = "c" * 64
    elif fault == "version":
        tools.read.return_value["aggregateVersion"] = 3
    elif fault == "source":
        row["result"]["sourceDigest"] = "c" * 64
    elif fault == "ambiguous":
        call.connection.execute.return_value.fetchall.return_value = [row, row]
    elif fault == "external-write":
        tools.read.return_value["record"]["operation"]["sideEffect"] = "external-write"
    elif fault == "script":
        tools.read.return_value["record"]["operation"]["source"]["kind"] = "PLUGIN_ZIP"
    elif fault == "post":
        tools.read.return_value["record"]["operation"]["source"]["method"] = "POST"
    with pytest.raises(AuthorityError):
        m.selected(call, command(action="TEST"))


def test_same_immutable_read_receipt_can_be_inspected_after_head_version_moves():
    m, call, tools, _row = selected_tools()
    tools.read.return_value["aggregateVersion"] = 3
    assert m.selected(call, command(), require_current_version=False)["published"]
    with pytest.raises(AuthorityError):
        m.selected(call, command())


@pytest.mark.parametrize(
    "state,denied,tombstone",
    [
        ("REVOKED", False, False),
        ("UNAVAILABLE", False, False),
        ("NOT_EFFECTIVE", True, False),
        ("NOT_EFFECTIVE", False, True),
    ],
)
def test_denied_revoked_unavailable_and_static_tombstone_precede_request(
    monkeypatch, state, denied, tombstone
):
    from agent_console import capability_tool_maintenance as module

    grant = ExactGrant("TOOL", "READ", "tool:fixed:revision:old")
    generation = NS(
        generation=38,
        credential_by_id=lambda _: None,
        account_by_id=lambda _: NS(grant_source_id="account"),
        static_grant_revocation_tombstones=frozenset({("account", grant)})
        if tombstone
        else frozenset(),
    )
    grants = NS(
        clock=lambda: NOW, generation=generation, recovery_epoch=0, authorization=Mock()
    )
    grants.authorization.read_linearized_authorization_states.return_value = (
        "credential",
        (),
    )
    monkeypatch.setattr(module, "current", lambda *_: state)
    monkeypatch.setattr(module, "was_denied", lambda *_: denied)
    with pytest.raises(AuthorityError):
        MaintenanceAccess(policy(), grants, None, None).check_grants(
            NS(context=CTX, connection=Mock()), grants, (grant,)
        )


def test_dependency_reads_only_come_from_immutable_selected_capability():
    from test_business_capability import capability

    caps = Mock()
    caps.read.return_value = capability()
    m = MaintenanceAccess(policy(), Mock(), None, caps)
    call = NS(context=CTX, connection=Mock())
    result = m.dependency_grants(
        call, command(kind="CAPABILITY"), NS(prepareSelectedDependencyReads=True)
    )
    assert {g.owner for g in result} == {"EMPLOYEE", "SKILL", "KNOWLEDGE"}
    assert all(g.action in {"READ", "READ_RESOURCE", "READ_DEFINITION"} for g in result)
    assert (
        m.dependency_grants(
            call, command(kind="CAPABILITY"), NS(prepareSelectedDependencyReads=False)
        )
        == ()
    )


def prepared_manager(monkeypatch):
    from agent_console import capability_tool_maintenance as module

    granted = set()
    requests, decisions = [], []
    generation = NS(
        generation=38,
        credential_by_id=lambda _: NS(grant_source_id="account"),
        account_by_id=lambda _: None,
        static_grant_revocation_tombstones=frozenset(),
    )
    authorization = Mock()
    authorization.has_dynamic_revocation.return_value = False
    authorization.read_linearized_authorization_states.return_value = ("credential", ())
    repository = NS(connection_scope=lambda connection=None: None)

    def submit(context, command):
        requests.append(command)
        return NS(request_id="request-" + str(len(requests)), created_at=NOW)

    def decide(issuer, command):
        assert issuer.principal_id == "service:issuer"
        decisions.append(command)
        granted.update(requests[-1].requested_grants)
        return NS(decision_id="decision-" + str(len(decisions)))

    grants = NS(
        repository=repository,
        authorization=authorization,
        generation=generation,
        recovery_epoch=0,
        clock=lambda: NOW,
        submit_request=submit,
        decide_request=decide,
    )
    p = policy()
    monkeypatch.setattr(
        type(p), "authenticate", lambda self, g, c: NS(principal_id="service:issuer")
    )
    monkeypatch.setattr(
        module,
        "current",
        lambda g, c, m: "EFFECTIVE" if set(m) <= granted else "NOT_EFFECTIVE",
    )
    monkeypatch.setattr(module, "was_denied", lambda *_: False)
    manager = MaintenanceAccess(p, grants, None, None)
    monkeypatch.setattr(
        manager,
        "selected",
        lambda *a, **k: dict(
            identity="tool:fixed",
            creator=CTX.principal_id,
            original_name="C-CAP-资料",
            published=True,
        ),
    )
    monkeypatch.setattr(manager, "row", Mock(return_value=None))
    c = Mock()
    call = NS(
        context=CTX,
        connection=c,
        payload=command(action="PUBLISH").model_dump(mode="json"),
        policy_generation=38,
    )
    return manager, call, requests, decisions, granted


def test_preparation_uses_configured_purposes_and_independent_issuer(
    monkeypatch,
):
    manager, call, requests, decisions, _ = prepared_manager(monkeypatch)
    result = manager.prepare(call)
    assert [r.purpose for r in requests] == [
        "F3_SYNTHETIC_EXPERIENCE_READ",
        "F3_ORDINARY_RESOURCE_MAINTENANCE",
    ]
    assert requests[0].requested_grants == (
        ExactGrant("TOOL", "READ", "tool:fixed:revision:old"),
    )
    assert requests[1].requested_grants == (
        ExactGrant("TOOL", "PUBLISH", "tool:fixed:aggregate"),
    )
    assert len(decisions) == 2 and result["policyDecisionIds"] == [
        "decision-1",
        "decision-2",
    ]
    assert result["executionAuthorized"] is False
    assert all(d.expected_version == 1 for d in decisions)
    # The adapter invokes no Tool command/repo or external executor.
    assert manager.tools is None


def test_same_key_readback_checks_current_qualification_without_new_requests(
    monkeypatch,
):
    from agent_console.resource_use_domain import canonical_digest

    manager, call, requests, _decisions, _ = prepared_manager(monkeypatch)
    result = manager.prepare(call)
    manager.row.return_value = {
        "digest": canonical_digest(call.payload),
        "result": result,
    }
    assert manager.prepare(call) == result
    assert len(requests) == 2
    call.payload = {**call.payload, "action": "TEST"}
    with pytest.raises(AuthorityError, match="MAINTENANCE_COMMAND_CONFLICT"):
        manager.prepare(call)
    assert len(requests) == 2


def test_expired_grant_cannot_be_silently_renewed_by_same_command(monkeypatch):
    from agent_console.resource_use_domain import canonical_digest

    manager, call, requests, _decisions, granted = prepared_manager(monkeypatch)
    result = manager.prepare(call)
    manager.row.return_value = {
        "digest": canonical_digest(call.payload),
        "result": result,
    }
    granted.clear()
    with pytest.raises(AuthorityError, match="MAINTENANCE_RECEIPT_NOT_EFFECTIVE"):
        manager.prepare(call)
    assert len(requests) == 2


def test_explicit_rejection_prevents_normal_request_creation(monkeypatch):
    from agent_console import capability_tool_maintenance as module

    manager, call, requests, _decisions, _ = prepared_manager(monkeypatch)
    monkeypatch.setattr(module, "was_denied", lambda *_: True)
    with pytest.raises(AuthorityError, match="MAINTENANCE_ACCESS_DENIED"):
        manager.prepare(call)
    assert requests == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("actor", "human:other"),
        ("scope", ["other", "test"]),
        ("schemaVersion", "other"),
    ],
)
def test_readback_does_not_trust_tampered_receipt(monkeypatch, field, value):
    from agent_console.resource_use_domain import canonical_digest

    manager, call, _requests, _decisions, _granted = prepared_manager(monkeypatch)
    result = manager.prepare(call)
    result[field] = value
    manager.row.return_value = {
        "digest": canonical_digest(call.payload),
        "result": result,
    }
    with pytest.raises(AuthorityError, match="MAINTENANCE_COMMAND_CONFLICT"):
        manager.prepare(call)
