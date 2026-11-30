"""Pure real-owner boundary tests; prior proofs and storage are controlled.

These tests do not claim real Postgres or authorization lifecycle acceptance.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthenticationSource, AuthorityError
from agent_console.owned_business_admission import OwnedBusinessAdmission
from agent_console.owned_business_policy import OwnedBusinessScope
from agent_console.owned_business_work_reader import (
    OwnedBusinessBinding,
    OwnedBusinessWorkReader,
)
from agent_console.plan_suggestion_domain import ExactReference
from agent_console.workbench_fixed_work_source import FixedWorkSourceOwner
from agent_console.workbench_owner_authorization import (
    AuthorizedOwnerCall,
    WorkbenchOwnerError,
)


def exact(name):
    return ExactReference(resource_id=name, revision_id=name + "-r1", digest="a" * 64)


@pytest.fixture
def scenario(monkeypatch):
    from agent_console import fixed_work_sources_postgres as store
    from agent_console import fixed_work_succession_postgres as succession
    from agent_console import owned_business_admission as admission
    from agent_console import workbench_fixed_work_source as source

    now = datetime.now(UTC)
    resource, member = exact("source"), exact("member")
    scope = OwnedBusinessScope(
        scopeId="purchase",
        authorizationBasisDigest="b" * 64,
        source=resource,
        sourceContentDigest="c" * 64,
        case="sales",
        employees=(member,),
        agents=(member,),
        skills=(member,),
        runtimes=(member,),
        nativeAgentName="analyst",
        operations=("read",),
        effectPolicy="READ_ONLY",
        externalWrites=False,
    )
    problem, work = exact("problem"), exact("work")
    ctx = NS(
        scope=NS(tenant_id="tenant", security_domain="domain"),
        principal_id="human",
        authentication_source=AuthenticationSource.BROWSER_SESSION,
    )
    state = {
        "problem": {
            "business_problem_id": problem.resource_id,
            "revision_id": problem.revision_id,
            "digest": problem.digest,
        },
        "userMessageId": "message",
        "question": "original instruction",
    }
    saved = {
        "draft": {
            "workId": work.resource_id,
            "revisionId": work.revision_id,
            "instruction": state["question"],
            "team": {"teamId": "team", "revisionId": "team-r1"},
        },
        "digest": work.digest,
    }
    metadata = {
        "source": resource.model_dump(),
        "sourceContentDigest": scope.sourceContentDigest,
        "sourceSchema": "sales-diagnostic-source.v1",
    }
    value = NS(
        context_id="context",
        invocation_id="invocation",
        state="SUCCEEDED",
        result_kind="DRAFT_READY",
        input_source=metadata,
        aggregate_version=3,
    )
    e = NS(
        now=now,
        selected=scope,
        work=work,
        metadata=metadata,
        revoked_read=False,
        revoked_ancestry=False,
        removed_scope=False,
        cross_policy=True,
        history_calls=[],
        current_reads=[],
        writes=[],
        bound=None,
    )
    e.binding = OwnedBusinessBinding(
        "old-admission",
        "d" * 64,
        "e" * 64,
        38,
        "tenant",
        "domain",
        "human",
        scope,
        problem,
        now + timedelta(hours=1),
    )

    class Connection:
        def execute(self, query, params=None):
            if "private_conversation.journeys" in query:
                return NS(fetchone=lambda: {"version": 1, "state": state})
            if "SELECT context_id,invocation_id" in query:
                return NS(
                    fetchall=lambda: [
                        {"context_id": "context", "invocation_id": "invocation"}
                    ]
                )
            if "private_conversation.messages" in query:
                return NS(
                    fetchone=lambda: {
                        "author_id": "human",
                        "content": state["question"],
                    }
                )
            raise AssertionError(query)

    c = Connection()
    reader = object.__new__(OwnedBusinessWorkReader)
    reader.generation, reader.recovery_epoch = 38, 1
    reader.authorization = NS(
        has_current_grants=lambda context, grants, **kw: (
            e.current_reads.append(tuple(grants)) or (not e.revoked_read,) * len(grants)
        )
    )

    class Business:
        work_reader = reader
        root = NS(experience=NS(conversation_scope=lambda *a: True))

        def work(self, connection, context, ref, *, history=False):
            e.history_calls.append(history)
            assert ref == problem and connection is c and context is ctx
            if e.cross_policy and not history:
                raise AuthorityError("OWNED_BUSINESS_POLICY_BINDING_CHANGED")
            return replace(e.binding, history_only=history)

        def _source_evidence(self, connection, context, invocation):
            if e.revoked_ancestry:
                raise AuthorityError("OWNED_BUSINESS_CONTEXT_REVOKED")
            assert connection is c and context is ctx and invocation == "invocation"
            return (
                {"record": {"conversation_id": "conversation"}},
                None,
                now,
                now + timedelta(hours=2),
                value,
                (),
            )

        _source = OwnedBusinessAdmission._source

    business = Business()

    def select(actual):
        assert actual == metadata
        if e.removed_scope:
            raise AuthorityError("OWNED_BUSINESS_SOURCE_NOT_AUTHORIZED")
        return e.selected

    business.policy = NS(selected=select, validate_source=lambda actual, content: None)
    monkeypatch.setattr(
        admission,
        "read_published",
        lambda *a, **kw: ({"schemaVersion": "controlled"}, None),
    )

    def authoring(call):
        return saved

    authoring.policy_path = "controlled-policy"
    authoring.clock = lambda: now
    owner = FixedWorkSourceOwner(authoring, business, object())
    owner.conversations = NS(
        owned=lambda *a, **kw: {"owner_id": "human", "archived_at": None}
    )
    monkeypatch.setattr(owner, "lock_work", lambda *a: None)
    monkeypatch.setattr(
        source,
        "request_row",
        lambda *a: {
            "record": {
                "conversation_id": "conversation",
                "first_user_message_id": "message",
            }
        },
    )
    monkeypatch.setattr(
        source.PlanningApplication,
        "current_input",
        lambda *a: {
            "target": {"problem": problem.model_dump(), "criterion_revision_ids": []},
            "title": "Existing target",
            "description": "Existing source",
            "criteria": [],
        },
    )
    monkeypatch.setattr(
        source.AuthoringPolicy, "load", lambda *a: NS(require=lambda *a: None)
    )
    monkeypatch.setattr(succession, "require_current", lambda *a: None)
    monkeypatch.setattr(succession, "rows", lambda *a, **kw: [])
    handoff = {
        "record": {
            "subjectId": "human",
            "conversationId": "conversation",
            "work": work.model_dump(),
            "instructionDigest": source.digest(state["question"]),
            "schemaVersion": "fixed-work-conversation.v1",
        },
        "digest": "f" * 64,
    }
    monkeypatch.setattr(
        store,
        "read",
        lambda c, scope, table, *ids: handoff if table == "handoffs" else e.bound,
    )

    def append(c, scope, table, payload):
        assert table == "bindings" and payload["executionEnabled"] is False
        e.writes.append(payload)
        e.bound = {"record": payload, "digest": source.digest(payload)}
        return e.bound

    monkeypatch.setattr(store, "append", append)
    e.call = lambda op="READ_FIXED_WORK_SOURCE", payload=None: AuthorizedOwnerCall(
        op,
        ctx,
        c,
        payload or {},
        {"team_id": "team", "team_revision_id": "team-r1"},
        {},
        (),
        NS(require=lambda *a: None),
        38,
        1,
    )
    e.owner = owner
    return e


@pytest.mark.parametrize("cross_policy", [False, True])
def test_original_or_retained_policy_reads_and_binds_exact_source_without_execution(
    scenario, cross_policy
):
    e = scenario
    e.cross_policy = cross_policy
    preview = e.owner(e.call())
    assert (
        preview["state"] == "READY_TO_CONFIRM" and preview["executionEnabled"] is False
    )
    assert preview["preview"]["admission"] == {
        "id": "old-admission",
        "digest": "d" * 64,
    }
    bound = e.owner(
        e.call(
            "BIND_FIXED_WORK_SOURCE",
            {
                "conversationId": "conversation",
                "workDigest": e.work.digest,
                "commandId": "bind-original",
                "previewDigest": preview["previewDigest"],
            },
        )
    )
    assert bound["state"] == "BOUND" and bound["executionEnabled"] is False
    assert bound["binding"]["record"]["inputSource"] == e.metadata
    assert e.owner(e.call()) == bound
    assert len(e.writes) == 1 and e.history_calls == [True, True, True]
    assert all(
        (g[0].owner, g[0].action, g[0].exact_resource)
        == (
            "KNOWLEDGE",
            "READ_RESOURCE",
            "knowledge:prepared-resource:source:source-r1",
        )
        for g in e.current_reads
    )


@pytest.mark.parametrize(
    "operation", ["READ_FIXED_WORK_SOURCE", "BIND_FIXED_WORK_SOURCE"]
)
@pytest.mark.parametrize(
    "failure",
    [
        "changed_scope",
        "removed_scope",
        "expired_binding",
        "current_read_revoked",
        "ancestry_revoked",
    ],
)
def test_retained_proof_does_not_bypass_current_binding_gates(
    scenario, operation, failure
):
    e = scenario
    if failure == "changed_scope":
        e.selected = e.selected.model_copy(
            update={"authorizationBasisDigest": "0" * 64}
        )
    elif failure == "removed_scope":
        e.removed_scope = True
    elif failure == "expired_binding":
        e.binding = replace(e.binding, expires_at=e.now - timedelta(seconds=1))
    elif failure == "current_read_revoked":
        e.revoked_read = True
    else:
        e.revoked_ancestry = True
    payload = (
        None
        if operation == "READ_FIXED_WORK_SOURCE"
        else {
            "conversationId": "conversation",
            "workDigest": e.work.digest,
            "commandId": "no-write",
            "previewDigest": "0" * 64,
        }
    )
    reason = {
        "changed_scope": "CURRENT_SOURCE_SCOPE_OR_EXPIRY_CHANGED",
        "removed_scope": "OWNED_BUSINESS_SOURCE_NOT_AUTHORIZED",
        "expired_binding": "CURRENT_SOURCE_SCOPE_OR_EXPIRY_CHANGED",
        "current_read_revoked": "OWNED_BUSINESS_READ_DENIED",
        "ancestry_revoked": "OWNED_BUSINESS_CONTEXT_REVOKED",
    }[failure]
    with pytest.raises((AuthorityError, WorkbenchOwnerError), match=reason):
        e.owner(e.call(operation, payload))
    assert e.writes == []
