"""Renew retained-response READ access; no execution or GET writes."""

from datetime import timedelta
from uuid import uuid4

from .authority_contracts import AuthorityError, ExactGrant, GrantDecision, GrantId
from .context_call_admission import lock, request_row
from .fixed_chat_grants import grants_on_connection
from .grant_administration_application import GrantRequestCommand
from .read_access_recovery import current
from .task_delegation import digest
from .task_identity_continuity import lock_owner_generation
from .test_resource_read_access import was_denied


def source_grant(c, context, source, *, policy=None, conversation=None):
    """Only canonical original-owner invocation records can establish a target."""
    if source.get("kind") != "DRAFT":
        return None
    row = c.execute(
        "SELECT record FROM draft_assistance.invocation_versions "
        "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s "
        "ORDER BY aggregate_version DESC LIMIT 1",
        (
            context.scope.tenant_id,
            context.scope.security_domain,
            source["invocationId"],
        ),
    ).fetchone()
    if (
        not row
        or row["record"]["initiatingPrincipalId"] != context.principal_id
        or any(
            row["record"][key] != source.get(key)
            for key in ("invocationId", "contextId", "turnId", "turnVersion")
        )
    ):
        raise AuthorityError("CONVERSATION_HISTORY_SOURCE_MISMATCH")
    if policy is not None:
        admitted = request_row(c, source["contextId"])
        if (
            not admitted
            or admitted["subject_id"] != context.principal_id
            or admitted["record"].get("conversation_id") != conversation
            or admitted["record"].get("owned_understanding_policy_digest")
            != policy.understanding_policy_digest
        ):
            raise AuthorityError("CONVERSATION_HISTORY_SOURCE_MISMATCH")
        policy.require_record(c, context, admitted)
    return ExactGrant(
        "DRAFT_ASSISTANCE",
        "READ_DRAFT_ASSISTANCE_INVOCATION",
        "draft-assistance:invocation:" + source["invocationId"],
    )


def retained_policy(service, c, source, *, general, catalogue=None):
    """Choose only an explicitly configured policy matching the saved context."""
    if source.get("kind") != "DRAFT":
        return None
    row = request_row(c, source.get("contextId"))
    recorded = (row or {}).get("record", {}).get("owned_understanding_policy_digest")
    if not recorded:
        if general:
            raise AuthorityError("CONVERSATION_HISTORY_SOURCE_MISMATCH")
        return None
    for candidate in (
        service,
        getattr(service, "conversation_relation", None),
        *getattr(service, "retained_conversation_relations", ()),
        *(
            getattr(getattr(member, "authorization", None), "context_admission", None)
            for member in (
                (catalogue, *getattr(catalogue, "retained_catalogue_services", ()))
            )
            if member is not None
        ),
    ):
        if (
            candidate is not None
            and candidate.experience is not None
            and candidate.experience.understanding_policy_digest == recorded
        ):
            return candidate
    raise AuthorityError("CONVERSATION_HISTORY_SOURCE_MISMATCH")


