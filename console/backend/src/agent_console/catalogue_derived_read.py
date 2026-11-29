"""v5 source dependencies through the existing DRAFT source/fact READ boundary."""

import copy

from .catalogue_invocation_provenance import KEY, VERSION
from .conversation_actions import reference
from .conversation_catalogue_input import dependency_digest, identity, require
from .conversation_source_input import read_selected
from .draft_assistance import DraftAssistanceError


def dependencies(context, invocation):
    proof = (invocation.conversation_context or {}).get(KEY)
    if (
        isinstance(proof, dict)
        and proof.get("version") == "catalogue-invocation-provenance.v3-multisource"
    ):
        from .catalogue_multisource_provenance import (
            dependencies as multisource_dependencies,
        )

        return multisource_dependencies(context, invocation)
    if (
        isinstance(proof, dict)
        and proof.get("version") == "catalogue-invocation-provenance.v2-dialogue"
    ):
        from .catalogue_dialogue_provenance import dependencies as dialogue_dependencies

        return dialogue_dependencies(context, invocation, proof)
    require(
        isinstance(proof, dict) and proof.get("version") == VERSION,
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    require(
        set(proof)
        == {
            "version",
            "inputVersion",
            "frameDigest",
            "dependenciesDigest",
            "purposePolicyDigest",
            "binding",
            "status",
            "truncated",
            "candidates",
        },
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    require(
        proof["inputVersion"] == "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1"
        and proof["dependenciesDigest"] == dependency_digest(proof["candidates"]),
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    if invocation.state.value == "SUCCEEDED":
        route = invocation.conversation_route or {}
        require(
            route.get("candidateFrameDigest") == proof["frameDigest"]
            and route.get("candidateDependenciesDigest") == proof["dependenciesDigest"],
            "CATALOGUE_PROVENANCE_UNAVAILABLE",
        )
    bound = proof["binding"]
    require(
        invocation.initiating_principal_id == context.principal_id
        and bound
        == identity(
            context, bound["conversation"], bound["message"], bound["journalVersion"]
        ),
        "DRAFT_ASSISTANCE_NOT_FOUND",
    )
    require(isinstance(proof["candidates"], list) and len(proof["candidates"]) <= 8)
    result = list(proof["candidates"])
    if invocation.input_source:
        result.append(invocation.input_source)
    unique = {}
    for item in result:
        source = item["source"]
        key = (
            source["resource_id"],
            source["revision_id"],
            source["digest"],
            item["sourceContentDigest"],
        )
        unique[key] = item
    return bound["conversation"], list(unique.values())


def execute_exact_history_read(port, context, conversation, inputs, handler):
    from .authority_contracts import ExactGrant
    from .workbench_prepared_resources import reference as resource_reference

    if not inputs:
        return handler(None)
    require(port is not None, "CONVERSATION_SOURCE_NOT_READABLE")
    grants = tuple(
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            resource_reference(
                "knowledge",
                item["source"]["resource_id"],
                item["source"]["revision_id"],
            ),
        )
        for item in inputs
    )

    def owned(call):
        row = port.access.records.owned(call.connection, context, conversation)
        require(row["owner_id"] == context.principal_id, "DRAFT_ASSISTANCE_NOT_FOUND")
        return handler(call)

    # Historical result READ is exact Knowledge READ, not a new understanding
    # admission. Do not invoke the generation-time model-purpose/allowance gate.
    return port.access.authorizer.execute(
        context,
        grants,
        operation="READ_CATALOGUE_DERIVED_SOURCES",
        payload={},
        path={"conversation": conversation},
        query={},
        handler=owned,
    )


def require_derived_read(port, context, invocation):
    if invocation.initiating_principal_id != context.principal_id:
        from .catalogue_administrator_read import read_original

        read_original(port, context, invocation)
        return
    proof = (invocation.conversation_context or {}).get(KEY) or {}
    if proof.get("version") == "catalogue-invocation-provenance.v3-multisource":
        from .catalogue_multisource_history import (
            require_derived_read as multisource_read,
        )

        multisource_read(port, context, invocation)
        return
    if proof.get("version") == "catalogue-invocation-provenance.v2-dialogue":
        from .catalogue_dialogue_history import require_prior_reads

        require_prior_reads(port, context, invocation)
        return
    conversation, inputs = dependencies(context, invocation)

    def read(call):
        for item in inputs:
            read_selected(port.access.automation, call, item, frozen_binding=True)

    try:
        execute_exact_history_read(port, context, conversation, inputs, read)
    except Exception:
        raise DraftAssistanceError("CONVERSATION_SOURCE_NOT_READABLE") from None


def retain_catalogue_response(
    actions, ctx, conversation, value, *, request_key, message_id, service
):
    """Store actual owner-returned content privately even if its display is denied.

    Only this exact trusted response's receipt is checked here, with the normal
    invocation READ owner. Public source reads continue to call service.read(),
    which checks ALL sent inputs. Existing fact storage/masking remains owner.
    """
    from .conversation_answer_retention import retain
    from .draft_assistance_api import _payload

    expected = reference("DRAFT", value)
    receipt = service._read_receipt(ctx, value["invocationId"])
    checked = _payload(receipt)["result"]
    require(
        reference("DRAFT", checked) == expected
        and checked["state"] == value["state"]
        and checked["resultKind"] == value["resultKind"],
        "CONVERSATION_SOURCE_MISMATCH",
    )
    private_writer = copy.copy(actions)
    original_read = actions.source_read

    def receipt_only(context, source):
        if source == expected:
            # No resource body or private result is returned by this internal
            # receipt view; no general source-read bypass is installed.
            current = service._read_receipt(context, value["invocationId"])
            return {
                "receiptState": current.invocation.state.value,
                "resultKind": current.invocation.result_kind.value
                if current.invocation.result_kind
                else None,
            }
        return original_read(context, source)

    private_writer.source_read = receipt_only
    return retain(
        private_writer,
        ctx,
        conversation,
        value,
        request_key=request_key,
        message_id=message_id,
    )


def public_frame(frame):
    return {
        "state": "AS_SENT_METADATA_CURRENT_READ",
        **{
            k: frame[k]
            for k in ("frameDigest", "status", "coverage", "truncated", "candidates")
        },
        "adoption": "NOT_ADOPTED",
        "executionStarted": False,
    }


def catalogue_observation(port, context, invocation):
    if invocation.initiating_principal_id != context.principal_id:
        from .catalogue_administrator_read import read_original

        return read_original(port, context, invocation)
    from .catalogue_invocation_provenance import restore

    proof = (invocation.conversation_context or {}).get(KEY) or {}
    try:
        bound = proof["binding"]
        original = restore(
            port,
            context,
            invocation,
            conversation=bound["conversation"],
            message=bound["message"],
            read_only=True,
        )
        result = public_frame(original.frame)
        if getattr(port, "protocol", None) == "catalogue-multisource.v1":
            from .catalogue_multisource_history import public_frame as multisource_frame

            return multisource_frame(original)
        if getattr(port, "protocol", None) == "catalogue-dialogue.v1":
            result.update(
                observationVersion="catalogue-observation.v2-dialogue",
                protocol=port.protocol,
                wireVersion="conversation-understanding-wire.v5-dialogue",
                complete=original.frame["complete"],
                dialogueDigest=original.dialogue["dialogueDigest"],
                inputMessageId=original.dialogue["messageId"],
                rootMessageId=original.dialogue["rootMessageId"],
            )
        return result
    except Exception:
        return {
            "state": "AS_SENT_METADATA_UNAVAILABLE",
            "frameDigest": proof.get("frameDigest"),
            "candidates": [],
            "adoption": "NOT_ADOPTED",
            "executionStarted": False,
        }


def project_catalogue_response(port, context, value, *, binding=None):
    try:
        response = port.service._read_receipt(context, value["invocationId"])
        require_derived_read(port, context, response.invocation)
        if binding is not None:
            proof = response.invocation.conversation_context[KEY]
            require(
                binding.frame["frameDigest"] == proof["frameDigest"]
                and binding.frame["binding"] == proof["binding"],
                "CATALOGUE_CONTEXT_CHANGED",
            )
        observation = (
            public_frame(binding.frame)
            if binding is not None
            and getattr(port, "protocol", None)
            not in {"catalogue-dialogue.v1", "catalogue-multisource.v1"}
            else catalogue_observation(port, context, response.invocation)
        )
        return {**value, "catalogueObservation": observation}
    except Exception:
        # Never guess that free text did not use an unselected catalogue item.
        # Receipt/usage and private original facts stay intact; no retry/delete.
        hidden = {
            k: v
            for k, v in value.items()
            if k
            not in {
                "answer",
                "dataNeeds",
                "draft",
                "understanding",
                "clarificationQuestion",
                "conversationRoute",
                "inputSource",
                "sourceInputObservation",
                "catalogueObservation",
            }
        }
        hidden.update(
            answer=None,
            dataNeeds=[],
            draft=None,
            understanding=None,
            clarificationQuestion=None,
            reasonCode="CONVERSATION_SOURCE_NOT_READABLE",
            sourceInputObservation={"state": "ACCESS_RESTRICTED"},
            conversationDelivery={"state": "ACCESS_RESTRICTED"},
            readNotice="本次答复依赖的资料当前不可读。原结果保留。未重新调用模型。",
        )
        return hidden
