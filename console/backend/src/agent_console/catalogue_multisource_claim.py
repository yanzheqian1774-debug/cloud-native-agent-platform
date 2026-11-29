"""Existing claim transaction fences exact dialogue; no new persistent state."""

from types import SimpleNamespace as NS

from .catalogue_multisource_provenance import (
    CONTEXT_KEY as KEY,
)
from .catalogue_multisource_provenance import (
    validate_context as validate_proof,
)
from .conversation_catalogue_input import require
from .private_conversation import digest


def unresolved(c, ctx, proof, *, except_invocation):
    return (
        c.execute(
            "SELECT 1 FROM draft_assistance.invocations i JOIN LATERAL "
            "(SELECT record FROM draft_assistance.invocation_versions v WHERE "
            "(v.namespace,v.security_domain,v.invocation_id)=(i.name"
            "space,i.security_domain,i.invocation_id) "
            "ORDER BY aggregate_version DESC LIMIT 1) v ON true WHERE i.namespace=%s "
            "AND i.security_domain=%s AND i.initiating_principal_id="
            "%s AND i.invocation_id<>%s "
            "AND COALESCE(v.record#>>'{conversationContext,catalogue"
            "MultisourceContext,version}',v.record#>>'{conversationC"
            "ontext,catalogueDialogueProvenance,version}') IN ('cata"
            "logue-multisource-context.v1','catalogue-dialogue-conte"
            "xt.v1') "
            "AND v.record#>>'{conversationContext,conversationId}'=%s "
            "AND (COALESCE(v.record#>>'{conversationContext,catalogu"
            "eMultisourceContext,rootMessageId}',v.record#>>'{conver"
            "sationContext,catalogueDialogueProvenance,rootMessageId"
            "}')=%s "
            "OR (%s::text IS NOT NULL AND (COALESCE(v.record#>>'{con"
            "versationContext,catalogueMultisourceContext,goalId}',v"
            ".record#>>'{conversationContext,catalogueDialogueProven"
            "ance,goalId}')) IS NOT DISTINCT FROM %s "
            "AND (COALESCE(v.record#>>'{conversationContext,catalogu"
            "eMultisourceContext,journeyKey}',v.record#>>'{conversat"
            "ionContext,catalogueDialogueProvenance,journeyKey}')) I"
            "S NOT DISTINCT FROM %s)) "
            "AND (v.record->>'state' NOT IN ('SUCCEEDED','FAILED','C"
            "ANCELLED','REJECTED') "
            "OR v.record->'localCleanup'->>'reason'='CLEANUP_FAILURE' OR EXISTS "
            "(SELECT 1 FROM draft_provider_budget.reservations r LEF"
            "T JOIN draft_provider_budget.settlements s "
            "USING(namespace,security_domain,ledger_id,reservation_i"
            "d) WHERE r.namespace=i.namespace "
            "AND r.security_domain=i.security_domain AND r.invocatio"
            "n_id=i.invocation_id "
            "AND s.reservation_id IS NULL)) LIMIT 1",
            (
                ctx.scope.tenant_id,
                ctx.scope.security_domain,
                ctx.principal_id,
                except_invocation,
                proof["conversationId"],
                proof["rootMessageId"],
                proof["goalId"],
                proof["goalId"],
                proof["journeyKey"],
            ),
        ).fetchone()
        is not None
    )


def require_claim(c, invocation):
    metadata = invocation.conversation_context or {}
    proof = metadata.get(KEY)
    if proof is None:
        return
    ctx = NS(
        principal_id=invocation.initiating_principal_id,
        scope=NS(
            tenant_id=invocation.scope.namespace,
            security_domain=invocation.scope.security_domain,
        ),
    )
    validate_proof(proof, ctx)
    from .conversation_goal_selection import PORT, journal_for_message

    actual_goal, journal = journal_for_message(
        c,
        PORT,
        ctx,
        proof["conversationId"],
        proof["messageId"],
        lock=True,
        expected_goal=proof["goalId"],
    )
    require(
        actual_goal == proof["goalId"]
        and metadata.get("conversationId") == proof["conversationId"]
        and metadata.get("messageId") == proof["messageId"]
        and metadata.get("goalId") == proof["goalId"]
        and digest(journal) == proof["journalDigest"],
        "DIALOGUE_CLAIM_CHANGED",
    )
    require(
        not unresolved(c, ctx, proof, except_invocation=invocation.invocation_id),
        "DIALOGUE_ORIGINAL_GOAL_OUTCOME_UNRESOLVED",
    )
