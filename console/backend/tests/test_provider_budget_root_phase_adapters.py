"""Original phase contracts, not a grant or a model invocation proof."""

import pytest
from agent_console.draft_assistance_policy import policy_for
from agent_console.provider_budget_subject_basis import root_runtime_adapter_supported

PHASES = (
    ("v3-execution", "conversation-understanding-output.v3-execution"),
    ("v3-relation", "conversation-understanding-output.v3-relation"),
    ("v3-relation-adoption", "conversation-understanding-output.v3-relation-adoption"),
    (
        "v3-relation-adoption-source",
        "conversation-understanding-output.v3-relation-adoption",
    ),
    (
        "v3-relation-adoption-source-answers",
        "conversation-understanding-output.v3-relation-adoption-answers",
    ),
    ("v4-structured-conversation", "conversation-understanding-wire.v4"),
)


def document(revision, schema):
    return {
        "adapter": {"id": "openai-responses-draft", "revision": revision},
        "outputSchemaVersion": schema,
    }


@pytest.mark.parametrize("revision,schema", PHASES)
def test_original_normal_phase_contract_is_supported(revision, schema):
    assert policy_for(revision, schema).revision == revision
    assert root_runtime_adapter_supported(document(revision, schema), planning=False)


@pytest.mark.parametrize("revision,schema", PHASES)
def test_phase_revision_does_not_accept_another_output_or_planning(revision, schema):
    assert not root_runtime_adapter_supported(
        document(revision, schema + ".wrong"), planning=False
    )
    assert not root_runtime_adapter_supported(document(revision, schema), planning=True)


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {"adapter": None},
        {},
        document(
            "v5-catalogue-dialogue", "conversation-understanding-wire.v5-dialogue"
        ),
        document(
            "v6-catalogue-multisource", "conversation-understanding-wire.v6-multisource"
        ),
        document("v7-unknown", "conversation-understanding-wire.v4"),
    ],
)
def test_unknown_or_adopted_contract_cannot_claim_root_provenance(value):
    assert not root_runtime_adapter_supported(value, planning=False)
    assert not root_runtime_adapter_supported(value, planning=True)


def test_original_planning_contract_stays_separate():
    value = document("v1", "plan-suggestion-output.v1")
    assert root_runtime_adapter_supported(value, planning=True)
    assert not root_runtime_adapter_supported(value, planning=False)
