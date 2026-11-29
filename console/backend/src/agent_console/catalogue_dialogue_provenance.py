"""No-content dialogue/frame proof in the original invocation JSON/CAS."""

import copy
import json
from types import SimpleNamespace as NS

from .catalogue_dialogue_context import KEY as DIALOGUE_KEY
from .catalogue_dialogue_context import human, validate_proof
from .catalogue_dialogue_protocol import KIND, project, validate_frame
from .conversation_catalogue_input import dependency_digest, require
from .private_conversation import digest

VERSION = "catalogue-invocation-provenance.v2-dialogue"


def provenance(binding):
    frame = validate_frame(binding.frame)
    validate_proof(binding.dialogue, binding.context)
    return dict(
        version=VERSION,
        inputVersion=KIND,
        frameDigest=frame["frameDigest"],
        dependenciesDigest=dependency_digest(frame["candidates"]),
        purposePolicyDigest=frame["purposePolicyDigest"],
        binding=frame["binding"],
        status=frame["status"],
        truncated=frame["truncated"],
        complete=frame["complete"],
        candidates=[
            {
                k: item[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "token")
            }
            for item in frame["candidates"]
        ],
        dialogue=copy.deepcopy(binding.dialogue),
    )


def validate(value, ctx, invocation):
    # Existing generation/selection path remains bound to the actual caller.
    require(
        invocation.initiating_principal_id == ctx.principal_id
        and invocation.scope.namespace == ctx.scope.tenant_id
        and invocation.scope.security_domain == ctx.scope.security_domain,
        "DIALOGUE_SCOPE_CHANGED",
    )
    return validate_record(value, invocation)


def validate_record(value, invocation):
    """Validate originator from the persisted invocation, not a viewer identity."""
    from .catalogue_dialogue_context import validate_record_proof

    require(
        isinstance(value, dict)
        and set(value)
        == {
            "version",
            "inputVersion",
            "frameDigest",
            "dependenciesDigest",
            "purposePolicyDigest",
            "binding",
            "status",
            "truncated",
            "complete",
            "candidates",
            "dialogue",
        }
        and value["version"] == VERSION
        and value["inputVersion"] == KIND,
        "DIALOGUE_PROVENANCE_INVALID",
    )
    proof = validate_record_proof(
        value["dialogue"],
        actor=invocation.initiating_principal_id,
        tenant=invocation.scope.namespace,
        domain=invocation.scope.security_domain,
    )
    require(
        value["binding"]
        == {
            "actor": invocation.initiating_principal_id,
            "tenant": invocation.scope.namespace,
            "domain": invocation.scope.security_domain,
            "conversation": proof["conversationId"],
            "message": proof["messageId"],
            "journalVersion": proof["journalVersion"],
        }
        and (invocation.conversation_context or {}).get(DIALOGUE_KEY) == proof
        and value["dependenciesDigest"] == dependency_digest(value["candidates"])
        and len(value["candidates"]) <= 8
        and type(value["complete"]) is bool,
        "DIALOGUE_PROVENANCE_INVALID",
    )
    if proof["prior"]:
        require(
            proof["prior"]["invocationId"] != invocation.invocation_id,
            "DIALOGUE_CHAIN_INVALID",
        )
    if invocation.state.value == "SUCCEEDED":
        require(
            (invocation.conversation_route or {}).get("candidateFrameDigest")
            == value["frameDigest"]
            and (invocation.conversation_route or {}).get("candidateDependenciesDigest")
            == value["dependenciesDigest"]
            and (invocation.conversation_route or {}).get("dialogueDigest")
            == proof["dialogueDigest"],
            "DIALOGUE_PROVENANCE_INVALID",
        )
    return proof


def dependencies(ctx, invocation, value):
    proof = validate(value, ctx, invocation)
    unique = {}
    for item in [*proof["priorInputs"], *value["candidates"]]:
        source = item["source"]
        key = (
            source["resource_id"],
            source["revision_id"],
            source["digest"],
            item["sourceContentDigest"],
        )
        require(
            set(item) >= {"source", "sourceContentDigest", "sourceSchema", "token"},
            "DIALOGUE_PROVENANCE_INVALID",
        )
        unique[key] = item
    require(
        invocation.input_source is None and len(unique) <= 24,
        "DIALOGUE_PROVENANCE_INVALID",
    )
    return proof["conversationId"], list(unique.values())


