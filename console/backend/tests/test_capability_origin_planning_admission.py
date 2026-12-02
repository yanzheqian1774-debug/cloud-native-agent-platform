"""Typed ordinary admission uses its existing limits without a draft source row."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.conversation_planning_admission import ConversationPlanningAdmission
from agent_console.plan_suggestion_invocation import PlanningRequest
from agent_console.planning_contracts import PlanningPolicy
from test_plan_suggestion_v2 import sample


def fixture(monkeypatch):
    from agent_console import conversation_planning_admission as module

    configuration = dict(
        ledger_id="ledger:f3-main-experience:20261112", calls=20, cost_microusd=1000000
    )
    request = PlanningRequest(
        target=sample()["target"],
        answers=("Exact fixed source",),
        policy=PlanningPolicy(),
        output_language="zh-CN",
        idempotency_key="cap-once",
    )
    target = dict(
        invocation_id="planning:new",
        suggestion_context_id="planning:context",
        input_commitment="commitment",
        problem={"problem": request.target.problem.model_dump(mode="json")},
    )
    record = dict(target=target, request=request.model_dump(mode="json"))
    proof = dict(
        conversationId="chat",
        sourceMessageId="source",
        contractDigest="a" * 64,
        problem=request.target.problem.model_dump(mode="json"),
        scopeProof={
            "policyDigest": "b" * 64,
            "expiresAt": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        },
    )
    now = datetime.now(UTC)
    account = dict(account_id="ordinary-account", revision=1)
    policy = NS(
        configuration=NS(calls=20, cost_microusd=1000000),
        allowanceId=None,
        authorizationDigest="c" * 64,
    )
    experience = NS(
        document=policy,
        policy_digest="d" * 64,
        matches=lambda context: True,
        _require=lambda *args: (account, now, now + timedelta(minutes=10)),
    )
    understanding = NS(experience=experience)
    admission = ConversationPlanningAdmission(understanding, configuration)
    state = dict(
        writes=[], row=None, previous=None, unknown=False, proof=proof, audits=[]
    )

    def execute(sql, params):
        if sql.startswith(
            "SELECT * FROM authorization_admin.planning_call_preparations"
        ):
            result = state["previous"]
        elif sql.startswith(
            "SELECT record FROM authorization_admin.planning_call_preparations"
        ):
            result = (
                None
                if state["previous"] is None
                else {"record": state["previous"]["record"]}
            )
        elif sql.startswith("SELECT 1 FROM authorization_admin.context_call_requests"):
            result = {"pending": True} if state["unknown"] else None
        else:
            state["writes"].append(sql)
            if sql.startswith("INSERT INTO authorization_admin.context_call_requests"):
                payload = params[7].obj
                state["row"] = dict(
                    context_id=params[0],
                    tenant_id=params[1],
                    security_domain=params[2],
                    subject_id=params[3],
                    account_id=params[4],
                    account_revision=params[5],
                    record=payload,
                )
            if sql.startswith(
                "INSERT INTO authorization_admin.planning_call_preparations"
            ):
                state["previous"] = dict(
                    context_id=params[4],
                    input_commitment=params[5],
                    record=params[6].obj,
                )
            result = None
        return NS(fetchone=lambda: result)

    c = NS(execute=execute)
    context = NS(
        principal_id="ordinary-user",
        scope=NS(tenant_id="tenant", security_domain="domain"),
    )
    service = NS(
        configuration=configuration,
        capability_source_reader=lambda *args, **kwargs: state["proof"],
        delegation=NS(grants=NS(generation=NS(generation=1), recovery_epoch=1)),
        repository=NS(_audit=lambda *args, **kwargs: state["audits"].append(kwargs)),
        _projection=lambda conn, row, saved: dict(row=row, record=saved),
    )
    monkeypatch.setattr(module, "lock", lambda *args: None)
    monkeypatch.setattr(module, "request_row", lambda *args: state["row"])
    monkeypatch.setattr(module, "active", lambda conn, row, config: None)
    monkeypatch.setattr(
        "agent_console.test_subject_experience.subject_context_fields", lambda *args: {}
    )
    return NS(
        admission=admission,
        c=c,
        context=context,
        request=request,
        record=record,
        state=state,
        service=service,
    )


def test_typed_capability_origin_does_not_manufacture_draft_or_spend(monkeypatch):
    e = fixture(monkeypatch)
    result = e.admission._prepare_capability(
        e.service, e.c, e.context, e.request, e.record
    )
    payload = result["row"]["record"]
    assert payload["source_context_id"] is None
    assert (
        payload["maximum_new_calls"] == 1
        and payload["configuration"] == e.service.configuration
    )
    assert payload["capability_source"] == e.state["proof"]
    assert (
        not payload.get("development_administrator") and "owned_business" not in payload
    )
    assert len(e.state["writes"]) == 3 and len(e.state["audits"]) == 1
    assert all(
        "draft_assistance" not in sql
        and "reservations" not in sql
        and "context_call_objects" not in sql
        for sql in e.state["writes"]
    )
    before = len(e.state["writes"])
    replay = e.admission._prepare_capability(
        e.service, e.c, e.context, e.request, e.record
    )
    assert replay == result and len(e.state["writes"]) == before


@pytest.mark.parametrize(
    "mode",
    [
        "unknown",
        "predecessor",
        "proposal",
        "key-conflict",
        "proof-changed",
        "account-denied",
    ],
)
def test_existing_guards_cannot_be_bypassed_by_capability_read(monkeypatch, mode):
    e = fixture(monkeypatch)
    if mode in {"key-conflict", "proof-changed"}:
        e.admission._prepare_capability(e.service, e.c, e.context, e.request, e.record)
        e.state["writes"].clear()
        if mode == "key-conflict":
            e.record["target"]["input_commitment"] = "changed"
        else:
            e.state["proof"] = {**e.state["proof"], "contractDigest": "f" * 64}
    elif mode == "unknown":
        e.state["unknown"] = True
    elif mode == "predecessor":
        e.record["request"]["predecessor_invocation_id"] = "old"
    elif mode == "proposal":
        e.record["request"]["source_proposal"] = {"changed": True}
    else:

        def denied(*args):
            raise AuthorityError("CONTEXT_ADMISSION_ACCOUNT_INACTIVE")

        e.admission.experience._require = denied
    with pytest.raises(AuthorityError):
        e.admission._prepare_capability(e.service, e.c, e.context, e.request, e.record)
    assert not e.state["writes"]


def test_problem_lock_precedes_pending_check_and_is_independent_of_request_key(
    monkeypatch,
):
    from agent_console import conversation_planning_admission as module

    observations = []
    for key, problem in (("one", None), ("two", None), ("other", "different-problem")):
        e = fixture(monkeypatch)
        e.request = e.request.model_copy(update={"idempotency_key": key})
        if problem is not None:
            target = e.request.target.model_copy(
                update={
                    "problem": e.request.target.problem.model_copy(
                        update={"resource_id": problem}
                    )
                }
            )
            e.request = e.request.model_copy(update={"target": target})
            e.state["proof"] = {
                **e.state["proof"],
                "problem": target.problem.model_dump(mode="json"),
            }
        e.record["request"] = e.request.model_dump(mode="json")
        events = []
        original = e.c.execute

        def execute(sql, params, events=events, original=original):
            events.append(("sql", sql))
            return original(sql, params)

        e.c.execute = execute
        monkeypatch.setattr(
            module,
            "lock",
            lambda c, identity, events=events: events.append(("lock", identity)),
        )
        e.admission._prepare_capability(e.service, e.c, e.context, e.request, e.record)
        assert events[0][0] == events[1][0] == "lock"
        assert events[0][1].startswith("capability-planning-problem:")
        assert events[1][1].startswith("planning:")
        assert events[2][0] == "sql" and "planning_call_preparations" in events[2][1]
        pending = next(
            i
            for i, event in enumerate(events)
            if event[0] == "sql"
            and event[1].startswith(
                "SELECT 1 FROM authorization_admin.context_call_requests"
            )
        )
        first_write = next(
            i
            for i, event in enumerate(events)
            if event[0] == "sql" and event[1].startswith("INSERT")
        )
        assert 0 < pending < first_write
        observations.append((events[0][1], events[1][1]))
    assert observations[0][0] == observations[1][0]
    assert observations[0][1] != observations[1][1]
    assert observations[0][0] != observations[2][0]
