# ruff: noqa: F401,F811,E501 -- Disposable PG fixture dependencies and exact owner assertions.
"""Arbitrary-name real creator maintenance; no invented Tool validate scope."""

import base64
import json
from dataclasses import replace

import pytest
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import GrantSource
from agent_console.browser_session_application import StaticGenerationAuthenticator
from agent_console.business_capability import (
    BindingKind,
    CapabilityBinding,
    FixedReference,
)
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


@pytest.mark.parametrize(
    "exact_tool_rules",
    [False, True],
    ids=["missing-exact-rules", "complete-exact-rules"],
)
def test_nonprefix_real_creator_capability_publish_and_tool_prerequisite(
    maintenance, exact_tool_rules
):
    m = maintenance
    user = replace(
        m.gen.credentials[0],
        grants=tuple(
            x
            for x in m.gen.credentials[0].grants
            if x.grant.action not in {"IMPORT", "CREATE"}
        ),
    )
    # Preserve the current missing-rule boundary and separately verify the normal
    # exact-rule successor. Neither branch substitutes a whole-scope grant.
    gen = replace(
        m.gen,
        credentials=(user, m.gen.credentials[1]),
        requestability=(
            *(
                r
                for r in m.gen.requestability
                if exact_tool_rules
                or not (r.owner == "TOOL" and r.action in {"VALIDATE", "REVISE"})
            ),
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
    m.manager.policy = m.manager.policy.model_copy(update={"workScopes": scopes})
    with TestClient(m.app, base_url="https://console.example") as client:
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)

        def prepare(body, key):
            r = client.post(ACCESS, headers=headers, json={**body, "commandKey": key})
            assert r.status_code == 200, r.text
            return r.json()["result"]

        prepare(
            dict(kind="TOOL", action="IMPORT", identity="tool:collection"),
            "ordinary-import-role",
        )
        source = {
            "openapi": "3.0.3",
            "info": {"title": "日常字段读取", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/read": {
                    "get": {
                        "operationId": "ordinary_read_fields",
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
                selected=["ordinary_read_fields"],
                effects={"ordinary_read_fields": "read-only"},
                expectedVersions={},
                commandId="ordinary-no-prefix-import",
            ),
        )
        assert r.status_code == 200, r.text
        t = r.json()["result"]["items"][0]
        tool = dict(
            kind="TOOL",
            action="READ",
            identity=t["toolId"],
            revision=t["revisionId"],
            digest=t["digest"],
            expectedVersion=1,
        )
        blocked = client.get(PROBE, params=tool).json()["result"]
        assert (
            not blocked["available"]
            and blocked["reasonCode"] == "MAINTENANCE_SCOPE_DENIED"
        )
        # Only the explicitly enabled Root-controlled server scope changes;
        # original actor/source receipts, names and immutable tuples do not.
        scopes = tuple(
            s.model_copy(update={"allowCreatedResourceMaintenance": True})
            for s in scopes
        )
        m.manager.policy = m.manager.policy.model_copy(update={"workScopes": scopes})
        assert client.get(PROBE, params=tool).json()["result"]["available"]
        prepare(tool, "ordinary-tool-read")
        for action in (
            ["VALIDATE", "TEST", "PUBLISH"] if exact_tool_rules else ["TEST", "PUBLISH"]
        ):
            prepare(
                {**tool, "action": action, "expectedVersion": t["aggregateVersion"]},
                "ordinary-tool-" + action,
            )
            r = client.post(
                ROOT + "/tool-definitions/" + t["toolId"] + "/commands",
                headers=headers,
                json=dict(
                    action=action.lower(),
                    commandId="ordinary-tool-owner-" + action,
                    expectedVersion=t["aggregateVersion"],
                    revisionId=t["revisionId"],
                    digest=t["digest"],
                    **(
                        dict(
                            testName="truthful-no-executor",
                            input={},
                            expectedOutput={"ok": True},
                        )
                        if action == "TEST"
                        else {}
                    ),
                ),
            )
            if action == "TEST":
                assert r.status_code == 200, r.text
                assert r.json()["result"]["testResult"]["status"] == "NOT_EXECUTED"
            elif not exact_tool_rules:
                assert (
                    r.status_code != 200
                    and r.json()["reasonCode"] == "TOOL_VALIDATION_REQUIRED"
                )
            if exact_tool_rules:
                assert r.status_code == 200, r.text
                t = r.json()["result"]["items"][0]
        validate = client.get(
            PROBE,
            params={
                **tool,
                "action": "VALIDATE",
                "expectedVersion": t["aggregateVersion"],
            },
        ).json()["result"]
        assert (
            validate["available"]
            if exact_tool_rules
            else (
                not validate["available"]
                and validate["reasonCode"] == "GRANT_REQUEST_NOT_FOUND"
            )
        )
        prepare(
            dict(
                kind="CAPABILITY",
                action="CREATE",
                identity="business-capability:collection",
            ),
            "ordinary-cap-create-role",
        )
        e = m.employee
        definition = replace(
            capability(),
            scope=m.a.e.scope,
            capability_id="capability:daily-handover",
            revision_id="capability-revision:daily-handover",
            title="日常交接检查能力",
            bindings=(
                CapabilityBinding(
                    BindingKind.EMPLOYEE,
                    FixedReference(e.resource_id, e.revision_id, e.digest),
                    "资料整理",
                ),
            ),
        )
        r = client.post(
            ROOT + "/business-capabilities",
            headers=headers,
            json=dict(
                revision=definition.canonical_record(),
                expectedVersion=0,
                commandId="ordinary-no-prefix-cap-create",
            ),
        )
        assert r.status_code == 201, r.text
        c = r.json()["result"]
        cap = dict(
            kind="CAPABILITY",
            action="REVIEW_PUBLISH",
            identity=definition.capability_id,
            revision=definition.revision_id,
            digest=c["digest"],
            expectedVersion=1,
        )
        assert client.get(PROBE, params=cap).json()["result"]["available"]
        prepare(cap, "ordinary-no-prefix-review")
        path = (
            ROOT
            + "/business-capabilities/"
            + definition.capability_id
            + "/revisions/"
            + definition.revision_id
        )
        preview = client.get(path + "/publication-preview")
        assert preview.status_code == 200, preview.text
        v = preview.json()["result"]
        r = client.post(
            path + "/publication",
            headers=headers,
            json=dict(
                expectedVersion=v["aggregateVersion"],
                digest=v["revisionDigest"],
                impactDigest=v["impactDigest"],
                commandId="ordinary-no-prefix-cap-publish",
                reason="仅定义验证;不代表业务接受",
            ),
        )
        assert r.status_code == 201, r.text
        assert client.get(path).json()["result"]["state"] == "PUBLISHED"
        with m.a.repository.pool.connection() as conn:
            assert conn.execute(
                "SELECT count(*) n FROM tool_definition.receipts WHERE result->>'commandKind'='PUBLISH'"
            ).fetchone()["n"] == (1 if exact_tool_rules else 0)
            assert (
                conn.execute(
                    "SELECT count(*) n FROM business_capability.publications"
                ).fetchone()["n"]
                == 1
            )
