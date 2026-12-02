# ruff: noqa: F401,F811 -- Reuse original isolated canonical owner fixture graph.
"""Same original exact read service, not a new model call/profile substitution."""

from dataclasses import replace

import pytest
from agent_console.catalogue_multisource_context import MultisourceContextReader
from agent_console.catalogue_multisource_provenance import (
    CONTEXT_VERSION,
    validate_context,
)
from agent_console.draft_assistance import DraftAssistanceError, DraftInvocationState
from test_catalogue_derived_read import guarded
from test_catalogue_dialogue_context import conversation
from test_catalogue_invocation_provenance import saved
from test_conversation_catalogue_input import owner
from test_conversation_source_reads import readable_source


def test_previous_v5_profile_is_read_on_its_original_service_with_actual_goal_facts(
    conversation,
):
    e = conversation
    reader = MultisourceContextReader(
        e.reader.records,
        e.reader.service_for,
        allowed_profiles=e.reader.allowed_profiles,
    )
    snapshot, proof = reader.prepare(e.context, "chat", "followup")
    assert proof["version"] == CONTEXT_VERSION and proof["rootMessageId"] == "message"
    assert (
        proof["prior"]["profileRevisionId"] == e.g.service.profile.profile_revision_id
    )
    validate_context(proof, e.context)
    assert reader.reconstruct(e.context, proof) == snapshot
    assert snapshot["input"]["currentQuestionType"] == "UNDERSTANDING"
    assert (
        e.db.journal["state"]["phase"] == "CLARIFY"
        and e.db.value.state is DraftInvocationState.SUCCEEDED
    )


def test_unknown_old_invocation_is_not_rediscovered_as_new_v6_request(conversation):
    e = conversation
    e.db.value = replace(e.db.value, state=DraftInvocationState.OUTCOME_UNKNOWN)
    reader = MultisourceContextReader(
        e.reader.records,
        e.reader.service_for,
        allowed_profiles=e.reader.allowed_profiles,
    )
    with pytest.raises(
        DraftAssistanceError, match="CATALOGUE_DIALOGUE_PRIOR_UNAVAILABLE"
    ):
        reader.prepare(e.context, "chat", "followup")
    assert e.db.journal["state"]["phase"] == "CLARIFY"


@pytest.mark.parametrize("fault", [None, "old_error", "unknown_prior", "wrong_goal"])
def test_goal_failed_pre_new_supplement_preserves_successful_prior(
    conversation, monkeypatch, fault
):
    # Mirror the actual UNDERSTAND/no-Problem journal: failed request is not draft.
    import copy

    import agent_console.catalogue_multisource_context as module
    from agent_console.draft_assistance import DraftResultKind

    e = conversation
    e.db.value = replace(e.db.value, result_kind=DraftResultKind.DRAFT_READY)
    e.db.fact["response"].update(
        resultKind="DRAFT_READY",
        dataNeeds=[],
        draft={"title": "地区销售分析", "description": "用8月销售额对比9月销售额"},
    )
    previous = e.db.value
    e.db.journal["state"].update(
        phase="UNDERSTAND",
        pending="understanding",
        error="Error: PROVIDER_INPUT_BOUND_EXCEEDED",
    )
    # Existing Journey.answer clears old error before its next durable claim.
    if fault != "old_error":
        e.db.journal["state"].pop("error")
    if fault == "unknown_prior":
        e.db.value = replace(previous, state=DraftInvocationState.OUTCOME_UNKNOWN)
    goal = "same-owned-goal"
    monkeypatch.setattr(
        module,
        "journal_for_message",
        lambda *a, **k: (goal, copy.deepcopy(e.db.journal)),
    )
    monkeypatch.setattr(
        module,
        "goal_for_invocation",
        lambda *a: "different-goal" if fault == "wrong_goal" else goal,
    )
    reader = MultisourceContextReader(
        e.reader.records,
        e.reader.service_for,
        allowed_profiles=e.reader.allowed_profiles,
    )
    if fault:
        reason = {
            "old_error": "CATALOGUE_DIALOGUE_UNSTARTED_GOAL_REQUIRED",
            "unknown_prior": "CATALOGUE_DIALOGUE_PRIOR_UNAVAILABLE",
            "wrong_goal": "CATALOGUE_DIALOGUE_GOAL_CHANGED",
        }[fault]
        with pytest.raises(DraftAssistanceError, match=reason):
            reader.prepare(e.context, "chat", "followup")
    else:
        snapshot, proof = reader.prepare(e.context, "chat", "followup")
        assert proof["goalId"] == goal
        assert proof["prior"]["invocationId"] == previous.invocation_id
        assert snapshot["target"]["kind"] == "UNSTARTED_GOAL"
    assert e.db.journal["state"]["draft"]["invocationId"] == previous.invocation_id
    assert previous.state is DraftInvocationState.SUCCEEDED