def failed_journey_sources(
    c, records, context, conversation, *, message_id=None, request_key=None
):
    """Recover only saved exact pending requests, including explicit Goal journals."""
    from .conversation_goal_selection import journal_for_message, journal_relation
    from .private_conversation import digest as request_digest

    present = c.execute(
        "SELECT to_regclass('private_conversation.journeys') legacy, "
        "to_regclass('conversation_goals.journals') goals, "
        "to_regclass('draft_assistance.idempotency_claims') claims, "
        "to_regclass('draft_assistance.invocation_versions') versions, "
        "to_regclass('draft_provider_budget.reservations') reservations, "
        "to_regclass('contextual_resource_use.uses') uses, "
        "to_regclass('contextual_resource_use.operations') operations"
    ).fetchone()
    if (
        not present
        or not (present["legacy"] or present["goals"])
        or any(
            not present[k]
            for k in ("claims", "versions", "reservations", "uses", "operations")
        )
    ):
        return []
    relation = journal_relation(c)  # Fixed server-owned relation, never caller SQL.
    rows = c.execute(
        f"SELECT state FROM {relation} j WHERE tenant_id=%s AND security_domain=%s "
        "AND conversation_id=%s AND state->>'phase'='UNDERSTAND' "
        "AND state->>'pending'='understanding' "
        "AND (%s::text IS NULL OR state->>'userMessageId'=%s) LIMIT 65",
        (*records.scope(context), conversation, message_id, message_id),
    ).fetchall()
    if len(rows) > 64:
        return []
    sources = []
    for row in rows:
        state = row["state"] or {}
        message = state.get("userMessageId")
        messages = state.get("messages")
        if (
            state.get("phase") != "UNDERSTAND"
            or state.get("pending") != "understanding"
            or not isinstance(message, str)
            or not isinstance(messages, list)
            or not messages
            or messages[-1].get("id") != "user:" + message
            or not isinstance(state.get("key"), str)
        ):
            continue
        saved_key = state["key"] + ":draft:" + str(len(messages))
        retry = state.get("understandingRetry")
        if retry is not None:
            if type(retry) is not int or retry < 0:
                continue
            if retry:
                saved_key += ":retry:" + str(retry)
        if not 1 <= len(saved_key) <= 128 or (
            request_key is not None and saved_key != request_key
        ):
            continue
        goal, journal = journal_for_message(c, records, context, conversation, message)
        if journal.get("state") != state:
            continue
        key = "conversation:" + request_digest([conversation, message, saved_key])
        claim = c.execute(
            "SELECT invocation_id FROM draft_assistance.idempotency_claims "
            "WHERE namespace=%s AND security_domain=%s AND initiating_principal_id=%s "
            "AND action='REQUEST_DRAFT_ASSISTANCE' AND scoped_idempotency_key=%s",
            (*records.scope(context), context.principal_id, key),
        ).fetchone()
        if not claim:
            continue
        latest = c.execute(
            "SELECT record FROM draft_assistance.invocation_versions "
            "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s "
            "ORDER BY aggregate_version DESC LIMIT 1",
            (*records.scope(context), claim["invocation_id"]),
        ).fetchone()
        if latest is None:
            continue
        record = latest["record"]
        metadata = record.get("conversationContext") or {}
        if (
            record.get("scopedIdempotencyKey") != key
            or metadata.get("conversationId") != conversation
            or metadata.get("messageId") != message
            or metadata.get("goalId") != goal
        ):
            continue
        # Only this registered catalogue owner has the immutable prepare-failure
        # contract. Other/older records continue through the existing facts path.
        proof = metadata.get("catalogueMultisourceContext") or metadata.get(
            "catalogueDialogueProvenance"
        )
        if not isinstance(proof, dict) or proof.get("version") not in {
            "catalogue-multisource-context.v1",
            "catalogue-dialogue-context.v1",
        }:
            continue
        from .catalogue_multisource_claim import never_dispatched_failure

        if never_dispatched_failure(
            c, context, {"invocation_id": claim["invocation_id"], "record": record}
        ):
            sources.append(
                {
                    "kind": "DRAFT",
                    **{
                        k: record[k]
                        for k in ("invocationId", "contextId", "turnId", "turnVersion")
                    },
                }
            )
    return sources


