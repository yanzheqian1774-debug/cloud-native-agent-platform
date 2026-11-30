from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace as N

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.provider_usage_directory import read_usage_directory
from test_workbench_pagination import context


def fixture(*, deny=False, revoke=False):
    reads, grants = [], []

    def require(*args):
        grants.append(args)
        if deny or (revoke and len(grants) > 1):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")

    class Connection:
        def execute(self, query, params=()):
            reads.append((query, params))
            if "count(*)" in query:
                return N(
                    fetchone=lambda: dict(
                        reserved=2,
                        settled=1,
                        retained=1,
                        settled_microusd=7,
                        retained_microusd=20,
                    )
                )
            return N(
                fetchall=lambda: [
                    dict(
                        reservation_id=f"r{i}",
                        invocation_id=f"i{i}",
                        created_at=datetime.now(UTC),
                        worst_case_cost_microusd=20,
                        actual_cost_microusd=7 if i == 0 else None,
                        input_tokens=1 if i == 0 else None,
                        output_tokens=1 if i == 0 else None,
                    )
                    for i in range(2)
                ]
            )

    @contextmanager
    def connection():
        yield Connection()

    owner = N(
        profile=N(scope=N(namespace="t", security_domain="d")),
        ledger_id="server-ledger",
        _connection=connection,
    )
    service = N(
        application=N(authority=N(require=require, context=context())),
        budget=N(owner=owner),
        commitment_key=b"k" * 32,
    )
    principal = N(principal_id="human:admin", tenant_id="t", security_domain="d")
    return service, principal, reads, grants


def test_role_denial_reads_no_ledger_or_totals():
    s, p, reads, _ = fixture(deny=True)
    with pytest.raises(AuthorityError):
        read_usage_directory(s, p)
    assert reads == []


def test_scope_mismatch_cannot_disclose_other_ledger():
    s, p, reads, _ = fixture()
    p.tenant_id = "other"
    with pytest.raises(AuthorityError):
        read_usage_directory(s, p)
    assert reads == []


def test_summary_and_bounded_page_never_settle_or_scan_conversations():
    s, p, reads, grants = fixture()
    result = read_usage_directory(s, p, limit=1)
    assert result["totals"]["settled_microusd"] == 7
    assert result["totals"]["retained_microusd"] == 20
    assert result["nextCursor"] and result["nextCursor"] != "r0"
    assert len(result["items"]) == 1
    assert len(grants) == 2
    assert len(reads) == 4
    assert reads[-1][1] == ("t", "d", "server-ledger", 2)
    assert "READ ONLY" in reads[0][0]
    assert all("INSERT" not in sql and "UPDATE" not in sql for sql, _ in reads)


def test_revoked_during_read_discards_all_totals():
    s, p, _, _ = fixture(revoke=True)
    with pytest.raises(AuthorityError):
        read_usage_directory(s, p)


def test_pending_reservation_never_reports_zero_paid_cost():
    s, p, _, _ = fixture()
    value = read_usage_directory(s, p)
    assert value["items"][1]["status"] == "PENDING_RECONCILIATION"
    assert value["items"][1]["actual_cost_microusd"] is None
    assert value["providerInvoice"] == "NOT_VERIFIED"


def test_cursor_cannot_cross_actor_or_server_ledger():
    s, p, reads, _ = fixture()
    cursor = read_usage_directory(s, p, limit=1)["nextCursor"]
    reads.clear()
    s.budget.owner.ledger_id = "different-ledger"
    with pytest.raises(AuthorityError, match="PROVIDER_USAGE_QUERY_INVALID"):
        read_usage_directory(s, p, limit=1, after=cursor)
    assert reads == []
    s.budget.owner.ledger_id = "server-ledger"
    p.principal_id = "human:other"
    with pytest.raises(AuthorityError, match="PROVIDER_USAGE_QUERY_INVALID"):
        read_usage_directory(s, p, limit=1, after=cursor)
    assert reads == []


def test_formal_route_uses_current_service_authority_and_preserves_denial():
    from agent_console.plan_suggestion_api import install_planning_invocations
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    service, principal, reads, _ = fixture(deny=True)
    context_value = N(
        principal_id=principal.principal_id,
        scope=N(
            tenant_id=principal.tenant_id, security_domain=principal.security_domain
        ),
    )
    app = FastAPI()
    install_planning_invocations(lambda context: service)(
        app, lambda request: (None, context_value), lambda *args: None, None
    )
    with TestClient(app) as client:
        response = client.get("/api/workbench/v1/planning-v2/usage")
    assert response.status_code == 404
    assert response.json() == {"reasonCode": "AUTHORIZATION_NOT_FOUND"}
    assert reads == []
