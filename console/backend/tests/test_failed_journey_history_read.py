# ruff: noqa: F811 -- Shared isolated PostgreSQL fixtures.
"""Failed pre-dispatch history READ renewal never retries the old request."""

from dataclasses import replace
from types import SimpleNamespace

from agent_console import conversation_goal_slots as goals
from agent_console.conversation_history_access import failed_journey_sources
from agent_console.draft_assistance import (
    DraftInvocationState,
)
from agent_console.fixed_chat_grants import grants_on_connection
from agent_console.private_conversation import digest
from agent_console.read_access_recovery import current
from psycopg.types.json import Jsonb
from test_conversation_history_access import env, history, setup  # noqa: F401

CTX = SimpleNamespace(
    principal_id="owner",
    scope=SimpleNamespace(tenant_id="tenant", security_domain="domain"),
)


def test_original_claim_no_effect_proof_is_shared_and_bounded():
    from agent_console.catalogue_multisource_claim import (
        _never_dispatched,
        never_dispatched_failure,
    )

    effects = (
        "admissionId",
        "dispatchFence",
        "budgetReservationId",
        "resourceUseId",
        "providerCorrelation",
        "measurement",
        "pricing",
        "localCleanup",
        "terminalObservationId",
        "lastObservationId",
        "lastObservationState",
        "lastObservationLatencyMs",
        "lastObservationInputTokens",
        "lastObservationOutputTokens",
        "ownerWriteReasonCode",
        "evidenceId",
        "problemId",
        "problemRevisionId",
        "problemDigest",
        "resultKind",
    )
    record = dict(
        contextId="ctx",
        turnId="turn",
        invocationId="inv",
        scope=["tenant", "domain"],
        initiatingPrincipalId="owner",
        scopedIdempotencyKey="key",
        commitment="digest",
        createdAt="then",
        profileRevisionId="profile",
        requestTarget="request",
        modelTarget="model",
        conversationContext={"conversationId": "chat", "messageId": "old"},
        inputSource=None,
        settlementStatus="NOT_MEASURED",
        reasonCode="PROVIDER_INPUT_BOUND_EXCEEDED",
        **dict.fromkeys(effects),
    )
    versions = []
    for i, state in enumerate(
        ("AUTHORIZATION_PENDING", "REQUESTED", "FAILED_PRE_DISPATCH"), 1
    ):
        versions.append(
            dict(
                aggregate_version=i,
                state=state,
                record={**record, "aggregateVersion": i, "state": state},
            )
        )

    class Connection:
        def execute(self, sql, args):
            assert "LIMIT 65" in sql or " AS used" in sql
            return SimpleNamespace(
                fetchall=lambda: versions, fetchone=lambda: {"used": False}
            )

    latest = {"invocation_id": "inv", "record": versions[-1]["record"]}
    assert never_dispatched_failure(Connection(), CTX, latest)
    assert not _never_dispatched(
        Connection(), CTX, {"conversationId": "chat", "messageId": "old"}, latest
    )
    assert _never_dispatched(
        Connection(), CTX, {"conversationId": "chat", "messageId": "new"}, latest
    )
    for field in effects:
        saved = versions[0]["record"].pop(field)
        assert not never_dispatched_failure(Connection(), CTX, latest)
        versions[0]["record"][field] = saved
        versions[0]["record"][field] = "effect"
        assert not never_dispatched_failure(Connection(), CTX, latest)
        versions[0]["record"][field] = None
    versions[-1]["record"]["state"] = "OUTCOME_UNKNOWN"
    assert not never_dispatched_failure(Connection(), CTX, latest)


