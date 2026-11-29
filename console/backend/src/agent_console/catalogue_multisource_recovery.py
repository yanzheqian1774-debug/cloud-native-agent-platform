"""Explicit fresh-turn POST preparation over existing exact TestRead decisions.

No discovery names or bodies are read until current READ passes. The declared
scope is the current static TestRead Knowledge target set, not all tenant data.
Dynamic selectors are intentionally not resolved by this versioned owner.
"""

from .authority_contracts import AuthorityError
from .fixed_chat_grants import grants_on_connection, static_read_revoked
from .private_conversation import digest
from .test_domain_resource_read import require_subject
from .test_resource_read_access import prepare


def scoped_heads(connection, context, policy, limit):
    """Exact configured revision metadata only, with owner row locks; no body/name."""
    targets = sorted(
        (
            t
            for t in policy.targets
            if t.owner == "KNOWLEDGE" and t.action == "READ_RESOURCE"
        ),
        key=lambda t: t.resource,
    )
    selected, unavailable = [], 0
    # Enumeration is over the complete explicit policy, bounded before SQL.
    truncated = len(targets) > limit
    for target in targets[:limit]:
        row = connection.execute(
            "SELECT knowledge_id identity, r->>'revisionId' revision, "
            "r->>'digest' digest, r->>'state' state, "
            "record->>'publishedRevisionId' head, "
            "record->'enabled' enabled, record->'archived' archived, "
            "record->>'lifecycleState' lifecycle "
            "FROM knowledge_operation.knowledge t CROSS JOIN LATERAL "
            "jsonb_array_elements(t.record->'revisions') r "
            "WHERE namespace=%s AND security_domain=%s AND "
            "'knowledge:prepared-resource:' || knowledge_id || ':' || "
            "(r->>'revisionId')=%s FOR SHARE OF t",
            (context.scope.tenant_id, context.scope.security_domain, target.resource),
        ).fetchone()
        if row is None:
            unavailable += 1
            continue
        # Configured historical revisions do not become the current corpus.
        # A different head is provably outside this exact-current scope.
        if row["head"] != row["revision"]:
            continue
        if str(row["digest"]).removeprefix("sha256:") != target.digest:
            unavailable += 1
            continue
        if (
            row["state"] != "PUBLISHED"
            or row["enabled"] is False
            or row["archived"]
            or row["lifecycle"]
            in {
                "DEPRECATED",
                "ARCHIVED",
                "REVOKED",
                "DISABLED",
                "UNPUBLISHED",
                "NOT_PUBLISHED",
            }
        ):
            continue
        selected.append((row, target))
    return selected, dict(
        scopeBasis=dict(
            kind="CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS",
            policyDigest=policy.digest,
        ),
        enumerationCoverage=dict(
            configuredCount=len(targets),
            inspectedCount=min(len(targets), limit),
            currentHeadCount=len(selected),
        ),
        scanComplete=not truncated and not unavailable,
        authorityState="CURRENT_VERIFIED",
        scanLimitReached=truncated,
        sourceUnavailableCount=unavailable,
        truncationReasons=(["CONFIGURED_ENUMERATION_LIMIT"] if truncated else [])
        + (["CONFIGURED_HEAD_UNAVAILABLE"] if unavailable else []),
    )


def prepare_discovery_reads(automation, call, policy, *, limit, turn_key):
    """Only explicit new-turn owner calls this; never a GET/read-side helper.

    Same connection, generation, subject, account/session, issuer, requestability,
    policy expiry, TTL, deny/revoke and exact snapshot owners remain authoritative.
    Any exceptional decision failure aborts the caller's transaction.
    """
    if policy is None:
        raise AuthorityError("MULTISOURCE_TEST_READ_POLICY_UNAVAILABLE")
    grants, ctx, c = automation.grants, call.context, call.connection
    policy.authenticate(grants, ctx)
    require_subject(policy, grants, ctx, c)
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
    if not account:
        raise AuthorityError("MULTISOURCE_ACCOUNT_INACTIVE")
    selected, observed = scoped_heads(c, ctx, policy, limit)
    bound = grants_on_connection(grants, c)
    targets, prior_ids = [], []
    for _, target in selected:
        if static_read_revoked(grants.generation, ctx, (target.grant,)):
            continue  # Explicit revocation, never replaced by a policy grant.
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
        prior_ids.append(prior["grant_id"] if prior else "INITIAL")
        targets.append(target)
    results = []
    for offset in range(0, len(targets), 16):
        batch = tuple(targets[offset : offset + 16])
        key = "multisource-discovery:" + digest(
            [
                policy.digest,
                turn_key,
                offset,
                prior_ids,
                [t.model_dump(mode="json") for t in batch],
            ]
        )
        result = prepare(policy, bound, ctx, c, key, _exact_targets=batch)
        results.extend(result["items"])
    # The subsequent normal READ owner still tests every row; a decision is not
    # an authorization bool cache and never discloses a denied target's name.
    return [row for row, _ in selected], observed, results