def prepare(
    service, records, context, conversation, c, *, catalogue=None, test_read_policy=None
):
    policy = service.experience
    if policy is None or policy.document.historyReadEnabled is not True:
        return {"available": False, "items": []}
    # Match the normal owner order: governance before account/session/local locks.
    # All authorization reads below reuse this transaction rather than borrowing
    # another slot while the history request holds an authority-pool connection.
    lock_owner_generation(c)
    # This is the current business eligibility window, not the old 8h call lease.
    _, now, lifetime = policy._require(service, c, context)
    general = conversation not in policy.document.conversations
    if general and not policy.document.ownedConversationUnderstanding:
        return {"available": False, "items": []}
    owned = records.owned(c, context, conversation, lock=True)
    if owned["owner_id"] != context.principal_id:
        raise AuthorityError("CONVERSATION_HISTORY_SCOPE_DENIED")
    facts = c.execute(
        "SELECT facts FROM private_conversation.message_facts WHERE tenant_id=%s "
        "AND security_domain=%s AND conversation_id=%s ORDER BY message_id",
        (context.scope.tenant_id, context.scope.security_domain, conversation),
    ).fetchall()
    targets = {}
    catalogue_sources = []
    for fact in facts:
        for key in ("source", "authorizationSource"):
            source = fact["facts"].get(key)
            if not source:
                continue
            selected = retained_policy(
                service, c, source, general=general, catalogue=catalogue
            )
            selected_policy = selected.experience if selected else None
            if selected:
                selected_policy._require(selected, c, context)
            grant = source_grant(
                c, context, source, policy=selected_policy, conversation=conversation
            )
            if grant:
                targets[grant] = selected_policy or policy
                for member in (
                    catalogue,
                    *getattr(catalogue, "retained_catalogue_services", ()),
                ):
                    if member is not None and selected is getattr(
                        getattr(member, "authorization", None),
                        "context_admission",
                        None,
                    ):
                        catalogue_sources.append((member, source))
                        break
    # Failed-before-dispatch requests have no assistant message facts. They still
    # need the same normal prior-READ renewal; this branch grants no new use.
    for source in failed_journey_sources(c, records, context, conversation):
        selected = retained_policy(
            service, c, source, general=general, catalogue=catalogue
        )
        selected_policy = selected.experience if selected else None
        if selected:
            selected_policy._require(selected, c, context)
        grant = source_grant(
            c, context, source, policy=selected_policy, conversation=conversation
        )
        if grant:
            targets[grant] = selected_policy or policy

    from .conversation_work_history import targets as work_targets

    work_reads = work_targets(service, records, c, context, conversation)
    targets.update({grant: policy for grant in work_reads})
    grants = service.delegation.grants
    from .catalogue_history_access import recover_inputs

    input_results = []
    grouped = {}
    for member, source in catalogue_sources:
        grouped.setdefault(member, []).append(source)
    for member, sources in grouped.items():
        input_results.extend(
            recover_inputs(
                c, context, conversation, member, sources, test_read_policy, grants
            )
        )
    bound = grants_on_connection(grants, c)
    results = []
    for grant in sorted(targets, key=lambda g: g.exact_resource):
        policy = targets[grant]
        lock(c, "history-read:" + context.principal_id + ":" + grant.exact_resource)
        state = current(bound, context, (grant,))
        if state == "UNAVAILABLE":
            raise AuthorityError("AUTHORITY_STORAGE_UNAVAILABLE")
        if state == "REVOKED" or was_denied(c, context, grant):
            results.append({"state": "REVOKED" if state == "REVOKED" else "DENIED"})
            continue
        if state == "EFFECTIVE":
            results.append({"state": state})
            continue
        prior = c.execute(
            "SELECT g.grant_id,r.purpose FROM authorization_admin.grants g "
            "JOIN authorization_admin.grant_requests r USING(request_id) "
            "WHERE g.tenant_id=%s "
            "AND g.security_domain=%s AND g.subject_principal_id=%s AND g.owner=%s "
            "AND g.action=%s AND g.exact_resource=%s "
            "ORDER BY g.created_at DESC,g.grant_id "
            "LIMIT 1",
            (
                context.scope.tenant_id,
                context.scope.security_domain,
                context.principal_id,
                grant.owner,
                grant.action,
                grant.exact_resource,
            ),
        ).fetchone()
        if not prior:
            results.append({"state": "NO_PRIOR_READ"})
            continue
        if (
            not bound.target_validator
            or not bound.target_validator.is_known_exact_target(
                context, grant, connection=c
            )
        ):
            raise AuthorityError("CONVERSATION_HISTORY_TARGET_UNAVAILABLE")
        key = "conversation-history:" + digest(
            [
                policy.history_policy_digest,
                conversation,
                grant.exact_resource,
                prior["grant_id"],
            ]
        )
        request = bound.submit_request(
            context,
            GrantRequestCommand(
                prior["purpose"] if grant in work_reads else "PROBLEM_DRAFT_ASSISTANCE",
                (grant,),
                key,
            ),
        )
        if request.status.value != "PENDING":
            results.append({"state": request.status.value})
            continue
        decision = GrantDecision(
            "grant-decision-" + uuid4().hex,
            request.request_id,
            "policy:f3-conversation-history-read",
            conversation,
            True,
            "RETAINED_CONVERSATION_READ",
            "POLICY",
            policy.history_policy_digest,
            grants.generation.policy_version,
            "f3-history-read:" + conversation,
            now,
        )
        c.execute(
            "INSERT INTO authorization_admin.grant_decisions "
            "(decision_id,request_id,issuer_principal_id,issuer_meta_decision_id,"
            "approved,reason_category,basis_type,basis_reference_digest,policy_version,"
            "audit_source,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                decision.decision_id,
                request.request_id,
                decision.issuer_principal_id,
                conversation,
                True,
                decision.reason_category,
                "POLICY",
                policy.history_policy_digest,
                decision.policy_version,
                decision.audit_source,
                now,
            ),
        )
        expiry = min(lifetime, now + timedelta(hours=8))
        service.repository._insert_grant(
            c,
            GrantId("grant-" + uuid4().hex),
            request,
            decision,
            grant,
            now,
            expiry,
            grants.recovery_epoch,
        )
        c.execute(
            "UPDATE authorization_admin.grant_requests SET state='APPROVED',"
            "aggregate_version=aggregate_version+1,decided_at=%s WHERE request_id=%s",
            (now, request.request_id),
        )
        service.repository._audit(
            c,
            event_type="CONVERSATION_HISTORY_READ_GRANTED",
            actor_id=decision.issuer_principal_id,
            outcome="APPROVED",
            reason="RETAINED_CONVERSATION_READ",
            occurred_at=now,
            scope=context.scope,
            subject_id=request.request_id,
            generation=grants.generation.generation,
            recovery_epoch=grants.recovery_epoch,
        )
        results.append({"state": "APPROVED", "expiresAt": expiry.isoformat()})
    return {"available": True, "items": [*results, *input_results]}


