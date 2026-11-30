# ruff: noqa: F401,F811 -- Imported disposable real PG fixture dependencies.
"""Only new probe: actual session, owner tuple and zero issuer writes."""

import base64
import json

from agent_console.grant_administration_application import GrantRevocationCommand
from fastapi.testclient import TestClient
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


def test_probe_actual_owner_session_and_revoke_never_submit_or_renew(maintenance):
    m = maintenance
    with TestClient(m.app, base_url="https://console.example") as client:
        assert (
            client.get(PROBE, params={"kind": "TOOL", "action": "LIST"}).status_code
            == 401
        )
        csrf = login(client, "unit-subject-secret")
        headers = unsafe_headers(csrf)
        source = {
            "openapi": "3.0.3",
            "info": {"title": "C-CAP-probe", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:9"}],
            "paths": {
                "/read": {
                    "get": {
                        "operationId": "C-CAP-probe",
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
            json={
                "kind": "API",
                "contentBase64": base64.b64encode(json.dumps(source).encode()).decode(),
                "selected": ["C-CAP-probe"],
                "effects": {"C-CAP-probe": "read-only"},
                "expectedVersions": {},
                "commandId": "probe-fixture-import",
            },
        )
        assert r.status_code == 200, r.text
        tool = r.json()["result"]["items"][0]
        selection = dict(
            kind="TOOL",
            action="READ",
            identity=tool["toolId"],
            revision=tool["revisionId"],
            digest=tool["digest"],
            expectedVersion=1,
        )

        def counts():
            with m.a.repository.pool.connection() as c:
                return tuple(
                    c.execute("SELECT count(*) n FROM " + table).fetchone()["n"]
                    for table in (
                        "authorization_admin.grant_requests",
                        "authorization_admin.grant_decisions",
                        "authorization_admin.grants",
                        "execution_authority.prepared_resource_commands",
                    )
                )

        before = counts()
        result = client.get(PROBE, params=selection)
        assert result.status_code == 200, result.text
        value = result.json()["result"]
        assert value["available"] and not value["authorized"]
        assert value["actor"] == m.a.subject.principal_id and value["generation"] == 1
        assert value["selection"] == selection and value["intendedAction"] == "READ"
        assert value["scope"] == [
            m.a.subject.scope.tenant_id,
            m.a.subject.scope.security_domain,
        ]
        assert counts() == before
        assert (
            client.get(PROBE, params={**selection, "digest": "0" * 64}).json()[
                "result"
            ]["available"]
            is False
        )
        assert (
            client.get(
                PROBE, params={**selection, "commandKey": "not-a-receipt"}
            ).status_code
            == 422
        )
        assert counts() == before
        # This explicit preparation is setup of a real existing grant, outside
        # the probe. Subsequent probes must not produce or renew any facts.
        r = client.post(
            ACCESS,
            headers=headers,
            json={**selection, "commandKey": "probe-existing-read"},
        )
        assert r.status_code == 200, r.text
        baseline = counts()
        value = client.get(PROBE, params=selection).json()["result"]
        assert value["available"] and value["authorized"]
        original_policy = m.manager.policy
        m.manager.policy = original_policy.model_copy(
            update={"issuer": "service:not-the-credential"}
        )
        value = client.get(PROBE, params=selection).json()["result"]
        assert not value["available"] and value["authorized"]
        assert counts() == baseline
        m.manager.policy = original_policy
        with m.a.repository.pool.connection() as c:
            grant = c.execute(
                "SELECT grant_id FROM authorization_admin.grants "
                "WHERE owner='TOOL' AND action='READ' AND exact_resource=%s",
                (tool["toolId"] + ":" + tool["revisionId"],),
            ).fetchone()
        _session, context = m.sessions.authenticate_session(
            client.cookies.get("__Host-workbench_session")
        )
        m.g.revoke_grant(
            context,
            GrantRevocationCommand(
                grant["grant_id"],
                "ASSIGNED_BUSINESS_DUTY",
                "probe-ordinary-surrender",
                surrender=True,
            ),
        )
        baseline = counts()
        value = client.get(PROBE, params=selection).json()["result"]
        assert not value["available"] and not value["authorized"]
        assert value["reasonCode"] == "MAINTENANCE_ACCESS_DENIED"
        assert counts() == baseline
