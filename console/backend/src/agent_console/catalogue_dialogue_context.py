# ruff: noqa: E501 -- Exact parameterized scoped owner SQL.
"""Canonical unstarted-goal dialogue, never browser-supplied prior model text."""

import copy

from .conversation_actions import reference
from .conversation_catalogue_input import require
from .conversation_goal_selection import goal_for_invocation, journal_for_message
from .conversation_relation_context import sealed_snapshot
from .draft_assistance import DraftInvocationState, DraftResultKind
from .draft_assistance_api import _payload
from .private_conversation import digest

VERSION = "catalogue-dialogue-context.v1"
KEY = "catalogueDialogueProvenance"
FIELDS = (
    "resultKind",
    "answer",
    "dataNeeds",
    "clarificationQuestion",
    "draft",
    "understanding",
)


def human(c, records, ctx, conversation, message):
    row = c.execute(
        "SELECT m.content,m.message_id,m.created_at FROM private_conversation.messages m WHERE "
        "m.tenant_id=%s AND m.security_domain=%s AND m.conversation_id=%s "
        "AND m.message_id=%s AND m.author_id=%s AND NOT EXISTS (SELECT 1 FROM "
        "private_conversation.message_facts f WHERE f.tenant_id=m.tenant_id AND "
        "f.security_domain=m.security_domain AND f.conversation_id=m.conversation_id "
        "AND f.message_id=m.message_id)",
        (*records.scope(ctx), conversation, message, ctx.principal_id),
    ).fetchone()
    require(
        row is not None
        and isinstance(row["content"], str)
        and 0 < len(row["content"]) <= 4000,
        "CATALOGUE_DIALOGUE_MESSAGE_INVALID",
    )
    stamp = row.get("created_at")
    require(
        stamp is not None and stamp.tzinfo is not None,
        "CATALOGUE_DIALOGUE_MESSAGE_INVALID",
    )
    return {
        "messageId": message,
        "text": row["content"],
        "createdAt": stamp.isoformat(),
    }


def canonical_fact(c, records, ctx, conversation, value, actual):
    rows = c.execute(
        "SELECT message_id,facts FROM private_conversation.message_facts WHERE "
        "tenant_id=%s AND security_domain=%s AND conversation_id=%s AND "
        "facts->>'assistantResponse'='true' AND facts#>>'{source,invocationId}'=%s LIMIT 2",
        (*records.scope(ctx), conversation, value.invocation_id),
    ).fetchall()
    require(len(rows) == 1, "CATALOGUE_DIALOGUE_PRIOR_UNAVAILABLE")
    row, source = rows[0], reference("DRAFT", actual)
    facts = row["facts"]
    require(
        facts.get("source") == source
        and facts.get("invokedBy") == ctx.principal_id
        and facts.get("state") == "SUCCEEDED"
        and facts.get("userMessageId")
        == (value.conversation_context or {}).get("messageId"),
        "CATALOGUE_DIALOGUE_PRIOR_CHANGED",
    )
    saved = facts.get("response") or {}
    require(
        facts.get("assistantResponse") is True
        and isinstance(facts.get("requestKey"), str)
        and 0 < len(facts["requestKey"]) <= 128
        and not facts.get("fixedCycleQuestion")
        and not facts.get("fixedCycleFocus")
        and saved.get("resultKind") == actual.get("resultKind")
        and saved.get("conversationRoute") == actual.get("conversationRoute"),
        "CATALOGUE_DIALOGUE_PRIOR_CHANGED",
    )
    if actual.get("reasonCode") != "RESULT_CONTENT_NOT_RETAINED":
        require(
            all(saved.get(k) == actual.get(k) for k in FIELDS),
            "CATALOGUE_DIALOGUE_PRIOR_CHANGED",
        )
    return {
        "messageId": row["message_id"],
        "source": source,
        "digest": digest(facts),
        "response": {
            **{k: copy.deepcopy(saved.get(k)) for k in FIELDS},
            "priorSourceInference": copy.deepcopy(saved.get("conversationRoute")),
        },
    }


