"""Discovery is a bounded read-only offer, never LIST-to-body permission."""

from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.capability_tool_maintenance import DiscoveryQuery, MaintenanceAccess
from agent_console.workbench_owner_authorization import AuthorizedOwnerCall
from pydantic import ValidationError
from test_capability_tool_maintenance import CTX, NOW, policy


def setup(monkeypatch, kind="TOOL", rows=None):
    from agent_console import capability_tool_maintenance as mod

    p = policy(
        workScopes=[
            dict(
                namespace="tenant:one",
                securityDomain="test",
                subject=CTX.principal_id,
                kind=kind,
                actions=["READ", "LIST"],
                allowReadMetadataResolution=True,
                allowPublishedRead=True,
                expiresAt=NOW.replace(year=2027),
            )
        ]
    )
    grants = NS(
        clock=lambda: NOW,
        generation=NS(generation=39),
        submit_request=Mock(),
        decide_request=Mock(),
    )
    tools = Mock()
    tools.read.return_value = dict(
        digest="a" * 64,
        aggregateVersion=4,
        draftRevisionId=None,
        publishedRevisionId="rev:pub",
        record=dict(name="Readable name"),
    )
    caps = Mock()
    caps.read.return_value = NS(title="Capability name")
    m = MaintenanceAccess(p, grants, tools, caps)
    monkeypatch.setattr(type(p), "authenticate", lambda *_: None)
    monkeypatch.setattr(mod, "bound_grants", lambda *_: grants)
    monkeypatch.setattr(mod, "current", lambda *_: "EFFECTIVE")
    m.check_grants = Mock()
    conn = Mock()

    def execute(sql, args):
        c = Mock()
        if "AS identity FROM" in sql:
            c.fetchall.return_value = (
                rows
                if rows is not None
                else [dict(identity="tool:one" if kind == "TOOL" else "cap:one")]
            )
        elif "SELECT head_revision_id" in sql:
            c.fetchone.return_value = dict(head_revision_id="rev:pub")
        elif "FROM business_capability.publications" in sql:
            c.fetchone.return_value = dict(revision_id="rev:pub")
        else:
            raise AssertionError(sql)
        return c

    conn.execute.side_effect = execute
    call = AuthorizedOwnerCall(
        "DISCOVER", CTX, conn, dict(kind=kind), {}, {}, (), Mock(), 39, 1
    )

    def metadata(c):
        return dict(
            available=True,
            resolvedSelection=dict(
                kind=kind,
                action="READ",
                identity=c.payload["identity"],
                revision=c.payload["revision"],
                digest="a" * 64,
                expectedVersion=4,
            ),
        )

    m.read_metadata = Mock(side_effect=metadata)
    m.probe = Mock(return_value=dict(available=True, authorized=False))
    return m, call, grants


@pytest.mark.parametrize("kind", ["TOOL", "CAPABILITY"])
def test_only_qualified_minimal_metadata_and_no_issuer_write(monkeypatch, kind):
    m, c, g = setup(monkeypatch, kind)
    r = m.discovery(c)
    assert r["available"] and len(r["items"]) == 1 and r["pageScanComplete"]
    i = r["items"][0]
    assert set(i) == {
        "selection",
        "name",
        "publishedRevisionId",
        "draftRevisionId",
        "preparationAvailable",
    }
    assert (
        i["selection"]["revision"] == "rev:pub"
        and i["publishedRevisionId"] == "rev:pub"
    )
    assert not {"record", "intent", "members", "inputs", "outputs"} & i.keys()
    assert all(
        x.args[0].startswith("SELECT") for x in c.connection.execute.call_args_list
    )
    assert m.read_metadata.call_args.args[0].connection is c.connection
    assert m.probe.call_args.args[0].connection is c.connection
    g.submit_request.assert_not_called()
    g.decide_request.assert_not_called()


@pytest.mark.parametrize(
    "fault", ["list", "scope", "expired", "generation", "issuer", "revoked"]
)
def test_unavailable_not_reported_as_real_empty(monkeypatch, fault):
    from agent_console import capability_tool_maintenance as mod

    m, c, g = setup(monkeypatch)
    if fault == "list":
        monkeypatch.setattr(mod, "current", lambda *_: "EXPIRED")
    elif fault == "scope":
        c = replace(c, context=NS(principal_id="human:other", scope=CTX.scope))
    elif fault == "expired":
        m.policy = m.policy.model_copy(
            update={
                "workScopes": (
                    m.policy.workScopes[0].model_copy(update={"expiresAt": NOW}),
                )
            }
        )
    elif fault == "generation":
        c = replace(c, policy_generation=40)
    elif fault == "issuer":
        monkeypatch.setattr(
            type(m.policy),
            "authenticate",
            lambda *_: (_ for _ in ()).throw(AuthorityError("ISSUER_UNAVAILABLE")),
        )
    else:
        m.check_grants.side_effect = AuthorityError("MAINTENANCE_ACCESS_DENIED")
    r = m.discovery(c)
    assert not r["available"] and not r["pageScanComplete"] and r["items"] == []
    c.connection.execute.assert_not_called()
    g.submit_request.assert_not_called()


def test_qualifying_no_rows_is_true_empty(monkeypatch):
    m, c, _ = setup(monkeypatch, rows=[])
    r = m.discovery(c)
    assert (
        r["available"]
        and r["reasonCode"] == "DISCOVERY_EMPTY"
        and r["pageScanComplete"]
        and r["scannedCount"] == 0
    )


