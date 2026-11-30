# ruff: noqa: F401,F811,E501 -- Imported disposable PG fixture dependencies and exact assertions.
"""New manager only: real normal issuer/UoW + actual browser session/CSRF."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from agent_console.authority_configuration import RequestabilityRule, StaticGrant
from agent_console.authority_contracts import AuthorityError, ExactGrant, GrantSource
from agent_console.browser_session_application import (
    BrowserSessionPolicy,
    BrowserSessionService,
    StaticGenerationAuthenticator,
)
from agent_console.business_capability import (
    BindingKind,
    CapabilityBinding,
    FixedReference,
)
from agent_console.business_capability_postgres import (
    PostgresBusinessCapabilityRepository,
)
from agent_console.business_capability_publication_postgres import (
    CapabilityPublicationRepository,
)
from agent_console.capability_tool_maintenance import MaintenanceAccess
from agent_console.capability_tool_maintenance_api import install_maintenance_access
from agent_console.capability_tool_maintenance_policy import (
    MaintenancePolicy,
    MaintenanceScope,
)
from agent_console.tool_definition_postgres import PostgresToolDefinitionRepository
from agent_console.workbench_bff import WorkbenchBffPolicy, create_workbench_bff
from agent_console.workbench_business_capability import (
    CapabilityReferences,
    CapabilityTargets,
    capability_operations,
)
from agent_console.workbench_pagination import WorkbenchCursorCodec
from agent_console.workbench_tool_definitions import (
    ToolDefinitionTargets,
    tool_definition_operations,
)
from fastapi.testclient import TestClient
from test_business_capability import capability
from test_plan_suggestion_v2 import repository
from test_planning_candidates_source_change import case
from test_prepared_resource_owners import services
from test_resource_automation import automation
from test_workbench_employee_commands_postgres import Controller, login, unsafe_headers

MIGRATIONS = Path(__file__).parents[1] / "migrations"
ROOT = "/api/workbench/v1"
ACCESS = ROOT + "/capability-tool-maintenance/access"


@pytest.fixture
def maintenance(automation, tmp_path, monkeypatch):
    a = automation
    g = a.automation.grants
    tools = PostgresToolDefinitionRepository(a.repository.pool)
    tools.migrate(MIGRATIONS / "0061_tool_definitions.sql")
    caps = PostgresBusinessCapabilityRepository(a.repository.pool)
    caps.migrate(MIGRATIONS / "0052_business_capability.sql")
    CapabilityPublicationRepository(a.repository.pool).migrate(
        MIGRATIONS / "0053_business_capability_publication.sql"
    )
    # Already normally published fixture employee; no manual grant INSERT.
    eref = a.e.p.semantics.requirements[0].selected
    if eref is None or not eref.resource_id.startswith("employee-definition:"):
        with a.repository.pool.connection() as c:
            row = c.execute(
                "SELECT definition_id,revision_id,digest FROM digital_employee_definition.revisions LIMIT 1"
            ).fetchone()
        raise AssertionError(("fixture employee reference missing", row))
    static = [
        ExactGrant("TOOL", "IMPORT", "tool:collection"),
        ExactGrant("TOOL", "LIST", "tool:collection"),
        ExactGrant("BUSINESS_CAPABILITY", "CREATE", "business-capability:collection"),
        ExactGrant(
            "EMPLOYEE", "READ", f"employee:{eref.resource_id}:{eref.revision_id}"
        ),
    ]
    user = replace(
        a.gen.credentials[0],
        authentication_source=GrantSource.BROWSER_BOOTSTRAP,
        grants=tuple(StaticGrant(x, GrantSource.BROWSER_BOOTSTRAP) for x in static),
    )
    gen = replace(
        a.gen,
        credentials=(user, a.gen.credentials[1]),
        requestability=a.gen.requestability
        + tuple(
            RequestabilityRule(owner, action, prefix, purpose)
            for owner, action, prefix, purpose in [
                *[("TOOL", x, "tool:", "MAINT_READ") for x in ("READ", "LIST")],
                *[
                    ("TOOL", x, "tool:", "MAINT_WRITE")
                    for x in ("REVISE", "VALIDATE", "TEST", "PUBLISH")
                ],
                ("BUSINESS_CAPABILITY", "READ", "business-capability:", "MAINT_READ"),
                (
                    "BUSINESS_CAPABILITY",
                    "REVISE",
                    "business-capability:",
                    "MAINT_WRITE",
                ),
                (
                    "BUSINESS_CAPABILITY",
                    "REVIEW_PUBLISH",
                    "business-capability:",
                    "MAINT_WRITE",
                ),
                ("EMPLOYEE", "READ", "employee:", "MAINT_READ"),
            ]
        ),
    )
    g._generation_provider = lambda: gen
    g.authorization._generation_provider = lambda: gen
    g.target_validator.additional += (ToolDefinitionTargets(), CapabilityTargets())
    a.adapter.controller = Controller(gen)
    p = MaintenancePolicy(
        enabled=True,
        policyId="isolated-ordinary",
        policyVersion="1",
        issuer=a.policy.issuer,
        credentialPath=a.policy.credentialPath,
        readPurpose="MAINT_READ",
        maintenancePurpose="MAINT_WRITE",
        workScopes=tuple(
            MaintenanceScope(
                namespace=a.subject.scope.tenant_id,
                securityDomain=a.subject.scope.security_domain,
                subject=a.subject.principal_id,
                kind=k,
                actions=acts,
                creatorNamePrefixes=("C-CAP-",),
                prepareSelectedDependencyReads=True,
                expiresAt=g.clock() + timedelta(hours=1),
            )
            for k, acts in (
                ("TOOL", ("READ", "REVISE", "VALIDATE", "TEST", "PUBLISH")),
                ("CAPABILITY", ("READ", "REVISE", "REVIEW_PUBLISH")),
            )
        ),
    )
    refs = CapabilityReferences(a.automation.employees, a.services, tools=tools)
    manager = MaintenanceAccess(p, g, tools, caps, refs)
    sessions = BrowserSessionService(
        a.authority,
        StaticGenerationAuthenticator(gen, source=GrantSource.BROWSER_BOOTSTRAP),
        BrowserSessionPolicy(
            login_nonce_lifetime=timedelta(minutes=5),
            idle_lifetime=timedelta(minutes=30),
            absolute_lifetime=timedelta(hours=2),
            csrf_lifetime=timedelta(minutes=10),
        ),
        csrf_signing_key=b"c" * 32,
        recovery_epoch=1,
    )
    # Use the normal whole-workbench composition factory and its new bootstrap
    # installer. Foundation construction is reused from the real fixture, not
    # replaced authorization/session/issuer implementations.
    from agent_console import capability_tool_maintenance_api as access_api
    from agent_console import workbench_bootstrap
    from agent_console.capability_catalogue_preferences import (
        migrate as migrate_preferences,
    )
    from agent_console.digital_employee_postgres import (
        PostgresDigitalEmployeeRepository,
    )
    from test_workbench_bootstrap import runtime_file

    with a.repository.pool.connection() as c:
        migrate_preferences(c)
    foundation = NS(
        generation_controller=a.adapter.controller,
        repository=a.authority,
        grants=g,
        sessions=sessions,
        continuation_owner=NS(signing_key=b"k" * 32),
        close=lambda: None,
    )
    monkeypatch.setattr(
        workbench_bootstrap,
        "build_authority_foundation",
        lambda *args, **kwargs: foundation,
    )
    captured = []
    original_install = access_api.install_maintenance_access

    def capture_manager(owner, authorizer):
        captured.append(owner)
        return original_install(owner, authorizer)

    monkeypatch.setattr(access_api, "install_maintenance_access", capture_manager)
    policy_path = tmp_path / "maintenance-policy.json"
    policy_path.write_text(p.model_dump_json())
    monkeypatch.setenv("CAPABILITY_TOOL_MAINTENANCE_POLICY", str(policy_path))
    monkeypatch.setenv("BUSINESS_CAPABILITIES_ENABLED", "true")
    monkeypatch.setenv("TOOL_DEFINITIONS_ENABLED", "true")
    database_url = a.repository.pool.conninfo

    def build_with_enabled(enabled, pin=None):
        import hashlib

        policy_path.write_text(
            p.model_copy(update={"enabled": enabled}).model_dump_json()
        )
        monkeypatch.setenv(
            "CAPABILITY_TOOL_MAINTENANCE_POLICY_SHA256",
            pin or hashlib.sha256(policy_path.read_bytes()).hexdigest(),
        )
        return workbench_bootstrap.build_workbench_composition(
            runtime_configuration_path=runtime_file(tmp_path, database_url),
            allowed_host="console.example",
            allowed_origin="https://console.example",
            owner_database_url=database_url,
            agent_database_url=database_url,
            business_problems=a.e.app,
            agent_definitions=a.services["agent"].repository,
            employee_definitions=a.automation.employees,
            digital_employees=PostgresDigitalEmployeeRepository(a.repository.pool),
        )

    composition = build_with_enabled(True)
    assert len(captured) == 1
    manager = captured[0]
    app = composition.application

    return NS(
        a=a,
        g=g,
        gen=gen,
        manager=manager,
        app=app,
        employee=eref,
        tools=tools,
        caps=caps,
        sessions=sessions,
        build=build_with_enabled,
    )


def test_real_browser_policy_issuer_exact_owner_chain_and_transaction_rollback(
    maintenance, monkeypatch
):
    import base64
    import json

    m = maintenance
    with TestClient(m.app, base_url="https://console.example") as client:
        assert (
            client.post(
                ACCESS,
                headers={"origin": "https://console.example"},
                json={"kind": "TOOL", "action": "LIST", "commandKey": "no-login"},
            ).status_code
            == 401
        )
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-new-policy", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/check": {
                    "get": {
                        "operationId": "C-CAP-new-policy-check",
                        "description": "定义验证,不调用",
                        "parameters": [
                            {
                                "name": "text",
                                "in": "query",
                                "schema": {"type": "string"},
                            }
                        ],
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
        content = base64.b64encode(json.dumps(source).encode()).decode()
        result = client.post(
            ROOT + "/tool-definitions/imports",
            headers=headers,
            json=dict(
                kind="API",
                contentBase64=content,
                selected=["C-CAP-new-policy-check"],
                effects={"C-CAP-new-policy-check": "read-only"},
                expectedVersions={},
                commandId="new-policy-import",
            ),
        )
        assert result.status_code == 200, result.text
        tool = result.json()["result"]["items"][0]

        def prepare(kind, action, identity, revision, digest, version, key):
            body = dict(
                kind=kind,
                action=action,
                identity=identity,
                revision=revision,
                digest=digest,
                expectedVersion=version,
                commandKey=key,
            )
            assert (
                client.post(
                    ACCESS, json=body, headers={"origin": "https://console.example"}
                ).status_code
                == 403
            )
            response = client.post(ACCESS, json=body, headers=headers)
            assert response.status_code == 200, response.text
            assert (
                response.json()["result"]["issuer"] == m.gen.credentials[1].principal_id
            )
            assert not response.json()["result"]["executionAuthorized"]
            return response.json()["result"]

        for action in ("VALIDATE", "TEST", "PUBLISH"):
            _proof = prepare(
                "TOOL",
                action,
                tool["toolId"],
                tool["revisionId"],
                tool["digest"],
                tool["aggregateVersion"],
                "tool-" + action,
            )
            r = client.post(
                ROOT + "/tool-definitions/" + tool["toolId"] + "/commands",
                headers=headers,
                json={
                    "action": action.lower(),
                    "commandId": "normal-" + action,
                    "expectedVersion": tool["aggregateVersion"],
                    "revisionId": tool["revisionId"],
                    "digest": tool["digest"],
                    **(
                        dict(
                            testName="no-executor",
                            input={"text": "x"},
                            expectedOutput={"ok": True},
                        )
                        if action == "TEST"
                        else {}
                    ),
                },
            )
            assert r.status_code == 200, r.text
            if action == "TEST":
                assert r.json()["result"]["testResult"]["status"] == "NOT_EXECUTED"
            tool = r.json()["result"]["items"][0]
        e = m.employee
        definition = replace(
            capability(),
            scope=m.a.e.scope,
            capability_id="capability:new-policy",
            revision_id="capability-revision:first",
            title="C-CAP-new-policy capability",
            bindings=(
                CapabilityBinding(
                    BindingKind.EMPLOYEE,
                    FixedReference(e.resource_id, e.revision_id, e.digest),
                    "承担资料核对",
                ),
                CapabilityBinding(
                    BindingKind.TOOL,
                    FixedReference(tool["toolId"], tool["revisionId"], tool["digest"]),
                    "仅引用定义,不调用",
                ),
            ),
        )
        r = client.post(
            ROOT + "/business-capabilities",
            headers=headers,
            json=dict(
                revision=definition.canonical_record(),
                expectedVersion=0,
                commandId="cap-create-once",
            ),
        )
        assert r.status_code == 201, r.text
        cap = r.json()["result"]
        _proof = prepare(
            "CAPABILITY",
            "REVIEW_PUBLISH",
            definition.capability_id,
            definition.revision_id,
            cap["digest"],
            1,
            "cap-review-publish",
        )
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
                commandId="normal-cap-publish",
                reason="合成定义核对,不代表业务接受",
            ),
        )
        assert r.status_code == 201, r.text
        assert client.get(path).json()["result"]["state"] == "PUBLISHED"
        assert client.get(ACCESS + "/cap-review-publish").status_code == 200
        with m.a.repository.pool.connection() as c:
            before = c.execute(
                "SELECT count(*) n FROM authorization_admin.grant_requests"
            ).fetchone()["n"]
        # A failure after both real issuer decisions rolls back all requests/decisions/audit.
        original = m.manager.validate_dependencies

        def fail_after_decision(call, cmd):
            if cmd.commandKey == "force-rollback":
                raise AuthorityError("FORCED_DEPENDENCY_REJECTION")
            return original(call, cmd)

        monkeypatch.setattr(m.manager, "validate_dependencies", fail_after_decision)
        r = client.post(
            ACCESS,
            headers=headers,
            json=dict(
                kind="CAPABILITY",
                action="REVIEW_PUBLISH",
                identity=definition.capability_id,
                revision=definition.revision_id,
                digest=cap["digest"],
                expectedVersion=2,
                commandKey="force-rollback",
            ),
        )
        assert r.status_code != 200
        with m.a.repository.pool.connection() as c:
            assert (
                c.execute(
                    "SELECT count(*) n FROM authorization_admin.grant_requests"
                ).fetchone()["n"]
                == before
            )
            facts = c.execute(
                "SELECT d.basis_type,d.issuer_principal_id FROM authorization_admin.grant_decisions d"
            ).fetchall()
            assert facts and all(
                x["issuer_principal_id"] == m.gen.credentials[1].principal_id
                and x["basis_type"] == "POLICY"
                for x in facts
            )


def test_disabled_factory_denied_and_revoked_access_never_reissued(maintenance):
    import base64
    import json

    from agent_console.grant_administration_application import (
        GrantDecisionCommand,
        GrantRevocationCommand,
    )

    m = maintenance
    with pytest.raises(AuthorityError, match="MAINTENANCE_POLICY_PIN_INVALID"):
        m.build(True, pin="0" * 64)
    disabled = m.build(False)
    assert not any(r.path == ACCESS for r in disabled.application.routes)
    with TestClient(disabled.application, base_url="https://console.example") as off:
        assert (
            off.post(
                ACCESS,
                headers={"origin": "https://console.example"},
                json={"kind": "TOOL", "action": "LIST", "commandKey": "off-key-1"},
            ).status_code
            == 404
        )
    with TestClient(m.app, base_url="https://console.example") as client:
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-negative", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/check": {
                    "get": {
                        "operationId": "C-CAP-negative",
                        "parameters": [
                            {
                                "name": "text",
                                "in": "query",
                                "schema": {"type": "string"},
                            }
                        ],
                        "responses": {
                            "200": {
                                "description": "ok",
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
                selected=["C-CAP-negative"],
                effects={"C-CAP-negative": "read-only"},
                expectedVersions={},
                commandId="negative-import",
            ),
        )
        assert r.status_code == 200, r.text
        t = r.json()["result"]["items"][0]
        req = client.post(
            ROOT + "/authorization/grant-requests",
            headers={**headers, "Idempotency-Key": "explicit-rejection-request"},
            json=dict(
                schemaVersion="exact-grant-request.v1",
                purpose="MAINT_WRITE",
                requestedGrants=[
                    dict(
                        owner="TOOL", action="TEST", resource=t["toolId"] + ":aggregate"
                    )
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
                "isolated-negative-policy",
                None,
                None,
                "explicit-rejection-decision",
            ),
        )
        body = dict(
            kind="TOOL",
            action="TEST",
            identity=t["toolId"],
            revision=t["revisionId"],
            digest=t["digest"],
            expectedVersion=1,
            commandKey="denied-no-reissue",
        )
        with m.a.repository.pool.connection() as c:
            before = c.execute(
                "SELECT count(*) n FROM authorization_admin.grant_requests"
            ).fetchone()["n"]
        denied = client.post(ACCESS, headers=headers, json=body)
        assert (
            denied.status_code != 200
            and denied.json()["reasonCode"] == "MAINTENANCE_ACCESS_DENIED"
        )
        body.update(action="READ", commandKey="read-before-revoke")
        assert client.post(ACCESS, headers=headers, json=body).status_code == 200
        with m.a.repository.pool.connection() as c:
            grant = c.execute(
                "SELECT grant_id FROM authorization_admin.grants WHERE owner='TOOL' AND action='READ' AND exact_resource=%s",
                (t["toolId"] + ":" + t["revisionId"],),
            ).fetchone()
        _session, context = m.sessions.authenticate_session(
            client.cookies.get("__Host-workbench_session")
        )
        m.g.revoke_grant(
            context,
            GrantRevocationCommand(
                grant["grant_id"],
                "ASSIGNED_BUSINESS_DUTY",
                "ordinary-surrender",
                surrender=True,
            ),
        )
        body.update(commandKey="no-revive-revoked-read")
        revoked = client.post(ACCESS, headers=headers, json=body)
        assert (
            revoked.status_code != 200
            and revoked.json()["reasonCode"] == "MAINTENANCE_ACCESS_DENIED"
        )
        assert client.get(ACCESS + "/read-before-revoke").status_code != 200
        with m.a.repository.pool.connection() as c:
            assert (
                c.execute(
                    "SELECT count(*) n FROM authorization_admin.grant_requests"
                ).fetchone()["n"]
                == before + 1
            )
            assert (
                c.execute(
                    "SELECT count(*) n FROM authorization_admin.grant_revocation_facts"
                ).fetchone()["n"]
                == 1
            )
