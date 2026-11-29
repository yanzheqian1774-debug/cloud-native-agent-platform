"""Reconstruct the exact persisted v6 frame, never rediscover or renew READ."""

import json
from types import SimpleNamespace as NS

from .catalogue_dialogue_context import human
from .catalogue_multisource_protocol import project, validate_frame
from .catalogue_multisource_provenance import dependencies, validate_context
from .conversation_catalogue_input import dependency_digest, require
from .private_conversation import digest


def restore(port, ctx, invocation, *, conversation, message, read_only=False):
    from .catalogue_dialogue_context import canonical_content
    from .catalogue_dialogue_input import DialogueBinding
    from .catalogue_invocation_provenance import KEY
    from .conversation_capability import describe
    from .conversation_source_input import read_selected

    dependencies(ctx, invocation)
    proof = validate_context(invocation.conversation_context[KEY]["dialogue"], ctx)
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
            maximum_candidates=16,
            maximum_frame_bytes=24000,
            policy_digest=data["purposePolicyDigest"],
        )
        frame = project(
            items,
            data["binding"],
            shape,
            status=data["status"],
            scan_complete=data["complete"],
            authority_state=data["authorityState"],
            scope_basis=data["scopeBasis"],
            enumeration_coverage=data["enumerationCoverage"],
            truncation_reasons=data["truncationReasons"],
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

        _, inputs = dependencies(ctx, invocation)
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
