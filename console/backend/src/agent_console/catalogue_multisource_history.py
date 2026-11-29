"""Actual stored v6 dependencies and prior facts through the existing READ UoW."""

from .catalogue_multisource_provenance import KEY, dependencies, validate_context
from .conversation_catalogue_input import require
from .draft_assistance import DraftAssistanceError, DraftInvocationState, DraftScope
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .private_conversation import digest


def require_derived_read(port, context, invocation):
    from .catalogue_derived_read import execute_exact_history_read
    from .conversation_source_input import read_selected

    conversation, inputs = dependencies(context, invocation)
    proof = invocation.conversation_context[KEY]["dialogue"]
    require(port is not None, "CONVERSATION_SOURCE_NOT_READABLE")

    def read(call):
        port.recheck_context(call, proof, read_only=True)
        for item in inputs:
            read_selected(port.access.automation, call, item, frozen_binding=True)

    try:
        if inputs:
            execute_exact_history_read(port, context, conversation, inputs, read)
        else:
            from .draft_assistance_authorization import read_grant

            def own_read(call):
                row = port.access.records.owned(call.connection, context, conversation)
                require(
                    row["owner_id"] == context.principal_id,
                    "DRAFT_ASSISTANCE_NOT_FOUND",
                )
                return read(call)

            port.access.authorizer.execute(
                context,
                (read_grant(invocation),),
                operation="READ_MULTISOURCE_EMPTY_CATALOGUE_CONTEXT",
                payload={},
                path={"conversation": conversation},
                query={},
                handler=own_read,
            )
    except Exception:
        raise DraftAssistanceError("CONVERSATION_SOURCE_NOT_READABLE") from None


def public_frame(binding):
    frame, proof = binding.frame, binding.dialogue
    return dict(
        state="AS_SENT_METADATA_CURRENT_READ",
        **{
            k: frame[k]
            for k in (
                "frameDigest",
                "status",
                "coverage",
                "truncated",
                "candidates",
                "complete",
                "scope",
                "scopeBasis",
                "enumerationCoverage",
                "truncationReasons",
                "authorityState",
            )
        },
        observationVersion="catalogue-observation.v3-multisource",
        protocol="catalogue-multisource.v1",
        wireVersion="conversation-understanding-wire.v6-multisource",
        dialogueDigest=proof["dialogueDigest"],
        inputMessageId=proof["messageId"],
        rootMessageId=proof["rootMessageId"],
        adoption="NOT_ADOPTED",
        executionStarted=False,
    )


def load_prior_values(c, ctx, invocation):
    from .catalogue_derived_read import dependencies as all_dependencies

    dependencies(ctx, invocation)
    proof = validate_context(invocation.conversation_context[KEY]["dialogue"], ctx)
    conversation = proof["conversationId"]
    refs = proof["priorDrafts"]
    values = {}
    for prior in refs:
        value = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(ctx), prior["invocationId"]
        )
        require(
            value is not None
            and value.state is DraftInvocationState.SUCCEEDED
            and value.aggregate_version == prior["aggregateVersion"]
            and value.terminal_observation_id == prior["terminalObservationId"]
            and value.profile_revision_id == prior["profileRevisionId"]
            and value.initiating_principal_id == ctx.principal_id
            and value.context_id == prior["contextId"]
            and value.turn_id == prior["turnId"]
            and value.turn_version == prior["turnVersion"]
            and (value.conversation_route or {}).get("candidateFrameDigest")
            == prior["frameDigest"],
            "DIALOGUE_HISTORY_PRIOR_CHANGED",
        )
        fact = c.execute(
            "SELECT facts FROM private_conversation.message_facts "
            "WHERE tenant_id=%s AND security_domain=%s "
            "AND conversation_id=%s AND message_id=%s",
            (
                ctx.scope.tenant_id,
                ctx.scope.security_domain,
                conversation,
                prior["factMessageId"],
            ),
        ).fetchone()
        require(
            fact is not None and digest(fact["facts"]) == prior["factDigest"],
            "DIALOGUE_HISTORY_PRIOR_CHANGED",
        )
        values[prior["invocationId"]] = value
    if proof["prior"]:
        direct = values.get(proof["prior"]["invocationId"])
        require(direct is not None, "DIALOGUE_HISTORY_CHAIN_INVALID")
        inherited = (
            (direct.conversation_context or {}).get("catalogueMultisourceContext")
            or (direct.conversation_context or {}).get("catalogueDialogueProvenance")
            or {}
        ).get("priorDrafts", [])
        require([*inherited, proof["prior"]] == refs, "DIALOGUE_HISTORY_CHAIN_INVALID")
        _, actual_inputs = all_dependencies(ctx, direct)
        require(actual_inputs == proof["priorInputs"], "DIALOGUE_HISTORY_CHAIN_INVALID")
    return list(values.values())
