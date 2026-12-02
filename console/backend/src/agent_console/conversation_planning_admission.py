"""Planning continuation of an exact ordinary-account conversation admission.

Uses existing context decisions and preparations, never an administrator allowance.
This is call admission only: CRUD, plan and model grants remain independently required.
"""

from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from .authority_contracts import AuthorityError
from .context_call_admission import active, lock, request_row
from .conversation_experience_admission import LEDGER
from .conversation_planning_source import require_same_source
from .task_delegation import digest


class ConversationPlanningAdmission:
    def __init__(self, understanding, configuration):
        self.understanding = understanding
        self.experience = understanding.experience
        self.configuration = dict(configuration)
        if self.experience is None or (
            configuration["ledger_id"],
            configuration["calls"],
            configuration["cost_microusd"],
        ) != (
            LEDGER,
            self.experience.document.configuration.calls,
            self.experience.document.configuration.cost_microusd,
        ):
            raise AuthorityError("CONTEXT_ADMISSION_CONFIGURATION_MISMATCH")

    def require_source(self, service, c, context, problem):
        account, now, expires = self.experience._require(self.understanding, c, context)
        if service.configuration != self.configuration:
            raise AuthorityError("CONTEXT_ADMISSION_CONFIGURATION_MISMATCH")
        source = c.execute(
            "SELECT r.*,o.invocation_id AS source_invocation FROM "
            "authorization_admin.context_call_objects o JOIN "
            "authorization_admin.context_call_requests r USING(context_id) "
            "WHERE o.tenant_id=%s AND o.security_domain=%s "
            "AND o.owner='BUSINESS_PROBLEM' AND o.resource_id=%s",
            (context.scope.tenant_id, context.scope.security_domain, problem),
        ).fetchone()
        owned = getattr(self.understanding, "owned_business", None)
        if (
            source
            and owned is not None
            and owned.supports(c, context, source["source_invocation"])
        ):
            return owned.bound_source(c, context, problem)
        resolver = getattr(self.understanding, "understanding_adoption", None)
        if (
            source
            and source["record"].get("owned_understanding_policy_digest")
            and resolver
        ):
            from .draft_assistance import DraftAssistanceError

            try:
                result = resolver.business_source(
                    c, context, source["source_invocation"]
                )
            except DraftAssistanceError as exc:
                raise AuthorityError(exc.reason_code) from exc
            adopted_source = result[0]
            if adopted_source["context_id"] != source["context_id"]:
                raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
            adopted_source["understanding_input_source"] = bound_source_input(
                c, adopted_source, problem
            )
            return result
        if not source or (
            source["subject_id"] != context.principal_id
            or source["record"].get("owned_understanding_policy_digest")
            or source["record"].get("experience_policy_digest")
            != self.experience.policy_digest
            or source["record"].get("conversation_id")
            not in self.experience.document.conversations
        ):
            raise AuthorityError("CONTEXT_ADMISSION_CONVERSATION_BINDING_REQUIRED")
        decision = active(c, source, self.understanding.configuration)
        source["understanding_input_source"] = bound_source_input(c, source, problem)
        return source, account, now, min(expires, decision["expires_at"])

    def prepare(self, service, c, context, request, record):
        if not self.experience.matches(context):
            return None
        if (
            record["target"]["problem"]["problem"]["resource_id"]
            != request.target.problem.resource_id
        ):
            raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
        bound = c.execute(
            "SELECT 1 FROM authorization_admin.context_call_objects WHERE "
            "tenant_id=%s AND security_domain=%s AND owner='BUSINESS_PROBLEM' "
            "AND resource_id=%s",
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                request.target.problem.resource_id,
            ),
        ).fetchone()
        if (
            bound is None
            and getattr(service, "capability_source_reader", None) is not None
        ):
            prepared = self._prepare_capability(service, c, context, request, record)
            if prepared is not None:
                return prepared
        source, account, now, expires = self.require_source(
            service, c, context, request.target.problem.resource_id
        )
        saved_request = (
            record["request"]
            if "request" in record
            else request.model_dump(mode="json")
        )
        require_same_source(source["understanding_input_source"], saved_request)
        scope = (context.scope.tenant_id, context.scope.security_domain)
        key = (*scope, context.principal_id, request.idempotency_key)
        lock(c, "planning:" + digest(key))
        from . import conversation_planning_recovery as recovery_owner

        recovery = recovery_owner.find(c, context, key=request.idempotency_key)
        if recovery:
            recovery_owner.validate(service, c, context, recovery, source)
            actual = {
                k: v
                for k, v in saved_request.items()
                if k in recovery_owner.PlanningRequest.model_fields
            }
            if (
                recovery_owner.PlanningRequest.model_validate(actual).model_dump(
                    mode="json"
                )
                != recovery["record"]["request"]
            ):
                raise AuthorityError("PLANNING_RECOVERY_REQUEST_CHANGED")
        previous = c.execute(
            "SELECT * FROM authorization_admin.planning_call_preparations "
            "WHERE tenant_id=%s AND security_domain=%s "
            "AND subject_id=%s AND request_key=%s",
            key,
        ).fetchone()
        if previous:
            if previous["input_commitment"] != record["target"]["input_commitment"]:
                raise AuthorityError("IDEMPOTENCY_PAYLOAD_CONFLICT")
            row = request_row(c, previous["context_id"])
            if recovery:
                recovery_owner.require_binding(service, c, context, row, source)
                fixed = previous["record"]
                if any(
                    fixed.get(k) != record.get(k)
                    for k in (
                        "binding",
                        "profile",
                        "provider_configuration",
                        "policy_digest",
                    )
                ) or fixed["target"].get("resource_snapshot") != record["target"].get(
                    "resource_snapshot"
                ):
                    raise AuthorityError("PLANNING_RECOVERY_CONFIGURATION_CHANGED")
            else:
                self.require(service, c, context, row)
            return service._projection(c, row, previous["record"])
        unresolved = recovery_owner.unresolved(c, source, record["target"]["problem"])
        covered = recovery_owner.covered_predecessors(
            c, context, record["target"].get("predecessor_invocation_id")
        )
        if recovery:
            covered.add(recovery["predecessor_invocation_id"])
        if any(r["invocation_id"] not in covered for r in unresolved):
            raise AuthorityError("PLANNING_RECOVERY_REQUIRED")
        if recovery and not any(
            r["invocation_id"] == recovery["predecessor_invocation_id"]
            for r in unresolved
        ):
            raise AuthorityError("PLANNING_RECOVERY_OBSERVATION_REQUIRED")
        from .conversation_planning_successor import successor

        identity, expires = successor(
            self, service, c, context, source, saved_request, record["target"], expires
        )
        from .test_subject_experience import subject_context_fields

        subject_fields = subject_context_fields(service, c, context, self.experience)
        if subject_fields:
            if subject_fields["authorization_digest"] != source["record"].get(
                "authorization_digest"
            ):
                raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
            subject_fields = {
                k: v for k, v in subject_fields.items() if k != "authorization_digest"
            }
        payload = dict(
            task_id="F3-CONVERSATION-EXPERIENCE",
            phase="planning",
            synthetic_only=True,
            external_writes=False,
            context_id=identity,
            first_invocation_id=record["target"]["invocation_id"],
            source_context_id=source["context_id"],
            configuration=self.configuration,
            subject_id=context.principal_id,
            account_id=account["account_id"],
            account_revision=account["revision"],
            target=record["target"],
            experience_policy_digest=self.experience.policy_digest,
            conversation_id=source["record"]["conversation_id"],
            cumulative_call_cap=self.configuration["calls"],
            total_cost_cap_microusd=self.configuration["cost_microusd"],
            maximum_new_calls=1,
            **({"recovery_id": recovery["recovery_id"]} if recovery else {}),
            understanding_input_source=source["understanding_input_source"],
            **(
                {
                    "owned_business": {
                        "admissionId": source["owned_business_admission_id"],
                        "recordDigest": source["owned_business_record_digest"],
                    }
                }
                if source.get("owned_business_admission_id")
                else {}
            ),
            **(
                {
                    "budget_allowance_id": source["record"]["budget_allowance_id"],
                    "authorization_digest": source["record"]["authorization_digest"],
                }
                if source["record"].get("budget_allowance_id")
                else {}
            ),
            **subject_fields,
        )
        c.execute(
            "INSERT INTO authorization_admin.context_call_requests "
            "(context_id,tenant_id,security_domain,subject_id,account_id,account_"
            "revision,"
            "first_invocation_id,record,digest) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity,
                *scope,
                context.principal_id,
                account["account_id"],
                account["revision"],
                record["target"]["invocation_id"],
                Jsonb(payload),
                digest(payload),
            ),
        )
        saved = {
            **record,
            "request": record["request"]
            if "request" in record
            else request.model_dump(mode="json"),
            "bounded_new_calls": 1,
        }
        c.execute(
            "INSERT INTO authorization_admin.planning_call_preparations "
            "VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (*key, identity, record["target"]["input_commitment"], Jsonb(saved)),
        )
        if recovery:
            proof = {
                "target": record["target"],
                "request_digest": recovery["digest"],
                "maximum_new_calls": 1,
            }
            c.execute(
                "INSERT INTO "
                "authorization_admin.conversation_planning_recovery_bindings(reco"
                "very_id,context_id,invocation_id,record,digest) VALUES(%s,%s,%s,"
                "%s,%s)",
                (
                    recovery["recovery_id"],
                    identity,
                    record["target"]["invocation_id"],
                    Jsonb(proof),
                    digest(proof),
                ),
            )
            return service._projection(c, request_row(c, identity), saved)
        decision = {
            "type": "F3_CONVERSATION_PLANNING",
            "request": payload,
            "policy_digest": self.experience.policy_digest,
            "ledger_unchanged": True,
        }
        grants = service.delegation.grants
        c.execute(
            "INSERT INTO authorization_admin.context_call_decisions VALUES"
            "(%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                "f3-planning:" + digest(identity),
                identity,
                "policy:f3-conversation-experience",
                context.principal_id,
                grants.generation.generation,
                grants.recovery_epoch,
                "f3:" + identity,
                digest(decision),
                Jsonb(decision),
                now,
                min(expires, now + timedelta(hours=8)),
            ),
        )
        service.repository._audit(
            c,
            event_type="CONTEXT_CALL_ADMISSION",
            actor_id="policy:f3-conversation-experience",
            outcome="APPROVED",
            reason="BOUNDED_SYNTHETIC_PLANNING",
            occurred_at=now,
            scope=context.scope,
            subject_id=identity,
            generation=grants.generation.generation,
            recovery_epoch=grants.recovery_epoch,
        )
        return service._projection(c, request_row(c, identity), saved)

    def require(self, service, c, context, row):
        if row["record"].get("capability_source") is not None:
            return self._require_capability(service, c, context, row)
        source, _, _, _ = self.require_source(
            service,
            c,
            context,
            row["record"]["target"]["problem"]["problem"]["resource_id"],
        )
        if (
            row["subject_id"] != context.principal_id
            or row["record"].get("source_context_id") != source["context_id"]
            or row["record"].get("experience_policy_digest")
            != self.experience.policy_digest
        ):
            raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
        if (
            row["record"].get("understanding_input_source")
            != source["understanding_input_source"]
        ):
            raise AuthorityError("CONTEXT_ADMISSION_SOURCE_MISMATCH")
        active(c, row, self.configuration)
        from .conversation_planning_recovery import require_binding

        require_binding(service, c, context, row, source)
        from .conversation_planning_successor import validated_predecessor

        target = row["record"]["target"]
        validated_predecessor(self, service, c, context, source, target, target)

    def _prepare_capability(self, service, c, context, request, record):
        # The configured ordinary scope and current allowance, never body READ,
        # authorize this new origin. No old draft/context is manufactured.
        proof = service.capability_source_reader(context, c, request, ordinary=True)
        if proof is None:
            return None
        account, now, expires = self.experience._require(self.understanding, c, context)
        expires = min(expires, datetime.fromisoformat(proof["scopeProof"]["expiresAt"]))
        if now >= expires:
            raise AuthorityError("CAPABILITY_PREPARATION_SCOPE_REQUIRED")
        saved_request = record.get("request", request.model_dump(mode="json"))
        if (
            saved_request.get("predecessor_invocation_id") is not None
            or saved_request.get("source_proposal") is not None
        ):
            raise AuthorityError("CAPABILITY_PLANNING_INITIAL_ONLY")
        scope = (context.scope.tenant_id, context.scope.security_domain)
        key = (*scope, context.principal_id, request.idempotency_key)
        # Serialize the pending check and insertion across different request keys.
        lock(
            c,
            "capability-planning-problem:"
            + digest([*scope, request.target.problem.resource_id]),
        )
        lock(c, "planning:" + digest(key))
        previous = c.execute(
            "SELECT * FROM authorization_admin.planning_call_preparations WHERE "
            "tenant_id=%s AND security_domain=%s AND subject_id=%s AND request_key=%s",
            key,
        ).fetchone()
        if previous:
            if previous["input_commitment"] != record["target"]["input_commitment"]:
                raise AuthorityError("IDEMPOTENCY_PAYLOAD_CONFLICT")
            row = request_row(c, previous["context_id"])
            self._require_capability(service, c, context, row)
            return service._projection(c, row, previous["record"])
        if c.execute(
            "SELECT 1 FROM authorization_admin.context_call_requests a LEFT JOIN "
            "workflow_planning.invocation_results r ON r.namespace=a.tenant_id "
            "AND r.security_domain=a.security_domain AND "
            "r.invocation_id=a.first_invocation_id "
            "WHERE a.tenant_id=%s AND a.security_domain=%s AND a.subject_id=%s "
            "AND a.record->'capability_source'->'problem'=%s AND "
            "(r.invocation_id IS NULL OR EXISTS(SELECT 1 FROM "
            "draft_provider_budget.reservations b "
            "LEFT JOIN draft_provider_budget.settlements s "
            "USING(namespace,security_domain,ledger_id,reservation_id) "
            "WHERE b.namespace=a.tenant_id AND b.security_domain=a.security_domain "
            "AND b.invocation_id=a.first_invocation_id AND s.reservation_id IS NULL))",
            (*scope, context.principal_id, Jsonb(proof["problem"])),
        ).fetchone():
            raise AuthorityError("CONTEXT_ADMISSION_OUTCOME_UNKNOWN")
        from .test_subject_experience import subject_context_fields

        fields = subject_context_fields(service, c, context, self.experience)
        if (
            fields
            and fields["authorization_digest"]
            != self.experience.document.authorizationDigest
        ):
            raise AuthorityError("SUBJECT_EXPERIENCE_BASIS_CHANGED")
        fields = {k: v for k, v in fields.items() if k != "authorization_digest"}
        identity = "capability-planning:" + digest(key)
        authorization = self.experience.document.authorizationDigest
        payload = dict(
            task_id="F3-CAPABILITY-PLANNING",
            phase="planning",
            synthetic_only=True,
            external_writes=False,
            context_id=identity,
            first_invocation_id=record["target"]["invocation_id"],
            source_context_id=None,
            configuration=self.configuration,
            subject_id=context.principal_id,
            account_id=account["account_id"],
            account_revision=account["revision"],
            target=record["target"],
            experience_policy_digest=self.experience.policy_digest,
            conversation_id=proof["conversationId"],
            capability_source=proof,
            cumulative_call_cap=self.configuration["calls"],
            total_cost_cap_microusd=self.configuration["cost_microusd"],
            maximum_new_calls=1,
            **(
                {
                    "budget_allowance_id": self.experience.document.allowanceId,
                    "authorization_digest": authorization,
                }
                if self.experience.document.allowanceId is not None
                else {}
            ),
            **fields,
        )
        c.execute(
            "INSERT INTO authorization_admin.context_call_requests "
            "(context_id,tenant_id,security_domain,subject_id,account_id,acco"
            "unt_revision,first_invocation_id,record,digest) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity,
                *scope,
                context.principal_id,
                account["account_id"],
                account["revision"],
                record["target"]["invocation_id"],
                Jsonb(payload),
                digest(payload),
            ),
        )
        saved = {**record, "request": saved_request, "bounded_new_calls": 1}
        c.execute(
            "INSERT INTO authorization_admin.planning_call_preparations "
            "VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (*key, identity, record["target"]["input_commitment"], Jsonb(saved)),
        )
        decision = dict(
            type="F3_CAPABILITY_PLANNING",
            request=payload,
            policy_digest=self.experience.policy_digest,
            ledger_unchanged=True,
        )
        grants = service.delegation.grants
        c.execute(
            "INSERT INTO authorization_admin.context_call_decisions "
            "VALUES(%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                "f3-capability-planning:" + digest(identity),
                identity,
                "policy:f3-conversation-experience",
                context.principal_id,
                grants.generation.generation,
                grants.recovery_epoch,
                "f3:" + identity,
                digest(decision),
                Jsonb(decision),
                now,
                min(expires, now + timedelta(hours=8)),
            ),
        )
        service.repository._audit(
            c,
            event_type="CONTEXT_CALL_ADMISSION",
            actor_id="policy:f3-conversation-experience",
            outcome="APPROVED",
            reason="BOUNDED_CAPABILITY_PLANNING",
            occurred_at=now,
            scope=context.scope,
            subject_id=identity,
            generation=grants.generation.generation,
            recovery_epoch=grants.recovery_epoch,
        )
        return service._projection(c, request_row(c, identity), saved)

    def _require_capability(self, service, c, context, row):
        from .plan_suggestion_invocation import PlanningRequest

        self.experience._require(self.understanding, c, context)
        if (
            row is None
            or row["subject_id"] != context.principal_id
            or row["record"].get("experience_policy_digest")
            != self.experience.policy_digest
        ):
            raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
        saved = c.execute(
            "SELECT record FROM authorization_admin.planning_call_preparations "
            "WHERE context_id=%s AND tenant_id=%s AND security_domain=%s AND "
            "subject_id=%s",
            (
                row["context_id"],
                context.scope.tenant_id,
                context.scope.security_domain,
                context.principal_id,
            ),
        ).fetchone()
        if saved is None or saved["record"]["target"] != row["record"]["target"]:
            raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
        request = PlanningRequest.model_validate(saved["record"]["request"])
        proof = service.capability_source_reader(context, c, request, ordinary=True)
        if proof is None or proof != row["record"].get("capability_source"):
            raise AuthorityError("CAPABILITY_PLANNING_SOURCE_CHANGED")
        active(c, row, self.configuration)


