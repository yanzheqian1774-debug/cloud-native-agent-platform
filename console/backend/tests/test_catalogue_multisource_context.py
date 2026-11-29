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
