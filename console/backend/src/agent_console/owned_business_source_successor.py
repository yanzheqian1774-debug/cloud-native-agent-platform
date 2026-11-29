"""Explicit confirmed material change within one existing owned Problem.

The original invocation and its selected source remain immutable origin facts.
Only a real approved Plan may consume the separate source admission below.
"""

from dataclasses import replace
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from .authority_contracts import AuthorityError, ExactGrant
from .execution_domain import ScopeIdentity
from .owned_business_policy import OwnedBusinessPolicy
from .plan_suggestion_domain import (
    ConfirmedPlanRevision,
    ExactReference,
    SourceChangeOrigin,
)
from .resource_use_domain import canonical_digest

SCHEMA = "owned-business-source-successor.v1"
PREFIX = "owned-business-source-successor:"


def require(value, reason):
    if not value:
        raise AuthorityError("OWNED_SOURCE_SUCCESSOR_" + reason)


def reference(plan):
    return ExactReference(
        resource_id=plan.plan_id, revision_id=str(plan.version), digest=plan.digest
    ).model_dump(mode="json")


def material_difference(before, after):
    from .native_document_tools import validate_source

    left, right = validate_source(before), validate_source(after)
    # This version covers only replacement of the submitted material, not a
    # change in standard, scope, or an inferred business instruction.
    require(
        {k: v for k, v in before.items() if k != "documents"}
        == {k: v for k, v in after.items() if k != "documents"}
        and [d for d in left if d["role"] == "POLICY"]
        == [d for d in right if d["role"] == "POLICY"],
        "STANDARD_OR_SCOPE_CHANGE_REQUIRES_SEPARATE_OWNER",
    )
    old = next(d for d in left if d["role"] == "SUBMISSION")
    new = next(d for d in right if d["role"] == "SUBMISSION")
    require(old != new, "MATERIAL_UNCHANGED")
    return {
        "kind": "SUBMISSION_ONLY",
        "before": canonical_digest(old),
        "after": canonical_digest(new),
        "beforeTitle": old["title"][:200],
        "afterTitle": new["title"][:200],
        "policyDigest": canonical_digest([d for d in left if d["role"] == "POLICY"]),
        "confirmedScope": before.get("confirmedScope"),
    }


def preview(owner, context, c, plan, request, before, after):
    from .planning_candidates import read_published
    from .planning_source_lineage import require_unstarted
    from .workbench_prepared_resources import reference as resource

    require(owner is not None, "OWNER_UNAVAILABLE")
    require_unstarted(
        c,
        context.scope.tenant_id,
        context.scope.security_domain,
        context.principal_id,
        plan.semantics.target.problem.resource_id,
    )
    binding = owner.work(c, context, plan.semantics.target.problem, plan=plan)
    require(binding.scope.source == request.old_source, "OLD_SOURCE_CHANGED")
    difference = material_difference(before, after)
    metadata = {
        "source": request.new_source.model_dump(mode="json"),
        "sourceContentDigest": canonical_digest(after),
        "sourceSchema": "document-review-source.v1",
    }
    p = owner.policy
    require(p.enabled and OwnedBusinessPolicy.load(owner.path) == p, "POLICY_CHANGED")
    content, _ = read_published(
        c, ScopeIdentity(p.tenantId, p.securityDomain), "KNOWLEDGE", request.new_source
    )
    selected = p.validate_source(metadata, content)
    require(
        selected.case == "document" and selected.documentRules is not None,
        "DOCUMENT_SCOPE_REQUIRED",
    )
    require(
        binding.scope.documentRules is not None
        and selected.documentRules.scope == binding.scope.documentRules.scope
        and (
            after.get("confirmedScope") is None
            or selected.documentRules.scope == after["confirmedScope"]
        )
        and selected.operations == binding.scope.operations,
        "BUSINESS_SCOPE_CHANGED",
    )
    grants = (
        ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            resource(
                "knowledge",
                request.new_source.resource_id,
                request.new_source.revision_id,
            ),
        ),
    )
    # The normal ontology service uses its own canonical target syntax.
    from .ontology_service import resource as ontology_resource

    grants = (
        grants[0],
        *(
            ExactGrant(
                "BUSINESS_ONTOLOGY",
                action,
                ontology_resource(
                    selected.documentRules.ontology.resource_id,
                    selected.documentRules.ontology.revision_id,
                ),
            )
            for action in ("READ", "USE")
        ),
    )
    owner.work_reader._reads(c, context, grants, datetime.now(UTC))
    from .ontology_execution import published_content

    published_content(
        c, ScopeIdentity(p.tenantId, p.securityDomain), selected.documentRules
    )
    return {
        "schemaVersion": SCHEMA,
        "previousAdmission": {
            "admissionId": binding.admission_id,
            "recordDigest": binding.record_digest,
        },
        "policyDigest": p.digest,
        "inputSource": metadata,
        "scope": selected.model_dump(mode="json"),
        "difference": difference,
    }