def test_ordinary_goal_failed_request_renews_existing_read_without_replay(history):
    """Same real PG grant/issuer path, ordinary owner, actual Goal storage."""
    from agent_console.grant_administration_application import GrantRevocationCommand

    e = history
    with e.repo.connection_scope() as connection:
        print(
            "OWN_TEST_DATABASE",
            connection.execute("SELECT current_database() AS name").fetchone()["name"],
        )
    with e.records.connect() as c:
        # The existing fixture's answer facts intentionally disappear here: this
        # failed request never saved an assistant response, the deployed gap.
        c.execute("DELETE FROM private_conversation.message_facts")
        c.execute(
            "UPDATE private_conversation.conversations SET version=1 WHERE "
            "conversation_id='approved-conversation'"
        )
        c.execute(
            "CREATE TABLE private_conversation.journeys(tenant_id "
            "text,security_domain text,conversation_id text,version bigint,state "
            "jsonb,PRIMARY KEY(tenant_id,security_domain,conversation_id))"
        )
        goals.migrate(c)
    head = e.records.head(e.reviewer, "approved-conversation")["conversation"]
    message = e.records.mutate(
        e.reviewer,
        "approved-conversation",
        dict(
            idempotencyKey="new-user",
            expectedVersion=head["version"],
            content="Compare September and August by region.",
            focusLinkId=None,
        ),
        "message",
    )["identity"]
    head = e.records.head(e.reviewer, "approved-conversation")["conversation"]
    with e.records.connect() as c:
        goal = goals.create(
            c,
            e.records,
            e.reviewer,
            "approved-conversation",
            goals.CreateGoal(
                commandId="goal",
                messageId=message,
                expectedConversationVersion=head["version"],
            ),
        )["goalId"]
        state = dict(
            key="goal:" + goal,
            phase="UNDERSTAND",
            pending="understanding",
            error="Error: PROVIDER_INPUT_BOUND_EXCEEDED",
            userMessageId=message,
            messages=[
                dict(
                    id="user:" + message, text="Compare September and August by region."
                )
            ],
        )
        goals.save(c, e.records, e.reviewer, "approved-conversation", goal, 0, state)
    request_key = state["key"] + ":draft:1"
    key = "conversation:" + digest(["approved-conversation", message, request_key])
    metadata = {
        "conversationId": "approved-conversation",
        "messageId": message,
        "goalId": goal,
        "catalogueMultisourceContext": {"version": "catalogue-multisource-context.v1"},
    }
    from agent_console.authority_configuration import RequestabilityRule
    from agent_console.draft_assistance_authorization import (
        cancel_grant,
        read_grant,
        request_grant,
    )
    from agent_console.draft_assistance_postgres import _record
    from agent_console.grant_administration_application import GrantRequestCommand

    original = e.draft.repository.get(e.source.scope, e.source.invocation_id)
    candidate = replace(
        original,
        invocation_id="draft-invocation:failed-journey",
        scoped_idempotency_key=key,
        conversation_context=metadata,
    )
    # A pre-existing immutable failed owner history is the fixture. No triggers
    # are disabled and no old version is rewritten; all three rows are inserts.
    with e.repo.connection_scope() as c:
        c.execute(
            "INSERT INTO draft_assistance.invocations SELECT "
            "namespace,"
            "security_domain,"
            "%s,"
            "context_id,"
            "turn_id,"
            "initiating_principal_id,"
            "created_at "
            "FROM draft_assistance.invocations WHERE invocation_id=%s",
            (candidate.invocation_id, original.invocation_id),
        )
        c.execute(
            "INSERT INTO draft_assistance.idempotency_claims SELECT "
            "namespace,"
            "security_domain,"
            "initiating_principal_id,"
            "action,"
            "%s,"
            "%s,"
            "commitment,"
            "commitment_algorithm,"
            "canonicalization_version,"
            "pepper_reference,"
            "pepper_version,"
            "created_at,"
            "replay_not_after "
            "FROM draft_assistance.idempotency_claims WHERE invocation_id=%s",
            (key, candidate.invocation_id, original.invocation_id),
        )
        for ordinal, kind in enumerate(
            (
                DraftInvocationState.AUTHORIZATION_PENDING,
                DraftInvocationState.REQUESTED,
                DraftInvocationState.FAILED_PRE_DISPATCH,
            ),
            1,
        ):
            version = replace(
                candidate,
                aggregate_version=ordinal,
                state=kind,
                reason_code="PROVIDER_INPUT_BOUND_EXCEEDED" if ordinal == 3 else None,
            )
            c.execute(
                "INSERT INTO "
                "draft_assistance.invocation_versions(namespace,"
                "security_domain,"
                "invocation_id,"
                "aggregate_version,"
                "state,"
                "record) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (
                    *e.records.scope(e.reviewer),
                    candidate.invocation_id,
                    ordinal,
                    kind.value,
                    Jsonb(_record(version)),
                ),
            )
    e.source = candidate
    e.read = read_grant(candidate)
    members = (request_grant(candidate), e.read, cancel_grant(candidate))
    generation = replace(
        e.grants.generation,
        requestability=tuple(
            RequestabilityRule(
                g.owner, g.action, g.exact_resource, "PROBLEM_DRAFT_ASSISTANCE"
            )
            for g in members
        ),
    )
    e.grants._generation_provider = lambda: generation
    e.grants.target_validator = SimpleNamespace(
        is_known_exact_target=lambda context, member, **kw: member in members
    )
    request = e.grants.submit_request(
        e.reviewer,
        GrantRequestCommand(
            "PROBLEM_DRAFT_ASSISTANCE", members, "initial-failed-request-read"
        ),
    )
    e.admission.experience.authorize_requests(
        e.admission, e.reviewer, candidate, [request.request_id]
    )
    with e.repo.connection_scope() as c:
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=now()-interval '9 "
            "hours',expires_at=now()-interval '1 hour'"
        )
        before_versions = c.execute(
            "SELECT count(*) n FROM draft_assistance.invocation_versions"
        ).fetchone()["n"]
        assert (
            failed_journey_sources(c, e.records, e.reviewer, "approved-conversation")[
                0
            ]["invocationId"]
            == candidate.invocation_id
        )
    result = e.run()
    assert len(result["items"]) == 1 and result["items"][0]["state"] == "APPROVED"
    with e.repo.connection_scope() as c:
        assert (
            current(grants_on_connection(e.grants, c), e.reviewer, (e.read,))
            == "EFFECTIVE"
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == before_versions
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.reservations"
            ).fetchone()["n"]
            == 0
        )
        assert (
            goals.read(c, e.records, e.reviewer, "approved-conversation", goal)["state"]
            == state
        )
        # The UI uses only a fresh in-memory projection; its saved journal stays
        # unchanged. A second visit after expiry must renew the same target.
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=now()-interval '9 "
            "hours',expires_at=now()-interval '1 hour'"
        )
    assert e.run()["items"][0]["state"] == "APPROVED"
    with e.repo.connection_scope() as c:
        assert (
            goals.read(c, e.records, e.reviewer, "approved-conversation", goal)["state"]
            == state
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == before_versions
        )
        grant = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE "
            "issuer_principal_id='policy:f3-conversation-history-read' ORDER BY "
            "created_at DESC LIMIT 1"
        ).fetchone()["grant_id"]
    e.grants.revoke_grant(
        e.reviewer,
        GrantRevocationCommand(grant, "USER_REQUESTED", "revoke-failed-read", True),
    )
    assert e.run()["items"] == [{"state": "REVOKED"}]


def test_pending_extension_bound_does_not_block_original_history():
    class Connection:
        def execute(self, sql, args=None):
            if " legacy," in sql:
                return SimpleNamespace(
                    fetchone=lambda: {
                        "legacy": "private_conversation.journeys",
                        "goals": None,
                        **{
                            k: k
                            for k in (
                                "claims",
                                "versions",
                                "reservations",
                                "uses",
                                "operations",
                            )
                        },
                    }
                )
            if "to_regclass" in sql:
                return SimpleNamespace(fetchone=lambda: {"t": None})
            assert "LIMIT 65" in sql and "state->>'pending'='understanding'" in sql
            return SimpleNamespace(fetchall=lambda: [{"state": {}}] * 65)

    records = SimpleNamespace(scope=lambda ctx: ("tenant", "domain"))
    assert failed_journey_sources(Connection(), records, CTX, "chat") == []
