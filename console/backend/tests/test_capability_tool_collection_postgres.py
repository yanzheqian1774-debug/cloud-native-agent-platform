# ruff: noqa: F401,F811 -- Imported disposable PG fixtures and exact owner assertions.
"""New initial collection role only; no rerun of exact-maintenance lifecycle."""

import base64
import json
from dataclasses import replace
from datetime import timedelta

from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import GrantSource
from agent_console.browser_session_application import StaticGenerationAuthenticator
from agent_console.business_capability import (
    BindingKind,
    CapabilityBinding,
    FixedReference,
)
from agent_console.grant_administration_application import GrantDecisionCommand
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

PROBE = ROOT + "/capability-tool-maintenance/capabilities"


def test_new_author_collection_prepare_create_import_expiry_and_rejection(maintenance):
    m = maintenance
    user = replace(
        m.gen.credentials[0],
        grants=tuple(
            x
            for x in m.gen.credentials[0].grants
            if x.grant.action not in {"IMPORT", "CREATE"}
        ),
    )
    gen = replace(
        m.gen,
        credentials=(user, m.gen.credentials[1]),
        requestability=(
            *m.gen.requestability,
            RequestabilityRule("TOOL", "IMPORT", "tool:", "MAINT_WRITE"),
            RequestabilityRule(
                "BUSINESS_CAPABILITY", "CREATE", "business-capability:", "MAINT_WRITE"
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
                "actions": (*s.actions, ("IMPORT" if s.kind == "TOOL" else "CREATE")),
                "collectionAuthoringActions": (
                    ("IMPORT" if s.kind == "TOOL" else "CREATE"),
                ),
            }
        )
        for s in m.manager.policy.workScopes
    )
    m.manager.policy = m.manager.policy.model_copy(
        update={"workScopes": scopes, "grantTTLSeconds": 60}
    )
    with TestClient(m.app, base_url="https://console.example") as client:
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        assert client.get(ROOT + "/tool-definitions/import-access").status_code == 404

        def count():
            with m.a.repository.pool.connection() as c:
                return c.execute(
                    "SELECT count(*) n FROM authorization_admin.grant_requests"
                ).fetchone()["n"]

        selections = [
            dict(kind="TOOL", action="IMPORT", identity="tool:collection"),
            dict(
                kind="CAPABILITY",
                action="CREATE",
                identity="business-capability:collection",
            ),
        ]
        before = count()
        for i, selection in enumerate(selections):
            value = client.get(PROBE, params=selection)
            assert value.status_code == 200, value.text
            data = value.json()["result"]
            assert data["available"] and not data["authorized"]
            assert (
                data["selection"]["revision"]
                is data["selection"]["digest"]
                is data["selection"]["expectedVersion"]
                is None
            )
            wrong = client.get(
                PROBE, params={**selection, "revision": "nonexistent-future-object"}
            )
            assert wrong.status_code == 422
            assert count() == before + i
            prepared = client.post(
                ACCESS,
                headers=headers,
                json={**selection, "commandKey": "collection-explicit-" + str(i)},
            )
            assert prepared.status_code == 200, prepared.text
            assert (
                prepared.json()["result"]["issuer"] == gen.credentials[1].principal_id
            )
        assert client.get(ROOT + "/tool-definitions/import-access").status_code == 200
        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-collection", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/read": {
                    "get": {
                        "operationId": "C-CAP-collection",
                        "parameters": [],
                        "responses": {
                            "200": {
                                "description": "result",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"ok": {"type": "boolean"}},
                                        }
                                    }
                                },
                            }
                        },
                    }
                }
            },
        }
        r = client.post(
            ROOT + "/tool-definitions/imports",
            headers=headers,
            json=dict(
                kind="API",
                contentBase64=base64.b64encode(json.dumps(source).encode()).decode(),
                selected=["C-CAP-collection"],
                effects={"C-CAP-collection": "read-only"},
                expectedVersions={},
                commandId="collection-normal-import-once",
            ),
        )
        assert r.status_code == 200, r.text
        e = m.employee
        definition = replace(
            capability(),
            scope=m.a.e.scope,
            capability_id="capability:collection-new",
            revision_id="capability-revision:collection-new",
            title="C-CAP-collection new author",
            bindings=(
                CapabilityBinding(
                    BindingKind.EMPLOYEE,
                    FixedReference(e.resource_id, e.revision_id, e.digest),
                    "承担资料整理",
                ),
            ),
        )
        r = client.post(
            ROOT + "/business-capabilities",
            headers=headers,
            json=dict(
                revision=definition.canonical_record(),
                expectedVersion=0,
                commandId="collection-normal-create-once",
            ),
        )
        assert r.status_code == 201, r.text
        # Expired 60-second lease can be normally renewed under still-live role;
        # no role/issuer/global deadline is extended and no business command replays.
        original_clock = m.g.clock
        future = original_clock() + timedelta(seconds=120)
        m.g.clock = lambda: future
        value = client.get(PROBE, params=selections[0]).json()["result"]
        assert value["available"] and not value["authorized"]
        renewed = client.post(
            ACCESS,
            headers=headers,
            json={**selections[0], "commandKey": "collection-new-user-intent-renew"},
        )
        assert renewed.status_code == 200, renewed.text
        assert count() == before + 3
        current_policy = m.manager.policy
        m.manager.policy = current_policy.model_copy(
            update={
                "workScopes": tuple(
                    s.model_copy(update={"expiresAt": future - timedelta(seconds=1)})
                    for s in scopes
                )
            }
        )
        assert not client.get(PROBE, params=selections[0]).json()["result"]["available"]
        assert (
            client.post(
                ACCESS,
                headers=headers,
                json={**selections[0], "commandKey": "expired-role-must-not-renew"},
            ).status_code
            != 200
        )
        assert count() == before + 3
        m.manager.policy = current_policy
        req = client.post(
            ROOT + "/authorization/grant-requests",
            headers={**headers, "Idempotency-Key": "collection-explicit-rejection"},
            json=dict(
                schemaVersion="exact-grant-request.v1",
                purpose="MAINT_WRITE",
                requestedGrants=[
                    dict(owner="TOOL", action="IMPORT", resource="tool:collection")
                ],
                continuationIds=[],
            ),
        )
        assert req.status_code == 202, req.text
        issuer = m.manager.policy.authenticate(m.g, m.a.subject)
        m.g.decide_request(
            issuer,
            GrantDecisionCommand(
                req.json()["requestId"],
                False,
                "ASSIGNED_BUSINESS_DUTY",
                "POLICY",
                "collection-role-rejected",
                None,
                None,
                "collection-rejection-decision",
            ),
        )
        baseline = count()
        value = client.get(PROBE, params=selections[0]).json()["result"]
        assert not value["available"] and not value["authorized"]
        assert (
            client.post(
                ACCESS,
                headers=headers,
                json={
                    **selections[0],
                    "commandKey": "collection-do-not-override-denial",
                },
            ).status_code
            != 200
        )
        assert count() == baseline
        m.g.clock = original_clock
