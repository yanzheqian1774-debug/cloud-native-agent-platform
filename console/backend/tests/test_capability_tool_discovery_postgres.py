# ruff: noqa: F401 -- Only this new PG chain; imported disposable fixture dependencies.
"""Real factory/session/CSRF metadata discovery after exact leases expire."""

import base64
import json
from dataclasses import replace
from datetime import timedelta

import pytest
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import GrantSource
from agent_console.browser_session_application import StaticGenerationAuthenticator
from agent_console.business_capability import (
    BindingKind,
    CapabilityBinding,
    FixedReference,
)
from agent_console.workbench_owner_authorization import WorkbenchOwnerAuthorization
from fastapi.testclient import TestClient
from test_business_capability import capability
from test_capability_tool_maintenance_postgres import (
    ACCESS,
    ROOT,
    automation,
    case,
    login,
    maintenance,
    repository,
    services,
    unsafe_headers,
)

DISCOVERY = ROOT + "/capability-tool-maintenance/discovery"


@pytest.fixture
def discovery_factory(request, monkeypatch):
    authorizers = []
    original = WorkbenchOwnerAuthorization.__init__

    def capture(self, *args, **kwargs):
        original(self, *args, **kwargs)
        authorizers.append(self)

    monkeypatch.setattr(WorkbenchOwnerAuthorization, "__init__", capture)
    return request.getfixturevalue("maintenance"), authorizers