class DialogueContextReader:
    """Sequential owner reads; no resource/model owner nested under another lock."""

    def __init__(self, records, service_for, *, allowed_profiles):
        self.records, self.service_for = records, service_for
        self.allowed_profiles = frozenset(allowed_profiles)

    def prepare(self, ctx, conversation, message):
        with self.records.connect() as c:
            goal, journal = journal_for_message(
                c, self.records, ctx, conversation, message
            )
            current_user = human(c, self.records, ctx, conversation, message)
            state = copy.deepcopy(journal.get("state") or {})
        require(
            not any(
                state.get(k)
                for k in ("problem", "planning", "execution", "run", "error")
            )
            and state.get("pending") in (None, "understanding")
            and state.get("phase") in (None, "UNDERSTAND", "CLARIFY", "CREATE"),
            "CATALOGUE_DIALOGUE_UNSTARTED_GOAL_REQUIRED",
        )
        prior_id = (state.get("draft") or {}).get("invocationId")
        if prior_id is None:
            snapshot = sealed_snapshot(
                conversation,
                message,
                None,
                {
                    "goal": None,
                    "scope": None,
                    "stage": "INITIAL_UNDERSTANDING",
                    "currentQuestion": None,
                },
                goal_id=goal,
            )
            snapshot["input"]["messageTimeBasis"] = {
                "createdAt": current_user["createdAt"],
                "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
            }
            proof = self._proof(
                ctx,
                conversation,
                message,
                goal,
                journal,
                current_user,
                root=message,
                prior=None,
                selection=None,
                messages=[current_user],
            )
            return snapshot, proof
        selected = self.service_for(ctx, prior_id)
        require(
            selected.profile.profile_revision_id in self.allowed_profiles,
            "CATALOGUE_DIALOGUE_PROFILE_UNAVAILABLE",
        )
        response = selected.read(ctx, prior_id)
        value = response.invocation
        require(
            value.initiating_principal_id == ctx.principal_id
            and value.state is DraftInvocationState.SUCCEEDED
            and value.result_kind
            in {
                DraftResultKind.DIRECT_ANSWER,
                DraftResultKind.DRAFT_READY,
                DraftResultKind.NEEDS_DATA,
                DraftResultKind.NEEDS_CLARIFICATION,
            }
            and value.problem_id is None
            and selected.repository.get_context_head(value.scope, value.context_id)
            == value,
            "CATALOGUE_DIALOGUE_PRIOR_UNAVAILABLE",
        )
        metadata = value.conversation_context or {}
        require(
            metadata.get("conversationId") == conversation
            and metadata.get("messageId") != message,
            "CATALOGUE_DIALOGUE_MESSAGE_CHANGED",
        )
        previous_proof = metadata.get(KEY)
        root = (
            previous_proof["rootMessageId"]
            if previous_proof
            else metadata.get("messageId")
        )
        ids = previous_proof["userMessageIds"] if previous_proof else [root]
        require(
            isinstance(ids, list)
            and 1 <= len(ids) < 32
            and message not in ids
            and len(set(ids)) == len(ids),
            "CATALOGUE_DIALOGUE_CHAIN_INVALID",
        )
        with self.records.connect() as c:
            observed_goal, observed = journal_for_message(
                c, self.records, ctx, conversation, message
            )
            require(
                observed_goal == goal
                and observed == journal
                and goal_for_invocation(c, ctx, value) == goal,
                "CATALOGUE_DIALOGUE_GOAL_CHANGED",
            )
            fact = canonical_fact(
                c, self.records, ctx, conversation, value, _payload(response)["result"]
            )
            messages = [human(c, self.records, ctx, conversation, mid) for mid in ids]
            # Actual previous source result must have settled; no UNKNOWN replacement.
            from .context_call_admission import request_row
            from .conversation_planning_admission import require_resolved_source

            row = request_row(c, value.context_id)
            require(
                row is not None
                and row["record"].get("conversation_id") == conversation
                and row["subject_id"] == ctx.principal_id,
                "CATALOGUE_DIALOGUE_PRIOR_CHANGED",
            )
            require_resolved_source(c, row)
        messages.append(current_user)
        require(
            sum(len(x["text"]) for x in messages) <= 12000,
            "CATALOGUE_DIALOGUE_CONTEXT_TOO_LARGE",
        )
        prior = {
            "invocationId": value.invocation_id,
            "aggregateVersion": value.aggregate_version,
            "contextId": value.context_id,
            "turnId": value.turn_id,
            "turnVersion": value.turn_version,
            "profileRevisionId": value.profile_revision_id,
            "terminalObservationId": value.terminal_observation_id,
            "factMessageId": fact["messageId"],
            "factDigest": fact["digest"],
            "frameDigest": (value.conversation_route or {}).get("candidateFrameDigest"),
        }
        selection = state.get("catalogueSelection")
        if selection is not None:
            from .catalogue_source_selection import stored_selection

            with self.records.connect() as c:
                stored_selection(c, ctx, value, selection)
        proof = self._proof(
            ctx,
            conversation,
            message,
            goal,
            journal,
            current_user,
            root=root,
            prior=prior,
            selection=selection,
            messages=messages,
        )
        from .catalogue_derived_read import dependencies

        _, inputs = dependencies(ctx, value)
        require(len(inputs) <= 16, "CATALOGUE_DIALOGUE_CONTEXT_TOO_LARGE")
        proof["priorInputs"] = copy.deepcopy(inputs)
        inherited = (previous_proof or {}).get("priorDrafts", [])
        proof["priorDrafts"] = [*copy.deepcopy(inherited), copy.deepcopy(prior)]
        require(
            len(proof["priorDrafts"]) <= 32
            and len({x["invocationId"] for x in proof["priorDrafts"]})
            == len(proof["priorDrafts"]),
            "CATALOGUE_DIALOGUE_CHAIN_INVALID",
        )
        proof["dialogueDigest"] = digest(
            {k: v for k, v in proof.items() if k != "dialogueDigest"}
        )
        return self.snapshot(
            conversation, message, proof, messages, fact["response"]
        ), proof

    def reconstruct(self, ctx, proof, *, read_only=False):
        validate_proof(proof, ctx)
        conversation, message = proof["conversationId"], proof["messageId"]
        with self.records.connect() as c:
            self.records.owned(c, ctx, conversation)
            messages = [
                human(c, self.records, ctx, conversation, mid)
                for mid in proof["userMessageIds"]
            ]
            require(
                digest(messages) == proof["userMessagesDigest"]
                and digest(messages[-1]) == proof["userMessageDigest"],
                "DIALOGUE_ORIGINAL_CONTEXT_UNAVAILABLE",
            )
            if not read_only:
                goal, journal = journal_for_message(
                    c, self.records, ctx, conversation, message
                )
                require(
                    goal == proof["goalId"]
                    and digest(journal) == proof["journalDigest"],
                    "DIALOGUE_JOURNAL_CHANGED",
                )
        prior = proof["prior"]
        if prior is None:
            result = sealed_snapshot(
                conversation,
                message,
                None,
                {
                    "goal": None,
                    "scope": None,
                    "stage": "INITIAL_UNDERSTANDING",
                    "currentQuestion": None,
                },
                goal_id=proof["goalId"],
            )
            result["input"]["messageTimeBasis"] = {
                "createdAt": messages[-1]["createdAt"],
                "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
            }
            return result
        service = self.service_for(ctx, prior["invocationId"])
        require(
            service.profile.profile_revision_id in self.allowed_profiles,
            "DIALOGUE_PROFILE_UNAVAILABLE",
        )
        response = service.read(ctx, prior["invocationId"])
        value = response.invocation
        require(
            value.aggregate_version == prior["aggregateVersion"]
            and value.context_id == prior["contextId"]
            and value.turn_id == prior["turnId"]
            and value.turn_version == prior["turnVersion"]
            and value.terminal_observation_id == prior["terminalObservationId"]
            and value.profile_revision_id == prior["profileRevisionId"]
            and value.initiating_principal_id == ctx.principal_id
            and value.state is DraftInvocationState.SUCCEEDED,
            "DIALOGUE_PRIOR_CHANGED",
        )
        with self.records.connect() as c:
            fact = canonical_fact(
                c, self.records, ctx, conversation, value, _payload(response)["result"]
            )
        require(
            fact["messageId"] == prior["factMessageId"]
            and fact["digest"] == prior["factDigest"],
            "DIALOGUE_ORIGINAL_CONTEXT_UNAVAILABLE",
        )
        return self.snapshot(conversation, message, proof, messages, fact["response"])

    @staticmethod
    def _proof(
        ctx,
        conversation,
        message,
        goal,
        journal,
        current_user,
        *,
        root,
        prior,
        selection,
        messages,
    ):
        value = {
            "version": VERSION,
            "actor": ctx.principal_id,
            "tenant": ctx.scope.tenant_id,
            "domain": ctx.scope.security_domain,
            "conversationId": conversation,
            "messageId": message,
            "goalId": goal,
            "journalVersion": journal["version"],
            "journeyKey": (journal.get("state") or {}).get("key"),
            "journalDigest": digest(journal),
            "userMessageDigest": digest(current_user),
            "userMessageIds": [x["messageId"] for x in messages],
            "userMessagesDigest": digest(messages),
            "rootMessageId": root,
            "prior": prior,
            "selection": copy.deepcopy(selection),
            "priorInputs": [],
            "priorDrafts": [],
        }
        value["dialogueDigest"] = digest(value)
        return value

    @staticmethod
    def snapshot(conversation, message, proof, messages, prior_response):
        target = {
            "kind": "UNDERSTANDING",
            **{
                k: proof["prior"][k]
                for k in (
                    "invocationId",
                    "contextId",
                    "turnId",
                    "turnVersion",
                    "aggregateVersion",
                )
            },
            "inputSourceDigest": digest(None),
            "journalVersion": proof["journalVersion"],
            "journeyKey": proof["journeyKey"],
            "dialogueDigest": proof["dialogueDigest"],
        }
        question = prior_response.get("clarificationQuestion") or "\n".join(
            prior_response.get("dataNeeds") or []
        )
        qa_context = (
            prior_response.get("resultKind") == "DIRECT_ANSWER"
            and proof["goalId"] is None
        )
        current = {
            "goal": None if qa_context else messages[0]["text"],
            "scope": None,
            "stage": "CONVERSATION_CONTINUATION"
            if qa_context
            else "UNSTARTED_GOAL_DIALOGUE",
            "currentQuestion": question or None,
            "currentQuestionType": "UNDERSTANDING" if question else None,
            "serverUserMessages": [
                {"id": "server-message:" + x["messageId"], "text": x["text"]}
                for x in messages[:-1]
            ],
            "messageTimeBasis": {
                "createdAt": messages[-1]["createdAt"],
                "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
            },
            "priorUnderstanding": {
                "kind": "SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION",
                **copy.deepcopy(prior_response),
            },
            "dialogueDigest": proof["dialogueDigest"],
        }
        if qa_context:
            target = {**target, "kind": "CONVERSATION_CONTEXT"}
        elif not question:
            # Source correction is a real current-goal relation, not a fake question.
            target = {**target, "kind": "UNSTARTED_GOAL"}
        require(
            len(str(current).encode()) <= 24000, "CATALOGUE_DIALOGUE_CONTEXT_TOO_LARGE"
        )
        return sealed_snapshot(
            conversation, message, target, current, goal_id=proof["goalId"]
        )


