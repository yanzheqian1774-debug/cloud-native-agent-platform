"""Explicit inactive-by-default frame owner; no profile/route registration."""

from .catalogue_dialogue_context import human
from .catalogue_multisource_protocol import (
    PROTOCOL,
    REVISION,
    WIRE,
    MultisourcePurposePolicy,
    project,
)
from .catalogue_multisource_provenance import dependencies, validate_context
from .catalogue_multisource_reader import discover
from .conversation_catalogue_input import require
from .conversation_goal_selection import journal_for_message
from .draft_assistance import DraftScope
from .draft_assistance_authorization import read_grant
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .private_conversation import digest
from .workbench_business_problem import OwnerPrincipal


def any_dependencies(ctx, value):
    proof = (value.conversation_context or {}).get("catalogueInputProvenance") or {}
    if proof.get("version") == "catalogue-invocation-provenance.v3-multisource":
        return dependencies(ctx, value)
    # Explicit old dispatch is READ identity only, never a new v6 invocation or
    # purpose. Its original8/24 bounds/decoder remain the authoritative checks.
    if proof.get("version") in {
        "catalogue-invocation-provenance.v1",
        "catalogue-invocation-provenance.v2-dialogue",
    }:
        from .catalogue_derived_read import dependencies as old_dependencies

        return old_dependencies(ctx, value)
    require(False, "MULTISOURCE_PRIOR_VERSION_UNSUPPORTED")


