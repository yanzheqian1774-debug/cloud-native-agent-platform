# ruff: noqa: F401, F811 -- imported existing pytest fixtures
"""Actual session/BFF/PG grant+conversation+retention path; controlled provider only."""

import hashlib
import json
import os
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import psycopg
import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.conversation_answer_retention import retain
from agent_console.draft_assistance import (
    AuthorizationState,
    DraftResultKind,
    DraftScope,
    ObservationState,
    ProviderObservation,
)
from agent_console.draft_assistance_api import _payload, install_draft_assistance_routes
from agent_console.draft_assistance_authorization import read_grant
from agent_console.draft_assistance_support import (
    ExactProfileModelResolver,
    StaticDraftAuthorization,
)
from agent_console.grant_administration_application import (
    GrantDecisionCommand,
    GrantRequestCommand,
    GrantRevocationCommand,
)
from agent_console.model_binding_resolution import ModelConsumptionScope
from agent_console.private_conversation import digest
from agent_console.workbench_bff import (
    SESSION_COOKIE,
    WorkbenchBffPolicy,
    create_workbench_bff,
)
from catalogue_multisource_live_support import authority
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from test_context_call_admission import env
from test_draft_assistance_postgres import _resolved, _service
from test_local_accounts_postgres import login, setup

pytestmark = pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="explicit isolated PostgreSQL required",
)

ROOT = "/api/workbench/v1"
ANSWER = "合成HTTP回归答案：正文来自实际数据库保存的结果，未调用真实模型。"  # noqa: RUF001 -- Preserve the tested literal Chinese response.


