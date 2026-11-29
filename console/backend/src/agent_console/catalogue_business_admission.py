"""Explicit v2 catalogue business evidence; legacy v1 code is unchanged."""

from .authority_contracts import ExactGrant
from .catalogue_business_work_reader import CatalogueBusinessWorkReader
from .catalogue_source_selection import (
    DIALOGUE_REVISION,
    model_evidence,
    stored_selection,
    supports_revision,
)
from .context_call_admission import lock, request_row
from .conversation_planning_admission import require_resolved_source
from .draft_assistance import DraftInvocationState, DraftResultKind, DraftScope
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .execution_domain import ScopeIdentity
from .owned_business_admission import OwnedBusinessAdmission, observed_source, require
from .owned_business_postgres import append, context_binding, require_not_revoked, saved
from .owned_business_result_link import same_result_after_problem_link
from .plan_suggestion_domain import ExactReference
from .planning_candidates import read_published
from .private_conversation import digest as selection_digest
from .understanding_adoption_postgres import read_chain
from .workbench_prepared_resources import reference


class CatalogueBusinessAdmission(OwnedBusinessAdmission):
    """Explicit registered v5 admission; no model-input-source substitution."""

    def __init__(self, root, path, *, selection, admission, retained_history_paths=()):
        super().__init__(root, path, retained_history_paths=retained_history_paths)
        self.selection, self.catalogue_admission = selection, admission
        require(
            selection.service.authorization.context_admission is admission,
            "CATALOGUE_ADMISSION_REQUIRED",
        )
        require(
            supports_revision(selection, selection.service.profile.adapter_revision),
            "CATALOGUE_PROFILE_REQUIRED",
        )
        require(
            admission.experience.document.ownedConversationUnderstanding,
            "CATALOGUE_ADMISSION_REQUIRED",
        )
        self.work_reader = CatalogueBusinessWorkReader(
            path,
            self.grants.authorization,
            self.grants.generation.generation,
            self.grants.recovery_epoch,
            retained_history_paths=retained_history_paths,
            catalogue_admission=admission,
            selection=selection,
        )

    def supports(self, c, context, invocation_id):
        value = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(context), invocation_id
        )
        if (
            value is not None
            and value.snapshot
            and supports_revision(self.selection, value.snapshot.adapter_revision)
        ):
            row = request_row(c, value.context_id)
            require(
                row is not None
                and row["record"].get("configuration")
                == self.catalogue_admission.configuration,
                "CATALOGUE_ADMISSION_REQUIRED",
            )
            return True
        return super().supports(c, context, invocation_id)

    def _selection(self, c, context, value):
        from .conversation_goal_selection import journal_for_invocation

        _, journal = journal_for_invocation(
            c, self.selection.records, context, value, lock=True
        )
        return stored_selection(
            c, context, value, (journal.get("state") or {}).get("catalogueSelection")
        )

    def _source(self, c, context, invocation_id, *, history=False):
        value = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(context), invocation_id
        )
        if (
            value is None
            or not value.snapshot
            or not supports_revision(self.selection, value.snapshot.adapter_revision)
        ):
            return super()._source(c, context, invocation_id, history=history)
        evidence = self._source_evidence(c, context, invocation_id)
        selected_input = self._selection(c, context, evidence[4])[
            "selectedBusinessSource"
        ]
        selected = self.policy.selected(selected_input)
        content, _ = read_published(
            c,
            ScopeIdentity(context.scope.tenant_id, context.scope.security_domain),
            "KNOWLEDGE",
            selected.source,
            _published_binding=True,
        )
        self.policy.validate_source(selected_input, content)
        return (*evidence[:5], selected, evidence[5])

    def _source_evidence(self, c, context, invocation_id):
        """Current readable original result; does not grant future business use."""
        actual = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(context), invocation_id
        )
        if (
            actual is None
            or not actual.snapshot
            or not supports_revision(self.selection, actual.snapshot.adapter_revision)
        ):
            return super()._source_evidence(c, context, invocation_id)
        account, now, expires = self._policy(c, context)
        value = actual
        require(
            value is not None
            and value.initiating_principal_id == context.principal_id
            and value.state is DraftInvocationState.SUCCEEDED
            and value.result_kind is DraftResultKind.DRAFT_READY
            and value.input_source is None,
            "READY_RESULT_REQUIRED",
        )
        if value.snapshot.adapter_revision == "v6-catalogue-multisource":
            require(
                not ((value.conversation_route or {}).get("sourceDecision") or {}).get(
                    "criticalUnknowns"
                ),
                "MULTISOURCE_BUSINESS_CLARIFICATION_REQUIRED",
            )
        row = request_row(c, value.context_id)
        require(row is not None, "CONTEXT_NOT_FOUND")
        conversation = row["record"].get("conversation_id")
        owned = c.execute(
            "SELECT owner_id,archived_at FROM private_conversation.conversations "
            "WHERE tenant_id=%s AND security_domain=%s "
            "AND conversation_id=%s FOR UPDATE",
            (context.scope.tenant_id, context.scope.security_domain, conversation),
        ).fetchone()
        require(
            owned is not None
            and owned["owner_id"] == context.principal_id
            and owned["archived_at"] is None,
            "CONVERSATION_DENIED",
        )
        selected_admission = self.catalogue_admission
        from .test_subject_owned_policy import require_subject_context

        require_subject_context(
            self.policy, selected_admission, c, context, row["record"]
        )
        require(
            row["record"].get("configuration") == selected_admission.configuration
            and value.profile_revision_id
            == selected_admission.configuration["profile_revision_id"]
            and value.snapshot is not None
            and value.snapshot.profile_digest
            == selected_admission.configuration["profile_digest"]
            and supports_revision(self.selection, value.snapshot.adapter_revision)
            and value.parent_turn_id is None
            and value.predecessor_invocation_id is None,
            "CATALOGUE_ADMISSION_REQUIRED",
        )
        require(
            self.selection.port.policy.permits(
                context, self.selection.service.profile, self.selection.port.clock()
            ),
            "CATALOGUE_PURPOSE_CHANGED",
        )
        # Read actual model receipt and every as-sent metadata source; no new call.
        self.work_reader.candidate_reads(c, context, value, now)
        multisource = value.snapshot.adapter_revision == "v6-catalogue-multisource"
        dialogue = (value.conversation_context or {}).get(
            "catalogueMultisourceContext"
            if multisource
            else "catalogueDialogueProvenance"
        )
        if value.snapshot.adapter_revision == DIALOGUE_REVISION or multisource:
            if multisource:
                from .catalogue_multisource_claim import unresolved
            else:
                from .catalogue_dialogue_claim import unresolved

            require(
                dialogue is not None
                and not unresolved(
                    c, context, dialogue, except_invocation=value.invocation_id
                ),
                "DIALOGUE_ORIGINAL_GOAL_OUTCOME_UNRESOLVED",
            )
            expected_relation = (
                "CURRENT_UNSTARTED_GOAL" if dialogue["prior"] else "INDEPENDENT"
            )
            require(
                (value.conversation_route or {}).get("relation") == expected_relation
                and (value.conversation_route or {}).get("intent") == "TASK",
                "DIALOGUE_ORIGINAL_GOAL_CHANGED",
            )
        contexts = {value.context_id: selected_admission}
        ancestry = ()
        self._reads(c, context, (value,), now)
        for identity in sorted(contexts):
            lock(c, identity)
            current = request_row(c, identity)
            admission = contexts[identity]
            require(current is not None, "CONTEXT_NOT_FOUND")
            record = current["record"]
            require(
                (
                    current["tenant_id"],
                    current["security_domain"],
                    current["subject_id"],
                )
                == (
                    context.scope.tenant_id,
                    context.scope.security_domain,
                    context.principal_id,
                )
                and record.get("conversation_id") == conversation
                and record.get("configuration") == admission.configuration
                and record.get("account_id") == account["account_id"]
                and record.get("budget_allowance_id") == self.policy.allowanceId,
                "CONTEXT_BINDING_CHANGED",
            )
            admission.experience._require(admission, c, context)
            admission.experience.require_record(c, context, current)
            # A completed model call is evidence, not an indefinitely renewable
            # execution lease. The separate current standing admission supplies
            # the future business window; explicit revocation still closes it.
            require(
                not c.execute(
                    "SELECT 1 FROM authorization_admin.context_call_decisions d "
                    "JOIN authorization_admin.context_call_revocations r "
                    "USING(admission_id) WHERE d.context_id=%s",
                    (identity,),
                ).fetchone(),
                "CONTEXT_REVOKED",
            )
            require_resolved_source(c, current)
        if ancestry:
            checked = read_chain(
                c,
                context,
                invocation_id,
                lambda conn, ctx, original, actual: self._reads(
                    conn, ctx, (original, actual), now
                ),
            )
            require(checked == ancestry, "ANCESTRY_CHANGED")
        require(
            row["record"].get("owned_understanding_policy_digest")
            == selected_admission.experience.understanding_policy_digest
            and row["record"].get("experience_policy_digest")
            == self.policy.rootPolicyDigest
            and row["record"].get("question_only") is not True,
            "OWNED_ORIGIN_REQUIRED",
        )
        selected_input = self._selection(c, context, value)["selectedBusinessSource"]
        source_ref = ExactReference.model_validate(selected_input["source"])
        grant = ExactGrant(
            "KNOWLEDGE",
            "READ_RESOURCE",
            reference("knowledge", source_ref.resource_id, source_ref.revision_id),
        )
        allowed = self.grants.authorization.has_current_grants(
            context,
            (grant,),
            now=now,
            generation=self.grants.generation.generation,
            recovery_epoch=self.grants.recovery_epoch,
            connection=c,
            configure_transaction=False,
        )
        require(len(allowed) == 1 and allowed[0], "SOURCE_READ_DENIED")
        content, _ = read_published(
            c,
            ScopeIdentity(context.scope.tenant_id, context.scope.security_domain),
            "KNOWLEDGE",
            source_ref,
            _published_binding=True,
        )
        # The model context binds catalogue metadata. The owner receipt separately
        # binds this business source; _source still checks the standing work scope.
        observed_source(selected_input, content)
        return row, account, now, expires, value, ancestry

    def _record(self, c, context, source, account, expires, value, selected, ancestry):
        if not value.snapshot or not supports_revision(
            self.selection, value.snapshot.adapter_revision
        ):
            return super()._record(
                c, context, source, account, expires, value, selected, ancestry
            )
        selected_receipt = self._selection(c, context, value)
        selected_input = selected_receipt["selectedBusinessSource"]
        record = {
            "schemaVersion": "owned-business-admission.v2-catalogue",
            "policyDigest": self.policy.digest,
            "scope": selected.model_dump(mode="json"),
            "subject": context.principal_id,
            "tenantId": context.scope.tenant_id,
            "securityDomain": context.scope.security_domain,
            "accountId": account["account_id"],
            "conversationId": source["record"]["conversation_id"],
            "contextId": value.context_id,
            "invocationId": value.invocation_id,
            "turnId": value.turn_id,
            "turnVersion": value.turn_version,
            "aggregateVersion": value.aggregate_version,
            "commitment": value.commitment,
            "profileRevision": value.profile_revision_id,
            "profileDigest": value.snapshot.profile_digest,
            "inputSource": selected_input,
            "selectedBusinessSource": selected_input,
            "modelInputSource": value.input_source,
            "modelEvidence": model_evidence(value),
            "catalogueSelection": {
                "recordDigest": selection_digest(selected_receipt),
                "receipt": selected_receipt,
            },
            "ancestryDigests": [r["digest"] for r in ancestry],
            "understandingBindings": [
                context_binding(request_row(c, identity))
                for identity in sorted(
                    {
                        value.context_id,
                        *(item["target"]["original_context_id"] for item in ancestry),
                    }
                )
            ],
            "ledgerId": self.policy.ledgerId,
            "allowanceId": self.policy.allowanceId,
            "generation": self.grants.generation.generation,
            "expiresAt": expires.isoformat(),
        }
        return record

    def admit(self, c, context, invocation_id):
        actual = PostgresDraftAssistanceRepository._latest(
            c, DraftScope.from_context(context), invocation_id
        )
        if (
            actual is None
            or not actual.snapshot
            or not supports_revision(self.selection, actual.snapshot.adapter_revision)
        ):
            return super().admit(c, context, invocation_id)
        source, account, now, expires, value, selected, ancestry = self._source(
            c, context, invocation_id
        )
        previous = saved(c, context, invocation_id)
        bound_problem = c.execute(
            "SELECT invocation_id,resource_id FROM "
            "authorization_admin.context_call_objects "
            "WHERE context_id=%s AND owner='BUSINESS_PROBLEM'",
            (value.context_id,),
        ).fetchone()
        if bound_problem is not None:
            require(
                bound_problem["invocation_id"] == invocation_id,
                "BUSINESS_BINDING_CHANGED",
            )
        else:
            from .conversation_goal_selection import selected_journal

            journey = selected_journal(
                c, context, source["record"]["conversation_id"], invocation=value
            )
            state = journey["state"] if journey else {}
            require(
                state.get("phase") == "CREATE"
                and not state.get("problem")
                and (state.get("draft") or {}).get("invocationId") == invocation_id
                and (state.get("draft") or {}).get("inputSource") == value.input_source
                and (state.get("catalogueSelection") or {}).get("receipt")
                == self._selection(c, context, value),
                "CURRENT_GOAL_CHANGED",
            )
        record = self._record(
            c, context, source, account, expires, value, selected, ancestry
        )
        previous = saved(c, context, invocation_id)
        if previous:
            if value.aggregate_version != previous["record"]["aggregateVersion"]:
                require(
                    bound_problem is not None
                    and same_result_after_problem_link(
                        c,
                        context,
                        value,
                        previous["record"]["aggregateVersion"],
                        bound_problem["resource_id"],
                    ),
                    "RESULT_CHANGED",
                )
                record["aggregateVersion"] = previous["record"]["aggregateVersion"]
            require(previous["record"] == record, "ADMISSION_CHANGED")
        else:
            previous = append(c, context, record)
        require_not_revoked(c, previous["admission_id"])
        return source, account, now, expires

    def bound_source(self, c, context, problem_id):
        """Planning consumes an existing business fact, never creates one."""
        current = c.execute(
            "SELECT p.current_revision_id,r.digest FROM "
            "business_problem_authority.problems p JOIN "
            "business_problem_authority.problem_revisions r ON r.namespace=p.namespace "
            "AND r.security_domain=p.security_domain "
            "AND r.revision_id=p.current_revision_id "
            "WHERE p.namespace=%s AND p.security_domain=%s "
            "AND p.business_problem_id=%s",
            (context.scope.tenant_id, context.scope.security_domain, problem_id),
        ).fetchone()
        require(current is not None, "BUSINESS_BINDING_REQUIRED")
        exact = ExactReference(
            resource_id=problem_id,
            revision_id=current["current_revision_id"],
            digest=current["digest"],
        )
        binding = self.work(c, context, exact)
        stored = c.execute(
            "SELECT invocation_id FROM authorization_admin.owned_business_admissions "
            "WHERE admission_id=%s",
            (binding.admission_id,),
        ).fetchone()
        row, account, now, expires, value, _, _ = self._source(
            c, context, stored["invocation_id"]
        )
        row["understanding_input_source"] = (
            self._selection(c, context, value)["selectedBusinessSource"]
            if supports_revision(self.selection, value.snapshot.adapter_revision)
            else value.input_source
        )
        row["owned_business_admission_id"] = binding.admission_id
        row["owned_business_record_digest"] = binding.record_digest
        return row, account, now, min(expires, binding.expires_at)
