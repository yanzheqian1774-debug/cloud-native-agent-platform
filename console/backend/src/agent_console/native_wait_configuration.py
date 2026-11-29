"""Explicit immutable successor configuration; no old executor/runtime upgrade."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from .native_document_skill import NativeDurableDocumentSkillExecutor


class DurableWaitConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    _file_digest: str | None = PrivateAttr(default=None)
    schemaVersion: Literal["native-durable-wait.v1"]
    enabled: Literal[True]
    executorId: str
    executorRevision: str
    executorConfigurationDigest: str
    nativeRuntimePolicyDigest: str = Field(pattern="^[0-9a-f]{64}$")
    maximumHumanWaitSeconds: int = Field(ge=181, le=86400)

    @model_validator(mode="after")
    def exact_successor(self):
        expected = NativeDurableDocumentSkillExecutor.revision
        if (
            self.executorId,
            self.executorRevision,
            self.executorConfigurationDigest,
        ) != (
            expected.executor_id,
            expected.executor_revision,
            expected.configuration_digest,
        ):
            raise ValueError("NATIVE_WAIT_EXECUTOR_BINDING_REQUIRED")
        return self

    @classmethod
    def load(cls, path, runtime_policy_digest):
        raw = Path(path).read_bytes()
        document = json.loads(raw)
        if (
            cls is DurableWaitConfiguration
            and document.get("schemaVersion") == "native-durable-wait-set.v1"
        ):
            return load_wait_set(document, runtime_policy_digest)
        model = (
            SemanticQuestionWaitConfiguration
            if cls is DurableWaitConfiguration
            and document.get("schemaVersion") == "native-durable-wait.v3"
            else TypedQuestionWaitConfiguration
            if cls is DurableWaitConfiguration
            and document.get("schemaVersion") == "native-durable-wait.v2"
            else cls
        )
        value = model.model_validate(document)
        if value.nativeRuntimePolicyDigest != runtime_policy_digest:
            raise ValueError("NATIVE_WAIT_RUNTIME_BINDING_CHANGED")
        value._file_digest = sha256(raw).hexdigest()
        return value


class TypedQuestionWaitConfiguration(DurableWaitConfiguration):
    """Explicit v7-only successor; v1 fields and executor binding stay frozen."""

    schemaVersion: Literal["native-durable-wait.v2"]
    typedQuestions: Literal[True]

    @model_validator(mode="after")
    def exact_successor(self):
        from .native_typed_document_skill import (
            NativeTypedQuestionDocumentSkillExecutor,
        )

        expected = NativeTypedQuestionDocumentSkillExecutor.revision
        if (
            self.executorId,
            self.executorRevision,
            self.executorConfigurationDigest,
        ) != (
            expected.executor_id,
            expected.executor_revision,
            expected.configuration_digest,
        ):
            raise ValueError("NATIVE_TYPED_QUESTION_EXECUTOR_BINDING_REQUIRED")
        return self


class SemanticQuestionWaitConfiguration(TypedQuestionWaitConfiguration):
    """Exact v8 opt-in; old v1/v2 retain their exact executor bindings."""

    schemaVersion: Literal["native-durable-wait.v3"]
    semanticAdvice: Literal["document-semantic-advice.v1"]

    @model_validator(mode="after")
    def exact_successor(self):
        from .native_semantic_document_skill import NativeSemanticDocumentSkillExecutor

        expected = NativeSemanticDocumentSkillExecutor.revision
        if (
            self.executorId,
            self.executorRevision,
            self.executorConfigurationDigest,
        ) != (
            expected.executor_id,
            expected.executor_revision,
            expected.configuration_digest,
        ):
            raise ValueError("NATIVE_SEMANTIC_EXECUTOR_BINDING_REQUIRED")
        return self


@dataclass(frozen=True, slots=True)
class LoadedWaitSet:
    legacy: TypedQuestionWaitConfiguration
    successor: SemanticQuestionWaitConfiguration
    legacy_pin: object
    successor_pin: object

    def __getattr__(self, name):
        # Original callers still see the unchanged selected v7 configuration.
        return getattr(self.legacy, name)

    def select(self, executor):
        for value, pin in (
            (self.legacy, self.legacy_pin),
            (self.successor, self.successor_pin),
        ):
            if wait_key(value) == executor:
                pin.bytes()  # current exact bytes, not a request-supplied digest
                return value
        raise ValueError("NATIVE_WAIT_EXECUTOR_BINDING_CHANGED")

    def configurations(self):
        return tuple(self.select(wait_key(v)) for v in (self.legacy, self.successor))


def wait_key(value):
    return (value.executorId, value.executorRevision, value.executorConfigurationDigest)


def selected_wait(configuration, executor):
    if isinstance(configuration, LoadedWaitSet):
        return configuration.select(executor)
    if configuration is None or wait_key(configuration) != executor:
        raise ValueError("NATIVE_WAIT_EXECUTOR_BINDING_CHANGED")
    return configuration


def selected_wait_digest(configuration, executor):
    value = selected_wait(configuration, executor)
    if value._file_digest is None:
        raise ValueError("NATIVE_WAIT_CONFIGURATION_FILE_REQUIRED")
    return value._file_digest


def load_wait_set(document, runtime_policy_digest):
    from .model_policy_approval import PinnedFile

    class WaitSet(BaseModel):
        model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
        schemaVersion: Literal["native-durable-wait-set.v1"]
        nativeRuntimePolicyDigest: str = Field(pattern="^[0-9a-f]{64}$")
        legacy: PinnedFile
        successor: PinnedFile

    value = WaitSet.model_validate(document)
    if value.nativeRuntimePolicyDigest != runtime_policy_digest:
        raise ValueError("NATIVE_WAIT_RUNTIME_BINDING_CHANGED")
    # Exact child schemas prohibit recursive sets or delegated selector chains.
    legacy = TypedQuestionWaitConfiguration.model_validate(
        json.loads(value.legacy.bytes())
    )
    successor = SemanticQuestionWaitConfiguration.model_validate(
        json.loads(value.successor.bytes())
    )
    if (
        legacy.nativeRuntimePolicyDigest != runtime_policy_digest
        or successor.nativeRuntimePolicyDigest != runtime_policy_digest
    ):
        raise ValueError("NATIVE_WAIT_RUNTIME_BINDING_CHANGED")
    if legacy.maximumHumanWaitSeconds != successor.maximumHumanWaitSeconds:
        raise ValueError("NATIVE_WAIT_SET_HUMAN_WINDOW_CHANGED")
    legacy._file_digest = value.legacy.sha256
    successor._file_digest = value.successor.sha256
    return LoadedWaitSet(legacy, successor, value.legacy, value.successor)


def selected_wait_runtime(runtime, executor):
    from copy import copy

    configuration = selected_wait(runtime.durable_wait, executor)
    if configuration is runtime.durable_wait:
        return runtime
    view = copy(runtime)
    view.durable_wait = configuration
    return view
