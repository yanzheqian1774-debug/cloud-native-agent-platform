"""One atomic READ closure for result, canonical prior drafts and Knowledge."""

from types import SimpleNamespace as NS

from .authority_contracts import ExactGrant
from .catalogue_dialogue_context import KEY as DIALOGUE_KEY
from .catalogue_dialogue_provenance import dependencies, validate
from .catalogue_invocation_provenance import KEY
from .conversation_catalogue_input import require
from .draft_assistance import DraftInvocationState, DraftScope
from .draft_assistance_authorization import read_grant
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .private_conversation import digest
from .workbench_prepared_resources import reference


def load_prior_values(c, ctx, invocation):
    from .catalogue_derived_read import dependencies as all_dependencies

    proof = validate(invocation.conversation_context[KEY], ctx, invocation)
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
        inherited = ((direct.conversation_context or {}).get(DIALOGUE_KEY) or {}).get(
            "priorDrafts", []
        )
        require([*inherited, proof["prior"]] == refs, "DIALOGUE_HISTORY_CHAIN_INVALID")
        _, actual_inputs = all_dependencies(ctx, direct)
        require(actual_inputs == proof["priorInputs"], "DIALOGUE_HISTORY_CHAIN_INVALID")
    return list(values.values())


def require_prior_reads(port, ctx, invocation):
    proof = validate(invocation.conversation_context[KEY], ctx, invocation)
    conversation, inputs = dependencies(
        ctx, invocation, invocation.conversation_context[KEY]
    )
    refs = proof["priorDrafts"]
    require(
        len({r["invocationId"] for r in refs}) == len(refs),
        "DIALOGUE_HISTORY_CHAIN_INVALID",
    )
    grants = (
        read_grant(invocation),
        *(read_grant(NS(invocation_id=r["invocationId"])) for r in refs),
        *(
            ExactGrant(
                "KNOWLEDGE",
                "READ_RESOURCE",
                reference(
                    "knowledge", x["source"]["resource_id"], x["source"]["revision_id"]
                ),
            )
            for x in inputs
        ),
    )

    def read(call):
        from .conversation_source_input import read_selected

        port.access.records.owned(call.connection, ctx, conversation)
        load_prior_values(call.connection, ctx, invocation)
        for item in inputs:
            read_selected(port.access.automation, call, item, frozen_binding=True)

    # READ has no generation-time purpose/allowance/TTL renewal. All exact grants
    # and immutable sources share the existing revocation-linearized owner UoW.
    port.access.authorizer.execute(
        ctx,
        grants,
        operation="READ_CATALOGUE_DIALOGUE_DERIVED_RESULT",
        payload={},
        path={"conversation": conversation},
        query={},
        handler=read,
    )
