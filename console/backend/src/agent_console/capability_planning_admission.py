"""Exact capability provenance for the existing bounded D12 planning admission."""

from psycopg.types.json import Jsonb

from .authority_contracts import AuthorityError
from .capability_conversation_source import verify_work_association
from .capability_execution_constraints import verify_current
from .private_conversation import ConversationError
from .workbench_business_problem import OwnerPrincipal
from .workbench_owner_authorization import (
    AuthorizedOwnerAuthority,
    AuthorizedOwnerCall,
    WorkbenchOwnerError,
)


def source_reader(automation, reader, authorizer):
    def read(context, connection, request, *, ordinary=False):
        target = request.target.problem.model_dump(mode="json")
        owner = {
            "kind": "PROBLEM",
            "target": {
                "problemId": target["resource_id"],
                "revisionId": target["revision_id"],
                "problemDigest": target["digest"],
            },
        }
        rows = connection.execute(
            "SELECT conversation_id,message_id "
            "FROM private_conversation.action_intents "
            "WHERE tenant_id=%s AND security_domain=%s AND confirmed_by=%s "
            "AND action='CREATE_PROBLEM' AND claimed_at IS NOT NULL "
            "AND source->>'kind'='CAPABILITY' AND owner_ref=%s",
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                context.principal_id,
                Jsonb(owner),
            ),
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise AuthorityError("DEVELOPMENT_CAPABILITY_SOURCE_AMBIGUOUS")
        try:
            with authorizer.controller.protected_request() as generation:
                call = AuthorizedOwnerCall(
                    operation="CAPABILITY_PLANNING_PROVENANCE",
                    context=context,
                    connection=connection,
                    payload={},
                    path={},
                    query={},
                    decisions=(),
                    authority=AuthorizedOwnerAuthority(
                        authorizer, context, connection, generation.generation, ()
                    ),
                    policy_generation=generation.generation,
                    recovery_epoch=authorizer.controller.readiness.recovery_epoch,
                )
                row = rows[0]
                resolved = reader(call, row["conversation_id"], row["message_id"])
                principal = OwnerPrincipal(
                    context.principal_id,
                    context.scope.tenant_id,
                    context.scope.security_domain,
                )
                current = automation.bound_app(call).current_input(
                    principal, target["resource_id"], connection
                )
                verify_current(resolved, current)
                if current["target"] != request.target.model_dump(mode="json"):
                    raise AuthorityError("DEVELOPMENT_CAPABILITY_TARGET_CHANGED")
                verify_work_association(call, resolved, target)
                proof = {
                    "conversationId": row["conversation_id"],
                    "sourceMessageId": row["message_id"],
                    "contractDigest": resolved["contractDigest"],
                    "problem": target,
                }
                if ordinary:
                    _, scope_proof, _, _, _ = preparation_scope(
                        automation, call, resolved, current
                    )
                    proof["scopeProof"] = scope_proof
                return proof
        except (ConversationError, WorkbenchOwnerError) as exc:
            raise AuthorityError(
                "CAPABILITY_PLANNING_SOURCE_INVALID"
                if ordinary
                else "DEVELOPMENT_CAPABILITY_SOURCE_INVALID"
            ) from exc

    from .capability_problem_workflow import workflow_reader

    read.workflow = workflow_reader(automation, reader, authorizer)
    return read