def require_resolved_source(c, source):
    """Unknowns block their original context, not unrelated conversations."""
    if c.execute(
        "SELECT 1 FROM draft_assistance.invocations i JOIN LATERAL "
        "(SELECT record FROM draft_assistance.invocation_versions v WHERE "
        "(v.namespace,v.security_domain,v.invocation_id)="
        "(i.namespace,i.security_domain,i.invocation_id) "
        "ORDER BY aggregate_version DESC LIMIT 1) v ON true "
        "WHERE i.namespace=%s AND i.security_domain=%s "
        "AND v.record->>'contextId'=%s AND "
        "(v.record->>'state' IN ('OUTCOME_UNKNOWN','CANCELLATION_REQUESTED') "
        "OR v.record->'localCleanup'->>'reason'='CLEANUP_FAILURE' "
        "OR EXISTS(SELECT 1 FROM draft_provider_budget.reservations r "
        "LEFT JOIN draft_provider_budget.settlements s "
        "USING(namespace,security_domain,ledger_id,reservation_id) "
        "WHERE r.namespace=i.namespace AND r.security_domain=i.security_domain "
        "AND r.invocation_id=i.invocation_id AND s.reservation_id IS NULL))",
        (source["tenant_id"], source["security_domain"], source["context_id"]),
    ).fetchone():
        raise AuthorityError("CONTEXT_ADMISSION_OUTCOME_UNKNOWN")


