"""Validate capability-created Problem preparation without issuing permissions."""

from .authority_contracts import AuthorityError
from .business_problem_authorization import (
    criteria_resource,
    criterion_revision_resource,
)
from .business_problem_domain import BusinessProblemError
from .capability_work_input import work_input
from .execution_domain import ScopeIdentity
from .private_conversation import ConversationError
from .workbench_business_problem import OwnerPrincipal
from .workbench_owner_authorization import (
    AuthorizedOwnerAuthority,
    AuthorizedOwnerCall,
    WorkbenchOwnerError,
)


def _criterion(value):
    return {
        "criterionType": value.criterion_type.value,
        "measurement": value.measurement,
        "requiredEvidenceKinds": list(value.required_evidence_kinds),
        "evaluatorType": value.evaluator_type,
        "evaluatorVersion": value.evaluator_version,
        "applicability": value.applicability,
    }


def _require_criterion(automation, call, revision, expected):
    principal = OwnerPrincipal(
        call.context.principal_id,
        call.context.scope.tenant_id,
        call.context.scope.security_domain,
    )
    call.authority.require(
        principal, "SUCCESS_CRITERION", "READ", criterion_revision_resource(revision)
    )
    value = automation.planning.problems.get_criterion_revision(
        ScopeIdentity(principal.tenant_id, principal.security_domain),
        revision,
        authorized=True,
        connection=call.connection,
    )
    if value.created_by != principal.principal_id or _criterion(value) != expected:
        raise AuthorityError("CAPABILITY_COMPLETION_CRITERIA_MISMATCH")


def validate_step(automation, call, resolved, current, operation, payload):
    """Preserve exact owner grants; validate only the fixed source association."""
    from .capability_planning_admission import preparation_scope

    preparation_scope(automation, call, resolved, current, workflow=True)
    expected = work_input(resolved)["criterion"]
    if operation == "WRITE_CRITERION":
        if (
            payload.get("predecessorRevisionId")
            or payload.get("successCriterionId")
            or {key: payload.get(key) for key in expected} != expected
        ):
            raise AuthorityError("CAPABILITY_COMPLETION_CRITERIA_MISMATCH")
    elif operation == "WRITE_CRITERIA_SET":
        revisions = payload.get("orderedCriterionRevisionIds", [])
        if (
            len(revisions) != 1
            or payload.get("predecessorSetRevisionId")
            or payload.get("problemRevisionId")
            != current["target"]["problem"]["revision_id"]
        ):
            raise AuthorityError("CAPABILITY_COMPLETION_CRITERIA_MISMATCH")
        _require_criterion(automation, call, revisions[0], expected)
    elif operation == "TRANSITION_PROBLEM":
        if payload.get("toState") != "ACTIVE":
            raise AuthorityError("CONTEXT_ADMISSION_EXACT_TARGET_DENIED")
        principal = OwnerPrincipal(
            call.context.principal_id,
            call.context.scope.tenant_id,
            call.context.scope.security_domain,
        )
        problem = current["target"]["problem"]
        call.authority.require(
            principal,
            "SUCCESS_CRITERIA_SET",
            "READ",
            criteria_resource(problem["resource_id"]),
        )
        sets = automation.planning.problems.list_criteria_set_revisions(
            ScopeIdentity(principal.tenant_id, principal.security_domain),
            problem["resource_id"],
            authorized=True,
            connection=call.connection,
        )
        if (
            not sets
            or sets[-1].problem_revision_id != problem["revision_id"]
            or len(sets[-1].ordered_criterion_revision_ids) != 1
        ):
            raise AuthorityError("CAPABILITY_COMPLETION_CRITERIA_MISMATCH")
        _require_criterion(
            automation, call, sets[-1].ordered_criterion_revision_ids[0], expected
        )
    else:
        raise AuthorityError("CONTEXT_ADMISSION_EXACT_TARGET_DENIED")


def workflow_reader(automation, reader, authorizer):
    def read(connection, context, operation, payload, path):
        problem = path.get("problem_id") or payload.get("problemId")
        if not problem:
            return False
        rows = connection.execute(
            "SELECT conversation_id,message_id "
            "FROM private_conversation.action_intents "
            "WHERE tenant_id=%s AND security_domain=%s AND action='CREATE_PROBLEM' "
            "AND claimed_at IS NOT NULL AND source->>'kind'='CAPABILITY' "
            "AND owner_ref->'target'->>'problemId'=%s",
            (context.scope.tenant_id, context.scope.security_domain, problem),
        ).fetchall()
        if not rows:
            return False
        if len(rows) != 1:
            raise AuthorityError("CAPABILITY_CREATOR_PROOF_REQUIRED")
        try:
            with authorizer.controller.protected_request() as generation:
                call = AuthorizedOwnerCall(
                    operation="CAPABILITY_PROBLEM_WORKFLOW",
                    context=context,
                    connection=connection,
                    payload=payload,
                    path=path,
                    query={},
                    decisions=(),
                    authority=AuthorizedOwnerAuthority(
                        authorizer, context, connection, generation.generation, ()
                    ),
                    policy_generation=generation.generation,
                    recovery_epoch=authorizer.controller.readiness.recovery_epoch,
                )
                resolved = reader(
                    call, rows[0]["conversation_id"], rows[0]["message_id"]
                )
                scope = ScopeIdentity(
                    context.scope.tenant_id, context.scope.security_domain
                )
                repository = automation.planning.problems
                head = repository.get_aggregate(
                    scope, problem, authorized=True, connection=connection
                )
                revisions = repository.get_problem(
                    scope, problem, authorized=True, connection=connection
                )
                selected = [
                    r for r in revisions if r.revision_id == head.current_revision_id
                ]
                if (
                    len(selected) != 1
                    or head.created_by != context.principal_id
                    or head.owner_id != context.principal_id
                ):
                    raise AuthorityError("CAPABILITY_CREATOR_PROOF_CHANGED")
                revision = selected[0]
                current = {
                    "description": revision.description,
                    "target": {
                        "problem": {
                            "resource_id": problem,
                            "revision_id": revision.revision_id,
                            "digest": revision.digest,
                        }
                    },
                }
                validate_step(automation, call, resolved, current, operation, payload)
                return True
        except (BusinessProblemError, ConversationError, WorkbenchOwnerError) as exc:
            raise AuthorityError("CAPABILITY_PROBLEM_WORKFLOW_INVALID") from exc

    return read