def preparation_scope(
    automation, call, resolved, current, content=None, *, workflow=False
):
    """Read-only preparation from an explicit standing capability scope.

    This does not manufacture a draft/admission and is never an execution work.
    The ordinary account/allowance owner remains the source of authority.
    """
    import json

    from .business_problem_application import BusinessProblemApplication
    from .business_problem_schemas import CreateBusinessProblem
    from .execution_domain import ScopeIdentity
    from .plan_suggestion_domain import ExactReference
    from .planning_candidates import read_employee_member, read_published, require_read
    from .resource_automation_policy import WorkScope, source_digest

    owner = getattr(automation, "owned_business", None)
    if owner is None:
        raise AuthorityError("CAPABILITY_PREPARATION_SCOPE_REQUIRED")
    account, now, expires = owner._policy(call.connection, call.context)
    subject_authorization = getattr(owner.policy, "subjectAuthorizationDigest", None)
    if subject_authorization is not None:
        # Consume only the existing typed, read-only per-subject basis port.
        # This does not issue a basis grant from a resource-read request.
        from .provider_budget_subject_basis import context_fields

        budget_owner = getattr(owner.root, "subject_basis_budget_owner", None)
        if budget_owner is None:
            raise AuthorityError("CAPABILITY_PREPARATION_SUBJECT_BASIS_REQUIRED")
        fields = context_fields(
            call.connection, budget_owner, call.context, owner.root.configuration
        ).record_fields()
        if fields.get("subject_authorization_digest") != subject_authorization:
            raise AuthorityError("CAPABILITY_PREPARATION_SUBJECT_BASIS_CHANGED")
    contract = resolved["contract"]
    principal = OwnerPrincipal(
        call.context.principal_id,
        call.context.scope.tenant_id,
        call.context.scope.security_domain,
    )
    problem = ExactReference.model_validate(current["target"]["problem"])
    if workflow:
        # Criteria have not necessarily been created at this owner boundary.
        # The fixed creator receipt and current Problem are still checked below.
        if current["description"] != contract["objective"]:
            raise AuthorityError("CAPABILITY_PROBLEM_INPUT_MISMATCH")
    else:
        verify_current(resolved, current)
    verify_work_association(call, resolved, problem.model_dump(mode="json"))
    key = "capability:" + resolved["contractDigest"] + ":problem"
    command = CreateBusinessProblem(
        title=contract["objective"][:200],
        description=contract["objective"],
        ownerId=principal.principal_id,
        idempotencyKey=key,
    )
    expected_payload = BusinessProblemApplication.payload(command)
    rows = call.connection.execute(
        "SELECT payload,owner_request_key,confirmed_by FROM "
        "private_conversation.action_intents WHERE tenant_id=%s "
        "AND security_domain=%s AND conversation_id=%s AND message_id=%s "
        "AND action='CREATE_PROBLEM' AND claimed_at IS NOT NULL",
        (
            principal.tenant_id,
            principal.security_domain,
            contract["conversationId"],
            contract["sourceMessageId"],
        ),
    ).fetchall()
    if len(rows) != 1 or rows[0] != dict(
        payload=command.model_dump(mode="json"),
        owner_request_key=key,
        confirmed_by=principal.principal_id,
    ):
        raise AuthorityError("CAPABILITY_CREATOR_PROOF_REQUIRED")
    from .business_problem_domain import BusinessProblemError

    try:
        receipt = automation.planning.problems.get_creator_receipt_for_problem(
            ScopeIdentity(principal.tenant_id, principal.security_domain),
            principal.principal_id,
            problem.resource_id,
            authorized=True,
            connection=call.connection,
        )
    except BusinessProblemError as exc:
        raise AuthorityError("CAPABILITY_CREATOR_PROOF_REQUIRED") from exc
    if (
        receipt.originating_command_idempotency_key != key
        or receipt.originating_command_payload_digest != expected_payload
        or receipt.revision_id != problem.revision_id
        or receipt.revision_digest != problem.digest
        or receipt.business_problem_id
        != BusinessProblemApplication.identity(principal, "CREATE_PROBLEM", key)
    ):
        raise AuthorityError("CAPABILITY_CREATOR_PROOF_CHANGED")
    capability = ExactReference.model_validate(contract["capability"])
    matches = [scope for scope in owner.policy.scopes if scope.capability == capability]
    if len(matches) != 1:
        raise AuthorityError("CAPABILITY_PREPARATION_SCOPE_REQUIRED")
    selected = matches[0]
    permitted = {
        "EMPLOYEE": selected.employees,
        "AGENT": selected.agents,
        "SKILL": selected.skills,
        "MCP": selected.skills,
        "RUNTIME_PROFILE": selected.runtimes,
        "KNOWLEDGE": (selected.source,),
        "ONTOLOGY": (
            () if selected.documentRules is None else (selected.documentRules.ontology,)
        ),
    }
    for binding in contract["bindings"]:
        reference = ExactReference.model_validate(binding["reference"])
        if reference not in permitted.get(binding["kind"], ()):
            raise AuthorityError("CAPABILITY_FIXED_MEMBER_OUTSIDE_SCOPE")
    employees = [
        ExactReference.model_validate(b["reference"])
        for b in contract["bindings"]
        if b["kind"] == "EMPLOYEE"
    ]
    sources = [
        ExactReference.model_validate(b["reference"])
        for b in contract["bindings"]
        if b["kind"] == "KNOWLEDGE"
    ]
    if len(employees) != 1 or sources != [selected.source]:
        raise AuthorityError("CAPABILITY_FIXED_MEMBER_OUTSIDE_SCOPE")
    scope = ScopeIdentity(principal.tenant_id, principal.security_domain)
    require_read(call.authority, principal, "EMPLOYEE", employees[0])
    definition, _ = read_published(call.connection, scope, "EMPLOYEE", employees[0])
    declared = {
        (
            b["kind"],
            b["reference"]["resource_id"],
            b["reference"]["revision_id"],
            b["reference"]["digest"].removeprefix("sha256:"),
        )
        for b in contract["bindings"]
        if b["kind"] not in {"EMPLOYEE", "ONTOLOGY"}
    }
    actual = {
        (
            m["kind"],
            m["resource_id"],
            m["revision_id"],
            m["digest"].removeprefix("sha256:"),
        )
        for m in definition["members"]
    }
    if not declared <= actual or any(
        m[0] in {"SKILL", "MCP", "KNOWLEDGE"} and m not in declared for m in actual
    ):
        raise AuthorityError("CAPABILITY_FIXED_MEMBER_DECLARATION_REQUIRED")
    for member in definition["members"]:
        reference = ExactReference(
            resource_id=member["resource_id"],
            revision_id=member["revision_id"],
            digest=member["digest"].removeprefix("sha256:"),
        )
        kind = member["kind"]
        if reference not in permitted.get(kind, ()):
            raise AuthorityError("CAPABILITY_FIXED_MEMBER_OUTSIDE_SCOPE")
        require_read(
            call.authority,
            principal,
            "RUNTIME" if kind == "RUNTIME_PROFILE" else kind,
            reference,
        )
    if content is None:
        content, _ = read_employee_member(
            call.connection, scope, employees[0], "KNOWLEDGE", selected.source
        )
    if source_digest(content) != selected.sourceContentDigest:
        raise AuthorityError("CAPABILITY_SOURCE_SCOPE_CHANGED")
    raw = json.loads(content["documents"][0]["chunks"][0]["content"])
    if (
        selected.case != "document"
        or raw.get("synthetic") is not True
        or raw.get("schemaVersion") != "document-review-source.v1"
    ):
        raise AuthorityError("CAPABILITY_PLANNING_ADAPTER_UNAVAILABLE")
    work = WorkScope(
        namespace=principal.tenant_id,
        securityDomain=principal.security_domain,
        subject=principal.principal_id,
        problem=problem,
        sourceContentDigests=(selected.sourceContentDigest,),
        expiresAt=expires,
    )
    proof = dict(
        policyDigest=owner.policy.digest,
        scopeId=selected.scopeId,
        capability=capability.model_dump(mode="json"),
        source=selected.source.model_dump(mode="json"),
        sourceContentDigest=selected.sourceContentDigest,
        creatorPayloadDigest=expected_payload,
        expiresAt=expires.isoformat(),
        **(
            {"activitySource": contract["activitySource"]}
            if "activitySource" in contract
            else {}
        ),
    )
    return work, proof, account, now, expires
