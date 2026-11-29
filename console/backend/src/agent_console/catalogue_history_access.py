"""Recover only configured exact Knowledge inputs of original own catalogue facts."""

import json
from types import SimpleNamespace

from .authority_contracts import AuthorityError
from .catalogue_derived_read import dependencies
from .catalogue_dialogue_history import load_prior_values
from .catalogue_dialogue_provenance import VERSION as DIALOGUE_VERSION
from .catalogue_invocation_provenance import KEY
from .catalogue_invocation_provenance import VERSION as LEGACY_VERSION
from .draft_assistance import DraftScope
from .draft_assistance_authorization import read_grant
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .fixed_chat_grants import grants_on_connection, static_read_revoked
from .plan_suggestion_domain import ExactReference
from .planning_candidates import read_published
from .private_conversation import digest
from .read_access_recovery import current
from .resource_automation_policy import source_digest
from .resource_automation_validation import validate
from .test_resource_read_access import prepare, was_denied
from .workbench_prepared_resources import reference


def require(value, reason="CONVERSATION_HISTORY_INPUT_MISMATCH"):
    if not value:
        raise AuthorityError(reason)


def recover_inputs(c, ctx, conversation, catalogue, sources, policy, grants):
    from .conversation_sources import ReadableSourceValidation
    from .test_domain_resource_read import require_subject

    inputs = {}
    original_reads = set()
    dependency_limit = 24
    for source in sources:
        value = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(ctx), source["invocationId"]
        )
        require(value is not None and value.initiating_principal_id == ctx.principal_id)
        require(value.profile_revision_id == catalogue.profile.profile_revision_id)
        original_chat, original_inputs = dependencies(ctx, value)
        require(original_chat == conversation)
        # dependencies already validates the exact original version/actor/frame.
        proof = value.conversation_context[KEY]
        require(
            proof["version"]
            in {
                LEGACY_VERSION,
                DIALOGUE_VERSION,
                "catalogue-invocation-provenance.v3-multisource",
            }
        )
        # v1 has no prior chain; v2 retains its complete original fact checks.
        if proof["version"] == "catalogue-invocation-provenance.v3-multisource":
            from .catalogue_multisource_history import (
                load_prior_values as load_multisource_priors,
            )

            priors = load_multisource_priors(c, ctx, value)
            dependency_limit = 48
        else:
            priors = (
                []
                if proof["version"] == LEGACY_VERSION
                else load_prior_values(c, ctx, value)
            )
        original_reads.update(read_grant(v) for v in (value, *priors))
        for item in original_inputs:
            key = digest(
                {
                    k: item[k]
                    for k in (
                        "source",
                        "sourceContentDigest",
                        "sourceSchema",
                    )
                }
            )
            inputs[key] = item
    require(len(inputs) <= dependency_limit)
    bound = grants_on_connection(grants, c)
    require(
        not static_read_revoked(grants.generation, ctx, original_reads),
        "CONVERSATION_HISTORY_INPUT_DRAFT_READ_BLOCKED",
    )
    for member in original_reads:
        state = current(bound, ctx, (member,))
        require(state != "UNAVAILABLE", "AUTHORITY_STORAGE_UNAVAILABLE")
        require(
            state != "REVOKED" and not was_denied(c, ctx, member),
            "CONVERSATION_HISTORY_INPUT_DRAFT_READ_BLOCKED",
        )
    if not inputs:
        return []
    require(policy is not None, "CONVERSATION_HISTORY_INPUT_POLICY_UNAVAILABLE")
    require(bool(policy.targets), "CONVERSATION_HISTORY_INPUT_NOT_CONFIGURED")
    policy.authenticate(grants, ctx)
    require_subject(policy, grants, ctx, c)
    # Same current-account identity used by the conversation experience owner;
    # keep its actual account/session revision locked through the decisions.
    grants.authorization.require_current_context(
        ctx,
        (policy.targets[0].grant,),
        now=grants.clock(),
        generation=grants.generation.generation,
        recovery_epoch=grants.recovery_epoch,
        connection=c,
    )
    account = c.execute(
        "SELECT 1 FROM browser_identity.local_accounts a JOIN "
        "browser_identity.local_account_sessions s USING(account_id) "
        "WHERE s.session_id=%s AND a.principal_id=%s AND a.tenant_id=%s "
        "AND a.security_domain=%s AND a.revision=s.account_revision "
        "AND a.status='ENABLED' FOR SHARE OF a",
        (
            ctx.session_id_or_service_credential_id,
            ctx.principal_id,
            ctx.scope.tenant_id,
            ctx.scope.security_domain,
        ),
    ).fetchone()
    require(account, "CONVERSATION_HISTORY_INPUT_ACCOUNT_INACTIVE")
    configured = {t.resource: t for t in policy.targets}
    targets, prior_ids, unavailable = {}, [], []
    for item in inputs.values():
        ref = ExactReference.model_validate(item["source"])
        resource = reference("knowledge", ref.resource_id, ref.revision_id)
        target = configured.get(resource)
        require(
            target is not None
            and target.owner == "KNOWLEDGE"
            and target.action == "READ_RESOURCE"
            and target.digest == ref.digest,
            "CONVERSATION_HISTORY_INPUT_NOT_CONFIGURED",
        )
        require(
            not static_read_revoked(grants.generation, ctx, (target.grant,)),
            "CONVERSATION_HISTORY_INPUT_READ_REVOKED",
        )
        # Original publication reader verifies exact historical revision,
        # publication facts, current enabled/archive state and canonical digest.
        content, _ = read_published(
            c,
            SimpleNamespace(
                namespace=ctx.scope.tenant_id, security_domain=ctx.scope.security_domain
            ),
            "KNOWLEDGE",
            ref,
            _published_binding=True,
        )
        checked = validate(
            "knowledge", content, ReadableSourceValidation((source_digest(content),))
        )
        raw = json.loads(content["documents"][0]["chunks"][0]["content"])
        require(
            checked["sourceContentDigest"] == item["sourceContentDigest"]
            and checked["sourceSchema"] == item["sourceSchema"]
            and raw.get("synthetic") is True,
        )
        prior = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE tenant_id=%s "
            "AND security_domain=%s AND subject_principal_id=%s AND owner=%s "
            "AND action=%s AND exact_resource=%s ORDER BY created_at DESC,grant_id "
            "LIMIT 1",
            (
                ctx.scope.tenant_id,
                ctx.scope.security_domain,
                ctx.principal_id,
                target.owner,
                target.action,
                target.resource,
            ),
        ).fetchone()
        if not prior:
            unavailable.append({"resource": target.resource, "state": "NO_PRIOR_READ"})
            continue
        prior_ids.append(prior["grant_id"])
        targets[target.grant] = target
    if not targets:
        return unavailable
    key = "catalogue-history:" + digest(
        [policy.digest, conversation, sorted(inputs), sorted(prior_ids)]
    )
    # Original issuer/TTL/requestability/current identity, revoke/deny checks,
    # decision facts and same-key receipt recovery. No global publication resolve.
    if dependency_limit == 24:
        result = prepare(
            policy, grants, ctx, c, key, _exact_targets=tuple(targets.values())
        )
        return [*result["items"], *unavailable]
    # Independent new 48 dependency contract, existing subset decision bound24.
    # All snapshots/denial guards above run before the first decision.
    items = []
    values = tuple(targets.values())
    for offset in range(0, len(values), 16):
        result = prepare(
            policy,
            grants,
            ctx,
            c,
            key + ":" + str(offset),
            _exact_targets=values[offset : offset + 16],
        )
        items.extend(result["items"])
    return [*items, *unavailable]
