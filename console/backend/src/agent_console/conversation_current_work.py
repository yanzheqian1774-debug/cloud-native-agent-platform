"""Current journal originator projection; no domain/execution permission.

All actor evidence is read from scoped persistent owner rows. Incoming state is
only a set of references, never an actor claim, role or continuation permission.
"""

from .private_conversation import ConversationError

VERSION = "conversation-current-work.v1"
RESERVED = frozenset({"currentWork", "canContinue", "originator", "actor"})


def _exists(c, table):
    return bool(c.execute("SELECT to_regclass(%s) t", (table,)).fetchone()["t"])


def _object(value):
    return value if isinstance(value, dict) else {}


def _identity(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def _message_actor(c, scope, conversation, identity):
    if not _identity(identity):
        return None
    row = c.execute(
        "SELECT m.author_id FROM private_conversation.messages m "
        "WHERE m.tenant_id=%s AND m.security_domain=%s AND "
        "m.conversation_id=%s AND m.message_id=%s AND NOT EXISTS(SELECT 1 "
        "FROM private_conversation.message_facts f WHERE f.tenant_id=m.tenant_id "
        "AND f.security_domain=m.security_domain AND "
        "f.conversation_id=m.conversation_id AND f.message_id=m.message_id)",
        (*scope, conversation, identity),
    ).fetchone()
    return row["author_id"] if row and _identity(row["author_id"]) else None


def _legacy_context_actor(c, scope, conversation, value):
    """Canonical old invocation admission identity; no permission renewal."""
    if not _exists(c, "authorization_admin.context_call_requests"):
        return None, False
    context_id = value.get("contextId")
    if not _identity(context_id):
        return None, False
    rows = c.execute(
        "SELECT subject_id,record FROM authorization_admin.context_call_requests "
        "WHERE tenant_id=%s AND security_domain=%s AND context_id=%s",
        (*scope, context_id),
    ).fetchall()
    if not rows:
        return None, False
    if len(rows) != 1:
        return None, True
    row = rows[0]
    record = _object(row.get("record"))
    actor = row.get("subject_id")
    if not (
        _identity(actor)
        and record.get("subject_id") == value.get("initiatingPrincipalId") == actor
        and record.get("context_id") == context_id
        and (record.get("tenant_id"), record.get("security_domain")) == scope
        and record.get("conversation_id") == conversation
        and value.get("scope") == list(scope)
        and _message_actor(c, scope, conversation, record.get("first_user_message_id"))
        == actor
    ):
        return None, True
    return actor, True


def _bound_problem_actor(c, scope, conversation, problem):
    """Read original context/Draft/human identity, never current call authority."""
    if not all(
        _exists(c, table)
        for table in (
            "authorization_admin.context_call_objects",
            "authorization_admin.context_call_requests",
            "draft_assistance.invocation_versions",
        )
    ):
        return None, False
    rows = c.execute(
        "SELECT o.context_id,o.invocation_id,r.subject_id,r.record "
        "FROM authorization_admin.context_call_objects o JOIN "
        "authorization_admin.context_call_requests r ON r.context_id=o.context_id "
        "AND r.tenant_id=o.tenant_id AND r.security_domain=o.security_domain "
        "WHERE o.tenant_id=%s AND o.security_domain=%s "
        "AND o.owner='BUSINESS_PROBLEM' AND o.resource_id=%s",
        (*scope, problem),
    ).fetchall()
    if not rows:
        return None, False
    if len(rows) != 1:
        return None, True
    row = rows[0]
    request = _object(row.get("record"))
    ctxid, inv = row.get("context_id"), row.get("invocation_id")
    subject = row.get("subject_id")
    if not all(_identity(v) for v in (ctxid, inv, subject)):
        return None, True
    stored = c.execute(
        "SELECT record FROM draft_assistance.invocation_versions "
        "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s "
        "ORDER BY aggregate_version DESC LIMIT 1",
        (*scope, inv),
    ).fetchone()
    value = _object(stored["record"] if stored else None)
    if not (
        request.get("context_id") == value.get("contextId") == ctxid
        and value.get("invocationId") == inv
        and request.get("subject_id") == value.get("initiatingPrincipalId") == subject
        and (request.get("tenant_id"), request.get("security_domain")) == scope
        and value.get("scope") == list(scope)
        and request.get("conversation_id") == conversation
        and value.get("state") == "SUCCEEDED"
        and value.get("resultKind") == "DRAFT_READY"
        and _message_actor(c, scope, conversation, request.get("first_user_message_id"))
        == subject
    ):
        return None, True
    meta = _object(value.get("conversationContext"))
    bound = _object(_object(meta.get("catalogueInputProvenance")).get("binding"))
    for actual in (meta.get("conversationId"), bound.get("conversation")):
        if actual is not None and actual != conversation:
            return None, True
    for actual in (meta.get("messageId"), bound.get("message")):
        if (
            actual is not None
            and _message_actor(c, scope, conversation, actual) != subject
        ):
            return None, True
    return subject, True


def projection(c, records, ctx, conversation, state, *, chat=None, root_message=None):
    """Same indexed owner connection; this is neither model nor work admission."""
    chat = chat or records.owned(c, ctx, conversation)
    scope = records.scope(ctx)
    actor, reason = None, "ORIGINATOR_UNVERIFIED"
    if state is None or state == {}:
        actor, reason = chat["owner_id"], "NO_CURRENT_WORK"
    elif isinstance(state, dict):
        actors, invalid = (
            [],
            any(
                state.get(key) is not None and not isinstance(state[key], dict)
                for key in ("draft", "planning", "problem")
            ),
        )
        for mid in [state.get("userMessageId"), root_message]:
            if mid is None:
                continue
            found = _message_actor(c, scope, conversation, mid)
            invalid |= found is None
            if found:
                actors.append(found)
        draft = state.get("draft") or {}
        identity = draft.get("invocationId") if isinstance(draft, dict) else None
        if identity:
            if not _identity(identity) or not _exists(
                c, "draft_assistance.invocation_versions"
            ):
                invalid = True
            else:
                row = c.execute(
                    "SELECT record FROM draft_assistance.invocation_versions "
                    "WHERE namespace=%s AND security_domain=%s AND invocation_id=%s "
                    "ORDER BY aggregate_version DESC LIMIT 1",
                    (*scope, identity),
                ).fetchone()
                record = _object(row["record"] if row else None)
                meta = _object(record.get("conversationContext"))
                bound = _object(
                    _object(meta.get("catalogueInputProvenance")).get("binding")
                )
                # Actual repository metadata, not a browser's draft actor field.
                actual_chat = meta.get("conversationId") or bound.get("conversation")
                actual_message = meta.get("messageId") or bound.get("message")
                found = record.get("initiatingPrincipalId")
                if (
                    record.get("scope") != list(scope)
                    or record.get("invocationId") != identity
                    or not _identity(found)
                    or (actual_chat and actual_chat != conversation)
                ):
                    invalid = True
                else:
                    actors.append(found)
                    request_actor, request_exists = _legacy_context_actor(
                        c, scope, conversation, record
                    )
                    invalid |= request_exists and request_actor != found
                    for original_chat in (
                        meta.get("conversationId"),
                        bound.get("conversation"),
                    ):
                        invalid |= (
                            original_chat is not None and original_chat != conversation
                        )
                    for original_message in (
                        meta.get("messageId"),
                        bound.get("message"),
                    ):
                        if original_message is not None:
                            invalid |= (
                                _message_actor(c, scope, conversation, original_message)
                                != found
                            )
                    if not actual_message and not actors[:-1]:
                        # Legacy invocations may predate conversationContext.
                        # Only the canonical request + original human proves it.
                        invalid |= request_actor != found
        planning = state.get("planning") or {}
        invocation = _object(planning).get("invocation")
        target = _object(invocation).get("target")
        invalid |= invocation is not None and not isinstance(invocation, dict)
        invalid |= target is not None and not isinstance(target, dict)
        planning_id = _object(
            _object(_object(planning).get("invocation")).get("target")
        ).get("invocation_id")
        if planning_id:
            if not _identity(planning_id) or not _exists(
                c, "workflow_planning.invocations"
            ):
                invalid = True
            else:
                row = c.execute(
                    "SELECT actor_id FROM workflow_planning.invocations WHERE "
                    "namespace=%s AND security_domain=%s AND invocation_id=%s",
                    (*scope, planning_id),
                ).fetchone()
                found = row["actor_id"] if row else None
                invalid |= not _identity(found)
                if _identity(found):
                    actors.append(found)
        problem = state.get("problem") or {}
        problem_id = (
            problem.get("business_problem_id") if isinstance(problem, dict) else None
        )
        if problem_id:
            if not _identity(problem_id):
                invalid = True
            else:
                bound_actor, bound_exists = _bound_problem_actor(
                    c, scope, conversation, problem_id
                )
                invalid |= bound_exists and bound_actor is None
                if bound_actor:
                    actors.append(bound_actor)
                row = None
                if _exists(c, "business_problem_authority.creator_receipts"):
                    row = c.execute(
                        "SELECT creator_principal_id FROM "
                        "business_problem_authority.creator_receipts "
                        "WHERE namespace=%s AND security_domain=%s "
                        "AND business_problem_id=%s",
                        (*scope, problem_id),
                    ).fetchone()
                if row:
                    creator = row["creator_principal_id"]
                    invalid |= not _identity(creator)
                    if _identity(creator):
                        actors.append(creator)
                elif not bound_exists:
                    invalid = True
        if not invalid and actors and len(set(actors)) == 1:
            actor, reason = actors[0], "CURRENT_WORK_OWNER"
    can_continue = bool(
        actor
        and actor == ctx.principal_id == chat["owner_id"]
        and not chat["archived_at"]
    )
    if chat["archived_at"]:
        reason = "CONVERSATION_ARCHIVED"
    elif actor and not can_continue:
        reason = "OTHER_WORK_ORIGINATOR"
    return {
        "version": VERSION,
        "canContinue": can_continue,
        "originator": {"principalId": actor} if actor else None,
        "reason": reason,
    }


def require_write(
    c, records, ctx, conversation, saved, incoming, *, chat=None, root_message=None
):
    """Check OLD persisted state first: incoming IDs cannot transfer its owner."""
    current = projection(
        c, records, ctx, conversation, saved, chat=chat, root_message=root_message
    )
    if not current["canContinue"]:
        raise ConversationError("CONVERSATION_CURRENT_WORK_READ_ONLY", 403)
    if RESERVED.intersection(incoming):
        raise ConversationError("CONVERSATION_WORK_AUTHORITY_FIELD_PROHIBITED", 422)
    proposed = projection(
        c, records, ctx, conversation, incoming, chat=chat, root_message=root_message
    )
    if saved and not proposed["originator"]:
        raise ConversationError("CONVERSATION_WORK_ORIGINATOR_UNVERIFIED", 403)
    if (
        proposed["originator"]
        and proposed["originator"]["principalId"] != ctx.principal_id
    ):
        raise ConversationError("CONVERSATION_WORK_ORIGINATOR_CHANGED", 403)
    # Unverifiable legacy initialization remains a private record, not a new
    # right: its GET is explicitly read-only and cannot auto-advance afterward.
    return proposed