def append(owner, context, c, proposal, confirmed, change):
    from .owned_business_admission_successor import read_exact as ancestor

    plan = ConfirmedPlanRevision.model_validate(confirmed["plan"])
    # Called only by the real PlanningApplication under its transaction, after
    # normal APPROVE. The stored source-change record is read by that owner.
    require(
        change is not None
        and isinstance(proposal.origin, SourceChangeOrigin)
        and proposal.origin.kind == "HUMAN_SOURCE_CHANGE",
        "OWNER_CHANGE_RECORD_REQUIRED",
    )
    basis = change["evidence"]["documentSourceSuccessor"]
    require(
        change["actor"] == context.principal_id == proposal.origin.prepared_by
        and owner.policy.digest == basis["policyDigest"]
        and owner.policy.enabled
        and OwnedBusinessPolicy.load(owner.path) == owner.policy,
        "OWNER_CHANGED",
    )
    prior = ancestor(
        c,
        basis["previousAdmission"]["admissionId"],
        context.scope.tenant_id,
        context.scope.security_domain,
        context.principal_id,
        expected_digest=basis["previousAdmission"]["recordDigest"],
    )
    record = dict(prior["record"])
    record.update(
        schemaVersion="owned-business-source-admission.v1",
        inputSource=basis["inputSource"],
        scope=basis["scope"],
        policyDigest=basis["policyDigest"],
    )
    previous = change["previousPlan"]
    previous_ref = {
        "resource_id": previous["planId"],
        "revision_id": str(previous["version"]),
        "digest": previous["digest"],
    }
    identity = {
        "subject": context.principal_id,
        "namespace": context.scope.tenant_id,
        "securityDomain": context.scope.security_domain,
        "sourceChange": change["requestId"],
        "plan": reference(plan),
        "previousAdmission": basis["previousAdmission"],
    }
    fact = {
        "schemaVersion": SCHEMA,
        "identityBasis": identity,
        "identity": PREFIX + canonical_digest(identity),
        "admission": record,
        "recordDigest": canonical_digest(record),
        "previous": basis["previousAdmission"],
        "previousPlan": previous_ref,
        "plan": reference(plan),
        "proposal": {"revision": proposal.revision, "digest": proposal.digest},
        "approval": confirmed["approval"],
        "sourceChange": change["requestId"],
        "sourceChangeDigest": canonical_digest(change),
    }
    prior_fact = c.execute(
        "SELECT payload_digest,record FROM "
        "execution_authority.resource_policy_plan_commands "
        "WHERE namespace=%s AND security_domain=%s "
        "AND subject_id=%s AND request_key=%s",
        (
            context.scope.tenant_id,
            context.scope.security_domain,
            context.principal_id,
            fact["identity"],
        ),
    ).fetchone()
    require(
        prior_fact is None
        or prior_fact == {"payload_digest": canonical_digest(fact), "record": fact},
        "KEY_CONFLICT",
    )
    if prior_fact is None:
        c.execute(
            "INSERT INTO execution_authority.resource_policy_plan_commands "
            "(namespace,security_domain,subject_id,request_key,payload_digest,record) "
            "VALUES(%s,%s,%s,%s,%s,%s)",
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                context.principal_id,
                fact["identity"],
                canonical_digest(fact),
                Jsonb(fact),
            ),
        )
    read_exact(
        c,
        fact["identity"],
        context.scope.tenant_id,
        context.scope.security_domain,
        context.principal_id,
        expected_digest=fact["recordDigest"],
    )
    return fact


