"""Explicit v8 resource/configuration only; no old resource upgrades."""

import json
from copy import deepcopy

import pytest
from agent_console.native_document_resource_bundle import resource_content
from agent_console.native_document_skill import document_executor_revision
from agent_console.native_semantic_document_skill import (
    NativeSemanticDocumentSkillExecutor as Executor,
)
from agent_console.native_typed_document_skill import (
    NativeTypedQuestionDocumentSkillExecutor as Old,
)
from agent_console.native_wait_configuration import (
    DurableWaitConfiguration,
    SemanticQuestionWaitConfiguration,
    TypedQuestionWaitConfiguration,
)
from test_native_semantic_document import SOURCE


def test_four_operations_pin_exact_v8_without_widening_old_output_contract():
    flags = dict(
        bound_employee=True,
        confirmed_user_scope=True,
        rule_bound=True,
        durable_wait=True,
        typed_questions=True,
    )
    old = resource_content(SOURCE, **flags)
    new = resource_content(SOURCE, **flags, semantic_advice=True)
    assert (
        document_executor_revision(new["skill"]["operations"]).executor_revision == "8"
    )
    assert (
        document_executor_revision(old["skill"]["operations"]).executor_revision == "7"
    )
    assert len(new["skill"]["operations"]) == 4
    for a, b in zip(
        old["skill"]["operations"], new["skill"]["operations"], strict=True
    ):
        assert a["inputSchema"] == b["inputSchema"]
        assert a["outputSchema"] == b["outputSchema"]
        assert (
            b["executorConfigurationDigest"] == Executor.revision.configuration_digest
        )
    changed = deepcopy(new["skill"])
    changed["operations"][0]["executorConfigurationDigest"] = "0" * 64
    with pytest.raises(ValueError, match="DOCUMENT_EXECUTOR_REVISION_MISMATCH"):
        document_executor_revision(changed["operations"])
    with pytest.raises(ValueError, match="SEMANTIC_EXACT_TYPED"):
        resource_content(SOURCE, semantic_advice=True)


def test_wait_v3_exact_opt_in_and_old_v2_cannot_silently_bind_v8(tmp_path):
    ref = Executor.revision
    value = dict(
        schemaVersion="native-durable-wait.v3",
        enabled=True,
        executorId=ref.executor_id,
        executorRevision=ref.executor_revision,
        executorConfigurationDigest=ref.configuration_digest,
        nativeRuntimePolicyDigest="a" * 64,
        maximumHumanWaitSeconds=1200,
        typedQuestions=True,
        semanticAdvice="document-semantic-advice.v1",
    )
    path = tmp_path / "wait.json"
    path.write_text(json.dumps(value))
    assert isinstance(
        DurableWaitConfiguration.load(path, "a" * 64), SemanticQuestionWaitConfiguration
    )
    with pytest.raises(ValueError, match="RUNTIME_BINDING_CHANGED"):
        DurableWaitConfiguration.load(path, "b" * 64)
    wrong = {**value, "schemaVersion": "native-durable-wait.v2"}
    wrong.pop("semanticAdvice")
    with pytest.raises(ValueError, match="TYPED_QUESTION_EXECUTOR_BINDING"):
        TypedQuestionWaitConfiguration.model_validate(wrong)
    wrong.update(
        executorRevision="7",
        executorConfigurationDigest=Old.revision.configuration_digest,
    )
    assert TypedQuestionWaitConfiguration.model_validate(wrong).executorRevision == "7"
