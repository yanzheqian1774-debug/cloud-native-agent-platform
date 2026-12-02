"""Capability workflow guards preserve exact authority and avoid ACTIVE cycles."""

from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.capability_problem_workflow import validate_step
from agent_console.capability_work_input import work_input
from agent_console.conversation_work_authorization import ConversationWorkAuthorization
from test_capability_origin_preparation_scope import fixture


def environment(monkeypatch):
    e = fixture(monkeypatch)
    e.resolved["contract"]["acceptanceCriteria"] = ["Evidence is readable"]
    e.current["description"] = e.resolved["contract"]["objective"]

    def forbid(*args):
        raise AssertionError("pre-criterion owner must not require ACTIVE criteria")

    monkeypatch.setattr(
        "agent_console.capability_planning_admission.verify_current", forbid
    )
    e.expected = work_input(e.resolved)["criterion"]
    e.grants = []
    e.call.authority = NS(require=lambda *args: e.grants.append(args))
    e.criterion = NS(
        criterion_type=NS(value=e.expected["criterionType"]),
        measurement=e.expected["measurement"],
        required_evidence_kinds=(),
        evaluator_type=e.expected["evaluatorType"],
        evaluator_version=e.expected["evaluatorVersion"],
        applicability=e.expected["applicability"],
        created_by=e.call.context.principal_id,
    )
    e.automation.planning.problems.get_criterion_revision = lambda *args, **kw: (
        e.criterion
    )
    e.automation.planning.problems.list_criteria_set_revisions = lambda *args, **kw: [
        NS(
            problem_revision_id=e.current["target"]["problem"]["revision_id"],
            ordered_criterion_revision_ids=("fixed-criterion",),
        )
    ]
    return e


def test_initial_criterion_checks_current_scope_without_active_set(monkeypatch):
    e = environment(monkeypatch)
    validate_step(
        e.automation, e.call, e.resolved, e.current, "WRITE_CRITERION", e.expected
    )
    assert e.grants == []


@pytest.mark.parametrize(
    "change", ["applicability", "measurement", "predecessorRevisionId"]
)
def test_criterion_cannot_change_fixed_contract_or_revise_history(monkeypatch, change):
    e = environment(monkeypatch)
    payload = deepcopy(e.expected)
    payload[change] = "changed"
    with pytest.raises(AuthorityError, match="CRITERIA_MISMATCH"):
        validate_step(
            e.automation, e.call, e.resolved, e.current, "WRITE_CRITERION", payload
        )


def test_set_and_active_transition_check_real_fixed_criterion_not_active_input(
    monkeypatch,
):
    e = environment(monkeypatch)
    validate_step(
        e.automation,
        e.call,
        e.resolved,
        e.current,
        "WRITE_CRITERIA_SET",
        {
            "problemRevisionId": e.current["target"]["problem"]["revision_id"],
            "orderedCriterionRevisionIds": ["fixed-criterion"],
        },
    )
    validate_step(
        e.automation,
        e.call,
        e.resolved,
        e.current,
        "TRANSITION_PROBLEM",
        {"toState": "ACTIVE"},
    )
    assert [g[1] for g in e.grants] == [
        "SUCCESS_CRITERION",
        "SUCCESS_CRITERIA_SET",
        "SUCCESS_CRITERION",
    ]


@pytest.mark.parametrize(
    "change", ["foreign-creator", "foreign-contract", "revoked-read", "no-set"]
)
def test_set_transition_reject_foreign_facts_and_missing_permissions(
    monkeypatch, change
):
    e = environment(monkeypatch)
    if change == "foreign-creator":
        e.criterion.created_by = "another-actor"
    elif change == "foreign-contract":
        e.criterion.applicability = {}
    elif change == "revoked-read":

        def deny(*args):
            raise AuthorityError("AUTHORIZATION_NOT_FOUND")

        e.call.authority.require = deny
    else:
        e.automation.planning.problems.list_criteria_set_revisions = (
            lambda *args, **kw: []
        )
    with pytest.raises(AuthorityError):
        validate_step(
            e.automation,
            e.call,
            e.resolved,
            e.current,
            "TRANSITION_PROBLEM",
            {"toState": "ACTIVE"},
        )