class MultisourceFrameOwner:
    protocol = PROTOCOL

    def __init__(self, access, policy, service, *, clock, test_read_policy=None):
        require(
            isinstance(policy, MultisourcePurposePolicy), "MULTISOURCE_PURPOSE_REQUIRED"
        )
        require(
            (service.profile.adapter_revision, service.profile.output_schema_version)
            == (REVISION, WIRE),
            "MULTISOURCE_PROFILE_REQUIRED",
        )
        self.test_read_policy = test_read_policy
        self.access, self.policy, self.service, self.clock = (
            access,
            policy,
            service,
            clock,
        )

    def _recheck_context(self, call, proof, *, read_only=False, check_unclaimed=False):
        ctx, c = call.context, call.connection
        validate_context(proof, ctx)
        if not read_only:
            require(
                self.policy.permits(ctx, self.service.profile, self.clock()),
                "MULTISOURCE_PURPOSE_CHANGED",
            )
            goal, journal = journal_for_message(
                c, self.access.records, ctx, proof["conversationId"], proof["messageId"]
            )
            require(
                goal == proof["goalId"] and digest(journal) == proof["journalDigest"],
                "MULTISOURCE_JOURNAL_CHANGED",
            )
            state = journal.get("state") or {}
            require(
                not any(
                    state.get(k)
                    for k in (
                        "problem",
                        "planning",
                        "run",
                        "execution",
                        "confirmation",
                        "error",
                    )
                )
                and state.get("pending") in {None, "understanding"}
                and state.get("phase") in {None, "UNDERSTAND", "CLARIFY", "CREATE"},
                "MULTISOURCE_UNSTARTED_GOAL_REQUIRED",
            )
        if not read_only and check_unclaimed:
            claimed = c.execute(
                "SELECT 1 FROM conversation_goals.claimed_messages WHERE tenant_id=%s "
                "AND security_domain=%s AND conversation_id=%s AND messa"
                "ge_id=%s LIMIT 1",
                (
                    ctx.scope.tenant_id,
                    ctx.scope.security_domain,
                    proof["conversationId"],
                    proof["messageId"],
                ),
            ).fetchone()
            require(claimed is None, "MULTISOURCE_ORIGINAL_REQUEST_REQUIRES_READ")
        current = human(
            c, self.access.records, ctx, proof["conversationId"], proof["messageId"]
        )
        messages = [
            human(c, self.access.records, ctx, proof["conversationId"], mid)
            for mid in proof["userMessageIds"]
        ]
        require(
            digest(current) == proof["userMessageDigest"]
            and digest(messages) == proof["userMessagesDigest"],
            "MULTISOURCE_MESSAGE_CHANGED",
        )
        original = None
        for reference in proof["priorDrafts"]:
            value = PostgresDraftAssistanceRepository._latest(
                c, DraftScope.from_context(ctx), reference["invocationId"]
            )
            require(
                value is not None
                and value.state.value == "SUCCEEDED"
                and value.initiating_principal_id == ctx.principal_id
                and value.aggregate_version == reference["aggregateVersion"]
                and value.context_id == reference["contextId"]
                and value.turn_id == reference["turnId"]
                and value.turn_version == reference["turnVersion"]
                and value.profile_revision_id == reference["profileRevisionId"]
                and value.terminal_observation_id == reference["terminalObservationId"]
                and (value.conversation_route or {}).get("candidateFrameDigest")
                == reference["frameDigest"],
                "MULTISOURCE_PRIOR_CHANGED",
            )
            grant = read_grant(value)
            call.authority.require(
                OwnerPrincipal(
                    ctx.principal_id, ctx.scope.tenant_id, ctx.scope.security_domain
                ),
                grant.owner,
                grant.action,
                grant.exact_resource,
            )
            fact = c.execute(
                "SELECT facts FROM private_conversation.message_facts WH"
                "ERE tenant_id=%s AND security_domain=%s AND conversatio"
                "n_id=%s AND message_id=%s",
                (
                    ctx.scope.tenant_id,
                    ctx.scope.security_domain,
                    proof["conversationId"],
                    reference["factMessageId"],
                ),
            ).fetchone()
            require(
                fact is not None and digest(fact["facts"]) == reference["factDigest"],
                "MULTISOURCE_PRIOR_CHANGED",
            )
            if (
                proof["prior"]
                and reference["invocationId"] == proof["prior"]["invocationId"]
            ):
                require(reference == proof["prior"], "MULTISOURCE_PRIOR_CHANGED")
                original = value
        if proof["prior"]:
            require(original is not None, "MULTISOURCE_PRIOR_CHANGED")
            chat, inputs = any_dependencies(ctx, original)
            require(
                chat == proof["conversationId"] and inputs == proof["priorInputs"],
                "MULTISOURCE_PRIOR_CHANGED",
            )
            from .conversation_source_input import read_selected

            for item in inputs:
                read_selected(self.access.automation, call, item, frozen_binding=True)

    def prepare_frame(self, context, proof):
        """Read-only qualification; never restore grants from a read/GET."""
        return self._prepare(context, proof, recover=False)

    def prepare_for_new_turn(self, context, proof):
        """Explicit original understanding POST composition entry, no dispatch."""
        return self._prepare(context, proof, recover=True)

    def _prepare(self, context, proof, *, recover):
        validate_context(proof, context)

        def read(call):
            self._recheck_context(call, proof, check_unclaimed=True)
            call.connection.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (str(self.policy.statement_timeout_ms),),
            )
            from .catalogue_multisource_recovery import prepare_discovery_reads

            scoped_rows, scope_observation = None, None
            if recover:
                scoped_rows, scope_observation, _ = prepare_discovery_reads(
                    self.access.automation,
                    call,
                    self.test_read_policy,
                    limit=self.policy.maximum_scan_rows,
                    turn_key=[
                        proof["conversationId"],
                        proof["messageId"],
                        proof["journalDigest"],
                    ],
                )
            items, observed = discover(
                self.access.automation,
                call,
                self.policy,
                scoped_rows=scoped_rows,
                scope_observation=scope_observation,
            )
            reasons = list(observed.get("truncationReasons", []))
            for key, reason in (
                ("readEligibilityUnknownCount", "READ_ELIGIBILITY_UNKNOWN"),
                ("sourceUnavailableCount", "SOURCE_UNAVAILABLE"),
            ):
                if observed.get(key) and reason not in reasons:
                    reasons.append(reason)
            if observed["authorityState"] == "UNAVAILABLE":
                reasons.append("AUTHORITY_UNAVAILABLE")
            # Original context/prior revocation cannot become a usable QA frame.
            self._recheck_context(call, proof, check_unclaimed=True)
            return project(
                items,
                dict(
                    actor=context.principal_id,
                    tenant=context.scope.tenant_id,
                    domain=context.scope.security_domain,
                    conversation=proof["conversationId"],
                    message=proof["messageId"],
                    journalVersion=proof["journalVersion"],
                ),
                self.policy,
                scan_complete=observed["scanComplete"],
                authority_state=observed["authorityState"],
                scope_basis=observed.get("scopeBasis"),
                enumeration_coverage=observed.get("enumerationCoverage"),
                truncation_reasons=reasons,
            )

        return self.access.execute(context, proof["conversationId"], read)


def capabilities(app, context):
    from .test_subject_dispatch import (
        catalogue_input_for,
        configured_services,
        selection_for,
    )

    owner = (
        catalogue_input_for(app, context)
        if configured_services(app) is not None
        else getattr(app.state, "conversation_multisource_input", None)
    )
    if not isinstance(owner, MultisourceFrameOwner) or not owner.policy.enabled:
        return None
    from .catalogue_multisource_selection import MultisourceSourceSelection
    from .catalogue_selection_composition import selection_available

    selection = selection_for(app, context)
    selection_enabled = (
        isinstance(selection, MultisourceSourceSelection)
        and selection.port is owner
        and selection_available(app, context)
    )
    return dict(
        protocol=PROTOCOL,
        adapterRevision=REVISION,
        wireVersion=WIRE,
        observationVersion="catalogue-observation.v3-multisource",
        maximumCandidates=16,
        maximumDependencies=48,
        singleUnderstandingPerUserTurn=True,
        purposeScopeEligible=owner.policy.permits(
            context, owner.service.profile, owner.clock()
        ),
        sourceSelectionVersions=(
            [
                "catalogue-source-selection.v3-multisource",
                "catalogue-source-selection.v3-multisource-inference",
            ]
            if selection_enabled
            else []
        ),
        selectionEnabled=selection_enabled,
    )
