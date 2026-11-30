"""Role-gated, same-ledger usage projection; never reserves or settles."""

from psycopg import Error as PsycopgError

from .authority_contracts import AuthorityError
from .resource_use_domain import canonical_digest
from .workbench_owner_authorization import WorkbenchOwnerError
from .workbench_pagination import WorkbenchCursorCodec


def read_usage_directory(service, principal, *, after=None, limit=25):
    def require():
        service.application.authority.require(
            principal, "DEVELOPMENT_ADMIN", "USE", "development-administrator:local"
        )

    require()  # Do not reveal ledger identity/counts before current authorization.
    if (
        not isinstance(limit, int)
        or not 1 <= limit <= 25
        or (
            after is not None
            and (not isinstance(after, str) or not 1 <= len(after) <= 2048)
        )
    ):
        raise AuthorityError("PROVIDER_USAGE_QUERY_INVALID")
    owner = service.budget.owner
    scope = owner.profile.scope
    if (principal.tenant_id, principal.security_domain) != (
        scope.namespace,
        scope.security_domain,
    ):
        raise AuthorityError("AUTHORIZATION_NOT_FOUND")
    identity = (scope.namespace, scope.security_domain, owner.ledger_id)
    context = service.application.authority.context
    codec = WorkbenchCursorCodec(service.commitment_key)
    route = "usage-ledger:" + canonical_digest(
        [
            principal.principal_id,
            owner.ledger_id,
            scope.namespace,
            scope.security_domain,
        ]
    )
    try:
        after_id = (
            codec.resolve(
                after, route=route, context=context, page_size=limit, key_size=1
            )[0]
            if after
            else None
        )
    except WorkbenchOwnerError:
        raise AuthorityError("PROVIDER_USAGE_QUERY_INVALID") from None
    try:
        with owner._connection() as c:
            # One read snapshot for totals and page, with no settlement side effect.
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            c.execute("SET LOCAL statement_timeout='5s'")
            common = (
                " FROM draft_provider_budget.reservations r LEFT JOIN "
                "draft_provider_budget.settlements s ON (s.namespace,s.security_domain,"
                "s.ledger_id,s.reservation_id)=(r.namespace,r.security_domain,"
                "r.ledger_id,r.reservation_id) "
                "WHERE r.namespace=%s AND r.security_domain=%s AND r.ledger_id=%s"
            )
            totals = c.execute(
                "SELECT count(*) reserved, count(s.reservation_id) settled, "
                "count(*) FILTER (WHERE s.reservation_id IS NULL) retained, "
                "coalesce(sum(s.actual_cost_microusd),0) settled_microusd, "
                "coalesce(sum(r.worst_case_cost_microusd) FILTER "
                "(WHERE s.reservation_id IS NULL),0) retained_microusd" + common,
                identity,
            ).fetchone()
            rows = c.execute(
                "SELECT r.reservation_id,r.invocation_id,r.created_at,"
                "r.worst_case_cost_microusd,"
                "s.actual_cost_microusd,s.input_tokens,s.output_tokens"
                + common
                + (" AND r.reservation_id>%s" if after_id else "")
                + " ORDER BY r.reservation_id LIMIT %s",
                (*identity, *((after_id,) if after_id else ()), limit + 1),
            ).fetchall()
            require()  # A revoked role cannot retain a completed projection.
    except PsycopgError:
        raise AuthorityError("PROVIDER_USAGE_UNAVAILABLE") from None
    return {
        "schemaVersion": "provider-usage-directory.v1",
        "subject": principal.principal_id,
        "tenantId": principal.tenant_id,
        "securityDomain": principal.security_domain,
        "ledgerId": owner.ledger_id,
        "scope": "CONFIGURED_LEDGER",
        "providerInvoice": "NOT_VERIFIED",
        "totals": {k: int(v) for k, v in totals.items()},
        "items": [
            dict(
                row,
                created_at=row["created_at"].isoformat(),
                status="ESTIMATE_SETTLED"
                if row["actual_cost_microusd"] is not None
                else "PENDING_RECONCILIATION",
            )
            for row in rows[:limit]
        ],
        "nextCursor": codec.mint(
            route=route,
            context=context,
            page_size=limit,
            last_key=(rows[limit - 1]["reservation_id"],),
        )
        if len(rows) > limit
        else None,
    }