def limits(c, row, budget):
    configuration = row["record"]["configuration"]
    policy = c.execute(
        "SELECT call_cap,total_cost_cap_microusd FROM draft_provider_budget.policies "
        "WHERE namespace=%s AND security_domain=%s AND ledger_id=%s FOR SHARE",
        (row["tenant_id"], row["security_domain"], budget.ledger_id),
    ).fetchone()
    if (
        budget.ledger_id != LEDGER
        or configuration["ledger_id"] != LEDGER
        or policy != {"call_cap": 20, "total_cost_cap_microusd": 1_000_000}
    ):
        raise AuthorityError("CONTEXT_ADMISSION_BUDGET_MISMATCH")
    if row["record"].get("capability_source") is not None:
        from datetime import UTC, datetime

        from .owned_business_policy import OwnedBusinessPolicy

        owner = getattr(budget, "owned_business", None)
        proof = row["record"]["capability_source"]["scopeProof"]
        if (
            owner is None
            or not owner.policy.enabled
            or OwnedBusinessPolicy.load(owner.path) != owner.policy
            or owner.policy.digest != proof["policyDigest"]
            or datetime.now(UTC) >= owner.policy.expiresAt
            or (row["tenant_id"], row["security_domain"], row["subject_id"])
            != (
                owner.policy.tenantId,
                owner.policy.securityDomain,
                owner.policy.subjectId,
            )
        ):
            raise AuthorityError("CAPABILITY_PREPARATION_SCOPE_REQUIRED")
        from .provider_budget_allowance import experience_limits

        return experience_limits(c, row, budget)
    source = request_row(c, row["record"]["source_context_id"])
    if (
        not source
        or source["subject_id"] != row["subject_id"]
        or source["record"].get("experience_policy_digest")
        != row["record"]["experience_policy_digest"]
        or source["record"].get("budget_allowance_id")
        != row["record"].get("budget_allowance_id")
        or (
            source["record"].get("budget_allowance_id") is not None
            and source["record"].get("authorization_digest")
            != row["record"].get("authorization_digest")
        )
        or any(
            source["record"]["configuration"][key] != configuration[key]
            for key in ("ledger_id", "calls", "cost_microusd")
        )
    ):
        raise AuthorityError("CONTEXT_ADMISSION_SCOPE_DENIED")
    if row["record"].get("owned_business"):
        reader = getattr(budget, "owned_business", None)
        if reader is None:
            raise AuthorityError("OWNED_BUSINESS_ADMISSION_REQUIRED")
        reader.planning_basis(c, row, source)
    else:
        active(c, source, source["record"]["configuration"])
    from .provider_budget_allowance import experience_limits

    return experience_limits(c, row, budget)


