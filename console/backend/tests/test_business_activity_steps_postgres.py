# ruff: noqa: F401 -- Disposable normal factory fixture dependencies.
"""Real persisted steps, exact binding validation and historical publication."""

import base64
import json
from dataclasses import replace

import pytest
from agent_console.authority_configuration import StaticGrant
from agent_console.authority_contracts import ExactGrant, GrantSource
from agent_console.browser_session_application import StaticGenerationAuthenticator
from agent_console.business_process_definition import BusinessProcessContent
from agent_console.business_process_postgres import PostgresBusinessProcessRepository
from agent_console.business_process_publication_postgres import (
    BusinessProcessPublicationRepository,
)
from agent_console.business_process_relation_withdrawals import (
    BusinessRelationWithdrawalRepository,
)
from agent_console.business_process_relations_postgres import (
    BusinessProcessRelationRepository,
)
from fastapi.testclient import TestClient
from test_business_activity_steps import step_content
from test_business_process_definition import architecture, content
from test_capability_tool_maintenance_postgres import (
    ACCESS,
    MIGRATIONS,
    ROOT,
    automation,
    case,
    login,
    maintenance,
    repository,
    services,
    unsafe_headers,
)

BP = ROOT + "/business-processes"


@pytest.fixture
def steps_factory(request, monkeypatch):
    a = request.getfixturevalue("automation")
    for cls, version in [
        (PostgresBusinessProcessRepository, "0056_business_process.sql"),
        (BusinessProcessPublicationRepository, "0057_business_process_publication.sql"),
        (BusinessProcessRelationRepository, "0058_business_capability_relations.sql"),
        (
            BusinessRelationWithdrawalRepository,
            "0059_business_relation_withdrawals.sql",
        ),
    ]:
        cls(a.repository.pool).migrate(MIGRATIONS / version)
    monkeypatch.setenv("BUSINESS_PROCESS_DEFINITIONS_ENABLED", "true")
    m = request.getfixturevalue("maintenance")
    # Explicit isolated authoring-role basis. This is fixture configuration, not
    # a Main role mutation or SQL-manufactured effective grant.
    roles = [
        ExactGrant("BUSINESS_PROCESS", a, t)
        for a, t in [
            ("REVISE", "business-process:architecture"),
            ("READ", "business-process:architecture"),
            ("CREATE", "business-process:collection"),
            ("LIST", "business-process:collection"),
            ("READ_SCOPE", "business-process:collection"),
            ("MAINTAIN_SCOPE", "business-process:collection"),
            ("PUBLISH", "business-process:collection"),
        ]
    ]
    user = replace(
        m.gen.credentials[0],
        grants=(
            *m.gen.credentials[0].grants,
            *(StaticGrant(g, GrantSource.BROWSER_BOOTSTRAP) for g in roles),
        ),
    )
    gen = replace(m.gen, credentials=(user, m.gen.credentials[1]))
    m.g._generation_provider = lambda: gen
    m.g.authorization._generation_provider = lambda: gen
    m.a.adapter.controller.generation = gen
    m.sessions.authenticator = StaticGenerationAuthenticator(
        gen, source=GrantSource.BROWSER_BOOTSTRAP
    )
    m.processes = PostgresBusinessProcessRepository(a.repository.pool)
    return m


