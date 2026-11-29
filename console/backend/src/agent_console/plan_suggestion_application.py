"""Confirmed Problem planning and Workflow Control confirmation coordinator."""

from .business_problem_authorization import (
    criteria_resource,
    criterion_revision_resource,
    problem_resource,
)
from .business_problem_domain import BusinessProblemState
from .execution_domain import ScopeIdentity
from .plan_suggestion_domain import (
    HumanResourceSupplementOrigin,
    PlanningConflict,
    PlanningError,
)


class PlanningApplication:
    def __init__(
        self,
        repository,
        problems,
        authority,
        *,
        sales_supplement_candidate=False,
        source_change_owner=None,
        source_change_context=None,
        source_change_automation=None,
    ):
        self.repository = repository
        self.problems = problems
        self.authority = authority
        self.sales_supplement_candidate = sales_supplement_candidate
        self.source_change_owner = source_change_owner
        self.source_change_context = source_change_context
        self.source_change_automation = source_change_automation

    @staticmethod
    def scope(principal):
        return ScopeIdentity(principal.tenant_id, principal.security_domain)

    def require(self, principal, action, proposal_id):
        return self.authority.require(
            principal, "PLAN", action, f"plan:v2:{proposal_id}"
        )

    def validate_target(self, principal, target, connection, *, current=True):
        self.authority.require(
            principal,
            "BUSINESS_PROBLEM",
            "READ",
            problem_resource(target.problem.resource_id),
        )
        self.authority.require(
            principal,
            "SUCCESS_CRITERIA_SET",
            "READ",
            criteria_resource(target.problem.resource_id),
        )
        scope = self.scope(principal)
        aggregate = self.problems.get_aggregate(
            scope, target.problem.resource_id, authorized=True, connection=connection
        )
        revisions = self.problems.get_problem(
            scope, target.problem.resource_id, authorized=True, connection=connection
        )
        revision = next(
            (r for r in revisions if r.revision_id == target.problem.revision_id), None
        )
        criteria = self.problems.get_criteria_set_revision(
            scope,
            target.criteria.revision_id,
            authorized=True,
            connection=connection,
            business_problem_id=target.problem.resource_id,
        )
        for identity in criteria.ordered_criterion_revision_ids:
            self.authority.require(
                principal,
                "SUCCESS_CRITERION",
                "READ",
                criterion_revision_resource(identity),
            )
        if (
            target.criteria.resource_id != target.problem.resource_id
            or revision is None
            or revision.digest != target.problem.digest
            or criteria.digest != target.criteria.digest
            or criteria.problem_revision_id != target.problem.revision_id
            or criteria.ordered_criterion_revision_ids != target.criterion_revision_ids
        ):
            raise PlanningConflict("PLANNING_TARGET_MISMATCH")
        if current:
            sets = self.problems.list_criteria_set_revisions(
                scope,
                target.problem.resource_id,
                authorized=True,
                connection=connection,
            )
            if (
                aggregate.aggregate_version != target.expected_problem_version
                or aggregate.current_revision_id != target.problem.revision_id
                or aggregate.current_state != BusinessProblemState.ACTIVE
                or not sets
                or sets[-1].set_revision_id != target.criteria.revision_id
            ):
                raise PlanningConflict("PLANNING_TARGET_STALE")

    def save_suggestion(self, principal, proposal):
        # This entry is called by the governed invocation owner, never model HTTP.
        if proposal.origin is not None or proposal.invocation_id is None:
            raise PlanningError("PLANNING_GOVERNED_SOURCE_REQUIRED")
        self.require(principal, "PREPARE", proposal.proposal_id)
        scope = self.scope(principal)
        with self.repository.transaction(
            scope, proposal.proposal_id, authorized=True
        ) as cursor:
            self.validate_target(
                principal, proposal.semantics.target, cursor.connection
            )
            saved = self.repository.add_proposal(cursor, scope, proposal)
            from .bounded_task_authorization import bind_plan

            bind_plan(cursor.connection, scope, principal.principal_id, saved)
            return saved

    def prepare_synthetic_validation(self, principal, request):
        """D324-7 A8: explicit owner proposal; no invocation, approval or Run."""
        from .synthetic_validation_plan import make_proposal

        proposal = make_proposal(principal, request)
        self.authority.require(
            principal,
            "PLAN",
            "PREPARE",
            "plan:prepare:" + proposal.semantics.target.problem.resource_id,
        )
        scope = self.scope(principal)
        with self.repository.transaction(
            scope, proposal.proposal_id, authorized=True
        ) as cursor:
            self.validate_target(
                principal, proposal.semantics.target, cursor.connection
            )
            saved = self.repository.add_proposal(cursor, scope, proposal)
            from .bounded_task_authorization import bind_plan

            bind_plan(cursor.connection, scope, principal.principal_id, saved)
            return {
                "proposal": saved.model_dump(mode="json"),
                "digest": saved.digest,
                "confirmation_required": True,
                "independent_admission_required": True,
                "execution_status": "NOT_STARTED",
            }

    def prepare_cost_execution_revision(self, principal, plan_id, request):
        from .cost_execution_revision import execution_successor
        from .plan_suggestion_domain import ConfirmedPlanRevision

        self.require(principal, "READ", plan_id)
        self.require(principal, "PREPARE", plan_id)
        scope = self.scope(principal)
        with self.repository.transaction(scope, plan_id, authorized=True) as cursor:
            result = self.repository.read_plan(
                cursor, scope, plan_id, request.plan_version
            )
            plan = ConfirmedPlanRevision.model_validate(result["plan"])
            self.validate_target(principal, plan.semantics.target, cursor.connection)
            source = self.repository.proposal(
                cursor, scope, plan.source_proposal_id, plan.source_proposal_revision
            )
            successor, changes = execution_successor(plan, source, request)
            self.repository.add_proposal(cursor, scope, successor)
            return {
                "proposal": successor.model_dump(mode="json"),
                "digest": successor.digest,
                "source_plan_digest": plan.digest,
                "changes": changes,
                "execution_status": "NOT_STARTED",
                "confirmation_required": True,
                "independent_admission_required": True,
            }

    def confirm(
        self, principal, proposal_id, revision, digest, *, expected_plan_version, key
    ):
        if not key or len(key) > 200 or expected_plan_version < 0:
            raise PlanningError("PLANNING_COMMAND_INVALID")
        self.require(principal, "APPROVE", proposal_id)
        scope = self.scope(principal)
        with self.repository.transaction(scope, proposal_id, authorized=True) as cursor:
            proposal = self.repository.proposal(cursor, scope, proposal_id, revision)
            if proposal.digest != digest:
                raise PlanningConflict("PROPOSAL_DIGEST_CONFLICT")
            if (
                isinstance(proposal.origin, HumanResourceSupplementOrigin)
                and not self.sales_supplement_candidate
            ):
                raise PlanningConflict("SALES_SUPPLEMENT_WRITES_DISABLED")
            from .planning_contracts import validation_report
            from .planning_source_change import validate_confirmation

            validate_confirmation(self, principal, cursor.connection, proposal)
            from .planning_sales_supplement import (
                validate_confirmation as validate_supplement,
            )

            validate_supplement(self, principal, cursor.connection, proposal)
            validation_report(proposal.semantics)
            self.validate_target(
                principal, proposal.semantics.target, cursor.connection, current=False
            )
            confirmed = self.repository.confirmation(
                cursor,
                scope,
                proposal,
                actor=principal.principal_id,
                key=key,
                expected_plan_version=expected_plan_version,
                authority_basis="TRUSTED_EXACT_PLAN_APPROVAL",
                validate_current=lambda: self.validate_target(
                    principal, proposal.semantics.target, cursor.connection
                ),
            )
            from .plan_suggestion_domain import SourceChangeOrigin
            from .planning_source_change import read as read_change

            if isinstance(proposal.origin, SourceChangeOrigin):
                change = read_change(
                    self,
                    principal,
                    cursor.connection,
                    proposal_id,
                    proposal.origin.request_id,
                )
                if (
                    change["evidence"].get("documentSourceSuccessor")
                    and change["proposal"]["revision"] == proposal.revision
                ):
                    if (
                        self.source_change_owner is None
                        or self.source_change_context is None
                    ):
                        raise PlanningConflict(
                            "DOCUMENT_SOURCE_SUCCESSOR_OWNER_REQUIRED"
                        )
                    from .owned_business_source_successor import append

                    append(
                        self.source_change_owner,
                        self.source_change_context,
                        cursor.connection,
                        proposal,
                        confirmed,
                        change,
                    )
            return confirmed

    def read(self, principal, plan_id, version):
        self.require(principal, "READ", plan_id)
        scope = self.scope(principal)
        with self.repository.transaction(scope, plan_id, authorized=True) as cursor:
            result = self.repository.read_plan(cursor, scope, plan_id, version)
            from .plan_suggestion_domain import ConfirmedPlanRevision

            plan = ConfirmedPlanRevision.model_validate(result["plan"])
            self.validate_target(
                principal, plan.semantics.target, cursor.connection, current=False
            )
            return result

    def current_input(self, principal, problem_id, connection):
        from dataclasses import asdict

        from .plan_suggestion_domain import ExactReference, ProblemTarget

        self.authority.require(
            principal, "BUSINESS_PROBLEM", "READ", problem_resource(problem_id)
        )
        self.authority.require(
            principal, "SUCCESS_CRITERIA_SET", "READ", criteria_resource(problem_id)
        )
        scope = self.scope(principal)
        aggregate = self.problems.get_aggregate(
            scope, problem_id, authorized=True, connection=connection
        )
        revisions = self.problems.get_problem(
            scope, problem_id, authorized=True, connection=connection
        )
        sets = self.problems.list_criteria_set_revisions(
            scope, problem_id, authorized=True, connection=connection
        )
        if aggregate.current_state != BusinessProblemState.ACTIVE or not sets:
            raise PlanningConflict("PLANNING_CONFIRMED_PROBLEM_AND_CRITERIA_REQUIRED")
        revision = next(
            r for r in revisions if r.revision_id == aggregate.current_revision_id
        )
        criteria = sets[-1]
        target = ProblemTarget(
            problem=ExactReference(
                resource_id=problem_id,
                revision_id=revision.revision_id,
                digest=revision.digest,
            ),
            criteria=ExactReference(
                resource_id=problem_id,
                revision_id=criteria.set_revision_id,
                digest=criteria.digest,
            ),
            criterion_revision_ids=criteria.ordered_criterion_revision_ids,
            expected_problem_version=aggregate.aggregate_version,
        )
        self.validate_target(principal, target, connection)
        members = self.problems.list_criterion_revisions(
            scope, problem_id, authorized=True, connection=connection
        )
        selected = {r.revision_id: asdict(r) for r in members}
        return {
            "target": target.model_dump(mode="json"),
            "title": revision.title,
            "description": revision.description,
            "criteria": [selected[i] for i in target.criterion_revision_ids],
        }