def bound_source_input(c, source, problem):
    """Read the exact Problem-bound draft, never the context's first/latest turn."""
    binding = c.execute(
        "SELECT invocation_id FROM authorization_admin.context_call_objects "
        "WHERE tenant_id=%s AND security_domain=%s AND context_id=%s "
        "AND owner='BUSINESS_PROBLEM' AND resource_id=%s",
        (source["tenant_id"], source["security_domain"], source["context_id"], problem),
    ).fetchone()
    if not binding:
        raise AuthorityError("CONTEXT_ADMISSION_CONVERSATION_BINDING_REQUIRED")
    invocation = c.execute(
        "SELECT record FROM draft_assistance.invocation_versions WHERE "
        "namespace=%s AND security_domain=%s AND invocation_id=%s "
        "ORDER BY aggregate_version DESC LIMIT 1",
        (source["tenant_id"], source["security_domain"], binding["invocation_id"]),
    ).fetchone()
    value = invocation["record"] if invocation else {}
    if (
        value.get("state") != "SUCCEEDED"
        or value.get("resultKind") != "DRAFT_READY"
        or value.get("contextId") != source["context_id"]
        or value.get("initiatingPrincipalId") != source["subject_id"]
    ):
        raise AuthorityError("CONTEXT_ADMISSION_DRAFT_INVALID")
    require_resolved_source(c, source)
    return value.get("inputSource")