def read_exact(c, identity, tenant, domain, subject, *, expected_digest=None, seen=()):
    from .owned_business_admission_successor import read_exact as ancestor

    require(identity not in seen and len(seen) < 8, "CHAIN_INVALID")
    row = c.execute(
        "SELECT payload_digest,record FROM "
        "execution_authority.resource_policy_plan_commands "
        "WHERE namespace=%s AND security_domain=%s "
        "AND subject_id=%s AND request_key=%s",
        (tenant, domain, subject, identity),
    ).fetchone()
    require(row is not None, "FACT_REQUIRED")
    fact = row["record"]
    require(
        fact.get("schemaVersion") == SCHEMA
        and fact.get("identity")
        == identity
        == PREFIX + canonical_digest(fact["identityBasis"])
        and row["payload_digest"] == canonical_digest(fact),
        "FACT_CORRUPT",
    )
    old = ancestor(
        c,
        fact["previous"]["admissionId"],
        tenant,
        domain,
        subject,
        expected_digest=fact["previous"]["recordDigest"],
        seen=(*seen, identity),
    )
    record = fact["admission"]
    allowed = {"schemaVersion", "inputSource", "scope", "policyDigest"}
    require(
        set(record) == set(old["record"])
        and all(record[k] == v for k, v in old["record"].items() if k not in allowed)
        and (record["tenantId"], record["securityDomain"], record["subject"])
        == (tenant, domain, subject)
        and record["schemaVersion"] == "owned-business-source-admission.v1"
        and canonical_digest(record) == fact["recordDigest"]
        and (expected_digest is None or expected_digest == fact["recordDigest"]),
        "ORIGIN_CHANGED",
    )
    source = c.execute(
        "SELECT record FROM workflow_planning.source_changes WHERE namespace=%s AND "
        "security_domain=%s AND request_id=%s",
        (tenant, domain, fact["sourceChange"]),
    ).fetchone()
    require(
        source is not None
        and canonical_digest(source["record"]) == fact["sourceChangeDigest"],
        "CHANGE_CORRUPT",
    )
    change = source["record"]
    proof = change["evidence"].get("documentSourceSuccessor", {})
    require(
        change["actor"] == subject
        and change.get("confirmationRequired") is True
        and fact["identityBasis"]
        == {
            "subject": subject,
            "namespace": tenant,
            "securityDomain": domain,
            "sourceChange": change["requestId"],
            "plan": fact["plan"],
            "previousAdmission": fact["previous"],
        }
        and fact["previousPlan"]
        == {
            "resource_id": change["previousPlan"]["planId"],
            "revision_id": str(change["previousPlan"]["version"]),
            "digest": change["previousPlan"]["digest"],
        }
        and fact["proposal"]
        == {"revision": change["proposal"]["revision"], "digest": change["digest"]}
        and proof.get("previousAdmission") == fact["previous"]
        and change["request"]["old_source"] == old["record"]["inputSource"]["source"]
        and change["request"]["new_source"] == record["inputSource"]["source"]
        and proof.get("inputSource") == record["inputSource"]
        and proof.get("scope") == record["scope"]
        and proof.get("policyDigest") == record["policyDigest"],
        "CHANGE_MISMATCH",
    )
    from .execution_domain import ScopeIdentity
    from .plan_suggestion_postgres import PostgresPlanningRepository

    approved = PostgresPlanningRepository(None).read_plan(
        c,
        ScopeIdentity(tenant, domain),
        fact["plan"]["resource_id"],
        int(fact["plan"]["revision_id"]),
    )
    plan = ConfirmedPlanRevision.model_validate(approved["plan"])
    require(
        reference(plan) == fact["plan"]
        and approved["approval"] == fact["approval"]
        and approved["approval"]["actor_id"] == subject
        and approved["approval"]["decision"] == "APPROVE"
        and approved["approval"]["reason_category"] == "BUSINESS_APPROVAL"
        and plan.semantics.model_dump(mode="json") == change["proposal"]["semantics"]
        and plan.predecessor_digest == fact["previousPlan"]["digest"]
        and isinstance(plan_origin(c, tenant, domain, plan), SourceChangeOrigin)
        and plan_origin(c, tenant, domain, plan).request_id == change["requestId"],
        "PLAN_CHANGED",
    )
    return {
        "admission_id": identity,
        "record": record,
        "record_digest": fact["recordDigest"],
        "source_successor": fact,
    }


def plan_origin(c, tenant, domain, plan):
    from .plan_suggestion_domain import ProposalRevision

    row = c.execute(
        "SELECT record FROM workflow_planning.proposals WHERE namespace=%s AND "
        "security_domain=%s AND proposal_id=%s AND revision=%s",
        (tenant, domain, plan.source_proposal_id, plan.source_proposal_revision),
    ).fetchone()
    require(row is not None, "PROPOSAL_REQUIRED")
    proposal = ProposalRevision.model_validate(row["record"])
    require(proposal.digest == plan.source_proposal_digest, "PROPOSAL_CHANGED")
    return proposal.origin


