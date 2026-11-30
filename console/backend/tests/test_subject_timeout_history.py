"""One normal old Plan/history read; no new execution or real provider."""

# ruff: noqa: F401,F811 -- Reuse unchanged normal isolated owner fixtures.
from dataclasses import replace

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.owned_business_work_reader import OwnedBusinessWorkReader
from agent_console.plan_suggestion_domain import ExactReference, ProposalRevision
from agent_console.policy_plan_confirmation import PolicyPlanConfirmation
from agent_console.test_subject_composition import SubjectHistoricalBusinessRead
from agent_console.workbench_owner_authorization import (
    AuthorizedOwnerAuthority,
    AuthorizedOwnerCall,
)
from owned_business_consumer_support import (
    configure_scope,
    prepare_current_resource_reads,
    prepare_source,
    resource_automation,
)
from owned_business_planning_support import generate_proposal
from test_context_call_admission import env
from test_conversation_experience_admission import pytestmark as pgmark
from test_conversation_relation_bff import routed
from test_owned_business_admission import owned_created, owned_ready
from test_owned_business_consumer_chain import cleanup_consumer_resources
from test_owned_conversation_bff import ordinary
from test_recovery_bound_understanding import setup
from test_understanding_adoption_bff import adopted

pytestmark = [
    pgmark,
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready",
        [
            dict(
                mode="SOURCE_SUCCESSOR",
                prepare_source=prepare_source,
                configure_scope=configure_scope,
            )
        ],
        indirect=True,
    ),
]


def test_actual_old_plan_and_work_history_stay_read_only(owned_created, tmp_path):
    e = owned_created
    generate_proposal(e)
    automation, adapter = resource_automation(e, e.consumer_planning_app, tmp_path)
    prepare_current_resource_reads(e, automation)
    proposal = e.consumer_proposal
    generation = automation.grants.generation.generation
    request = dict(
        problem=proposal["semantics"]["target"]["problem"],
        revision=proposal["revision"],
        digest=ProposalRevision.model_validate(proposal).digest,
        expectedPlanVersion=0,
        idempotencyKey="timeout-old-plan-fixture",
    )
    with e.repo.connection_scope() as c:
        result = PolicyPlanConfirmation(automation)(
            AuthorizedOwnerCall(
                "CONFIRM_POLICY_PLAN",
                e.context,
                c,
                request,
                {"proposal_id": proposal["proposal_id"]},
                {},
                (),
                AuthorizedOwnerAuthority(adapter, e.context, c, generation, ()),
                generation,
                1,
            )
        )
    assert result["executionStarted"] is False
    plan = result["confirmation"]["plan"]
    read = e.consumer_planning_app.read(
        e.consumer_planning_principal, plan["plan_id"], plan["version"]
    )
    assert read["plan"] == plan
    original = e.business_owner.work_reader
    retained = OwnedBusinessWorkReader(
        original.path,
        original.authorization,
        original.generation,
        original.recovery_epoch,
        _retained_read_only=True,
        environment=original.environment,
    )
    readonly = SubjectHistoricalBusinessRead(retained)
    revision = e.created["revision"]
    problem = ExactReference(
        resource_id=revision["business_problem_id"],
        revision_id=revision["revision_id"],
        digest=revision["digest"],
    )
    with e.repo.connection_scope() as c:
        history = readonly.work(c, e.context, problem, history=True)
    assert history.history_only and history.policy_digest == original.policy.digest
    assert (
        e.consumer_planning_app.read(
            e.consumer_planning_principal, plan["plan_id"], plan["version"]
        )
        == read
    )
    with pytest.raises((AuthorityError, ValueError), match="HISTORY_ONLY"):
        readonly.work(None, e.context, problem)
    with pytest.raises((AuthorityError, ValueError), match="HISTORY_ONLY"):
        readonly.planning_basis(None, None, None)
    with pytest.raises((AuthorityError, ValueError), match="SCOPE_DENIED"):
        readonly.work(
            None,
            replace(e.context, principal_id="human:another"),
            problem,
            history=True,
        )
    assert len(e.calls) == e.business_model_call_count
