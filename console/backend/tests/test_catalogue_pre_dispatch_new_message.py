# ruff: noqa: E501 -- Exact scoped SQL fixture statements.
"""Real scoped PG history/effect fences; no provider or live platform calls."""

import copy
import os
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import psycopg
import pytest
from agent_console.catalogue_multisource_claim import unresolved
from agent_console.draft_assistance import AuthorizationState
from agent_console.draft_assistance_postgres import _record
from closed_database_backends import await_closed_backends
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_draft_assistance import build
from test_draft_assistance import context as request_context

URL = os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="isolated PostgreSQL required")


@pytest.fixture
def database():
    name = "pre_dispatch_" + uuid4().hex
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    from psycopg.conninfo import make_conninfo

    url = make_conninfo(URL, dbname=name)
    try:
        with psycopg.connect(url, row_factory=dict_row) as c:
            c.execute("SET statement_timeout='30s'")
            c.execute("SET lock_timeout='2s'")
            root = Path(__file__).parents[1] / "migrations"
            for migration in (
                "0023_draft_assistance.sql",
                "0024_draft_provider_budget.sql",
                "0046_private_conversation.sql",
            ):
                c.execute((root / migration).read_text())
            yield c
    finally:
        with psycopg.connect(URL, autocommit=True) as admin:
            await_closed_backends(admin, name)
            assert not admin.execute(
                "SELECT 1 FROM pg_stat_activity WHERE datname=%s", (name,)
            ).fetchone()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def original(c):
    service, *_ = build(authorization_state=AuthorizationState.PENDING)
    context = request_context()
    value = service.begin(context, key="old", content="Original selection.").invocation
    record = _record(value)
    # Exact synthetic never-dispatched records, not fake provider output.
    for key in (
        "admissionId",
        "dispatchFence",
        "budgetReservationId",
        "providerCorrelation",
        "measurement",
        "pricing",
        "localCleanup",
        "terminalObservationId",
        "lastObservationId",
        "resultKind",
        "ownerWriteReasonCode",
        "lastObservationState",
        "lastObservationLatencyMs",
        "lastObservationInputTokens",
        "lastObservationOutputTokens",
        "resourceUseId",
        "evidenceId",
        "problemId",
        "problemRevisionId",
        "problemDigest",
    ):
        record[key] = None
    record["settlementStatus"] = "NOT_MEASURED"
    scope = tuple(record["scope"])
    proof = dict(
        version="catalogue-multisource-context.v1",
        conversationId="chat",
        rootMessageId="root",
        goalId=None,
        journeyKey="goal",
        messageId="old-message",
    )
    record["conversationContext"] = {
        "conversationId": "chat",
        "messageId": "old-message",
        "catalogueMultisourceContext": proof,
    }
    c.execute(
        "INSERT INTO private_conversation.conversations(tenant_id,security_domain,conversation_id,owner_id,title,request_key,request_digest) VALUES(%s,%s,'chat',%s,'test','chat','digest')",
        (*scope, context.principal_id),
    )
    c.execute(
        "INSERT INTO draft_assistance.contexts VALUES(%s,%s,%s,%s,now())",
        (*scope, value.context_id, context.principal_id),
    )
    c.execute(
        "INSERT INTO draft_assistance.turns VALUES(%s,%s,%s,%s,1,1,NULL,now())",
        (*scope, value.context_id, value.turn_id),
    )
    c.execute(
        "INSERT INTO draft_assistance.invocations VALUES(%s,%s,%s,%s,%s,%s,now())",
        (
            *scope,
            value.invocation_id,
            value.context_id,
            value.turn_id,
            context.principal_id,
        ),
    )
    c.execute(
        "INSERT INTO draft_assistance.idempotency_claims VALUES("
        "%s,%s,%s,'REQUEST_DRAFT_ASSISTANCE',%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            *scope,
            context.principal_id,
            record["scopedIdempotencyKey"],
            value.invocation_id,
            record["commitment"],
            record["commitmentAlgorithm"],
            record["canonicalizationVersion"],
            record["pepperReference"],
            record["pepperVersion"],
            value.created_at,
            value.replay_not_after,
        ),
    )
    for ordinal, state in enumerate(
        ("AUTHORIZATION_PENDING", "REQUESTED", "FAILED_PRE_DISPATCH"), 1
    ):
        r = {
            **copy.deepcopy(record),
            "aggregateVersion": ordinal,
            "state": state,
            "reasonCode": "PROVIDER_REQUEST_INVALID" if ordinal == 3 else None,
        }
        c.execute(
            "INSERT INTO draft_assistance.invocation_versions VALUES(%s,%s,%s,%s,%s,%s,now())",
            (*scope, value.invocation_id, ordinal, state, Jsonb(r)),
        )
    ctx = NS(
        principal_id=context.principal_id,
        scope=NS(tenant_id=scope[0], security_domain=scope[1]),
    )
    # The real claim owner holds this same conversation/goal transaction lock.
    c.execute(
        "SELECT 1 FROM private_conversation.conversations WHERE tenant_id=%s AND security_domain=%s AND conversation_id='chat' FOR UPDATE",
        scope,
    )
    return (
        ctx,
        {**proof, "messageId": "new-message"},
        value.invocation_id,
        scope,
        service,
        context,
    )