def restore(port, ctx, invocation, *, conversation, message, read_only=False):
    from .catalogue_dialogue_context import canonical_content
    from .catalogue_dialogue_input import DialogueBinding
    from .catalogue_invocation_provenance import KEY
    from .conversation_capability import describe
    from .conversation_source_input import read_selected

    proof = validate(invocation.conversation_context[KEY], ctx, invocation)
    data = invocation.conversation_context[KEY]
    require(
        (conversation, message) == (proof["conversationId"], proof["messageId"]),
        "DIALOGUE_SCOPE_CHANGED",
    )
    if not read_only:
        require(
            port.policy.permits(ctx, port.service.profile, port.clock())
            and port.policy.policy_digest == data["purposePolicyDigest"],
            "DIALOGUE_PURPOSE_CHANGED",
        )
    snapshot = port.reader.reconstruct(ctx, proof, read_only=read_only)

    def build(call):
        items = []
        for candidate in data["candidates"]:
            content = json.loads(
                read_selected(
                    port.access.automation, call, candidate, frozen_binding=True
                )
            )
            raw = content["originalContent"]
            offer = describe(raw, {"state": "UNVERIFIED", "operations": []})
            items.append(
                {
                    **{
                        k: content[k]
                        for k in (
                            "source",
                            "sourceContentDigest",
                            "sourceSchema",
                            "name",
                        )
                    },
                    "label": offer["label"],
                    "periods": raw.get("periods", []),
                    "documentTitles": [
                        d["title"]
                        for d in raw.get("documents", [])
                        if isinstance(d, dict) and isinstance(d.get("title"), str)
                    ],
                    "synthetic": True,
                    **(
                        {"sourceTitle": raw["title"]}
                        if isinstance(raw.get("title"), str)
                        else {}
                    ),
                    **(
                        {
                            "documentMetadata": [
                                {
                                    k: d[k]
                                    for k in ("id", "title", "role", "scope")
                                    if k in d
                                }
                                for d in raw.get("documents", [])
                                if isinstance(d, dict)
                            ]
                        }
                        if candidate["sourceSchema"] == "document-review-source.v1"
                        else {}
                    ),
                }
            )
        shape = NS(
            maximum_candidates=8,
            maximum_frame_bytes=12000,
            policy_digest=data["purposePolicyDigest"],
        )
        frame = project(
            items,
            data["binding"],
            shape,
            status=data["status"],
            complete=data["complete"],
        )
        frame["truncated"] = data["truncated"]
        frame["complete"] = data["complete"]
        frame["frameDigest"] = digest(
            {k: v for k, v in frame.items() if k != "frameDigest"}
        )
        validate_frame(frame)
        require(
            frame["frameDigest"] == data["frameDigest"]
            and dependency_digest(frame["candidates"]) == data["dependenciesDigest"],
            "DIALOGUE_ORIGINAL_FRAME_UNAVAILABLE",
        )
        return frame

    if read_only:
        from .catalogue_derived_read import execute_exact_history_read

        _, inputs = dependencies(ctx, invocation, data)
        frame = execute_exact_history_read(port, ctx, conversation, inputs, build)
    else:

        def guarded(call):
            port.recheck_context(call, proof)
            return build(call)

        frame = port.access.execute(ctx, conversation, guarded)
    snapshot["input"].update(
        catalogueFrameDigest=frame["frameDigest"],
        dialogueDigest=proof["dialogueDigest"],
        dialoguePrior=proof["prior"] is not None,
        dialogueUserMessageIds=[
            "server-message:" + x for x in proof["userMessageIds"][:-1]
        ]
        + ["user:" + message],
        dialogueUserMessageDigest=proof["userMessageDigest"],
    )
    snapshot["contextDigest"] = digest(
        {
            "snapshot": snapshot["contextDigest"],
            "catalogue": frame["frameDigest"],
            "dialogue": proof["dialogueDigest"],
        }
    )
    require(
        snapshot["contextDigest"]
        == invocation.conversation_context.get("contextDigest"),
        "DIALOGUE_ORIGINAL_FRAME_UNAVAILABLE",
    )
    with port.access.records.connect() as c:
        current = human(c, port.access.records, ctx, conversation, message)
    return DialogueBinding(
        port,
        ctx,
        frame,
        snapshot,
        proof,
        canonical_content(current, proof["journalVersion"]),
    )