def test_guard_capability_branch_does_not_issue_draft_or_model_permissions():
    from contextlib import nullcontext

    guard = ConversationWorkAuthorization.__new__(ConversationWorkAuthorization)
    seen = []
    guard.experience = NS(matches=lambda context: True)
    guard.repository = NS(connection_scope=lambda: nullcontext("same-connection"))

    def workflow(*args):
        seen.append(args)
        return True

    guard.planning = NS(capability_source_reader=NS(workflow=workflow))

    def forbidden(*args):
        raise AssertionError("capability source must not use draft grant issuer")

    guard._issue = forbidden
    grant = object()
    guard.before("caller", "WRITE_CRITERION", {"problemId": "fixed"}, {}, (grant,))
    assert seen == [
        ("same-connection", "caller", "WRITE_CRITERION", {"problemId": "fixed"}, {})
    ]

    def denied(*args):
        raise AuthorityError("CAPABILITY_CREATOR_PROOF_CHANGED")

    guard.planning.capability_source_reader.workflow = denied
    with pytest.raises(AuthorityError, match="CREATOR_PROOF_CHANGED"):
        guard.before("caller", "WRITE_CRITERION", {"problemId": "other"}, {}, (grant,))


def test_non_capability_source_keeps_original_draft_resolver():
    from contextlib import nullcontext

    guard = ConversationWorkAuthorization.__new__(ConversationWorkAuthorization)
    guard.experience = NS(matches=lambda context: True)
    guard.repository = NS(connection_scope=lambda: nullcontext("connection"))
    guard.planning = NS(capability_source_reader=NS(workflow=lambda *args: False))
    seen = []
    guard._issue = lambda context, resolve: seen.append(resolve)
    guard.before(
        "caller",
        "TRANSITION_PROBLEM",
        {"toState": "ACTIVE"},
        {"problem_id": "draft"},
        (),
    )
    assert len(seen) == 1


@pytest.mark.parametrize("mode", ["valid", "foreign-owner", "ambiguous", "unrelated"])
def test_reader_uses_saved_owner_effect_current_head_and_same_connection(
    monkeypatch, mode
):
    from contextlib import nullcontext

    from agent_console import capability_problem_workflow as module

    context = NS(
        principal_id="ordinary", scope=NS(tenant_id="tenant", security_domain="domain")
    )
    rows = (
        []
        if mode == "unrelated"
        else [{"conversation_id": "chat", "message_id": "source"}]
    )
    if mode == "ambiguous":
        rows *= 2
    queries = []

    def execute(sql, params):
        queries.append((sql, params))
        return NS(fetchall=lambda: rows)

    connection = NS(execute=execute)
    head = NS(
        current_revision_id="rev",
        created_by="ordinary",
        owner_id="other" if mode == "foreign-owner" else "ordinary",
    )
    repository = NS(
        get_aggregate=lambda *args, **kw: head,
        get_problem=lambda *args, **kw: [
            NS(revision_id="rev", description="fixed", digest="a" * 64)
        ],
    )
    automation = NS(planning=NS(problems=repository))
    authorizer = NS(
        controller=NS(
            protected_request=lambda: nullcontext(NS(generation=39)),
            readiness=NS(recovery_epoch=1),
        )
    )
    seen = []

    def source(call, chat, message):
        assert call.connection is connection and (chat, message) == ("chat", "source")
        return {"fixed": "contract"}

    monkeypatch.setattr(module, "validate_step", lambda *args: seen.append(args))
    read = module.workflow_reader(automation, source, authorizer)
    if mode in {"foreign-owner", "ambiguous"}:
        with pytest.raises(AuthorityError, match="CREATOR_PROOF"):
            read(connection, context, "WRITE_CRITERION", {"problemId": "problem"}, {})
        assert seen == []
    else:
        assert read(
            connection, context, "WRITE_CRITERION", {"problemId": "problem"}, {}
        ) is (mode == "valid")
        assert len(seen) == (1 if mode == "valid" else 0)
    assert queries[0][1] == ("tenant", "domain", "problem")