def test_real_pg_new_message_only_and_all_effect_fences(database):
    c = database
    ctx, proof, identity, scope, service, original_context = original(c)
    before = c.execute(
        "SELECT record FROM draft_assistance.invocation_versions ORDER BY aggregate_version"
    ).fetchall()
    assert not unresolved(c, ctx, proof, except_invocation="new-call")
    assert unresolved(
        c,
        ctx,
        {**proof, "messageId": "old-message"},
        except_invocation="new-key-for-old-message",
    )
    # Every effect/history mutation is a transaction-local fixture variant.
    for change in (
        {"dispatchFence": 1},
        {"resourceUseId": "use"},
        {"providerCorrelation": "remote"},
        {"localCleanup": {"reaped": True}},
        {"state": "OUTCOME_UNKNOWN"},
        {"reasonCode": "CREDENTIAL_RESOLUTION_FAILED"},
    ):
        c.execute("SAVEPOINT variant")
        c.execute(
            "ALTER TABLE draft_assistance.invocation_versions DISABLE TRIGGER USER"
        )
        c.execute(
            "UPDATE draft_assistance.invocation_versions SET record=record||%s,state=COALESCE(%s,state) WHERE aggregate_version=3",
            (Jsonb(change), change.get("state")),
        )
        assert unresolved(c, ctx, proof, except_invocation="new-call")
        c.execute("ROLLBACK TO SAVEPOINT variant")
    c.execute("SAVEPOINT missing_history")
    c.execute("ALTER TABLE draft_assistance.invocation_versions DISABLE TRIGGER USER")
    c.execute(
        "DELETE FROM draft_assistance.invocation_versions WHERE aggregate_version=2"
    )
    assert unresolved(c, ctx, proof, except_invocation="new-call")
    c.execute("ROLLBACK TO SAVEPOINT missing_history")
    c.execute("SAVEPOINT actual_use")
    c.execute(
        "INSERT INTO contextual_resource_use.operations VALUES(%s,%s,'effect','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','actual-use',%s,now())",
        (*scope, Jsonb({"contextId": identity})),
    )
    assert unresolved(c, ctx, proof, except_invocation="new-call")
    c.execute("ROLLBACK TO SAVEPOINT actual_use")
    c.execute("SAVEPOINT actual_budget")
    c.execute(
        "INSERT INTO draft_provider_budget.policies VALUES(%s,%s,'ledger','profile',%s,'USD',200,20000000,1,1,'{}',now())",
        (*scope, "a" * 64),
    )
    c.execute(
        "INSERT INTO draft_provider_budget.reservations VALUES(%s,%s,'ledger','reservation','operation',%s,1,1,1,%s,now())",
        (*scope, identity, "b" * 64),
    )
    assert unresolved(c, ctx, proof, except_invocation="new-call")
    c.execute("ROLLBACK TO SAVEPOINT actual_budget")
    assert (
        before
        == c.execute(
            "SELECT record FROM draft_assistance.invocation_versions ORDER BY aggregate_version"
        ).fetchall()
    )
    assert not unresolved(c, ctx, proof, except_invocation="new-call")

    # Existing same-key owner semantics stay terminal; a new key does not mutate old rows.
    from dataclasses import replace

    from agent_console.draft_assistance import DraftAssistanceError
    from agent_console.draft_assistance_postgres import (
        PostgresDraftAssistanceRepository,
    )
    from psycopg.conninfo import make_conninfo

    c.commit()
    repository = PostgresDraftAssistanceRepository(
        make_conninfo(URL, dbname=c.info.dbname),
        migration_path=Path(__file__).parents[1]
        / "migrations"
        / "0023_draft_assistance.sql",
    )
    service.repository = repository
    try:
        old = service.begin(original_context, key="old", content="Original selection.")
        assert old.invocation.state.value == "FAILED_PRE_DISPATCH"
        assert service.transport.dispatch_count == 0
        wrong = replace(
            original_context, scope=replace(original_context.scope, tenant_id="other")
        )
        with pytest.raises(DraftAssistanceError, match="DRAFT_ASSISTANCE_NOT_FOUND"):
            service.begin(wrong, key="new", content="New actual user message.")
        assert service.transport.dispatch_count == 0
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: service.begin(
                        original_context,
                        key="new-message-key",
                        content="New actual user message.",
                    ),
                    range(2),
                )
            )
        assert (
            results[0].invocation.invocation_id == results[1].invocation.invocation_id
        )
        assert results[0].invocation.invocation_id != identity
        assert service.transport.dispatch_count == 0
        assert (
            c.execute(
                "SELECT count(*) AS n FROM draft_assistance.idempotency_claims WHERE scoped_idempotency_key='new-message-key'"
            ).fetchone()["n"]
            == 1
        )
        assert (
            c.execute(
                "SELECT count(*) AS n FROM draft_provider_budget.reservations"
            ).fetchone()["n"]
            == 0
        )
    finally:
        repository.close()