def project(reader, c, context, binding, requested, *, _seen=()):
    if requested is None:
        return binding
    table = c.execute(
        "SELECT to_regclass("
        "'execution_authority.resource_policy_plan_commands') AS name"
    ).fetchone()
    if not table["name"]:
        return binding
    from .plan_suggestion_postgres import PostgresPlanningRepository

    ref = (
        requested
        if isinstance(requested, ExactReference)
        else ExactReference.model_validate(reference(requested))
    )
    require(ref.digest not in _seen and len(_seen) < 8, "PLAN_LINEAGE_INVALID")
    value = PostgresPlanningRepository(None).read_plan(
        c,
        ScopeIdentity(binding.tenant_id, binding.security_domain),
        ref.resource_id,
        int(ref.revision_id),
    )
    plan = ConfirmedPlanRevision.model_validate(value["plan"])
    require(reference(plan) == ref.model_dump(mode="json"), "PLAN_CHANGED")
    origin = plan_origin(c, binding.tenant_id, binding.security_domain, plan)
    if not isinstance(origin, SourceChangeOrigin):
        return execution_projection(
            reader, c, context, binding, plan, value, origin, _seen=(*_seen, ref.digest)
        )
    rows = c.execute(
        "SELECT request_key FROM execution_authority.resource_policy_plan_commands "
        "WHERE namespace=%s AND security_domain=%s AND subject_id=%s AND "
        "record->>'schemaVersion'=%s AND record->>'sourceChange'=%s",
        (
            binding.tenant_id,
            binding.security_domain,
            binding.subject_id,
            SCHEMA,
            origin.request_id,
        ),
    ).fetchall()
    if not rows:
        return binding
    require(len(rows) == 1, "AMBIGUOUS_FACT")
    row = read_exact(
        c,
        rows[0]["request_key"],
        binding.tenant_id,
        binding.security_domain,
        binding.subject_id,
    )
    fact, record = row["source_successor"], row["record"]
    binding = project(
        reader,
        c,
        context,
        binding,
        ExactReference.model_validate(fact["previousPlan"]),
        _seen=(*_seen, ref.digest),
    )
    require(
        fact["previous"]["admissionId"] == binding.admission_id
        and fact["previous"]["recordDigest"] == binding.record_digest
        and record["policyDigest"] == reader.policy.digest,
        "PREDECESSOR_CHANGED",
    )
    selected = reader.policy.selected(record["inputSource"])
    require(
        record["scope"] == selected.model_dump(mode="json")
        and plan.semantics.target.problem == binding.problem
        and origin.root == binding.problem
        and origin.source_snapshot == selected.source,
        "SOURCE_CHANGED",
    )
    from .planning_source_reference import approved_source

    require(approved_source(plan.semantics) == selected.source, "SOURCE_CHANGED")
    from .planning_candidates import read_published

    content, _ = read_published(
        c,
        ScopeIdentity(binding.tenant_id, binding.security_domain),
        "KNOWLEDGE",
        selected.source,
        _published_binding=True,
    )
    reader.policy.validate_source(record["inputSource"], content)
    from .ontology_service import resource as ontology_resource
    from .workbench_prepared_resources import reference as resource

    reader._reads(
        c,
        context,
        (
            ExactGrant(
                "KNOWLEDGE",
                "READ_RESOURCE",
                resource(
                    "knowledge",
                    selected.source.resource_id,
                    selected.source.revision_id,
                ),
            ),
            *(
                ExactGrant(
                    "BUSINESS_ONTOLOGY",
                    action,
                    ontology_resource(
                        selected.documentRules.ontology.resource_id,
                        selected.documentRules.ontology.revision_id,
                    ),
                )
                for action in ("READ", "USE")
            ),
        ),
        datetime.now(UTC),
        history=binding.history_only,
    )
    return replace(
        binding,
        admission_id=row["admission_id"],
        record_digest=row["record_digest"],
        scope=selected,
        ontology_correction=None,
        assembly_adoption=None,
        source_adoption={
            "identity": row["admission_id"],
            "recordDigest": row["record_digest"],
            "sourcePlan": fact["plan"],
            "sourceChange": fact["sourceChange"],
        },
    )


def prepared_binding(owner, c, context, command, preparation):
    """Read only the original source Plan named by the actual preparation receipt."""
    from .ontology_execution import BusinessSemanticsBinding, DocumentSemanticsBinding

    semantics = getattr(preparation, "business_semantics", None)
    if not isinstance(semantics, DocumentSemanticsBinding):
        # Original v1 and sales-v2 preparations have no document source change.
        # Unknown non-null semantics must not become a permissive legacy path.
        require(
            semantics is None or isinstance(semantics, BusinessSemanticsBinding),
            "DOCUMENT_BINDING_REQUIRED",
        )
        return None
    table = c.execute(
        "SELECT to_regclass('execution_authority.prepared_resource_commands') AS name"
    ).fetchone()
    if not table["name"]:
        return None
    rows = c.execute(
        "SELECT result FROM execution_authority.prepared_resource_commands WHERE "
        "namespace=%s AND security_domain=%s AND actor_id=%s AND "
        "result->>'preparationDigest'=%s "
        "AND result->'ownedBusiness' ? 'sourceAdoption'",
        (
            preparation.namespace,
            preparation.security_domain,
            context.principal_id,
            preparation.digest,
        ),
    ).fetchall()
    if not rows:
        return None
    require(len(rows) == 1, "PREPARATION_AMBIGUOUS")
    receipt = rows[0]["result"]
    require(
        receipt["subject"] == context.principal_id == command.principal_id,
        "SUBJECT_CHANGED",
    )
    executed = ConfirmedPlanRevision.model_validate(receipt["executionPlan"]["plan"])
    require(
        (executed.plan_id, executed.version, executed.digest)
        == (preparation.plan_id, preparation.plan_version, preparation.plan_digest),
        "PREPARATION_CHANGED",
    )
    source = ExactReference(
        resource_id=receipt["sourcePlanId"],
        revision_id=str(receipt["sourcePlanVersion"]),
        digest=receipt["sourcePlanDigest"],
    )
    binding = owner.work(c, context, preparation.semantics.target.problem, plan=source)
    require(
        binding.source_adoption == receipt["ownedBusiness"]["sourceAdoption"]
        and binding.scope.source == preparation.source_snapshot
        and binding.scope.documentRules
        == getattr(preparation, "business_semantics", None),
        "PREPARATION_BINDING_CHANGED",
    )
    return binding


