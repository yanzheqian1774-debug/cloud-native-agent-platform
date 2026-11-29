"""Shared transaction fence for explicit source successors and normal START.

No Run is cancelled or inferred to have had no effect. An existing START is a
conservative boundary even if its eventual effect permission was never issued.
"""

from .execution_preparation import ExecutionPreparationError
from .plan_suggestion_domain import PlanningConflict
from .resource_use_domain import canonical_digest


def lock(c, namespace, domain, actor, problem):
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,3240066))",
        ("business-lineage:" + canonical_digest([namespace, domain, actor, problem]),),
    )


def require_unstarted(c, namespace, domain, actor, problem):
    lock(c, namespace, domain, actor, problem)
    tables = c.execute(
        "SELECT to_regclass('execution_authority.workflow_runs') AS runs, "
        "to_regclass('execution_authority.native_dispatch_commands') AS commands, "
        "to_regclass('execution_authority.prepared_resource_commands') AS prepared"
    ).fetchone()
    if (
        tables["runs"]
        and c.execute(
            "SELECT 1 FROM execution_authority.workflow_runs r JOIN "
            "workflow_planning.plans p ON p.namespace=r.namespace AND "
            "p.security_domain=r.security_domain AND p.plan_id=r.plan_id AND "
            "p.version=r.plan_version WHERE r.namespace=%s AND r.security_domain=%s "
            "AND p.record->'semantics'->'target'->'problem'->>'resource_id'=%s LIMIT 1",
            (namespace, domain, problem),
        ).fetchone()
    ):
        raise PlanningConflict("SOURCE_CHANGE_PRIOR_RUN_STARTED")
    if (
        tables["commands"]
        and tables["prepared"]
        and c.execute(
            "SELECT 1 FROM execution_authority.native_dispatch_commands d JOIN "
            "execution_authority.prepared_resource_commands p ON "
            "p.namespace=d.namespace AND p.security_domain=d.security_domain AND "
            "p.actor_id=d.principal_id AND d.authorization_resource="
            "'governed-execution:prepared:'||(p.result->>'preparationDigest') "
            "WHERE p.namespace=%s AND p.security_domain=%s AND p.actor_id=%s AND "
            "p.result->'executionPlan'->'plan'->'semantics'->'target'->'problem'"
            "->>'resource_id'=%s LIMIT 1",
            (namespace, domain, actor, problem),
        ).fetchone()
    ):
        raise PlanningConflict("SOURCE_CHANGE_PRIOR_DISPATCH_EXISTS")


def before_start(c, principal, preparation):
    lock(
        c,
        preparation.namespace,
        preparation.security_domain,
        principal.principal_id,
        preparation.semantics.target.problem.resource_id,
    )
    table = c.execute(
        "SELECT to_regclass('execution_authority.resource_policy_plan_commands') "
        "AS name"
    ).fetchone()
    if (
        table["name"]
        and c.execute(
            "SELECT 1 FROM execution_authority.resource_policy_plan_commands WHERE "
            "namespace=%s AND security_domain=%s AND subject_id=%s AND "
            "record->>'schemaVersion'='owned-business-source-successor.v1' AND "
            "record->'previousPlan'->>'resource_id'=%s AND "
            "(record->'previousPlan'->>'revision_id')::integer >= %s LIMIT 1",
            (
                preparation.namespace,
                preparation.security_domain,
                principal.principal_id,
                preparation.plan_id,
                preparation.plan_version,
            ),
        ).fetchone()
    ):
        raise ExecutionPreparationError("PREPARED_SOURCE_PLAN_SUPERSEDED")
