"""Fresh READ metadata is qualified and exact; no authoring or grant mutation."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.capability_tool_maintenance import ReadMetadata
from agent_console.tool_definition_postgres import ToolStorageError
from pydantic import ValidationError
from test_capability_tool_maintenance import CTX, NOW, policy, selected_tools


def setup(monkeypatch, *, reader=False):
    m, call, tools, row = selected_tools()
    scope = m.policy.workScopes[0].model_copy(
        update={"allowReadMetadataResolution": True, "allowPublishedRead": reader}
    )
    m.policy = policy(workScopes=[scope])
    m.grants = NS(
        clock=lambda: NOW,
        generation=NS(generation=38),
        repository=NS(),
        submit_request=Mock(),
        decide_request=Mock(),
    )
    monkeypatch.setattr(
        type(m.policy), "authenticate", lambda *_: NS(principal_id="service:issuer")
    )
    m.check_grants = Mock()
    if reader:
        row["actor_id"] = "human:original-creator"
    call.payload = dict(kind="TOOL", identity="tool:fixed", revision="revision:old")
    call.policy_generation = 38
    tools.read.return_value["publishedRevisionId"] = "revision:new"
    return m, call, tools, row


def test_creator_resolves_only_minimal_selection_and_never_grants(monkeypatch):
    m, call, _tools, _ = setup(monkeypatch)
    result = m.read_metadata(call)
    assert result["available"] and result["resolvedSelection"] == dict(
        kind="TOOL",
        action="READ",
        identity="tool:fixed",
        revision="revision:old",
        digest="a" * 64,
        expectedVersion=2,
    )
    assert result["requestedSelection"] == dict(
        kind="TOOL", identity="tool:fixed", revision="revision:old", expectedDigest=None
    )
    assert result["actor"] == CTX.principal_id and result["scope"] == [
        "tenant:one",
        "test",
    ]
    assert not result["executionAuthorized"]
    assert not {"record", "name", "members", "content", "sourceDigest"} & result.keys()
    m.grants.submit_request.assert_not_called()
    m.grants.decide_request.assert_not_called()
    assert all(
        x.args[0].startswith("SELECT") for x in call.connection.execute.call_args_list
    )


def test_noncreator_published_historical_revision_does_not_become_latest(monkeypatch):
    m, call, tools, _ = setup(monkeypatch, reader=True)
    result = m.read_metadata(call)
    assert (
        result["available"]
        and result["resolvedSelection"]["revision"] == "revision:old"
    )
    assert all(x.args[3] == "revision:old" for x in tools.read.call_args_list)
    assert tools.was_published.call_args.args[-2:] == ("revision:old", "a" * 64)


@pytest.mark.parametrize(
    "fault",
    [
        "flag",
        "scope",
        "actor",
        "expiry",
        "unpublished",
        "revoked",
        "digest",
        "generation",
        "absent",
        "issuer",
    ],
)
def test_unqualified_or_wrong_fixed_selection_never_returns_metadata(
    monkeypatch, fault
):
    m, call, tools, _ = setup(monkeypatch, reader=True)
    if fault == "flag":
        m.policy = m.policy.model_copy(
            update={
                "workScopes": (
                    m.policy.workScopes[0].model_copy(
                        update={"allowReadMetadataResolution": False}
                    ),
                )
            }
        )
    elif fault == "scope":
        call.context = NS(
            principal_id=CTX.principal_id,
            scope=NS(tenant_id="foreign", security_domain="test"),
        )
    elif fault == "actor":
        call.context = NS(principal_id="human:foreign", scope=CTX.scope)
    elif fault == "expiry":
        m.policy = m.policy.model_copy(
            update={
                "workScopes": (
                    m.policy.workScopes[0].model_copy(update={"expiresAt": NOW}),
                )
            }
        )
    elif fault == "unpublished":
        tools.was_published.return_value = False
    elif fault == "revoked":
        m.check_grants.side_effect = AuthorityError("MAINTENANCE_ACCESS_DENIED")
    elif fault == "digest":
        call.payload["expectedDigest"] = "0" * 64
    elif fault == "generation":
        call.policy_generation = 39
    elif fault == "absent":
        tools.read.side_effect = ToolStorageError("TOOL_NOT_FOUND")
    elif fault == "issuer":
        monkeypatch.setattr(
            type(m.policy),
            "authenticate",
            lambda *_: (_ for _ in ()).throw(
                AuthorityError("RESOURCE_POLICY_SCOPE_DENIED")
            ),
        )
    result = m.read_metadata(call)
    assert not result["available"] and result["resolvedSelection"] is None
    m.grants.submit_request.assert_not_called()
    m.grants.decide_request.assert_not_called()
    if fault in {"flag", "scope", "actor", "expiry", "generation", "issuer"}:
        tools.read.assert_not_called()
    if fault == "digest":
        assert result["reasonCode"] == "MAINTENANCE_REQUESTED_DIGEST_MISMATCH"


def test_capability_metadata_uses_same_scope_exact_revision_without_members(
    monkeypatch,
):
    m, call, _tools, _ = setup(monkeypatch, reader=True)
    scope = m.policy.workScopes[0].model_copy(
        update={"kind": "CAPABILITY", "actions": ("READ",)}
    )
    m.policy = policy(workScopes=[scope])
    caps = Mock()
    caps.read.return_value = NS(content_digest="b" * 64, title="C-CAP-original")
    m.capabilities = caps

    def execute(sql, args):
        cursor = Mock()
        if "SELECT aggregate_version" in sql:
            cursor.fetchone.return_value = {"aggregate_version": 7}
        elif "SELECT r.actor_id" in sql:
            cursor.fetchall.return_value = [
                {"actor_id": "human:other", "revision_id": "cap-r-initial"}
            ]
        elif "SELECT 1 FROM business_capability.publications" in sql:
            cursor.fetchone.return_value = {"published": 1}
        else:
            raise AssertionError(sql)
        return cursor

    call.connection.execute.side_effect = execute
    call.payload = dict(
        kind="CAPABILITY",
        identity="capability:fixed",
        revision="cap-r-old",
        expectedDigest="b" * 64,
    )
    value = m.read_metadata(call)
    assert value["available"] and value["resolvedSelection"]["revision"] == "cap-r-old"
    assert value["resolvedSelection"]["expectedVersion"] == 7
    assert all(
        x.args[1].namespace == "tenant:one" and x.args[1].security_domain == "test"
        for x in caps.read.call_args_list
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("action", "READ"),
        ("expectedVersion", 1),
        ("commandKey", "bad-key"),
        ("actor", "human:fake"),
        ("expectedDigest", "bad"),
    ],
)
def test_client_cannot_supply_authority_or_fake_aggregate(field, value):
    with pytest.raises(ValidationError):
        ReadMetadata.model_validate(
            dict(
                kind="TOOL",
                identity="tool:fixed",
                revision="revision:old",
                **{field: value},
            )
        )


def test_cold_api_route_is_not_a_receipt_and_respects_session_and_dto(monkeypatch):
    from contextlib import nullcontext

    from agent_console.capability_tool_maintenance_api import install_maintenance_access
    from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
    from fastapi.testclient import TestClient
    from test_workbench_bff import SessionStub

    m, call, _tools, _row = setup(monkeypatch)
    sessions = SessionStub(CTX.principal_id)
    sessions.context = CTX
    authorizer = NS(
        controller=NS(
            protected_request=lambda: nullcontext(NS(generation=38)),
            readiness=NS(recovery_epoch=0),
        ),
        repository=NS(connection_scope=lambda: nullcontext(call.connection)),
    )
    m.row = Mock(
        side_effect=AssertionError("metadata route must not read command receipt")
    )
    policy = WorkbenchBffPolicy("console.example", "https://console.example")
    app = create_workbench_bff(
        sessions,
        authorizer,
        policy,
        route_installers=(install_maintenance_access(m, authorizer),),
    )
    root = "/api/workbench/v1/capability-tool-maintenance/read-metadata"
    query = dict(kind="TOOL", identity="tool:fixed", revision="revision:old")
    with TestClient(app, base_url="https://console.example") as client:
        assert client.get(root, params=query).status_code == 401
        client.cookies.set("__Host-workbench_session", sessions.secret)
        r = client.get(root, params=query)
        assert r.status_code == 200, r.text
        result = r.json()["result"]
        assert result["available"]
        assert result["resolvedSelection"]["revision"] == "revision:old"
        assert result["actor"] == CTX.principal_id and result["generation"] == 38
        assert (
            client.get(root, params={**query, "expectedDigest": "0" * 64}).json()[
                "result"
            ]["resolvedSelection"]
            is None
        )
        assert (
            client.get(root, params={**query, "expectedVersion": "1"}).status_code
            == 422
        )
        assert (
            client.get(
                root + "?kind=TOOL&kind=CAPABILITY&identity=x&revision=y"
            ).status_code
            == 422
        )
    with TestClient(
        create_workbench_bff(sessions, authorizer, policy),
        base_url="https://console.example",
    ) as off:
        r = off.get(root, params=query)
        assert (
            r.status_code == 404
            and r.json()["reasonCode"] == "WORKBENCH_ROUTE_NOT_FOUND"
        )
    m.row.assert_not_called()
    m.grants.submit_request.assert_not_called()
    m.grants.decide_request.assert_not_called()


def test_ambiguous_creator_proof_never_resolves_metadata(monkeypatch):
    m, call, _tools, row = setup(monkeypatch, reader=True)
    call.connection.execute.return_value.fetchall.return_value = [row, row]
    value = m.read_metadata(call)
    assert not value["available"] and value["resolvedSelection"] is None
    assert value["reasonCode"] == "MAINTENANCE_CREATOR_AMBIGUOUS"
    m.grants.submit_request.assert_not_called()
    m.grants.decide_request.assert_not_called()