def execution_projection(reader, c, context, binding, plan, approved, origin, *, _seen):
    from .plan_suggestion_domain import PolicyResourcePreparationOrigin

    if not isinstance(origin, PolicyResourcePreparationOrigin):
        return binding
    prior = project(reader, c, context, binding, origin.predecessor_plan, _seen=_seen)
    if prior.source_adoption is None:
        return binding
    rows = c.execute(
        "SELECT result FROM execution_authority.prepared_resource_commands WHERE "
        "namespace=%s AND security_domain=%s AND actor_id=%s AND "
        "result->'executionPlan'->'plan'->>'plan_id'=%s AND "
        "result->'executionPlan'->'plan'->>'version'=%s",
        (
            binding.tenant_id,
            binding.security_domain,
            context.principal_id,
            plan.plan_id,
            str(plan.version),
        ),
    ).fetchall()
    require(len(rows) == 1, "EXECUTION_RECEIPT_REQUIRED")
    receipt = rows[0]["result"]
    source = origin.predecessor_plan
    require(
        receipt["schemaVersion"] == "readonly-continuation.v1"
        and receipt["developmentJourney"] is False
        and receipt["executionStarted"] is True
        and receipt["subject"] == context.principal_id == binding.subject_id
        and receipt["executionPlan"] == approved
        and receipt["ownedBusiness"].get("sourceAdoption") == prior.source_adoption
        and (
            receipt["sourcePlanId"],
            str(receipt["sourcePlanVersion"]),
            receipt["sourcePlanDigest"],
        )
        == (source.resource_id, source.revision_id, source.digest)
        and plan.plan_id == source.resource_id
        and plan.version == int(source.revision_id) + 1
        and plan.predecessor_digest == source.digest
        and approved["approval"]["decision"] == "APPROVE"
        and approved["approval"]["reason_category"]
        == "POLICY_READONLY_EXECUTION_APPROVAL"
        and approved["approval"]["actor_id"] == receipt["policyIssuer"]
        and origin.root == prior.problem
        and origin.source_snapshot == prior.scope.source,
        "EXECUTION_RECEIPT_CHANGED",
    )
    require(
        binding.history_only
        or datetime.now(UTC)
        < min(
            prior.expires_at, datetime.fromisoformat(receipt["authorizationExpiresAt"])
        ),
        "EXECUTION_EXPIRED",
    )
    return prior


def _base_rebind_request(request):
    return request.model_copy(
        update={
            "criteria_rebind": None,
            "confirmed_difference_digest": None,
            "change_origin": None,
        }
    )


