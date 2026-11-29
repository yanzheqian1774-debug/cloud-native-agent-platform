"""Exact temporary wait files, no grants/model/configuration writes."""

import json
from hashlib import sha256

from agent_console.native_semantic_document_skill import (
    NativeSemanticDocumentSkillExecutor as V8,
)
from agent_console.native_typed_document_skill import (
    NativeTypedQuestionDocumentSkillExecutor as V7,
)
from agent_console.native_wait_configuration import DurableWaitConfiguration


def make_set(directory, runtime_digest="a" * 64, maximum_wait=1200):
    directory.mkdir(parents=True, exist_ok=True)
    pins = []
    for executor, version in ((V7, "v2"), (V8, "v3")):
        r = executor.revision
        value = dict(
            schemaVersion="native-durable-wait." + version,
            enabled=True,
            executorId=r.executor_id,
            executorRevision=r.executor_revision,
            executorConfigurationDigest=r.configuration_digest,
            nativeRuntimePolicyDigest=runtime_digest,
            maximumHumanWaitSeconds=maximum_wait,
            typedQuestions=True,
        )
        if version == "v3":
            value["semanticAdvice"] = "document-semantic-advice.v1"
        path = directory / ("wait-" + version + ".json")
        raw = json.dumps(value, sort_keys=True).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        pins.append(dict(path=str(path.resolve()), sha256=sha256(raw).hexdigest()))
    value = dict(
        schemaVersion="native-durable-wait-set.v1",
        nativeRuntimePolicyDigest=runtime_digest,
        legacy=pins[0],
        successor=pins[1],
    )
    path = directory / "set.json"
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path, DurableWaitConfiguration.load(path, runtime_digest), value