def test_factory_discovery_exact_expired_to_click_read_and_head_cursor(
    discovery_factory,
):
    m, authorizers = discovery_factory
    assert authorizers
    gen = replace(
        m.gen,
        requestability=(
            *m.gen.requestability,
            RequestabilityRule(
                "BUSINESS_CAPABILITY", "LIST", "business-capability:", "MAINT_READ"
            ),
        ),
    )
    m.g._generation_provider = lambda: gen
    m.g.authorization._generation_provider = lambda: gen
    m.a.adapter.controller.generation = gen
    m.sessions.authenticator = StaticGenerationAuthenticator(
        gen, source=GrantSource.BROWSER_BOOTSTRAP
    )
    scopes = tuple(
        s.model_copy(
            update={
                "actions": tuple(dict.fromkeys((*s.actions, "LIST"))),
                "allowCollectionList": True,
                "allowReadMetadataResolution": True,
            }
        )
        for s in m.manager.policy.workScopes
    )
    m.manager.policy = m.manager.policy.model_copy(
        update={"workScopes": scopes, "grantTTLSeconds": 60}
    )
    with TestClient(m.app, base_url="https://console.example") as client:
        assert client.get(DISCOVERY, params=dict(kind="TOOL")).status_code == 401
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)

        def prep(selection, key):
            r = client.post(
                ACCESS, headers=headers, json={**selection, "commandKey": key}
            )
            assert r.status_code == 200, r.text
            return r.json()["result"]

        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-discovery", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                ("/" + x): {
                    "get": {
                        "operationId": "C-CAP-discovery-" + x,
                        "responses": {
                            "200": {
                                "description": "result",
                                "content": {
                                    "application/json": {"schema": {"type": "object"}}
                                },
                            }
                        },
                    }
                }
                for x in ["a", "b"]
            },
        }
        r = client.post(
            ROOT + "/tool-definitions/imports",
            headers=headers,
            json=dict(
                kind="API",
                contentBase64=base64.b64encode(json.dumps(source).encode()).decode(),
                selected=["C-CAP-discovery-a", "C-CAP-discovery-b"],
                effects={"C-CAP-discovery-" + x: "read-only" for x in ["a", "b"]},
                expectedVersions={},
                commandId="discovery-two-setup",
            ),
        )
        assert r.status_code == 200, r.text
        tool = r.json()["result"]["items"][0]
        exact = dict(
            kind="TOOL",
            identity=tool["toolId"],
            revision=tool["revisionId"],
            digest=tool["digest"],
            expectedVersion=1,
        )
        for action in ["VALIDATE", "PUBLISH"]:
            prep({**exact, "action": action}, "setup-" + action)
            r = client.post(
                ROOT + "/tool-definitions/" + tool["toolId"] + "/commands",
                headers=headers,
                json=dict(
                    action=action.lower(),
                    commandId="discovery-setup-" + action,
                    expectedVersion=1,
                    revisionId=tool["revisionId"],
                    digest=tool["digest"],
                ),
            )
            assert r.status_code == 200, r.text
        prep({**exact, "action": "REVISE", "expectedVersion": 2}, "setup-successor")
        r = client.post(
            ROOT + "/tool-definitions/" + tool["toolId"] + "/commands",
            headers=headers,
            json=dict(
                action="successor",
                commandId="discovery-setup-successor",
                expectedVersion=2,
                revisionId=tool["revisionId"],
                digest=tool["digest"],
            ),
        )
        assert r.status_code == 200, r.text
        draft = r.json()["result"]["items"][0]
        e = m.employee
        definition = replace(
            capability(),
            scope=m.a.e.scope,
            capability_id="capability:C-CAP-discovery",
            revision_id="cap-rev:C-CAP-discovery",
            title="C-CAP-discovery capability",
            bindings=(
                CapabilityBinding(
                    BindingKind.EMPLOYEE,
                    FixedReference(e.resource_id, e.revision_id, e.digest),
                    "Check supplied material",
                ),
            ),
        )
        r = client.post(
            ROOT + "/business-capabilities",
            headers=headers,
            json=dict(
                revision=definition.canonical_record(),
                expectedVersion=0,
                commandId="discovery-cap-setup",
            ),
        )
        assert r.status_code == 201, r.text
        # Test clocks move together. Existing resource leases expire, while the
        # original one-hour role, credential and session boundaries remain intact.
        future = m.g.clock() + timedelta(seconds=120)
        m.g.clock = lambda: future
        for a in authorizers:
            a.clock = lambda: future
        prep(dict(kind="CAPABILITY", action="LIST"), "discovery-normal-collection-list")
        client.cookies.clear()
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        # No exact lease for the newly committed Tool draft or Capability body.
        tpath = ROOT + "/tool-definitions/" + tool["toolId"]
        cpath = (
            ROOT
            + "/business-capabilities/"
            + definition.capability_id
            + "/revisions/"
            + definition.revision_id
        )
        assert (
            client.get(tpath, params={"revision": draft["revisionId"]}).status_code
            == 404
        )
        assert client.get(cpath).status_code == 404

        def counts():
            with m.a.repository.pool.connection() as c:
                return tuple(
                    c.execute("SELECT count(*) n FROM " + t).fetchone()["n"]
                    for t in [
                        "authorization_admin.grant_requests",
                        "authorization_admin.grant_decisions",
                        "tool_definition.receipts",
                        "business_capability.receipts",
                        "business_capability.publications",
                    ]
                )

        before = counts()
        items = []
        after = ""
        while True:
            r = client.get(DISCOVERY, params=dict(kind="TOOL", pageSize=1, after=after))
            assert r.status_code == 200, r.text
            page = r.json()["result"]
            assert page["available"], page
            items.extend(page["items"])
            if page["pageScanComplete"]:
                break
            assert page["nextAfter"] and page["nextAfter"] != after
            after = page["nextAfter"]
        assert len(items) == 2 and len({i["selection"]["identity"] for i in items}) == 2
        chosen = next(i for i in items if i["selection"]["identity"] == tool["toolId"])
        assert (
            chosen["selection"]["revision"] == draft["revisionId"]
            and chosen["draftRevisionId"] == draft["revisionId"]
            and chosen["publishedRevisionId"] is None
        )
        cap_page = client.get(DISCOVERY, params=dict(kind="CAPABILITY")).json()[
            "result"
        ]
        assert cap_page["available"] and len(cap_page["items"]) == 1
        cap_selected = cap_page["items"][0]
        assert (
            cap_selected["selection"]["revision"] == definition.revision_id
            and cap_selected["draftRevisionId"] == definition.revision_id
        )
        assert counts() == before
        # A metadata listing did not grant either resource body.
        assert (
            client.get(tpath, params={"revision": draft["revisionId"]}).status_code
            == 404
        )
        assert client.get(cpath).status_code == 404
        bad = client.post(
            ACCESS,
            headers={"origin": "https://console.example"},
            json={**chosen["selection"], "commandKey": "discovery-invalid-csrf"},
        )
        assert bad.status_code == 403 and counts() == before
        prep(chosen["selection"], "discovery-click-tool-read")
        r = client.get(tpath, params={"revision": draft["revisionId"]})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["publishedRevisionId"] == tool["revisionId"]
        prep(cap_selected["selection"], "discovery-click-cap-read")
        assert client.get(cpath).status_code == 200
        # Exercise actual publication rows as well as draft/null-head shapes.
        cap_ref = cap_selected["selection"]
        cap_preview = client.get(cpath + "/publication-preview").json()["result"]
        prep({**cap_ref, "action": "REVIEW_PUBLISH"}, "discovery-cap-publish-right")
        r = client.post(
            cpath + "/publication",
            headers=headers,
            json=dict(
                expectedVersion=1,
                digest=cap_ref["digest"],
                impactDigest=cap_preview["impactDigest"],
                commandId="discovery-cap-publish",
                reason="Definition-only fixture publication",
            ),
        )
        assert r.status_code == 201, r.text
        for action in ["VALIDATE", "PUBLISH"]:
            prep({**chosen["selection"], "action": action}, "new-head-" + action)
            r = client.post(
                tpath + "/commands",
                headers=headers,
                json=dict(
                    action=action.lower(),
                    commandId="discovery-new-head-" + action,
                    expectedVersion=3,
                    revisionId=draft["revisionId"],
                    digest=draft["digest"],
                ),
            )
            assert r.status_code == 200, r.text
        published_before = counts()
        cap_published = client.get(DISCOVERY, params=dict(kind="CAPABILITY")).json()[
            "result"
        ]
        assert (
            cap_published["items"][0]["publishedRevisionId"] == definition.revision_id
        )
        assert cap_published["items"][0]["draftRevisionId"] is None
        tool_published = client.get(DISCOVERY, params=dict(kind="TOOL")).json()[
            "result"
        ]
        published_item = next(
            i
            for i in tool_published["items"]
            if i["selection"]["identity"] == tool["toolId"]
        )
        assert published_item["publishedRevisionId"] == draft["revisionId"]
        assert published_item["draftRevisionId"] is None
        assert counts() == published_before
        saved = m.manager.policy
        m.manager.policy = saved.model_copy(
            update={
                "workScopes": tuple(
                    s.model_copy(update={"expiresAt": future - timedelta(seconds=1)})
                    for s in scopes
                )
            }
        )
        last = counts()
        r = client.get(DISCOVERY, params=dict(kind="TOOL")).json()["result"]
        assert (
            not r["available"]
            and r["items"] == []
            and not r["pageScanComplete"]
            and counts() == last
        )
        m.manager.policy = saved
