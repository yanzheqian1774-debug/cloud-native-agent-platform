"""Exact material-only boundary; no model inference or authorization fixtures."""

from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.execution_preparation import ExecutionPreparationError
from agent_console.owned_business_source_successor import material_difference
from agent_console.plan_suggestion_domain import PlanningConflict
from agent_console.planning_source_lineage import before_start, require_unstarted
from test_native_document_tools import SOURCE


def changed():
    old = deepcopy(SOURCE)
    old["confirmedScope"] = "production"
    new = deepcopy(old)
    next(d for d in new["documents"] if d["role"] == "SUBMISSION")["text"] += (
        "\nUpdated submitted material."
    )
    return old, new


def test_material_only_is_structural_evidence_not_semantic_validation():
    old, new = changed()
    evidence = material_difference(old, new)
    assert evidence["kind"] == "SUBMISSION_ONLY"
    assert evidence["before"] != evidence["after"]
    assert old != new and evidence["confirmedScope"] == "production"


@pytest.mark.parametrize("fault", ["scope", "policy", "unchanged", "invalid"])
def test_standards_scope_or_invalid_source_are_not_material_successors(fault):
    old, new = changed()
    if fault == "scope":
        new["confirmedScope"] = None
    elif fault == "policy":
        next(d for d in new["documents"] if d["role"] == "POLICY")["text"] += "new rule"
    elif fault == "unchanged":
        new = deepcopy(old)
    else:
        new["documents"] = []
    with pytest.raises((AuthorityError, ValueError)):
        material_difference(old, new)


class State:
    def __init__(self, *, started=False, dispatched=False, superseded=False):
        self.started, self.dispatched, self.superseded = started, dispatched, superseded
        self.calls = []

    def execute(self, sql, args=None):
        self.calls.append((sql, args))
        row = None
        if "to_regclass" in sql:
            row = dict(runs=True, commands=True, prepared=True, name=True)
        elif "FROM execution_authority.workflow_runs" in sql:
            row = {"exists": 1} if self.started else None
        elif "FROM execution_authority.native_dispatch_commands" in sql:
            row = {"exists": 1} if self.dispatched else None
        elif "FROM execution_authority.resource_policy_plan_commands" in sql:
            row = {"exists": 1} if self.superseded else None
        else:
            assert sql.startswith("SELECT pg_advisory_xact_lock")
        return NS(fetchone=lambda: row)


def preparation():
    return NS(
        namespace="n",
        security_domain="d",
        plan_id="plan",
        plan_version=1,
        semantics=NS(target=NS(problem=NS(resource_id="problem"))),
    )


def test_confirmation_and_start_use_identical_scope_actor_problem_lock():
    c = State()
    require_unstarted(c, "n", "d", "human:one", "problem")
    expected = c.calls[0]
    c.calls.clear()
    before_start(c, NS(principal_id="human:one"), preparation())
    assert c.calls[0] == expected
    assert all(sql.startswith("SELECT") for sql, _ in c.calls)


@pytest.mark.parametrize("state", ["started", "dispatched"])
def test_any_started_or_unknown_dispatch_is_not_claimed_unstarted(state):
    with pytest.raises(PlanningConflict, match="SOURCE_CHANGE_PRIOR"):
        require_unstarted(State(**{state: True}), "n", "d", "human:one", "problem")


def test_old_start_is_denied_after_persisted_confirmed_source_successor():
    with pytest.raises(ExecutionPreparationError, match="SOURCE_PLAN_SUPERSEDED"):
        before_start(
            State(superseded=True), NS(principal_id="human:one"), preparation()
        )


@pytest.mark.parametrize("meaning_change", [False, True])
def test_document_criterion_rebind_does_not_authorize_a_new_meaning(meaning_change):
    from dataclasses import replace
    from datetime import UTC, datetime

    from agent_console.business_problem_domain import (
        CriterionType,
        SuccessCriterionRevision,
    )
    from agent_console.execution_domain import ScopeIdentity
    from agent_console.plan_suggestion_domain import ExactReference, ProblemTarget
    from agent_console.planning_source_change import criterion_impacts

    left = dict(resource_id="source", revision_id="1", digest="a" * 64)
    right = dict(resource_id="source-new", revision_id="1", digest="b" * 64)
    scope = ScopeIdentity("n", "d")
    a = SuccessCriterionRevision(
        scope,
        "criterion",
        "c1",
        1,
        None,
        CriterionType.HUMAN_EVALUATED,
        {"rubric": "same standard"},
        (),
        "HUMAN",
        "v1",
        {"sourceReference": left},
        "human:one",
        datetime.now(UTC),
    )
    b = replace(
        a,
        revision_id="c2",
        revision=2,
        predecessor_revision_id="c1",
        applicability={"sourceReference": right},
        measurement={"rubric": "different meaning"}
        if meaning_change
        else a.measurement,
        digest="",
    )
    problem = ExactReference(resource_id="problem", revision_id="p1", digest="c" * 64)
    target = ProblemTarget(
        problem=problem,
        criteria=ExactReference(
            resource_id="problem", revision_id="set1", digest="d" * 64
        ),
        criterion_revision_ids=("c1",),
        expected_problem_version=1,
    )
    current = target.model_copy(update={"criterion_revision_ids": ("c2",)})
    # Only the deterministic criterion comparator is isolated here. Current
    # target permissions/publication are exercised separately by the PG owner.
    app = NS(
        validate_target=lambda *args: None,
        scope=lambda principal: scope,
        problems=NS(
            get_criterion_revision=lambda scope, key, **kwargs: {"c1": a, "c2": b}[key]
        ),
    )
    if meaning_change:
        with pytest.raises(PlanningConflict, match="CRITERION_MEANING_CHANGED"):
            criterion_impacts(
                app,
                None,
                None,
                NS(target=target),
                current,
                changed()[1],
                {"c1": "c2"},
                source_reference=right,
                predecessor_reference=left,
            )
    else:
        assert (
            criterion_impacts(
                app,
                None,
                None,
                NS(target=target),
                current,
                changed()[1],
                {"c1": "c2"},
                source_reference=right,
                predecessor_reference=left,
            )
            == []
        )