@pytest.mark.parametrize("stage", ["metadata", "probe"])
def test_rejected_exact_item_not_exposed_or_prepared(monkeypatch, stage):
    m, c, g = setup(monkeypatch)
    getattr(m, "read_metadata" if stage == "metadata" else "probe").side_effect = None
    getattr(m, "read_metadata" if stage == "metadata" else "probe").return_value = dict(
        available=False, reasonCode="MAINTENANCE_ACCESS_DENIED"
    )
    r = m.discovery(c)
    assert (
        r["available"]
        and r["items"] == []
        and r["reasonCode"] == "NO_ELIGIBLE_METADATA_ON_PAGE"
        and r["scannedCount"] == 1
    )
    g.submit_request.assert_not_called()
    g.decide_request.assert_not_called()


def test_scan_cursor_advances_even_when_page_has_no_eligible_items(monkeypatch):
    m, c, _ = setup(
        monkeypatch, rows=[dict(identity="tool:one"), dict(identity="tool:two")]
    )
    c = replace(c, payload=dict(kind="TOOL", pageSize=1, after="tool:before"))
    m.read_metadata.side_effect = None
    m.read_metadata.return_value = dict(available=False)
    r = m.discovery(c)
    assert (
        r["nextAfter"] == "tool:one"
        and not r["pageScanComplete"]
        and r["scannedCount"] == 1
    )
    assert c.connection.execute.call_args.args[1] == (
        "tenant:one",
        "test",
        "tool:before",
        2,
    )


@pytest.mark.parametrize(
    "payload",
    [
        dict(kind="AGENT"),
        dict(kind="TOOL", pageSize=51),
        dict(kind="TOOL", action="READ"),
    ],
)
def test_discovery_query_rejects_unapproved_kind_action_or_unbounded_scan(payload):
    with pytest.raises(ValidationError):
        DiscoveryQuery.model_validate(payload)


def test_new_discovery_cold_route_normal_session_not_receipt_and_off(monkeypatch):
    from contextlib import nullcontext

    from agent_console.capability_tool_maintenance_api import install_maintenance_access
    from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
    from fastapi.testclient import TestClient
    from test_workbench_bff import SessionStub

    m, c, g = setup(monkeypatch)
    execute = c.connection.execute.side_effect
    c.connection.execute.side_effect = lambda sql, args=None: (
        Mock() if sql.startswith("SET ") else execute(sql, args)
    )
    sessions = SessionStub(CTX.principal_id)
    sessions.context = CTX
    authorizer = NS(
        controller=NS(
            protected_request=lambda: nullcontext(NS(generation=39)),
            readiness=NS(recovery_epoch=0),
        ),
        repository=NS(connection_scope=lambda: nullcontext(c.connection)),
    )
    m.row = Mock(side_effect=AssertionError("discovery must not enter receipt"))
    p = WorkbenchBffPolicy("console.example", "https://console.example")
    app = create_workbench_bff(
        sessions,
        authorizer,
        p,
        route_installers=(install_maintenance_access(m, authorizer),),
    )
    route = "/api/workbench/v1/capability-tool-maintenance/discovery"
    with TestClient(app, base_url="https://console.example") as client:
        assert client.get(route, params=dict(kind="TOOL")).status_code == 401
        client.cookies.set("__Host-workbench_session", sessions.secret)
        r = client.get(route, params=dict(kind="TOOL"))
        assert r.status_code == 200, r.text
        assert r.json()["result"]["items"][0]["name"] == "Readable name"
        assert client.get(route + "?kind=TOOL&kind=CAPABILITY").status_code == 422
        assert (
            client.get(route, params=dict(kind="TOOL", actor="human:fake")).status_code
            == 422
        )
    with TestClient(
        create_workbench_bff(sessions, authorizer, p),
        base_url="https://console.example",
    ) as client:
        assert client.get(route, params=dict(kind="TOOL")).status_code == 404
    m.row.assert_not_called()
    g.submit_request.assert_not_called()
    g.decide_request.assert_not_called()


@pytest.mark.parametrize("eligible", [True, False])
def test_discovery_retains_real_noncreator_published_metadata_qualification(
    monkeypatch, eligible
):
    from agent_console import capability_tool_maintenance as mod
    from test_capability_tool_read_metadata import setup as metadata_setup

    m, c, tools, row = metadata_setup(monkeypatch, reader=True)
    tools.read.return_value.update(
        publishedRevisionId="revision:old", draftRevisionId=None
    )
    tools.was_published.return_value = eligible

    def execute(sql, args):
        cursor = Mock()
        if "AS identity FROM" in sql:
            cursor.fetchall.return_value = [dict(identity="tool:fixed")]
        elif "result->>'commandKind'='IMPORT'" in sql:
            cursor.fetchall.return_value = [row]
        else:
            cursor.fetchone.return_value = {}
        return cursor

    c.connection.execute.side_effect = execute
    c = AuthorizedOwnerCall(
        "DISCOVER",
        c.context,
        c.connection,
        dict(kind="TOOL"),
        {},
        {},
        (),
        Mock(),
        38,
        0,
    )
    monkeypatch.setattr(mod, "bound_grants", lambda *_: m.grants)
    monkeypatch.setattr(mod, "current", lambda *_: "EFFECTIVE")
    m.probe = Mock(return_value=dict(available=True))
    r = m.discovery(c)
    assert r["available"] and bool(r["items"]) == eligible
    if eligible:
        assert r["items"][0]["selection"]["revision"] == "revision:old"
        assert tools.was_published.call_args.args[-2:] == ("revision:old", "a" * 64)
    m.grants.submit_request.assert_not_called()
    m.grants.decide_request.assert_not_called()
