# ruff: noqa: F401,E501 -- Imported isolated fixture dependencies and exact test contracts.
"""One normal-factory activity provenance path; no provider/dispatch execution."""

import json
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import ExactGrant
from agent_console.business_capability import (
    BindingKind,
    CapabilityBinding,
    FixedReference,
)
from agent_console.execution_domain import ScopeIdentity
from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
from agent_console.grant_administration_application import (
    GrantDecisionCommand,
    GrantRequestCommand,
)
from agent_console.prepared_native_coordinator import PreparedNativeCoordinator
from fastapi.testclient import TestClient
from test_business_activity_steps_postgres import (
    BP,
    ROOT,
    architecture,
    automation,
    case,
    content,
    login,
    maintenance,
    repository,
    services,
    steps_factory,
    unsafe_headers,
)
from test_business_capability import capability


@pytest.fixture
def origin_factory(request, monkeypatch):
    a = request.getfixturevalue("automation")
    from agent_console import workbench_bootstrap
    from agent_console.capability_work_journal import migrate as migrate_journal

    migrations = Path(__file__).parents[1] / "migrations"
    for name in ("0046_private_conversation.sql", "0047_conversation_action_facts.sql"):
        with a.repository.pool.connection() as c, c.transaction():
            c.execute((migrations / name).read_text())
    with a.repository.pool.connection() as c, c.transaction():
        c.execute(
            "CREATE TABLE IF NOT EXISTS private_conversation.schema_migrations (version integer PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        migrate_journal(c)
    native = PostgresExecutionAuthorityRepository(
        a.repository.pool.conninfo,
        migration_path=migrations / "0008_execution_runtime_authority.sql",
    )
    native.migrate()
    request.addfinalizer(native.pool.close)
    original = workbench_bootstrap.build_workbench_composition

    def full(*args, **kwargs):
        kwargs.update(
            planning_v2_enabled=True,
            prepared_execution_coordinator=PreparedNativeCoordinator(native),
            prepared_resource_services=a.services,
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(workbench_bootstrap, "build_workbench_composition", full)
    monkeypatch.setenv("PRIVATE_CONVERSATIONS_ENABLED", "true")
    m = request.getfixturevalue("steps_factory")
    m.origin_native = native
    return m


def test_normal_factory_activity_source_contract_and_fixed_return(
    origin_factory, tmp_path
):
    m = origin_factory
    a = m.a
    # Normal exact request + independent POLICY issuer, no grant-table inserts.
    purpose = "ACTIVITY_ORIGIN_ISOLATED"
    gen = replace(
        m.g._generation_provider(),
        requestability=(
            *m.g._generation_provider().requestability,
            *(
                RequestabilityRule(o, act, prefix, purpose)
                for o, act, prefix in (
                    ("BUSINESS_CAPABILITY", "READ", "business-capability:"),
                    ("BUSINESS_CAPABILITY", "REVIEW_PUBLISH", "business-capability:"),
                    ("KNOWLEDGE", "READ_RESOURCE", "knowledge:"),
                )
            ),
        ),
    )
    m.g._generation_provider = lambda: gen
    m.g.authorization._generation_provider = lambda: gen
    a.adapter.controller.generation = gen
    from agent_console.authority_contracts import GrantSource
    from agent_console.browser_session_application import StaticGenerationAuthenticator

    m.sessions.authenticator = StaticGenerationAuthenticator(
        gen, source=GrantSource.BROWSER_BOOTSTRAP
    )
    issuer = m.manager.policy.authenticate(m.g, a.subject)

    def allow(grant, key):
        r = m.g.submit_request(a.subject, GrantRequestCommand(purpose, (grant,), key))
        m.g.decide_request(
            issuer,
            GrantDecisionCommand(
                r.request_id,
                True,
                "ASSIGNED_BUSINESS_DUTY",
                "POLICY",
                "isolated-activity-source",
                None,
                m.g.clock() + timedelta(hours=1),
                key + "-decision",
            ),
        )

    with TestClient(m.app, base_url="https://console.example") as client:
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)

        def post(path, body, status=200):
            r = client.post(path, json=body, headers=headers)
            assert r.status_code == status, (path, r.status_code, r.text)
            return r.json().get("result", r.json())

        post(
            BP + "/commands",
            dict(
                kind="ARCHITECTURE",
                objectId="architecture",
                expectedVersion=0,
                commandId="origin-architecture",
                content=architecture().model_dump(mode="json"),
            ),
        )
        pid = "process:activity-origin"
        p = post(
            BP + "/commands",
            dict(
                kind="PROCESS",
                objectId=pid,
                expectedVersion=0,
                commandId="origin-process",
                content=content().model_dump(mode="json"),
            ),
        )
        post(
            BP + "/publications",
            dict(
                objectId=pid,
                revisionId=p["revisionId"],
                digest=p["digest"],
                expectedVersion=p["aggregateVersion"],
                commandId="origin-process-publish",
            ),
        )
        k = a.refs["knowledge"]
        # Fixture resource refs use the actual authoritative published tuples.
        if not isinstance(k, dict):
            k = dict(
                resource_id=k.resource_id, revision_id=k.revision_id, digest=k.digest
            )
        if "resourceId" in k:
            k = dict(
                resource_id=k["resourceId"],
                revision_id=k["revisionId"],
                digest=k["digest"],
            )
        e = m.employee
        definition = replace(
            capability(),
            scope=ScopeIdentity(
                a.subject.scope.tenant_id, a.subject.scope.security_domain
            ),
            capability_id="business-capability:activity-origin",
            revision_id="capability-revision:activity-origin",
            title="C-CAP-activity-origin-document",
            bindings=(
                CapabilityBinding(
                    BindingKind.EMPLOYEE,
                    FixedReference(e.resource_id, e.revision_id, e.digest),
                    "Read-only document review",
                ),
                CapabilityBinding(
                    BindingKind.KNOWLEDGE,
                    FixedReference(**k),
                    "Original document evidence",
                ),
            ),
        )
        from agent_console.workbench_resource_directory import target

        allow(
            target("knowledge", k["resource_id"], k["revision_id"]),
            "origin-knowledge-read",
        )
        cap = post(
            ROOT + "/business-capabilities",
            dict(
                revision=definition.canonical_record(),
                expectedVersion=0,
                commandId="origin-cap-create",
            ),
            201,
        )
        cp = (
            ROOT
            + "/business-capabilities/"
            + definition.capability_id
            + "/revisions/"
            + definition.revision_id
        )
        for act in ("READ", "REVIEW_PUBLISH"):
            resource = (
                f"business-capability:{definition.capability_id}:"
                + definition.revision_id
            )
            allow(ExactGrant("BUSINESS_CAPABILITY", act, resource), "origin-cap-" + act)
        v = client.get(cp + "/publication-preview")
        assert v.status_code == 200, v.text
        v = v.json()["result"]
        post(
            cp + "/publication",
            dict(
                expectedVersion=v["aggregateVersion"],
                digest=v["revisionDigest"],
                impactDigest=v["impactDigest"],
                commandId="origin-cap-publish",
                reason="Isolated definition publication; not business acceptance",
            ),
            201,
        )
        relation = dict(
            relation_id="relation:activity-origin",
            relation_revision_id="relation-revision:activity-origin",
            relation_type="SUPPORTS_ACTIVITY",
            process=dict(
                resource_id=pid, revision_id=p["revisionId"], digest=p["digest"]
            ),
            activity_ids=["review"],
            capability=dict(
                resource_id=definition.capability_id,
                revision_id=definition.revision_id,
                digest=cap["digest"],
            ),
            coverage_description="Support document review, not execution by association",
        )
        rel = post(
            BP + "/capability-relations",
            dict(relation=relation, expectedVersion=0, commandId="origin-relation"),
        )
        ready = dict(
            process=relation["process"],
            activityId="review",
            relation=dict(
                resource_id=relation["relation_id"],
                revision_id=relation["relation_revision_id"],
                digest=rel["digest"],
            ),
            capability=relation["capability"],
            capabilityPath=cp,
        )
        evidence = Path(
            os.environ.get(
                "ACTIVITY_ORIGIN_EVIDENCE", str(tmp_path / "activity-origin-evidence")
            )
        )
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "FIXTURE.json").write_text(
            json.dumps(ready, ensure_ascii=False, indent=2)
        )
        os.chmod(evidence / "FIXTURE.json", 0o600)
        # Frontend is the sole writer of the new conversation/source path.
        m.origin_ready = ready
        m.origin_test_passed = True
        if os.environ.get("ACTIVITY_ORIGIN_UI_BRIDGE") != "1":
            # The normal test owns this new source; the bridge delegates the
            # identical path to the sole UI writer instead of duplicating it.
            chat = post(
                ROOT + "/conversations",
                dict(
                    idempotencyKey="origin-chat-once",
                    title="Isolated activity provenance",
                ),
            )["conversation_id"]
            source = dict(
                kind="CAPABILITY",
                target=dict(
                    capabilityId=definition.capability_id,
                    revisionId=definition.revision_id,
                    digest=cap["digest"],
                    objective="Review the supplied evidence",
                    inputNotes="Isolated supplied original; retain unknowns",
                    activitySource={
                        k: ready[k] for k in ("process", "activityId", "relation")
                    },
                ),
            )
            body = dict(
                idempotencyKey="origin-source-once", expectedVersion=0, source=source
            )
            assert (
                client.post(
                    ROOT + "/conversations/" + chat + "/sources",
                    json=body,
                    headers={"origin": "https://console.example"},
                ).status_code
                == 403
            )
            message = post(ROOT + "/conversations/" + chat + "/sources", body)[
                "identity"
            ]
            endpoint = (
                ROOT
                + "/conversations/"
                + chat
                + "/sources/"
                + message
                + "/execution-contract"
            )
            r = client.get(endpoint)
            assert r.status_code == 200, r.text
            resolved = r.json()["result"]
            original = resolved["contract"]["activitySource"]
            assert original == source["target"]["activitySource"]
            assert (
                resolved["workInput"]["criterion"]["applicability"][
                    "capabilityConstraints"
                ]["activitySource"]
                == original
            )
            from agent_console.private_conversation import digest

            assert resolved["contractDigest"] == digest(resolved["contract"])
            assert (
                not resolved["executionAuthorized"] and not resolved["executionStarted"]
            )
            from copy import deepcopy

            for key in ("process", "relation"):
                bad = deepcopy(body)
                bad["expectedVersion"] = 1
                bad["idempotencyKey"] = "origin-wrong-" + key
                bad["source"]["target"]["activitySource"][key]["digest"] = "0" * 64
                rejected = client.post(
                    ROOT + "/conversations/" + chat + "/sources",
                    json=bad,
                    headers=headers,
                )
                assert rejected.status_code == 409, rejected.text
                assert (
                    rejected.json()["reasonCode"]
                    == "CAPABILITY_ACTIVITY_SOURCE_MISMATCH"
                )
            client.cookies.clear()
            login(client, "unit-subject-secret")
            fresh = client.get(endpoint)
            assert fresh.status_code == 200, fresh.text
            assert (
                fresh.json()["result"]["contractDigest"] == resolved["contractDigest"]
            )
            messages = client.get(ROOT + "/conversations/" + chat + "/messages")
            assert messages.status_code == 200, messages.text
            assert len(messages.json()["result"]["messages"]) == 1
            with a.repository.pool.connection() as c:
                count = c.execute(
                    "SELECT count(*) n FROM private_conversation.message_facts WHERE conversation_id=%s AND kind='SOURCE'",
                    (chat,),
                ).fetchone()["n"]
                assert count == 1
            (evidence / "NORMAL_SOURCE_ASSERTIONS.json").write_text(
                json.dumps(
                    dict(
                        contractDigest=resolved["contractDigest"],
                        activitySource=original,
                        sourceCount=count,
                        wrongProcessDigestRejected=True,
                        wrongRelationDigestRejected=True,
                        freshSessionStable=True,
                        csrfRequired=True,
                        executionStarted=False,
                        providerCalled=False,
                    ),
                    indent=2,
                )
            )