def install_history_access(service, authorizer, *, catalogue=None):
    from fastapi import Request
    from pydantic import BaseModel, ConfigDict, Field

    class PrepareHistory(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class PrepareTaskHistory(BaseModel):
        model_config = ConfigDict(extra="forbid")
        afterConversationId: str | None = Field(
            default=None, min_length=1, max_length=200
        )

    def install(app, authenticate, require_csrf, boundary_policy):
        def exact_owners(context):
            from .test_subject_dispatch import configured_services

            registry = configured_services(app)
            if registry is None:
                return service, catalogue
            leaf = registry.for_context(context)
            return leaf.root.authorization.context_admission, leaf.current

        def history_available(context):
            owner, _ = exact_owners(context)
            return bool(
                owner.experience
                and owner.experience.document.historyReadEnabled is True
                and owner.experience.matches(context)
            )

        app.state.conversation_history_access_available = history_available

        @app.post("/api/workbench/v1/current-work/history-access")
        def prepare_task_history(request: Request, spec: PrepareTaskHistory):
            from .current_work_history_access import prepare_directory

            session, context = authenticate(request)
            require_csrf(request, session)
            actions = getattr(app.state, "conversation_actions", None)
            if actions is None or request.query_params:
                raise AuthorityError("CONVERSATION_HISTORY_UNAVAILABLE")
            actual_service, _ = exact_owners(context)
            return {
                "result": prepare_directory(
                    actual_service,
                    actions.records,
                    authorizer,
                    context,
                    spec.afterConversationId,
                )
            }

        @app.post("/api/workbench/v1/conversations/{conversation}/history-access")
        def prepare_history(conversation: str, request: Request, spec: PrepareHistory):
            session, context = authenticate(request)
            require_csrf(request, session)
            actions = getattr(app.state, "conversation_actions", None)
            if actions is None or request.query_params:
                raise AuthorityError("CONVERSATION_HISTORY_UNAVAILABLE")
            actual_service, actual_catalogue = exact_owners(context)
            with (
                authorizer.controller.protected_request(),
                actual_service.repository.connection_scope() as c,
            ):
                return {
                    "result": prepare(
                        actual_service,
                        actions.records,
                        context,
                        conversation,
                        c,
                        catalogue=actual_catalogue,
                        test_read_policy=getattr(
                            app.state, "test_resource_read_policy", None
                        ),
                    )
                }

    return install
