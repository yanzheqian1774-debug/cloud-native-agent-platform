# ruff: noqa: E501 -- Exact owner SQL and wire-state constants.
"""Explicit v2 catalogue business evidence; legacy v1 code is unchanged."""

from datetime import UTC, datetime

from .authority_contracts import ExactGrant
from .catalogue_source_selection import (
    DIALOGUE_REVISION,
    model_evidence,
    stored_selection,
    supports_revision,
)
from .context_call_admission import request_row
from .draft_assistance import DraftInvocationState, DraftResultKind, DraftScope
from .draft_assistance_authorization import read_grant
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .execution_domain import ScopeIdentity
from .owned_business_policy import OwnedBusinessPolicy
from .owned_business_postgres import context_binding, require_not_revoked, saved
from .owned_business_result_link import same_result_after_problem_link
from .owned_business_work_reader import (
    OwnedBusinessBinding,
    OwnedBusinessWorkReader,
    require,
)
from .plan_suggestion_domain import ExactReference
from .planning_candidates import read_published
from .workbench_prepared_resources import reference


class CatalogueBusinessWorkReader(OwnedBusinessWorkReader):
    def __init__(self, *args, catalogue_admission, selection, **kwargs):
        super().__init__(*args, **kwargs)
        self.catalogue_admission, self.selection = catalogue_admission, selection
        # Original retained_readers has already checked the exact pins and
        # immutable perimeter. Preserve those checks; use the typed v2 reader
        # for its old facts, while work() still delegates v1 facts unchanged.
        for policy_digest, previous in tuple(self.retained_history.items()):
            retained = CatalogueBusinessWorkReader(
                previous.path,
                previous.authorization,
                previous.generation,
                previous.recovery_epoch,
                catalogue_admission=catalogue_admission,
                selection=selection,
                _retained_read_only=True,
                environment=previous.environment,
            )
            require(
                retained.policy == previous.policy
                and retained.policy.digest == policy_digest,
                "RETAINED_POLICY_CHANGED",
            )
            self.retained_history[policy_digest] = retained

    def candidate_reads(self, c, context, value, now, *, history=False):
        from .catalogue_derived_read import dependencies
        from .owned_business_admission import observed_source

        _, inputs = dependencies(context, value)
        if value.snapshot.adapter_revision in {
            DIALOGUE_REVISION,
            "v6-catalogue-multisource",
        }:
            if value.snapshot.adapter_revision == "v6-catalogue-multisource":
                from .catalogue_multisource_history import load_prior_values
            else:
                from .catalogue_dialogue_history import load_prior_values

            priors = load_prior_values(c, context, value)
            if priors:
                self._reads(
                    c,
                    context,
                    tuple(read_grant(v) for v in priors),
                    now,
                    history=history,
                )
        self._reads(
            c,
            context,
            tuple(
                ExactGrant(
                    "KNOWLEDGE",
                    "READ_RESOURCE",
                    reference(
                        "knowledge",
                        item["source"]["resource_id"],
                        item["source"]["revision_id"],
                    ),
                )
                for item in inputs
            ),
            now,
            history=history,
        )
        for item in inputs:
            content, _ = read_published(
                c,
                ScopeIdentity(context.scope.tenant_id, context.scope.security_domain),
                "KNOWLEDGE",
                ExactReference.model_validate(item["source"]),
                _published_binding=True,
            )
            observed_source(item, content)

    def work(self, c, context, problem, **kwargs):
        bound = c.execute(
            "SELECT invocation_id FROM authorization_admin.context_call_objects WHERE tenant_id=%s "
            "AND security_domain=%s AND owner='BUSINESS_PROBLEM' AND resource_id=%s",
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                problem.resource_id,
            ),
        ).fetchone()
        stored = saved(c, context, bound["invocation_id"]) if bound else None
        if (
            not stored
            or stored["record"].get("schemaVersion")
            != "owned-business-admission.v2-catalogue"
        ):
            return super().work(c, context, problem, **kwargs)
        return self._work_v2(c, context, problem, **kwargs)

    def _work_v2(
        self,
        c,
        context,
        problem,
        *,
        source_digest=None,
        history=False,
        _apply_correction=True,
        plan=None,
        _selection_record=None,
    ):
        require(not self.retained_read_only or history, "HISTORY_ONLY")
        p, now = self.policy, datetime.now(UTC)
        require(isinstance(problem, ExactReference), "EXACT_PROBLEM_REQUIRED")
        require(p.enabled and OwnedBusinessPolicy.load(self.path) == p, "DISABLED")
        from .owned_business_admission_successor import for_plan
        from .owned_resource_assembly import MODE

        exact_admission = None
        if plan is not None and any(
            getattr(scope, "trustedAssemblyAdoption", None) == MODE
            for scope in p.scopes
        ):
            exact_admission = for_plan(c, context, plan)
        if history and self.retained_history and exact_admission is None:
            from .owned_business_retained_history import select_reader

            retained = select_reader(self, c, context, problem)
            if retained is not None:
                return retained.work(
                    c, context, problem, source_digest=source_digest, history=True
                )
        require(
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                context.principal_id,
            )
            == (p.tenantId, p.securityDomain, p.subjectId),
            "SCOPE_DENIED",
        )
        # Current-grant reads below acquire the governance lock. Take it before
        # admission/revocation locks, matching effect-time authorization callers.
        from .task_identity_continuity import lock_owner_generation

        lock_owner_generation(c)
        generation = c.execute(
            "SELECT generation,recovery_epoch FROM "
            "authorization_admin.active_generation "
            "WHERE singleton=true",
        ).fetchone()
        require(
            generation
            == dict(generation=self.generation, recovery_epoch=self.recovery_epoch),
            "GENERATION_CHANGED",
        )
        account = c.execute(
            "SELECT principal_id,tenant_id,security_domain,status FROM "
            "browser_identity.local_accounts WHERE account_id=%s",
            (p.accountId,),
        ).fetchone()
        require(
            account
            == dict(
                principal_id=p.subjectId,
                tenant_id=p.tenantId,
                security_domain=p.securityDomain,
                status="ENABLED",
            ),
            "ACCOUNT_INACTIVE",
        )
        bound = c.execute(
            "SELECT invocation_id,context_id FROM "
            "authorization_admin.context_call_objects "
            "WHERE tenant_id=%s AND security_domain=%s AND owner='BUSINESS_PROBLEM' "
            "AND resource_id=%s",
            (p.tenantId, p.securityDomain, problem.resource_id),
        ).fetchone()
        require(bound is not None, "BUSINESS_BINDING_REQUIRED")
        from .owned_business_admission_successor import for_plan, read_exact

        stored = saved(c, context, bound["invocation_id"])
        if not history and _selection_record is not None:
            stored = _selection_record
        elif exact_admission is not None:
            stored = exact_admission
        require(stored is not None, "ADMISSION_REQUIRED")
        if stored["admission_id"].startswith("owned-business-successor:"):
            if _selection_record is None:
                stored = read_exact(
                    c,
                    stored["admission_id"],
                    p.tenantId,
                    p.securityDomain,
                    p.subjectId,
                    expected_digest=stored["record_digest"],
                )
        else:
            require_not_revoked(c, stored["admission_id"])
        require(
            stored["record"]["invocationId"] == bound["invocation_id"],
            "BUSINESS_BINDING_CHANGED",
        )
        r = stored["record"]
        require(
            r["policyDigest"] == p.digest
            and r["accountId"] == p.accountId
            and r["ledgerId"] == p.ledgerId
            and r["allowanceId"] == p.allowanceId,
            "POLICY_BINDING_CHANGED",
        )
        selected = p.selected(r["inputSource"])
        require(
            r["scope"] == selected.model_dump(mode="json"),
            "SOURCE_CHANGED",
        )
        value = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(context), bound["invocation_id"]
        )
        require(
            value is not None
            and value.state is DraftInvocationState.SUCCEEDED
            and value.result_kind is DraftResultKind.DRAFT_READY
            and value.initiating_principal_id == p.subjectId
            and value.context_id == bound["context_id"] == r["contextId"]
            and value.turn_id == r["turnId"]
            and value.turn_version == r["turnVersion"]
            and value.commitment == r["commitment"]
            and same_result_after_problem_link(
                c, context, value, r["aggregateVersion"], problem.resource_id
            )
            and value.profile_revision_id == r["profileRevision"]
            and value.snapshot is not None
            and value.snapshot.profile_digest == r["profileDigest"]
            and value.input_source is None
            and r["modelInputSource"] is None
            and r["selectedBusinessSource"] == r["inputSource"]
            and r["modelEvidence"] == model_evidence(value)
            and supports_revision(
                self.selection,
                value.snapshot.adapter_revision,
                self.catalogue_admission,
            ),
            "RESULT_CHANGED",
        )
        self._reads(c, context, (read_grant(value),), now, history=history)
        self.candidate_reads(c, context, value, now, history=history)
        require(
            r.get("schemaVersion") == "owned-business-admission.v2-catalogue"
            and not r["ancestryDigests"],
            "CATALOGUE_ADMISSION_REQUIRED",
        )
        selected_receipt = stored_selection(
            c, context, value, r.get("catalogueSelection")
        )
        require(
            selected_receipt["selectedBusinessSource"] == r["inputSource"],
            "SOURCE_CHANGED",
        )
        catalogue_admission = self.catalogue_admission
        if getattr(catalogue_admission, "retained_catalogue_admissions", ()):
            actual_row = request_row(c, value.context_id)
            actual_record = (actual_row or {}).get("record", {})
            matches = [
                candidate
                for candidate in (
                    catalogue_admission,
                    *catalogue_admission.retained_catalogue_admissions,
                )
                if candidate.configuration.get("profile_revision_id")
                == value.profile_revision_id
                and candidate.configuration.get("profile_digest")
                == value.snapshot.profile_digest
                and candidate.configuration == actual_record.get("configuration")
                and candidate.experience.understanding_policy_digest
                == actual_record.get("owned_understanding_policy_digest")
            ]
            require(len(matches) == 1, "CATALOGUE_EXACT_ADMISSION_UNAVAILABLE")
            catalogue_admission = matches[0]
        contexts = {value.context_id}
        frozen = r.get("understandingBindings")
        require(
            isinstance(frozen, list)
            and len(frozen) == len(contexts)
            and all(
                isinstance(item, dict) and isinstance(item.get("contextId"), str)
                for item in frozen
            ),
            "CONTEXT_BINDING_CHANGED",
        )
        bindings = {item["contextId"]: item for item in frozen}
        require(set(bindings) == contexts, "CONTEXT_BINDING_CHANGED")
        for identity in sorted(contexts):
            row = request_row(c, identity)
            require(
                row is not None
                and row["subject_id"] == p.subjectId
                and (row["tenant_id"], row["security_domain"])
                == (p.tenantId, p.securityDomain)
                and row["record"].get("conversation_id") == r["conversationId"]
                and row["record"].get("account_id") == p.accountId
                and row["record"].get("budget_allowance_id") == p.allowanceId
                and row["record"].get("experience_policy_digest") == p.rootPolicyDigest
                and context_binding(row) == bindings[identity]
                and row["record"].get("configuration")
                == catalogue_admission.configuration
                and row["record"].get("owned_understanding_policy_digest")
                == catalogue_admission.experience.understanding_policy_digest
                and row["record"].get("question_only") is not True,
                "CONTEXT_BINDING_CHANGED",
            )
            if not history:
                from .conversation_planning_admission import require_resolved_source

                require_resolved_source(c, row)
            require(
                not c.execute(
                    "SELECT 1 FROM authorization_admin.context_call_decisions d JOIN "
                    "authorization_admin.context_call_revocations r "
                    "USING(admission_id) "
                    "WHERE d.context_id=%s",
                    (identity,),
                ).fetchone(),
                "CONTEXT_REVOKED",
            )
        conversation = c.execute(
            "SELECT owner_id,archived_at FROM private_conversation.conversations "
            "WHERE tenant_id=%s AND security_domain=%s AND conversation_id=%s",
            (p.tenantId, p.securityDomain, r["conversationId"]),
        ).fetchone()
        require(
            conversation is not None
            and conversation["owner_id"] == p.subjectId
            and conversation["archived_at"] is None,
            "CONVERSATION_DENIED",
        )
        self._reads(
            c,
            context,
            (
                ExactGrant(
                    "KNOWLEDGE",
                    "READ_RESOURCE",
                    reference(
                        "knowledge",
                        selected.source.resource_id,
                        selected.source.revision_id,
                    ),
                ),
            ),
            now,
            history=history,
        )
        content, _ = read_published(
            c,
            ScopeIdentity(p.tenantId, p.securityDomain),
            "KNOWLEDGE",
            selected.source,
            _published_binding=True,
        )
        self.policy.validate_source(r["inputSource"], content)
        actual = c.execute(
            "SELECT p.owner_id,p.current_revision_id,r.digest FROM "
            "business_problem_authority.problems p JOIN "
            "business_problem_authority.problem_revisions r ON r.namespace=p.namespace "
            "AND r.security_domain=p.security_domain "
            "AND r.revision_id=p.current_revision_id "
            "WHERE p.namespace=%s AND p.security_domain=%s "
            "AND p.business_problem_id=%s",
            (p.tenantId, p.securityDomain, problem.resource_id),
        ).fetchone()
        require(
            actual
            == dict(
                owner_id=p.subjectId,
                current_revision_id=problem.revision_id,
                digest=problem.digest,
            ),
            "PROBLEM_VERSION_CHANGED",
        )
        expiry = min(p.expiresAt, datetime.fromisoformat(r["expiresAt"]))
        require(history or now < expiry, "EXPIRED")
        result = OwnedBusinessBinding(
            stored["admission_id"],
            stored["record_digest"],
            p.digest,
            self.generation,
            p.tenantId,
            p.securityDomain,
            p.subjectId,
            selected,
            problem,
            expiry,
            history,
        )

        if _apply_correction:
            from .ontology_action_correction import project

            result = project(self, c, context, result)
        from .owned_resource_assembly import project as project_assembly

        result = project_assembly(self, c, context, result, plan)
        from .owned_business_source_successor import project as project_source

        result = project_source(self, c, context, result, plan)
        require(
            source_digest is None or source_digest == result.scope.sourceContentDigest,
            "SOURCE_CHANGED",
        )
        return result