def preview_rebind(app, principal, c, identity, request):
    """No effective writes: derive only exact same-meaning owner commands."""
    from dataclasses import replace as revise

    from .business_problem_application import BusinessProblemApplication
    from .business_problem_domain import SuccessCriteriaSetRevision
    from .business_problem_schemas import CreateCriterionRevision
    from .conversation_goal_selection import goal_for_invocation
    from .draft_assistance import DraftScope
    from .draft_assistance_postgres import PostgresDraftAssistanceRepository
    from .owned_business_admission_successor import read_exact as admission
    from .planning_source_change import preview

    plan, observed = preview(app, principal, c, identity, _base_rebind_request(request))
    basis = observed.get("documentSourceSuccessor")
    require(
        basis is not None and request.change_origin is not None,
        "DOCUMENT_ORIGIN_REQUIRED",
    )
    original = admission(
        c,
        basis["previousAdmission"]["admissionId"],
        principal.tenant_id,
        principal.security_domain,
        principal.principal_id,
        expected_digest=basis["previousAdmission"]["recordDigest"],
    )["record"]
    value = PostgresDraftAssistanceRepository._latest(
        c, DraftScope.from_context(app.source_change_context), original["invocationId"]
    )
    require(value is not None, "ORIGIN_REQUIRED")
    goal = goal_for_invocation(c, app.source_change_context, value)
    change = request.change_origin
    require(
        change.conversation_id == original["conversationId"] and change.goal_id == goal,
        "CHAT_OR_GOAL_CHANGED",
    )
    message = c.execute(
        "SELECT m.content,m.author_id FROM private_conversation.messages m WHERE "
        "m.tenant_id=%s AND m.security_domain=%s AND m.conversation_id=%s AND "
        "m.message_id=%s AND NOT EXISTS(SELECT 1 FROM "
        "private_conversation.message_facts f "
        "WHERE f.tenant_id=m.tenant_id AND f.security_domain=m.security_domain AND "
        "f.conversation_id=m.conversation_id AND f.message_id=m.message_id)",
        (
            principal.tenant_id,
            principal.security_domain,
            change.conversation_id,
            change.message_id,
        ),
    ).fetchone()
    require(
        message is not None
        and message["author_id"] == principal.principal_id
        and message["content"] == request.reason.strip(),
        "MESSAGE_CHANGED",
    )
    table = c.execute("SELECT to_regclass('conversation_goals.messages') t").fetchone()
    linked = (
        c.execute(
            "SELECT goal_id FROM conversation_goals.messages WHERE tenant_id=%s AND "
            "security_domain=%s AND conversation_id=%s AND message_id=%s",
            (
                principal.tenant_id,
                principal.security_domain,
                change.conversation_id,
                change.message_id,
            ),
        ).fetchone()
        if table["t"]
        else None
    )
    require((linked["goal_id"] if linked else None) == goal, "MESSAGE_GOAL_CHANGED")
    old_target = plan.semantics.target
    app.validate_target(principal, old_target, c)
    prefix = "source-rebind:" + canonical_digest(
        [
            principal.tenant_id,
            principal.security_domain,
            principal.principal_id,
            identity,
            request.idempotency_key,
        ]
    )
    commands, revisions, mapping = [], [], {}
    for index, old_id in enumerate(old_target.criterion_revision_ids):
        old = app.problems.get_criterion_revision(
            app.scope(principal), old_id, authorized=True, connection=c
        )
        applicability = dict(old.applicability)
        for field, before, after in (
            (
                "sourceReference",
                request.old_source.model_dump(mode="json"),
                request.new_source.model_dump(mode="json"),
            ),
            (
                "sourceContentDigest",
                observed["before"]["contentDigest"],
                observed["after"]["contentDigest"],
            ),
        ):
            if field in applicability:
                require(
                    applicability[field] in (before, after), "CRITERION_SOURCE_CHANGED"
                )
                applicability[field] = after
        if applicability == old.applicability:
            revisions.append(old.revision_id)
            mapping[old.revision_id] = old.revision_id
            continue
        key = prefix + ":criterion:" + str(index)
        command = CreateCriterionRevision(
            successCriterionId=old.success_criterion_id,
            predecessorRevisionId=old.revision_id,
            expectedVersion=old.revision,
            criterionType=old.criterion_type.value,
            measurement=old.measurement,
            requiredEvidenceKinds=list(old.required_evidence_kinds),
            evaluatorType=old.evaluator_type,
            evaluatorVersion=old.evaluator_version,
            applicability=applicability,
            idempotencyKey=key,
        )
        predicted = revise(
            old,
            revision_id=BusinessProblemApplication.identity(
                principal, "CRITERION_REVISION", key
            ),
            revision=old.revision + 1,
            predecessor_revision_id=old.revision_id,
            applicability=applicability,
            created_by=principal.principal_id,
            digest="",
        )
        commands.append(
            {
                "command": command.model_dump(mode="json"),
                "revisionId": predicted.revision_id,
                "digest": predicted.digest,
                "identity": old.success_criterion_id,
            }
        )
        revisions.append(predicted.revision_id)
        mapping[old.revision_id] = predicted.revision_id
    old_set = app.problems.get_criteria_set_revision(
        app.scope(principal),
        old_target.criteria.revision_id,
        authorized=True,
        connection=c,
        business_problem_id=old_target.problem.resource_id,
    )
    target = old_target.model_dump(mode="json")
    set_command = None
    if commands:
        key = prefix + ":criteria-set"
        predicted_set = SuccessCriteriaSetRevision(
            app.scope(principal),
            BusinessProblemApplication.identity(
                principal, "CRITERIA_SET", key, old_target.problem.resource_id
            ),
            old_target.problem.resource_id,
            old_target.problem.revision_id,
            old_set.revision + 1,
            old_set.set_revision_id,
            tuple(revisions),
            principal.principal_id,
            datetime.now(UTC),
        )
        target.update(
            criteria={
                "resource_id": old_target.problem.resource_id,
                "revision_id": predicted_set.set_revision_id,
                "digest": predicted_set.digest,
            },
            criterion_revision_ids=revisions,
            expected_problem_version=old_target.expected_problem_version + 1,
        )
        set_command = dict(
            problemRevisionId=old_target.problem.revision_id,
            predecessorSetRevisionId=old_set.set_revision_id,
            orderedCriterionRevisionIds=revisions,
            expectedVersion=old_target.expected_problem_version,
            idempotencyKey=key,
        )
    descriptor = {
        "schemaVersion": "same-meaning-source-criteria.v1",
        "oldPlan": reference(plan),
        "oldTarget": old_target.model_dump(mode="json"),
        "newTarget": target,
        "criterionCommands": commands,
        "criteriaSetCommand": set_command,
        "mapping": mapping,
        "sourceBasis": basis,
        "changeOrigin": change.model_dump(mode="json"),
        "reason": request.reason.strip(),
    }
    if commands:
        _configured_rebind_policy(
            app,
            {
                **descriptor,
                "oldPlanSource": request.old_source.model_dump(mode="json"),
                "oldSourceDigest": observed["before"]["contentDigest"],
            },
        )
    observed = {
        **observed,
        "state": "READY_FOR_SEPARATE_CONFIRMATION",
        "criterionImpacts": [],
        "criteriaRebind": descriptor,
        "confirmationDigest": canonical_digest(descriptor),
        "effectiveCriteriaChanged": False,
    }
    return plan, observed


