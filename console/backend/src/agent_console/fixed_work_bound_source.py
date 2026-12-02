"""Same-transaction source proof checks; never borrow the Human's permissions."""

from .authority_contracts import ExactGrant
from .execution_domain import ScopeIdentity
from .fixed_work_bound_policy import BoundServicePlanningPolicy, compile_windows
from .fixed_work_service_admission import require
from .fixed_work_sources_postgres import read
from .plan_suggestion_domain import ExactReference
from .planning_candidates import read_published
from .resource_automation_policy import source_digest
from .workbench_prepared_resources import reference


def require_bound_source(c, context, policy, saved, authorization, kwargs):
    require(isinstance(policy, BoundServicePlanningPolicy))
    scope = policy.tenantId, policy.securityDomain
    from .fixed_work_succession_postgres import require_current

    require_current(c, scope, policy.work.resource_id, policy.work.revision_id)
    bound = read(c, scope, "bindings", policy.work.resource_id, policy.work.revision_id)
    handoff = read(
        c, scope, "handoffs", policy.work.resource_id, policy.work.revision_id
    )
    require(bound and handoff, "FIXED_WORK_BOUND_SOURCE_REQUIRED")
    record = bound["record"]
    require(
        bound["digest"] == policy.sourceBindingDigest
        and record["work"] == policy.work.model_dump(mode="json")
        and record["target"] == policy.target.model_dump(mode="json")
        and record["team"] == saved["record"]["team"]
        and record["handoffDigest"] == handoff["digest"]
        and record["subjectId"] == handoff["record"]["subjectId"]
        and record["conversationId"] == handoff["record"]["conversationId"]
        and record["instructionDigest"] == handoff["record"]["instructionDigest"],
        "FIXED_WORK_BOUND_SOURCE_CHANGED",
    )
    head = c.execute(
        "SELECT head_revision_id FROM fixed_work_authoring.heads WHERE namespace=%s "
        "AND security_domain=%s AND work_id=%s FOR SHARE",
        (*scope, policy.work.resource_id),
    ).fetchone()
    require(
        head and head["head_revision_id"] == policy.work.revision_id,
        "FIXED_WORK_SERVICE_WORK_CHANGED",
    )
    expected = compile_windows(
        policy.work, saved["record"]["trigger"], policy.scheduleWindow
    )
    require(
        set(expected) == set(policy.allowedEventIds)
        and expected == policy.eventWindows,
        "FIXED_WORK_BOUND_SCHEDULE_CHANGED",
    )
    selected = record["inputSource"]
    source = ExactReference.model_validate(selected["source"])
    grants = (
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            reference("knowledge", source.resource_id, source.revision_id),
        ),
    )
    authorization.require_current_context(context, grants, **kwargs)
    require(
        authorization.has_current_grants(
            context, grants, configure_transaction=False, **kwargs
        )
        == (True,),
        "FIXED_WORK_BOUND_SOURCE_READ_REQUIRED",
    )
    content, _ = read_published(
        c, ScopeIdentity(*scope), "KNOWLEDGE", source, _published_binding=True
    )
    require(
        source_digest(content) == selected["sourceContentDigest"],
        "FIXED_WORK_BOUND_SOURCE_CHANGED",
    )
    return bound["digest"]


def require_bound_preparation(c, policy, receipt):
    """Before commit, bind the actual prepared input to the confirmed source."""
    from .execution_preparation_postgres import PreparedExecutionStore

    require(isinstance(policy, BoundServicePlanningPolicy))
    scope = policy.tenantId, policy.securityDomain
    from .fixed_work_succession_postgres import require_current

    require_current(c, scope, policy.work.resource_id, policy.work.revision_id)
    bound = read(c, scope, "bindings", policy.work.resource_id, policy.work.revision_id)
    require(
        bound and bound["digest"] == policy.sourceBindingDigest,
        "FIXED_WORK_BOUND_SOURCE_CHANGED",
    )
    source = ExactReference.model_validate(bound["record"]["inputSource"]["source"])
    prepared, _ = PreparedExecutionStore(c).read(*scope, receipt["runId"])
    actual = {
        (r.reference.resource_id, r.reference.revision_id, r.reference.digest)
        for participant in prepared.participants
        for r in participant.resources
        if r.kind == "KNOWLEDGE"
    }
    require(
        prepared.digest == receipt["preparationDigest"]
        and prepared.source_snapshot == policy.resourceSnapshot
        and actual == {(source.resource_id, source.revision_id, source.digest)},
        "FIXED_WORK_BOUND_EXECUTION_SOURCE_CHANGED",
    )


