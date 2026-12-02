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


def _never_dispatched(c, ctx, proof, row):
    """Only a distinct new user message may pass an immutable prepare failure."""
    latest = row["record"]
    metadata = latest.get("conversationContext") or {}
    if (
        latest.get("state") != "FAILED_PRE_DISPATCH"
        or latest.get("reasonCode")
        not in {"PROVIDER_REQUEST_INVALID", "PROVIDER_INPUT_BOUND_EXCEEDED"}
        or not isinstance(proof.get("messageId"), str)
        or not isinstance(metadata.get("messageId"), str)
        or metadata["messageId"] == proof["messageId"]
        or metadata.get("conversationId") != proof["conversationId"]
    ):
        return False
    return never_dispatched_failure(c, ctx, row)


def never_dispatched_failure(c, ctx, row):
    """Read-only immutable owner proof; does not authorize or dispatch a new call."""
    latest = row["record"]
    if latest.get("state") != "FAILED_PRE_DISPATCH" or latest.get("reasonCode") not in {
        "PROVIDER_REQUEST_INVALID",
        "PROVIDER_INPUT_BOUND_EXCEEDED",
    }:
        return False
    scope = (ctx.scope.tenant_id, ctx.scope.security_domain)
    identity = row["invocation_id"]
    versions = c.execute(
        "SELECT aggregate_version,state,record FROM "
        "draft_assistance.invocation_versions "
        "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s "
        "ORDER BY aggregate_version LIMIT 65",
        (*scope, identity),
    ).fetchall()
    if not 3 <= len(versions) <= 64 or versions[-1]["record"] != latest:
        return False
    effects = (
        "admissionId",
        "dispatchFence",
        "budgetReservationId",
        "resourceUseId",
        "providerCorrelation",
        "measurement",
        "pricing",
        "localCleanup",
        "terminalObservationId",
        "lastObservationId",
        "lastObservationState",
        "lastObservationLatencyMs",
        "lastObservationInputTokens",
        "lastObservationOutputTokens",
        "ownerWriteReasonCode",
        "evidenceId",
        "problemId",
        "problemRevisionId",
        "problemDigest",
        "resultKind",
    )
    immutable = (
        "contextId",
        "turnId",
        "invocationId",
        "scope",
        "initiatingPrincipalId",
        "scopedIdempotencyKey",
        "commitment",
        "createdAt",
        "profileRevisionId",
        "requestTarget",
        "modelTarget",
        "conversationContext",
        "inputSource",
    )
    for ordinal, version in enumerate(versions, 1):
        record = version["record"]
        if (
            version["aggregate_version"] != ordinal
            or record.get("aggregateVersion") != ordinal
            or version["state"] != record.get("state")
            or any(key not in record or record[key] is not None for key in effects)
            or record.get("settlementStatus") != "NOT_MEASURED"
            or record.get("conversationRoute") is not None
            or any(
                key not in record or record[key] != latest.get(key) for key in immutable
            )
            or record.get("invocationId") != identity
            or record.get("scope") != list(scope)
            or record.get("initiatingPrincipalId") != ctx.principal_id
            or record.get("state")
            != (
                "AUTHORIZATION_PENDING"
                if ordinal == 1
                else "FAILED_PRE_DISPATCH"
                if ordinal == len(versions)
                else "REQUESTED"
            )
        ):
            return False
    # These actual owner rows are checked even when all invocation IDs are null.
    used = c.execute(
        "SELECT EXISTS(SELECT 1 FROM draft_provider_budget.reservations "
        "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s) OR "
        "EXISTS(SELECT 1 FROM contextual_resource_use.uses WHERE namespace=%s "
        "AND security_domain=%s AND (context_id=%s OR resource_use_id=%s)) OR "
        "EXISTS(SELECT 1 FROM contextual_resource_use.operations WHERE namespace=%s "
        "AND security_domain=%s AND "
        "(resource_use_id=%s OR record->>'contextId'=%s)) AS used",
        (
            *scope,
            identity,
            *scope,
            identity,
            "contextual-resource-use:" + identity,
            *scope,
            "contextual-resource-use:" + identity,
            identity,
        ),
    ).fetchone()
    return used is not None and used["used"] is False


def unresolved(c, ctx, proof, *, except_invocation):
    rows = c.execute(
        "SELECT i.invocation_id,v.record FROM draft_assistance.invocations i "
        "JOIN LATERAL "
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
        "AND s.reservation_id IS NULL)) LIMIT 65",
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
    ).fetchall()
    if len(rows) > 64:
        return True
    for row in rows:
        try:
            if not _never_dispatched(c, ctx, proof, row):
                return True
        except Exception:
            # An unavailable or malformed proof never authorizes another call.
            return True
    return False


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