def test_actual_canonical_body_while_dispatch_holds_session_share(env, setup, request):
    e = env
    repo, _generation, sessions, _reader = setup
    dsn = repo.pool.conninfo
    # Same normal production pool limit with bounded waits, no different database.
    repo.pool.close()
    repo.pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=4,
        kwargs={
            "row_factory": dict_row,
            "options": "-c lock_timeout=250ms -c statement_timeout=30000",
        },
    )
    repo.pool.wait()
    draft, dr, uses, evidence, transport = _service(dsn)
    for owner in (dr, uses, evidence):
        request.addfinalizer(owner.close)
    draft.profile = replace(
        draft.profile,
        scope=DraftScope("s5-323-demo", "isolated-real-demo"),
        adapter_revision="v3",
        output_schema_version="conversation-understanding-output.v3",
    )
    resolved = _resolved()
    draft.model_resolver = ExactProfileModelResolver(
        replace(
            resolved,
            scope=ModelConsumptionScope("s5-323-demo", "isolated-real-demo"),
            eligibility=replace(
                resolved.eligibility,
                scope=__import__(
                    "agent_console.model_governance", fromlist=["ModelScope"]
                ).ModelScope("s5-323-demo", "isolated-real-demo"),
            ),
        )
    )
    provider = []

    def dispatch(**kw):
        provider.append(kw["invocation_id"])
        return ProviderObservation(
            "controlled:" + kw["invocation_id"],
            ObservationState.SUCCEEDED,
            result_kind=DraftResultKind.DIRECT_ANSWER,
            answer=ANSWER,
        )

    transport.dispatch = dispatch
    seed_auth = draft.authorization
    e.draft = draft
    grants, authorizer = authority(e, setup, goal_schema=False)
    formal_auth = draft.authorization
    secret = login(sessions)
    session, ctx = sessions.authenticate_session(secret.value)
    issuer = e.reviewer
    app = create_workbench_bff(
        sessions,
        authorizer,
        WorkbenchBffPolicy("testserver", "https://testserver"),
        conversation_database_url=dsn,
        route_installers=[install_draft_assistance_routes(draft)],
    )
    request.addfinalizer(app.state.conversation_actions.records.close_pool)
    client = TestClient(app, base_url="https://testserver")
    request.addfinalizer(client.close)
    client.cookies.set(SESSION_COOKIE, secret.value)
    headers = {
        "Origin": "https://testserver",
        "X-CSRF-Token": sessions.issue_csrf(session),
    }

    def post(path, body):
        r = client.post(ROOT + path, json=body, headers=headers)
        assert r.status_code in (200, 201), r.text
        return r.json()["result"]

    conversation = post(
        "/conversations",
        {"title": "controlled HTTP lock read", "idempotencyKey": str(uuid4())},
    )["conversation_id"]

    def message(text):
        version = client.get(ROOT + "/conversations/" + conversation).json()["result"][
            "conversation"
        ]["version"]
        return post(
            "/conversations/" + conversation + "/messages",
            {
                "idempotencyKey": str(uuid4()),
                "expectedVersion": version,
                "content": text,
            },
        )["identity"]

    def seeded(text, pending=False, unknown=False):
        mid = message(text)
        key = str(uuid4())
        draft.authorization = (
            StaticDraftAuthorization(state=AuthorizationState.PENDING)
            if pending
            else seed_auth
        )
        response = draft.begin(
            ctx, key="conversation:" + digest([conversation, mid, key]), content=text
        )
        inv = response.invocation
        draft.authorization = formal_auth
        grant = read_grant(inv)
        r = grants.submit_request(
            ctx,
            GrantRequestCommand(
                "PROBLEM_DRAFT_ASSISTANCE", (grant,), "read:" + str(uuid4())
            ),
        )
        grants.decide_request(
            issuer,
            GrantDecisionCommand(
                r.request_id,
                True,
                "TEST",
                "TICKET",
                "isolated-controlled-test",
                None,
                sessions.clock() + timedelta(minutes=5),
                "decide:" + str(uuid4()),
            ),
        )
        value = _payload(response)["result"]
        if not pending and not unknown:
            assert (
                retain(
                    app.state.conversation_actions,
                    ctx,
                    conversation,
                    value,
                    request_key=key,
                    message_id=mid,
                )["conversationDelivery"]["state"]
                == "SAVED"
            )
        route = (
            ROOT + "/conversations/" + conversation + "/understanding-results/" + mid
        )
        return inv, route, key

    inv, route, key = seeded("Please explain this synthetic record.")

    def get(route=route, key=key):
        return client.get(route, params={"requestKey": key})

    first = get()
    assert first.status_code == 200, first.text
    assert first.json()["result"]["answer"] == ANSWER
    assert first.json()["result"]["conversationDelivery"]["state"] == "SAVED"
    rows = client.get(ROOT + "/conversations/" + conversation).json()["result"][
        "messages"
    ]
    assert (
        rows[-1]["content"] == ANSWER and rows[-1]["facts"]["assistantResponse"] is True
    )
    timings = {}
    with psycopg.connect(dsn, row_factory=dict_row) as lock:
        # Exact production provider-admission session fence on the actual local session.
        assert repo._current_credential_id(
            lock, ctx, now=sessions.clock(), recovery_epoch=1, lock_session=True
        )
        t = time.monotonic()
        r = get()
        timings["canonicalSeconds"] = time.monotonic() - t
        assert r.status_code == 200 and r.json()["result"]["answer"] == ANSWER, r.text
        t = time.monotonic()
        with pytest.raises(
            AuthorityError, match="AUTHORITY_STORAGE_UNAVAILABLE"
        ) as touched:
            sessions.authenticate_session(secret.value)
        timings["defaultTouchSeconds"] = time.monotonic() - t
        cause = touched.value
        chain = []
        while cause is not None:
            chain.append(cause)
            cause = cause.__cause__ or cause.__context__
        assert any(getattr(error, "sqlstate", None) == "55P03" for error in chain)
        assert lock.info.transaction_status.name == "INTRANS"
    wrong = get(key="different-key")
    assert wrong.status_code == 404 and "answer" not in wrong.text
    other = login(sessions, "reviewer324")
    client.cookies.set(SESSION_COOKIE, other.value)
    foreign = get()
    assert foreign.status_code == 404 and ANSWER not in foreign.text
    client.cookies.set(SESSION_COOKIE, secret.value)
    _, pending_route, pending_key = seeded(
        "A separate synthetic request remains pending.", pending=True
    )
    pending = get(pending_route, pending_key)
    assert pending.status_code == 200, pending.text
    assert (
        pending.json()["result"]["state"] != "SUCCEEDED"
        and pending.json()["result"].get("answer") is None
        and pending.json()["result"]["conversationDelivery"]["state"] == "NOT_COMPLETED"
    )

    # A real persisted UNKNOWN observation must remain UNKNOWN on canonical read.
    def dispatch_unknown(**kw):
        provider.append(kw["invocation_id"])
        return ProviderObservation(
            "controlled-unknown:" + kw["invocation_id"], ObservationState.UNKNOWN
        )

    transport.dispatch = dispatch_unknown
    _, unknown_route, unknown_key = seeded(
        "Synthetic provider produced an unresolved outcome.", unknown=True
    )
    unknown = get(unknown_route, unknown_key)
    assert unknown.status_code == 200, unknown.text
    assert (
        unknown.json()["result"]["state"] == "OUTCOME_UNKNOWN"
        and unknown.json()["result"].get("answer") is None
        and unknown.json()["result"]["conversationDelivery"]["state"] == "NOT_COMPLETED"
    )
    # Expired exact READ rights are independently enforced while the session lives.
    previous_authorizer_clock = formal_auth.clock
    formal_auth.clock = lambda: sessions.clock() + timedelta(minutes=6)
    grant_expired = get()
    assert grant_expired.status_code in (403, 404) and ANSWER not in grant_expired.text
    formal_auth.clock = previous_authorizer_clock
    # Current exact grant withdrawal must still hide the retained body.
    with repo.connection_scope() as c:
        gid = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE request_id IN "
            "(SELECT request_id FROM authorization_admin.grant_request_members "
            "WHERE exact_resource=%s)",
            (read_grant(inv).exact_resource,),
        ).fetchone()["grant_id"]
    grants.revoke_grant(
        ctx,
        GrantRevocationCommand(gid, "TEST", "withdraw:" + str(uuid4()), surrender=True),
    )
    denied = get()
    assert denied.status_code in (403, 404) and ANSWER not in denied.text
    oldclock = sessions.clock
    sessions.clock = lambda: oldclock() + timedelta(hours=9)
    expired = get()
    assert expired.status_code == 401 and ANSWER not in expired.text
    sessions.clock = oldclock
    repo.revoke_session(
        session.session_id,
        reason="TEST",
        actor_id=ctx.principal_id,
        now=sessions.clock(),
    )
    revoked = get()
    assert revoked.status_code == 401 and ANSWER not in revoked.text
    assert len(provider) == 2
    result = {
        "state": "ACTUAL_PG_HTTP_PASS",
        "syntheticProviderFixture": True,
        "actualProviderCalls": 0,
        "controlledDispatches": len(provider),
        "canonicalStatus": 200,
        "canonicalBodyReadable": True,
        "privateHistoryBodyReadable": True,
        "timings": timings,
        "negativeCases": [
            "wrong-request-key",
            "other-actual-account",
            "pending-not-success",
            "unknown-remains-unknown",
            "exact-read-expiry",
            "exact-read-surrender",
            "absolute-session-expiry",
            "revoked-session",
        ],
        "coreReadMethodsPatched": False,
        "database": dsn.rsplit("/", 1)[-1],
    }
    (
        Path(
            os.environ.get(
                "CANONICAL_HTTP_EVIDENCE_DIRECTORY",
                str(request.getfixturevalue("tmp_path")),
            )
        )
        / "HTTP_RESULT.json"
    ).write_text(json.dumps(result, indent=2) + "\n")