def validate_proof(proof, ctx):
    return validate_record_proof(
        proof,
        actor=ctx.principal_id,
        tenant=ctx.scope.tenant_id,
        domain=ctx.scope.security_domain,
    )


def validate_record_proof(proof, *, actor, tenant, domain):
    """Pure immutable evidence check; never establishes reader/command authority."""
    keys = {
        "version",
        "actor",
        "tenant",
        "domain",
        "conversationId",
        "messageId",
        "goalId",
        "journalVersion",
        "journeyKey",
        "journalDigest",
        "userMessageDigest",
        "userMessageIds",
        "userMessagesDigest",
        "rootMessageId",
        "prior",
        "selection",
        "priorInputs",
        "priorDrafts",
        "dialogueDigest",
    }
    require(
        isinstance(proof, dict) and set(proof) == keys and proof["version"] == VERSION,
        "DIALOGUE_PROVENANCE_INVALID",
    )
    require(
        proof["actor"] == actor
        and proof["tenant"] == tenant
        and proof["domain"] == domain,
        "DIALOGUE_SCOPE_CHANGED",
    )
    require(
        proof["dialogueDigest"]
        == digest({k: v for k, v in proof.items() if k != "dialogueDigest"}),
        "DIALOGUE_PROVENANCE_INVALID",
    )
    require(
        type(proof["journalVersion"]) is int
        and proof["journalVersion"] >= 0
        and isinstance(proof["userMessageIds"], list)
        and 1 <= len(proof["userMessageIds"]) <= 32
        and len(set(proof["userMessageIds"])) == len(proof["userMessageIds"])
        and proof["userMessageIds"][0] == proof["rootMessageId"]
        and proof["userMessageIds"][-1] == proof["messageId"]
        and isinstance(proof["priorInputs"], list)
        and len(proof["priorInputs"]) <= 16
        and isinstance(proof["priorDrafts"], list)
        and len(proof["priorDrafts"]) <= 32,
        "DIALOGUE_PROVENANCE_INVALID",
    )
    if proof["prior"] is None:
        require(
            proof["rootMessageId"] == proof["messageId"]
            and not proof["priorInputs"]
            and not proof["priorDrafts"]
            and proof["selection"] is None,
            "DIALOGUE_PROVENANCE_INVALID",
        )
    else:
        require(
            isinstance(proof["prior"], dict)
            and set(proof["prior"])
            == {
                "invocationId",
                "aggregateVersion",
                "contextId",
                "turnId",
                "turnVersion",
                "profileRevisionId",
                "terminalObservationId",
                "factMessageId",
                "factDigest",
                "frameDigest",
            },
            "DIALOGUE_PROVENANCE_INVALID",
        )
    return proof


def canonical_content(user, journal_version):
    """Actual current human message only; no client-claimed prior user history."""
    import json

    from .draft_assistance_policy import (
        V3_CONTEXT_VERSION,
        conversation_context_references,
    )

    result = json.dumps(
        {
            "schemaVersion": V3_CONTEXT_VERSION,
            "uiRevision": journal_version + 1,
            "messages": [{"id": "user:" + user["messageId"], "text": user["text"]}],
            "currentDraft": None,
            "previousUnderstanding": None,
            "previousQuestion": None,
            "previousAssistantResponse": None,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    conversation_context_references(result)
    return result