class BoundCyclePlanSource:
    """Internal fixed-cycle port, never an incoming API/body source assertion.

    Every use revalidates the actual saved event/proposal/settlement/current
    service authority before reading the already-approved fixed-work binding.
    """

    def __init__(self, registry, event, readonly_owner):
        self.registry, self.event, self.readonly_owner = registry, event, readonly_owner

    def resolve(self, call, plan, automation):
        from .fixed_work_service_admission import ServicePlanningRegistry
        from .planning_source_reference import approved_source, is_source_boundary
        from .readonly_native_policy import ServiceNativeReadonlyWork

        require(
            type(self.registry) is ServicePlanningRegistry,
            "FIXED_CYCLE_SOURCE_OWNER_REQUIRED",
        )
        require(
            self.readonly_owner.automation is automation,
            "FIXED_CYCLE_SOURCE_OWNER_CHANGED",
        )
        policy = self.registry._policy()
        require(
            isinstance(policy, BoundServicePlanningPolicy),
            "FIXED_WORK_CONFIRMED_SOURCE_POLICY_REQUIRED",
        )
        self.registry.authorize_confirmed_plan(
            call.connection, call.context, self.event, plan
        )
        bound = read(
            call.connection,
            (policy.tenantId, policy.securityDomain),
            "bindings",
            policy.work.resource_id,
            policy.work.revision_id,
        )
        require(
            bound and bound["digest"] == policy.sourceBindingDigest,
            "FIXED_WORK_BOUND_SOURCE_CHANGED",
        )
        selected = bound["record"]["inputSource"]
        source = ExactReference.model_validate(selected["source"])
        require(
            source == policy.resourceSnapshot,
            "FIXED_CYCLE_SINGLE_SOURCE_SNAPSHOT_REQUIRED",
        )
        now = call.connection.execute("SELECT clock_timestamp() AS now").fetchone()[
            "now"
        ]
        work = self.readonly_owner.policy.work(
            call.context, policy.target.problem, selected["sourceContentDigest"], now
        )
        require(
            isinstance(work, ServiceNativeReadonlyWork) and work.source == source,
            "FIXED_CYCLE_READONLY_SOURCE_REQUIRED",
        )
        # Exact model references remain binding, never overwritten by a policy.
        if any(is_source_boundary(line) for line in plan.semantics.boundaries):
            require(
                approved_source(plan.semantics) == source,
                "FIXED_CYCLE_PLAN_SOURCE_CHANGED",
            )
        selections = fixed_cycle_selections(plan.semantics, work)
        return source, selected["sourceContentDigest"], selections


def fixed_cycle_selections(semantics, work):
    """Project only the pre-authorized Native tuples onto a compatible graph.

    An optional resource referenced by a task is still a real task dependency.
    No workflow/MCP or unknown operation is silently replaced with a Native skill.
    """
    from .plan_suggestion_domain import FlexiblePlanSemantics
    from .readonly_native_policy import ServiceNativeReadonlyWork

    require(
        isinstance(semantics, FlexiblePlanSemantics),
        "FIXED_CYCLE_PLAN_OPERATION_UNBOUND",
    )
    require(
        isinstance(work, ServiceNativeReadonlyWork),
        "FIXED_CYCLE_READONLY_SOURCE_REQUIRED",
    )
    require(semantics.effect == "READ_ONLY", "FIXED_CYCLE_PLAN_EFFECT_DENIED")
    operations = set(work.adapter.operations)
    require(
        all(getattr(task, "operation", None) in operations for task in semantics.tasks),
        "FIXED_CYCLE_PLAN_OPERATION_UNBOUND",
    )
    exact = {"EMPLOYEE": work.employee, "KNOWLEDGE": work.source, "SKILL": work.skill}
    used = {r for task in semantics.tasks for r in task.requirement_ids}
    used.update(task.employee_requirement_id for task in semantics.tasks)
    selections = {}
    for item in semantics.requirements:
        expected = exact.get(item.kind)
        if expected is None:
            require(
                not item.required
                and item.requirement_id not in used
                and item.selected is None,
                "FIXED_CYCLE_PLAN_RESOURCE_UNBOUND",
            )
            continue
        require(
            item.selected is None or item.selected == expected,
            "FIXED_CYCLE_PLAN_RESOURCE_CHANGED",
        )
        require(
            item.operation is None or item.operation in operations,
            "FIXED_CYCLE_PLAN_OPERATION_UNBOUND",
        )
        selections[item.requirement_id] = expected
    return selections


def cycle_source_kwargs(registry, event, readonly_owner, context):
    """Only an actual Native Service leaf selects this new typed seam.

    Existing v1 readonly work keeps the original exact-source branch.
    Matching leaves still undergo every current check in resolve.
    """
    from .readonly_native_policy import (
        ReadonlyContinuationPolicyV2,
        ServiceNativeReadonlyWork,
    )

    configured = readonly_owner.policy
    if not isinstance(configured, ReadonlyContinuationPolicyV2):
        return {}
    policy = registry._policy()
    native = any(
        isinstance(work, ServiceNativeReadonlyWork)
        and (work.namespace, work.securityDomain, work.subject, work.problem)
        == (
            context.scope.tenant_id,
            context.scope.security_domain,
            context.principal_id,
            policy.target.problem,
        )
        for work in configured.works
    )
    if not native:
        return {}
    return {"fixed_cycle_source": BoundCyclePlanSource(registry, event, readonly_owner)}
