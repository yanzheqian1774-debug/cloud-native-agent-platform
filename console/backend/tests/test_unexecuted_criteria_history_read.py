"""Owned unexecuted criteria derive exact READ targets; no grants or work writes."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console import conversation_work_history as work
from agent_console.authority_contracts import AuthorityError, ExactGrant


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "unknown-set",
        "wrong-problem-revision",
        "wrong-set-owner",
        "cross-context",
        "cross-invocation",
        "unknown-criterion-version",
        "missing-revision",
        "revoked-context",
    ],
)
def test_unexecuted_owned_targets_are_current_and_original_context_bound(
    monkeypatch, mutation
):
    scope = ("tenant", "domain")
    problem = {
        "business_problem_id": "problem",
        "revision_id": "problem:1",
        "digest": "a" * 64,
    }
    state = {"problem": problem, "criterion": "criterion:1", "phase": "PLAN"}
    context = NS(
        principal_id="ordinary", scope=NS(tenant_id=scope[0], security_domain=scope[1])
    )
    policy = NS(policy_digest="policy", document=NS(conversations=("conversation",)))
    binding = NS(
        scope=NS(
            source=NS(
                resource_id="knowledge:source", revision_id="knowledge-revision:1"
            )
        )
    )
    owned = NS(work=lambda *args, **kwargs: binding)
    service = NS(
        experience=policy,
        configuration={"current": "configuration"},
        owned_business=owned,
    )
    records = NS(scope=lambda _: scope)
    from agent_console import owned_business_postgres

    monkeypatch.setattr(
        owned_business_postgres, "saved", lambda *args: {"record": "owned"}
    )

    class Connection:
        def execute(self, sql, params=None):
            assert sql.startswith("SELECT"), "History target discovery cannot mutate"
            one, many = None, []
            if "private_conversation.links" in sql:
                many = [
                    {
                        "target": {
                            "problemId": "problem",
                            "revisionId": "problem:1",
                            "problemDigest": "a" * 64,
                        }
                    }
                ]
            elif "criteria_set_members" in sql:
                many = [
                    {
                        "ordinal": 1,
                        "criterion_revision_id": "criterion:other"
                        if mutation == "unknown-criterion-version"
                        else "criterion:1",
                        "success_criterion_id": "criterion",
                        "created_by": None
                        if mutation == "missing-revision"
                        else "ordinary",
                        "context_id": "other"
                        if mutation == "cross-context"
                        else "original-context",
                        "invocation_id": "other"
                        if mutation == "cross-invocation"
                        else "original-invocation",
                    }
                ]
            elif "business_problem_authority.criteria_sets" in sql:
                one = (
                    None
                    if mutation == "unknown-set"
                    else {
                        "set_revision_id": "criteria-set:1",
                        "revision": 1,
                        "digest": "b" * 64,
                        "problem_revision_id": "other"
                        if mutation == "wrong-problem-revision"
                        else "problem:1",
                        "created_by": "other"
                        if mutation == "wrong-set-owner"
                        else "ordinary",
                    }
                )
            elif "context_call_objects" in sql:
                one = {
                    "context_id": "original-context",
                    "invocation_id": "original-invocation",
                }
            elif "context_call_requests" in sql:
                one = {
                    "context_id": "original-context",
                    "tenant_id": scope[0],
                    "security_domain": scope[1],
                    "subject_id": "ordinary",
                    "record": {
                        "conversation_id": "conversation",
                        "experience_policy_digest": "policy",
                    },
                }
            elif "context_call_revocations" in sql:
                one = {"revoked": True} if mutation == "revoked-context" else None
            elif "draft_assistance.invocation_versions" in sql:
                one = {
                    "record": {
                        "contextId": "original-context",
                        "initiatingPrincipalId": "ordinary",
                        "state": "SUCCEEDED",
                        "resultKind": "DRAFT_READY",
                    }
                }
            elif "business_problem_authority.problems" in sql:
                one = {
                    "owner_id": "ordinary",
                    "current_revision_id": "problem:1",
                    "digest": "a" * 64,
                }
            else:
                pytest.fail(sql)
            return NS(fetchone=lambda: one, fetchall=lambda: many)

    if mutation:
        with pytest.raises(AuthorityError, match="CONVERSATION_HISTORY_WORK_"):
            work._targets_for_state(
                service, records, Connection(), context, "conversation", state
            )
    else:
        result = work._targets_for_state(
            service, records, Connection(), context, "conversation", state
        )
        assert (
            ExactGrant("SUCCESS_CRITERIA_SET", "READ", "success-criteria-set:problem")
            in result
        )
        assert (
            ExactGrant(
                "SUCCESS_CRITERION", "READ", "success-criterion:revision:criterion:1"
            )
            in result
        )
        assert {g.owner for g in result} == {
            "BUSINESS_PROBLEM",
            "PLAN",
            "KNOWLEDGE",
            "SUCCESS_CRITERIA_SET",
            "SUCCESS_CRITERION",
        }
        assert all(g.action in {"READ", "READ_RESOURCE"} for g in result)


@pytest.mark.parametrize(
    "state,denied,expected",
    [
        ("REVOKED", False, "REVOKED"),
        ("EXPIRED", True, "DENIED"),
        ("EXPIRED", False, "NO_PRIOR_READ"),
    ],
)
def test_criteria_target_uses_unchanged_history_refusal_owner(
    monkeypatch, state, denied, expected
):
    from agent_console import conversation_history_access as history

    now = datetime.now(UTC)
    policy = NS(
        document=NS(historyReadEnabled=True, conversations=("conversation",)),
        _require=lambda *args: (None, now, now + timedelta(hours=1)),
    )
    grants = NS()
    service = NS(experience=policy, delegation=NS(grants=grants))
    records = NS(owned=lambda *args, **kwargs: {"owner_id": "ordinary"})
    context = NS(
        principal_id="ordinary", scope=NS(tenant_id="tenant", security_domain="domain")
    )
    member = ExactGrant(
        "SUCCESS_CRITERION", "READ", "success-criterion:revision:criterion:1"
    )
    monkeypatch.setattr(history, "lock_owner_generation", lambda *args: None)
    monkeypatch.setattr(history, "lock", lambda *args: None)
    monkeypatch.setattr(history, "grants_on_connection", lambda *args: grants)
    monkeypatch.setattr(history, "current", lambda *args: state)
    monkeypatch.setattr(history, "was_denied", lambda *args: denied)
    monkeypatch.setattr(work, "targets", lambda *args: {member})

    class Connection:
        def execute(self, sql, params=None):
            assert sql.startswith("SELECT"), (
                "Revoked/denied/no-prior READ must not issue grants"
            )
            return NS(fetchall=lambda: [], fetchone=lambda: None)

    assert history.prepare(service, records, context, "conversation", Connection()) == {
        "available": True,
        "items": [{"state": expected}],
    }