def _issue_rebind(app, c, descriptor, members, key):
    """Actual independent service issuer; no dynamic meta or browser basis."""
    from datetime import timedelta

    from .grant_administration_application import (
        GrantDecisionCommand,
        GrantRequestCommand,
    )
    from .resource_automation import bound_grants

    automation, policy, context, permit, old = _configured_rebind_policy(
        app, descriptor
    )
    grants = bound_grants(automation.grants, c)
    original = grants.authorization

    class Current:
        def has_current_grant(self, ctx, member, **kwargs):
            return original.has_current_grants(
                ctx, (member,), connection=c, configure_transaction=False, **kwargs
            )[0]

    grants.authorization = Current()
    issuer = policy.authenticate(grants, context)
    request = grants.submit_request(
        context,
        GrantRequestCommand(
            "WORKBENCH_SUCCESS_CRITERIA", tuple(members), key + ":request"
        ),
    )
    decision = grants.decide_request(
        issuer,
        GrantDecisionCommand(
            request.request_id,
            True,
            "SAME_MEANING_SOURCE_REBIND",
            "POLICY",
            "source-reference-rebind:"
            + policy.digest
            + ":"
            + canonical_digest(descriptor),
            None,
            min(
                permit.expiresAt,
                old.expiresAt,
                request.created_at + timedelta(seconds=policy.grantTTLSeconds),
            ),
            key + ":decision",
        ),
    )
    require(
        decision.approved
        and decision.issuer_principal_id == policy.issuer
        and decision.basis_type == "POLICY",
        "DECISION_INVALID",
    )
    return {
        "requestId": request.request_id,
        "decisionId": decision.decision_id,
        "issuer": decision.issuer_principal_id,
        "basisType": decision.basis_type,
        "basisDigest": decision.basis_reference_digest,
        "grants": list(decision.grants),
        "policyDigest": policy.digest,
    }


def applied_response(app, principal, c, record):
    if not record.get("sourceCriteriaRebind"):
        return record
    rows = c.execute(
        "SELECT version FROM workflow_planning.plans WHERE namespace=%s "
        "AND security_domain=%s AND proposal_id=%s AND proposal_revision=%s",
        (
            principal.tenant_id,
            principal.security_domain,
            record["proposal"]["proposal_id"],
            record["proposal"]["revision"],
        ),
    ).fetchall()
    require(len(rows) == 1, "APPLIED_PLAN_REQUIRED")
    confirmed = app.repository.read_plan(
        c, app.scope(principal), record["proposal"]["proposal_id"], rows[0]["version"]
    )
    binding = app.source_change_owner.work(
        c,
        app.source_change_context,
        ConfirmedPlanRevision.model_validate(
            confirmed["plan"]
        ).semantics.target.problem,
        plan=ConfirmedPlanRevision.model_validate(confirmed["plan"]),
    )
    require(binding.source_adoption is not None, "APPLIED_SOURCE_REQUIRED")
    return {
        **record,
        "appliedConfirmation": confirmed,
        "sourceAdoption": binding.source_adoption,
        "executionStarted": False,
    }