def test_normal_owner_steps_save_publish_fresh_history_and_references(steps_factory):
    m = steps_factory
    with TestClient(m.app, base_url="https://console.example") as client:
        assert client.get(BP).status_code == 401
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)

        def owner(path, body, expected=200):
            r = client.post(path, headers=headers, json=body)
            assert r.status_code == expected, r.text
            return r.json()["result"]

        def prep(action, t, key):
            return owner(
                ACCESS,
                dict(
                    kind="TOOL",
                    action=action,
                    identity=t["toolId"],
                    revision=t["revisionId"],
                    digest=t["digest"],
                    expectedVersion=t["aggregateVersion"],
                    commandKey=key,
                ),
            )

        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-steps", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/fields": {
                    "get": {
                        "operationId": "C-CAP-steps-fields",
                        "responses": {
                            "200": {
                                "description": "fields",
                                "content": {
                                    "application/json": {"schema": {"type": "object"}}
                                },
                            }
                        },
                    }
                }
            },
        }
        tool = owner(
            ROOT + "/tool-definitions/imports",
            dict(
                kind="API",
                contentBase64=base64.b64encode(json.dumps(source).encode()).decode(),
                selected=["C-CAP-steps-fields"],
                effects={"C-CAP-steps-fields": "read-only"},
                expectedVersions={},
                commandId="steps-tool-import",
            ),
        )["items"][0]
        for action in ["VALIDATE", "PUBLISH"]:
            prep(action, tool, "steps-tool-" + action)
            result = owner(
                ROOT + "/tool-definitions/" + tool["toolId"] + "/commands",
                dict(
                    action=action.lower(),
                    commandId="steps-owner-" + action,
                    expectedVersion=1,
                    revisionId=tool["revisionId"],
                    digest=tool["digest"],
                ),
            )
        assert (
            result["validation"]["scope"] == "DEFINITION_CONTRACT_ONLY"
            and not result["validation"]["executionVerified"]
        )
        arch = owner(
            BP + "/commands",
            dict(
                kind="ARCHITECTURE",
                objectId="architecture",
                expectedVersion=0,
                commandId="steps-architecture",
                content=architecture().model_dump(mode="json"),
            ),
        )
        identity = "process:C-CAP-internal-steps"

        def save(record, version, key):
            return owner(
                BP + "/commands",
                dict(
                    kind="PROCESS",
                    objectId=identity,
                    expectedVersion=version,
                    commandId=key,
                    content=record,
                ),
            )

        def publish(v, key):
            return owner(
                BP + "/publications",
                dict(
                    objectId=identity,
                    revisionId=v["revisionId"],
                    digest=v["digest"],
                    expectedVersion=v["aggregateVersion"],
                    commandId=key,
                ),
            )

        old = save(content().model_dump(mode="json"), 0, "steps-legacy-create")
        publish(old, "steps-legacy-publish")
        old_read = client.get(
            BP + "/" + identity, params={"revision": old["revisionId"]}
        ).json()["result"]
        record = step_content().model_dump(mode="json")
        resource = record["activities"][1]["resources"][0]
        resource["reference"] = dict(
            resource_id=tool["toolId"],
            revision_id=tool["revisionId"],
            digest=tool["digest"],
        )
        e = m.employee
        resource_employee = dict(
            binding_id="binding:analyst",
            kind="EMPLOYEE",
            reference=dict(
                resource_id=e.resource_id, revision_id=e.revision_id, digest=e.digest
            ),
            purpose="Explain known field gaps; retain human review",
        )
        record["activities"][1]["resources"].append(resource_employee)
        ai = dict(
            step_id="step:ai",
            name="Explain known gaps",
            processing_type="AI",
            responsible_role=None,
            inputs=["Known gaps"],
            outputs=["Suggestions with sources"],
            completion_conditions=["Unknowns retained"],
            failure_handling="Retain deterministic field checks and ask reviewer",
            failure_handoff_id=None,
            resource_binding_ids=["binding:analyst"],
        )
        record["activities"][1]["steps"].insert(1, ai)
        record["activities"][0].update(
            support_mode="SYSTEM",
            support_summary="Read-only source collection",
            resources=[dict(resource, binding_id="binding:source")],
            steps=[
                dict(
                    step_id="step:collect",
                    name="Read supplied fields",
                    processing_type="SYSTEM",
                    inputs=["Authorized source"],
                    outputs=["Source records"],
                    completion_conditions=["Source is explicit"],
                    failure_handling="Ask source owner",
                    resource_binding_ids=["binding:source"],
                )
            ],
        )
        record = BusinessProcessContent.model_validate(record).model_dump(mode="json")
        # A wrong exact digest is rejected before any new revision/receipt exists.
        with m.a.repository.pool.connection() as c:
            before = c.execute(
                "SELECT count(*) n FROM business_process.receipts"
            ).fetchone()["n"]
        bad = json.loads(json.dumps(record))
        bad["activities"][1]["resources"][0]["reference"]["digest"] = "0" * 64
        r = client.post(
            BP + "/commands",
            headers=headers,
            json=dict(
                kind="PROCESS",
                objectId=identity,
                expectedVersion=1,
                commandId="steps-reject-digest",
                content=bad,
            ),
        )
        assert r.status_code == 409, r.text
        with m.a.repository.pool.connection() as c:
            assert (
                c.execute(
                    "SELECT count(*) n FROM business_process.receipts"
                ).fetchone()["n"]
                == before
            )
        no_csrf = client.post(
            BP + "/commands",
            json=dict(
                kind="PROCESS",
                objectId=identity,
                expectedVersion=1,
                commandId="steps-no-csrf",
                content=record,
            ),
            headers={"origin": "https://console.example"},
        )
        assert no_csrf.status_code == 403
        new = save(record, 1, "steps-real-definition")
        pub = publish(new, "steps-real-publish")
        assert (
            pub["state"] == "PUBLISHED"
            and pub["contentVersion"] == 2
            and not pub["executionAuthorized"]
        )
        path = BP + "/" + identity
        fresh = client.get(path, params={"revision": new["revisionId"]})
        assert fresh.status_code == 200, fresh.text
        result = fresh.json()["result"]
        assert result["record"]["content"] == record
        assert result["definitionValidation"]["status"] == "COMPLETE"
        assert {
            s["processing_type"]
            for a in result["record"]["content"]["activities"]
            for s in a.get("steps", [])
        } == {"SYSTEM", "RULE", "AI", "HUMAN"}
        details = result["referenceDetails"]["items"]
        assert len(details) == 3 and all(v["status"] == "AVAILABLE" for v in details)
        assert {x["kind"] for x in details} == {"tool", "employee"}
        old_again = client.get(path, params={"revision": old["revisionId"]}).json()[
            "result"
        ]
        assert (
            old_again["digest"] == old["digest"]
            and old_again["record"] == old_read["record"]
        )
        assert all(
            "steps" not in a for a in old_again["record"]["content"]["activities"]
        )
        # Content reads survive a fresh normal session; no static UI-only steps.
        client.cookies.clear()
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        again = client.get(path, params={"revision": new["revisionId"]})
        assert again.status_code == 200, again.text
        assert again.json()["result"]["record"]["content"] == record
        # Resource-only activities must still revalidate publication. A new
        # un-published Tool revision cannot be signed as a published dependency.
        prep("REVISE", {**tool, "aggregateVersion": 2}, "steps-tool-draft-right")
        draft = owner(
            ROOT + "/tool-definitions/" + tool["toolId"] + "/commands",
            dict(
                action="successor",
                commandId="steps-unpublished-tool",
                expectedVersion=2,
                revisionId=tool["revisionId"],
                digest=tool["digest"],
            ),
        )["items"][0]
        prep("READ", draft, "steps-unpublished-read")
        unpub = json.loads(json.dumps(record))
        for activity in unpub["activities"]:
            for binding in activity["resources"]:
                if binding["kind"] == "TOOL":
                    binding["reference"]["revision_id"] = draft["revisionId"]
        pending = save(unpub, 2, "steps-unpublished-definition")
        r = client.post(
            BP + "/publications",
            headers=headers,
            json=dict(
                objectId=identity,
                revisionId=pending["revisionId"],
                digest=pending["digest"],
                expectedVersion=3,
                commandId="steps-unpublished-reject",
            ),
        )
        assert r.status_code == 409, r.text
        restored = save(record, 3, "steps-restore-fixed-published")
        publish(restored, "steps-restored-publish")
        final = client.get(path, params={"revision": restored["revisionId"]})
        assert final.status_code == 200, final.text
        assert final.json()["result"]["record"]["content"] == record
        m.steps_evidence = dict(
            processId=identity,
            old=old,
            firstSteps=new,
            current=restored,
            architecture=arch,
            content=record,
            tool=tool,
            employee=resource_employee["reference"],
            freshReadback=final.json()["result"],
        )
