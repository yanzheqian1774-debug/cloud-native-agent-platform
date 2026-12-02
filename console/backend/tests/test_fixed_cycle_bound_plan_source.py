"""Fixed-cycle exact projection, without inventing executable legacy semantics."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as N
from unittest.mock import Mock

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.fixed_work_bound_source import (
    BoundCyclePlanSource,
    fixed_cycle_selections,
)
from agent_console.fixed_work_service_admission import ServicePlanningRegistry
from agent_console.native_data_adapters import capabilities
from agent_console.plan_suggestion_domain import (
    ExactReference,
    FlexiblePlanSemantics,
    PlanningConflict,
    PlanSemantics,
)
from agent_console.planning_source_reference import approved_source
from agent_console.readonly_native_policy import ServiceNativeReadonlyWork
from test_plan_suggestion_v2 import sample
from test_planning_contracts import modern


def ref(kind):
    return ExactReference(resource_id=kind, revision_id=kind + ":r1", digest="a" * 64)


def work():
    return ServiceNativeReadonlyWork(
        namespace="t",
        securityDomain="d",
        subject="service:cycle",
        problem=ref("problem"),
        sourceContentDigests=("b" * 64,),
        case="native_readonly",
        nativeAgentName="native-test",
        expiresAt=datetime.now(UTC) + timedelta(hours=1),
        adapter=capabilities("synthetic-delivery-source.v1")[0],
        **{
            k: ref(v)
            for k, v in {
                "source": "knowledge",
                "employee": "employee",
                "skill": "skill",
                "agent": "agent",
                "runtime": "runtime",
            }.items()
        },
    )


def sem():
    doc = modern(("READ_DATA", "VALIDATE_DATA", "ANALYZE_DATA", "RENDER_REPORT"))
    doc["requirements"][1]["kind"] = "KNOWLEDGE"
    for r in doc["requirements"]:
        r["required"] = False
    return FlexiblePlanSemantics.model_validate(doc)


def test_projection_does_not_rewrite_or_relax_ordinary_source_contract():
    s = sem()
    before = s.model_dump_json()
    assert fixed_cycle_selections(s, work()) == {
        "employee": ref("employee"),
        "snapshot": ref("knowledge"),
    }
    assert s.model_dump_json() == before
    with pytest.raises(
        PlanningConflict, match="SOURCE_CHANGE_EXACT_OLD_SOURCE_REQUIRED"
    ):
        approved_source(s)


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("source", "FIXED_CYCLE_PLAN_RESOURCE_CHANGED"),
        ("employee", "FIXED_CYCLE_PLAN_RESOURCE_CHANGED"),
        ("operation", "FIXED_CYCLE_PLAN_OPERATION_UNBOUND"),
        ("workflow_used", "FIXED_CYCLE_PLAN_RESOURCE_UNBOUND"),
        ("workflow_required", "FIXED_CYCLE_PLAN_RESOURCE_UNBOUND"),
        ("workflow_selected", "FIXED_CYCLE_PLAN_RESOURCE_UNBOUND"),
    ],
)
def test_mismatches_are_not_guessed_or_replaced(mutation, reason):
    d = sem().model_dump(mode="json")
    if mutation in {"source", "employee"}:
        d["requirements"][int(mutation == "source")]["selected"] = ref(
            "other"
        ).model_dump()
    elif mutation == "operation":
        d["requirements"][0]["operation"] = "WRITE_ORDER"
    else:
        r = {
            **d["requirements"][1],
            "requirement_id": "workflow",
            "kind": "WORKFLOW",
            "required": mutation == "workflow_required",
        }
        if mutation == "workflow_selected":
            r["selected"] = ref("workflow").model_dump()
        d["requirements"].append(r)
        if mutation == "workflow_used":
            d["tasks"][-1]["requirement_ids"].append("workflow")
    with pytest.raises(AuthorityError, match=reason):
        fixed_cycle_selections(FlexiblePlanSemantics.model_validate(d), work())


def test_unsupported_task_operation_refuses():
    w = work().model_copy(
        update={
            "adapter": work().adapter.model_copy(update={"operations": ("READ_DATA",)})
        }
    )
    with pytest.raises(AuthorityError, match="FIXED_CYCLE_PLAN_OPERATION_UNBOUND"):
        fixed_cycle_selections(sem(), w)


def test_unused_optional_workflow_is_retained_but_not_selected():
    d = sem().model_dump(mode="json")
    d["requirements"].append(
        {**d["requirements"][1], "requirement_id": "workflow", "kind": "WORKFLOW"}
    )
    s = FlexiblePlanSemantics.model_validate(d)
    assert (
        "workflow" not in fixed_cycle_selections(s, work()) and len(s.requirements) == 3
    )


def test_saved_v2_optional_workflow_does_not_gain_invented_operations():
    d = sample()
    for r in d["requirements"]:
        r["required"] = False
    d["requirements"].append(
        {**d["requirements"][1], "kind": "WORKFLOW", "requirement_id": "workflow"}
    )
    d["tasks"][-1]["requirement_ids"].append("workflow")
    s = PlanSemantics.model_validate(d)
    before = s.model_dump_json()
    with pytest.raises(AuthorityError, match="FIXED_CYCLE_PLAN_OPERATION_UNBOUND"):
        fixed_cycle_selections(s, work())
    assert s.model_dump_json() == before


def test_no_incoming_owner_dict_or_swapped_automation():
    p = BoundCyclePlanSource(
        ServicePlanningRegistry(None, None, None), "event", N(automation=object())
    )
    with pytest.raises(AuthorityError, match="FIXED_CYCLE_SOURCE_OWNER_CHANGED"):
        p.resolve(None, None, object())
    p = BoundCyclePlanSource({}, "event", N(automation=None))
    with pytest.raises(AuthorityError, match="FIXED_CYCLE_SOURCE_OWNER_REQUIRED"):
        p.resolve(None, None, None)


def test_current_denial_stops_before_binding_read(monkeypatch):
    import agent_console.fixed_work_bound_source as source
    from agent_console.fixed_work_bound_policy import BoundServicePlanningPolicy

    r = ServicePlanningRegistry(None, None, None)
    r._policy = lambda: object.__new__(BoundServicePlanningPolicy)
    r.authorize_confirmed_plan = Mock(side_effect=AuthorityError("CURRENT_REVOKED"))
    reader = Mock(side_effect=AssertionError("no fallback"))
    monkeypatch.setattr(source, "read", reader)
    a = object()
    p = BoundCyclePlanSource(r, "event", N(automation=a))
    call = N(connection="same-c", context="ctx")
    with pytest.raises(AuthorityError, match="CURRENT_REVOKED"):
        p.resolve(call, "plan", a)
    r.authorize_confirmed_plan.assert_called_once_with("same-c", "ctx", "event", "plan")
    reader.assert_not_called()


def test_original_non_native_readonly_leaf_keeps_original_source_branch():
    from agent_console.fixed_work_bound_source import cycle_source_kwargs
    from agent_console.readonly_continuation_policy import ReadonlyContinuationPolicy

    old = ReadonlyContinuationPolicy(policyId="old", policyVersion="1", works=())
    forbidden = Mock(side_effect=AssertionError("must not replace the old branch"))
    assert cycle_source_kwargs(N(_policy=forbidden), "event", N(policy=old), None) == {}
    forbidden.assert_not_called()