def apply_rebind(app, principal, identity, request):
    from .business_plan_postgres import PostgresProblemPlanUnitOfWork
    from .business_problem_application import BusinessProblemApplication
    from .business_problem_authorization import (
        criteria_resource,
        criterion_resource,
        criterion_revision_resource,
    )
    from .business_problem_schemas import (
        CreateCriteriaSetRevision,
        CreateCriterionRevision,
    )
    from .plan_suggestion_domain import ProblemTarget, ProposalRevision
    from .planning_source_change import prepare, read

    require(
        request.confirmed_difference_digest is not None,
        "EXPLICIT_CONFIRMATION_REQUIRED",
    )
    from .authority_contracts import AuthenticationSource

    require(
        app.source_change_context is not None
        and app.source_change_context.authentication_source
        == AuthenticationSource.BROWSER_SESSION,
        "BROWSER_CONFIRMATION_REQUIRED",
    )
    app.require(principal, "READ", identity)
    app.require(principal, "PREPARE", identity)
    app.require(principal, "APPROVE", identity)
    incoming = request.model_dump(mode="json")
    request_digest = canonical_digest(incoming)
    with app.repository.transaction(
        app.scope(principal), identity, authorized=True
    ) as cursor:
        c = cursor.connection
        previous = c.execute(
            "SELECT record FROM workflow_planning.source_changes WHERE "
            "namespace=%s AND security_domain=%s AND actor_id=%s AND request_key=%s",
            (
                principal.tenant_id,
                principal.security_domain,
                principal.principal_id,
                request.idempotency_key,
            ),
        ).fetchone()
        if previous:
            require(
                (previous["record"].get("sourceCriteriaRebind") or {}).get(
                    "requestDigest"
                )
                == request_digest,
                "KEY_CONFLICT",
            )
            return applied_response(
                app,
                principal,
                c,
                read(app, principal, c, identity, previous["record"]["requestId"]),
            )
        plan, observed = preview_rebind(app, principal, c, identity, request)
        require(
            observed["confirmationDigest"] == request.confirmed_difference_digest,
            "DIFFERENCE_CHANGED",
        )
        descriptor = observed["criteriaRebind"]
        authorization = {
            **descriptor,
            "oldPlanSource": request.old_source.model_dump(mode="json"),
            "oldSourceDigest": observed["before"]["contentDigest"],
        }
        receipts = []
        prefix = "source-rebind:" + request_digest
        members = []
        for item in descriptor["criterionCommands"]:
            members.extend(
                ExactGrant(
                    "SUCCESS_CRITERION", action, criterion_resource(item["identity"])
                )
                for action in ("READ", "REVISE")
            )
            members.append(
                ExactGrant(
                    "SUCCESS_CRITERION",
                    "READ",
                    criterion_revision_resource(
                        item["command"]["predecessorRevisionId"]
                    ),
                )
            )
        if descriptor["criteriaSetCommand"]:
            members.extend(
                ExactGrant(
                    "SUCCESS_CRITERIA_SET",
                    action,
                    criteria_resource(plan.semantics.target.problem.resource_id),
                )
                for action in ("READ", "REVISE")
            )
        if members:
            receipts.append(
                _issue_rebind(
                    app,
                    c,
                    authorization,
                    sorted(
                        set(members),
                        key=lambda g: (g.owner, g.action, g.exact_resource),
                    ),
                    prefix,
                )
            )
        business = BusinessProblemApplication(
            PostgresProblemPlanUnitOfWork(app.problems, None),
            app.authority,
            None,
            None,
            None,
        )
        for item in descriptor["criterionCommands"]:
            actual = business.criterion(
                principal,
                CreateCriterionRevision.model_validate(item["command"]),
                connection=c,
            )["revision"]
            require(
                (actual["revision_id"], actual["digest"])
                == (item["revisionId"], item["digest"]),
                "CRITERION_RESULT_CHANGED",
            )
        if descriptor["criteriaSetCommand"]:
            members = [
                ExactGrant(
                    "SUCCESS_CRITERION", "READ", criterion_revision_resource(key)
                )
                for key in descriptor["criteriaSetCommand"][
                    "orderedCriterionRevisionIds"
                ]
            ]
            receipts.append(
                _issue_rebind(app, c, authorization, members, prefix + ":new-read")
            )
            actual = business.criteria_set(
                principal,
                plan.semantics.target.problem.resource_id,
                CreateCriteriaSetRevision.model_validate(
                    descriptor["criteriaSetCommand"]
                ),
                connection=c,
            )["revision"]
            require(
                (actual["set_revision_id"], actual["digest"])
                == (
                    descriptor["newTarget"]["criteria"]["revision_id"],
                    descriptor["newTarget"]["criteria"]["digest"],
                ),
                "CRITERIA_SET_RESULT_CHANGED",
            )
        spec = (
            _base_rebind_request(request).model_copy(
                update={
                    "new_target": ProblemTarget.model_validate(descriptor["newTarget"]),
                    "criterion_revision_map": descriptor["mapping"],
                }
            )
            if descriptor["criterionCommands"]
            else _base_rebind_request(request)
        )
        proof = {
            "schemaVersion": "confirmed-source-criteria-rebind.v1",
            "requestDigest": request_digest,
            "differenceDigest": request.confirmed_difference_digest,
            "origin": request.change_origin.model_dump(mode="json"),
            "descriptor": descriptor,
            "grantReceipts": receipts,
        }
        changed = prepare(app, principal, identity, spec, _rebind=proof)
        proposal = ProposalRevision.model_validate(changed["proposal"])
        app.confirm(
            principal,
            identity,
            proposal.revision,
            proposal.digest,
            expected_plan_version=plan.version,
            key=prefix + ":confirm",
        )
        return applied_response(app, principal, c, changed)


def _configured_rebind_policy(app, descriptor):
    from .resource_automation_policy import SourceRebindAutomationPolicy

    automation = app.source_change_automation
    require(
        automation is not None
        and isinstance(automation.policy, SourceRebindAutomationPolicy),
        "AUTO_POLICY_NOT_CONFIGURED",
    )
    policy, context = automation.policy, app.source_change_context
    permit = policy.sourceRebind
    basis = descriptor["sourceBasis"]
    old = app.source_change_owner.policy
    require(
        (permit.namespace, permit.securityDomain)
        == (context.scope.tenant_id, context.scope.security_domain)
        and context.principal_id in permit.subjects
        and old.digest in permit.ownedPolicyDigests
        and basis["scope"]["authorizationBasisDigest"]
        in permit.authorizationBasisDigests
        and old.selected(
            {
                "source": descriptor["oldPlanSource"],
                "sourceContentDigest": descriptor["oldSourceDigest"],
                "sourceSchema": "document-review-source.v1",
            }
        ).authorizationBasisDigest
        in permit.authorizationBasisDigests
        and datetime.now(UTC) < min(permit.expiresAt, old.expiresAt),
        "AUTO_POLICY_SCOPE_DENIED",
    )
    require(policy.enabled, "AUTO_POLICY_DISABLED")
    return automation, policy, context, permit, old
