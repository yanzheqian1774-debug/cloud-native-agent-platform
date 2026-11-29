# ruff: noqa: E501 -- Exact owner SQL and wire-state constants.
"""Exact v5 source choice in the original chat; never a model-input rewrite."""

import copy

from psycopg.types.json import Jsonb

from .catalogue_invocation_provenance import restore
from .conversation_actions import reference
from .conversation_catalogue_input import REVISION, require
from .conversation_goal_selection import journal_for_invocation
from .conversation_source_input import read_selected
from .draft_assistance import DraftInvocationState, DraftResultKind
from .private_conversation import ConversationError, digest

VERSION = "catalogue-source-selection.v1"
INFERENCE_VERSION = "catalogue-source-selection.v2-inference"
DIALOGUE_REVISION = "v5-catalogue-dialogue"


def model_evidence(value):
    if value.snapshot and value.snapshot.adapter_revision == "v6-catalogue-multisource":
        return (
            "AS_SENT_MULTISOURCE_COMPARISON_AND_CANONICAL_DIALOGUE_NOT_NEW_SOURCE_BODY"
        )
    return (
        "AS_SENT_CATALOGUE_AND_CANONICAL_DIALOGUE_NOT_NEW_SOURCE_BODY"
        if value.snapshot and value.snapshot.adapter_revision == DIALOGUE_REVISION
        else "AS_SENT_CATALOGUE_METADATA_NOT_SOURCE_BODY"
    )


def supports_revision(selection, revision, admission=None):
    if revision in {REVISION, DIALOGUE_REVISION}:
        return True
    if revision == "v6-catalogue-multisource":
        if selection is None:
            from .catalogue_multisource_runtime import MultisourceReaderSpec

            if isinstance(admission, MultisourceReaderSpec):
                admission.check()
                return True
            return False
        from .catalogue_multisource_input import MultisourceMetadataPort
        from .catalogue_multisource_selection import MultisourceSourceSelection

        return isinstance(selection, MultisourceSourceSelection) and isinstance(
            selection.port, MultisourceMetadataPort
        )
    return False


def receipt(value, command, candidate, binding, goal, previous):
    return {
        "version": command["version"],
        "actor": binding["actor"],
        "tenant": binding["tenant"],
        "domain": binding["domain"],
        "conversation": binding["conversation"],
        "message": binding["message"],
        "goalId": goal,
        "requestKey": command["requestKey"],
        "requestDigest": digest(command),
        "invocationId": value.invocation_id,
        "aggregateVersion": value.aggregate_version,
        "terminalObservationId": value.terminal_observation_id,
        "frameDigest": command["frameDigest"],
        "candidateToken": candidate["token"],
        "selectedBusinessSource": {
            k: candidate[k] for k in ("source", "sourceContentDigest", "sourceSchema")
        },
        "modelInputSource": value.input_source,
        "modelEvidence": model_evidence(value),
        "previousSelectionDigest": previous,
        "journalVersionBefore": command["expectedJournalVersion"],
    }


def validate_journal(value, command, goal, journal):
    state = journal.get("state") or {}
    require(goal == command["expectedGoalId"], "CATALOGUE_GOAL_CHANGED")
    require(
        journal["version"] == command["expectedJournalVersion"],
        "CATALOGUE_JOURNAL_CHANGED",
    )
    require(
        state.get("phase") in {"UNDERSTAND", "CLARIFY", "CREATE"}
        and not any(
            state.get(k)
            for k in ("pending", "error", "problem", "planning", "run", "execution")
        )
        and (state.get("draft") or {}).get("invocationId") == value.invocation_id,
        "CATALOGUE_UNSTARTED_GOAL_REQUIRED",
    )
    previous = state.get("catalogueSelection")
    require(
        (previous or {}).get("recordDigest")
        == command["expectedPreviousSelectionDigest"],
        "CATALOGUE_SELECTION_CHANGED",
    )
    return state


class CatalogueSourceSelection:
    """Explicit opt-in owner; constructor performs no writes or registration."""

    versions = frozenset({VERSION, INFERENCE_VERSION})
    inference_version = INFERENCE_VERSION

    def __init__(self, port, actions):
        self.port, self.actions = port, actions
        self.service, self.records = port.service, port.access.records

    def _value(self, ctx, conversation, message, command):
        require(
            command["version"] in self.versions,
            "CATALOGUE_SELECTION_VERSION",
        )
        value = self.service.read(ctx, command["invocationId"]).invocation
        require(
            value.state is DraftInvocationState.SUCCEEDED
            and value.result_kind is DraftResultKind.DRAFT_READY
            and value.problem_id is None
            and value.input_source is None
            and value.snapshot is not None
            and value.snapshot.adapter_revision in {REVISION, DIALOGUE_REVISION}
            and value.aggregate_version == command["expectedInvocationVersion"],
            "CATALOGUE_READY_UNBOUND_RESULT_REQUIRED",
        )
        require(
            self.port.policy.permits(ctx, self.service.profile, self.port.clock()),
            "CATALOGUE_PURPOSE_CHANGED",
        )
        binding = restore(
            self.port,
            ctx,
            value,
            conversation=conversation,
            message=message,
            read_only=True,
        )
        require(
            binding.frame["frameDigest"] == command["frameDigest"]
            and binding.frame["purposePolicyDigest"] == self.port.policy.policy_digest,
            "CATALOGUE_FRAME_CHANGED",
        )
        matches = [
            item
            for item in binding.frame["candidates"]
            if item["token"] == command["candidateToken"]
        ]
        require(len(matches) == 1, "CATALOGUE_CANDIDATE_CHANGED")
        if value.snapshot.adapter_revision == DIALOGUE_REVISION:
            expected_relation = (
                "CURRENT_UNSTARTED_GOAL" if binding.dialogue["prior"] else "INDEPENDENT"
            )
            require(
                (value.conversation_route or {}).get("relation") == expected_relation
                and (value.conversation_route or {}).get("intent") == "TASK",
                "DIALOGUE_ORIGINAL_GOAL_CHANGED",
            )
        if command["version"] == self.inference_version:
            self._inference(value, binding, command)
        return value, binding, matches[0]

    def _inference(self, value, binding, command):
        require(
            value.snapshot.adapter_revision == DIALOGUE_REVISION
            and binding.frame["complete"]
            and not binding.frame["truncated"]
            and len(binding.frame["candidates"]) == 1,
            "DIALOGUE_AUTOMATIC_SELECTION_UNAVAILABLE",
        )
        decision = (value.conversation_route or {}).get("sourceDecision") or {}
        from .catalogue_dialogue_wire import INTENT_VERSION

        require(
            decision.get("version") == INTENT_VERSION
            and decision.get("decisionDigest") == command["sourceDecisionDigest"]
            and decision.get("decisionDigest")
            == digest({k: v for k, v in decision.items() if k != "decisionDigest"})
            and decision.get("intent")
            in {"AUTO_USE_EXPLICIT_UNIQUE", "AUTO_USE_RELEVANT_UNIQUE"}
            and decision.get("autoEligibility")
            in {
                "VERIFIED_UNIQUE_EXPLICIT_INFERENCE",
                "VERIFIED_UNIQUE_BUSINESS_INFERENCE",
            }
            and decision.get("token") == command["candidateToken"]
            and decision.get("frameDigest") == binding.frame["frameDigest"]
            and decision.get("dialogueDigest") == binding.dialogue["dialogueDigest"]
            and decision.get("basis") == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION"
            and command.get("basis") == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
            "DIALOGUE_AUTOMATIC_SELECTION_UNAVAILABLE",
        )

    def _saved(self, c, ctx, conversation, request_key):
        row = c.execute(
            "SELECT m.request_digest,f.facts FROM private_conversation.messages m "
            "JOIN private_conversation.message_facts f USING(tenant_id,security_domain,"
            "conversation_id,message_id) WHERE m.tenant_id=%s AND m.security_domain=%s "
            "AND m.conversation_id=%s AND m.request_key=%s",
            (
                *self.records.scope(ctx),
                conversation,
                "catalogue-selection:" + request_key,
            ),
        ).fetchone()
        if row:
            r = row["facts"].get("catalogueSelection")
            require(
                isinstance(r, dict)
                and r.get("version") in self.versions
                and r.get("actor") == ctx.principal_id
                and r.get("conversation") == conversation,
                "CATALOGUE_SELECTION_CHANGED",
            )
        return row

    def read(self, ctx, conversation, message, key):
        with self.records.connect() as c:
            self.records.owned(c, ctx, conversation)
            old = self._saved(c, ctx, conversation, key)
        require(old is not None, "CATALOGUE_SELECTION_NOT_FOUND")
        r = old["facts"]["catalogueSelection"]
        require(r["message"] == message, "CATALOGUE_CONTEXT_CHANGED")
        value = self.service.read(ctx, r["invocationId"]).invocation
        with self.records.connect() as c:
            self.records.owned(c, ctx, conversation)
            stored_selection(c, ctx, value, {"recordDigest": digest(r), "receipt": r})
        return {
            "selection": r,
            "recordDigest": digest(r),
            "replayed": True,
            "continuationState": "SOURCE_SELECTED_REQUIRES_EXISTING_BUSINESS_ADMISSION",
        }

    def apply(self, ctx, conversation, message, command):
        with self.records.connect() as c:
            self.records.owned(c, ctx, conversation)
            prior = self._saved(c, ctx, conversation, command["requestKey"])
        if prior:
            require(prior["request_digest"] == digest(command), "CATALOGUE_KEY_REUSED")
            return self.read(ctx, conversation, message, command["requestKey"])
        value, binding, candidate = self._value(ctx, conversation, message, command)

        def choose(call):
            c = call.connection
            require(
                self.port.policy.permits(ctx, self.service.profile, self.port.clock()),
                "CATALOGUE_PURPOSE_CHANGED",
            )
            # Keep the original purpose + exact READ gate in this same owner UoW.
            # All sent candidates, not only selected tokens, remain dependencies.
            for item in binding.frame["candidates"]:
                read_selected(
                    self.port.access.automation, call, item, frozen_binding=True
                )
            chat = self.records.owned(c, ctx, conversation, lock=True)
            old = self._saved(c, ctx, conversation, command["requestKey"])
            if old:
                require(
                    old["request_digest"] == digest(command), "CATALOGUE_KEY_REUSED"
                )
                r = old["facts"]["catalogueSelection"]
                require(r["message"] == message, "CATALOGUE_CONTEXT_CHANGED")
                return {
                    "selection": r,
                    "recordDigest": digest(r),
                    "replayed": True,
                    "continuationState": "SOURCE_SELECTED_REQUIRES_EXISTING_BUSINESS_ADMISSION",
                }
            # Original message association and Goal journal are resolved by owner.
            goal, journal = journal_for_invocation(
                c, self.records, ctx, value, lock=True
            )
            state = validate_journal(value, command, goal, journal)
            previous = state.get("catalogueSelection")
            if previous:
                prior_receipt = previous.get("receipt") or {}
                if prior_receipt.get("invocationId") == value.invocation_id:
                    stored_selection(c, ctx, value, previous)
                else:
                    require(
                        getattr(binding, "dialogue", {}).get("selection") == previous,
                        "DIALOGUE_PREVIOUS_SELECTION_CHANGED",
                    )
            if command["version"] == self.inference_version:
                business = getattr(self, "business_owner", None)
                require(
                    business is not None, "DIALOGUE_AUTOMATIC_SELECTION_UNAVAILABLE"
                )
                business._policy(c, ctx)
                business.policy.selected(candidate)
            from .context_call_admission import lock, request_row
            from .conversation_planning_admission import require_resolved_source

            lock(c, value.context_id)
            from .draft_assistance import DraftScope
            from .draft_assistance_postgres import PostgresDraftAssistanceRepository

            current = PostgresDraftAssistanceRepository._latest(
                c, DraftScope.from_context(ctx), value.invocation_id
            )
            require(
                current is not None
                and current.aggregate_version == value.aggregate_version
                and current.state is DraftInvocationState.SUCCEEDED
                and current.terminal_observation_id == value.terminal_observation_id
                and current.problem_id is None,
                "CATALOGUE_RESULT_CHANGED",
            )
            context_row = request_row(c, value.context_id)
            require(context_row is not None, "CATALOGUE_CONTEXT_CHANGED")
            require_resolved_source(c, context_row)
            # A created Problem / claimed context cannot be rebound by changing UI state.
            require(
                not c.execute(
                    "SELECT 1 FROM authorization_admin.context_call_objects "
                    "WHERE context_id=%s",
                    (value.context_id,),
                ).fetchone(),
                "CATALOGUE_UNSTARTED_GOAL_REQUIRED",
            )
            r = receipt(
                value,
                command,
                candidate,
                binding.frame["binding"],
                goal,
                command["expectedPreviousSelectionDigest"],
            )
            if command["version"] == self.inference_version:
                r.update(
                    basis="SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
                    sourceDecisionDigest=command["sourceDecisionDigest"],
                )
            rd = digest(r)
            next_state = copy.deepcopy(state)
            next_state["source"] = r["selectedBusinessSource"]
            next_state["catalogueSelection"] = {"recordDigest": rd, "receipt": r}
            # No inputSource replacement, CREATE dispatch, model request or auto-approval.
            facts = {
                "authorizationSource": reference(
                    "DRAFT",
                    {
                        "invocationId": value.invocation_id,
                        "contextId": value.context_id,
                        "turnId": value.turn_id,
                        "turnVersion": value.turn_version,
                    },
                ),
                "catalogueSelection": r,
            }
            self.actions.insert(
                c,
                ctx,
                chat,
                "catalogue-selection:" + command["requestKey"],
                "已更新本次资料选择。",
                "OWNER_RECEIPT",
                facts,
                digest(command),
            )
            if goal is not None:
                from .conversation_goal_slots import save

                saved = save(
                    c,
                    self.records,
                    ctx,
                    conversation,
                    goal,
                    journal["version"],
                    next_state,
                )
            else:
                changed = c.execute(
                    "UPDATE private_conversation.journeys SET version=version+1,"
                    "state=%s,updated_at=now() WHERE tenant_id=%s AND security_domain=%s "
                    "AND conversation_id=%s AND version=%s RETURNING version",
                    (
                        Jsonb(next_state),
                        *self.records.scope(ctx),
                        conversation,
                        journal["version"],
                    ),
                ).fetchone()
                if not changed:
                    raise ConversationError("JOURNEY_VERSION_CONFLICT")
                saved = {"version": changed["version"], "state": next_state}
            return {
                "selection": r,
                "recordDigest": rd,
                "journal": saved,
                "replayed": False,
                "continuationState": "SOURCE_SELECTED_REQUIRES_EXISTING_BUSINESS_ADMISSION",
            }

        return self.port.access.execute(ctx, conversation, choose)


def stored_selection(c, ctx, value, selection):
    """Verify the actual append-only fact, not a browser-authored journal object."""
    require(isinstance(selection, dict), "CATALOGUE_SELECTION_REQUIRED")
    r = selection.get("receipt")
    if isinstance(r, dict) and r.get("version") in {
        "catalogue-source-selection.v3-multisource",
        "catalogue-source-selection.v3-multisource-inference",
    }:
        from .catalogue_multisource_selection import (
            stored_selection as multisource_selection,
        )

        return multisource_selection(c, ctx, value, selection)
    require(
        isinstance(r, dict) and digest(r) == selection.get("recordDigest"),
        "CATALOGUE_SELECTION_CHANGED",
    )
    require(
        r.get("version") in {VERSION, INFERENCE_VERSION}
        and r.get("actor") == ctx.principal_id
        and r.get("tenant") == ctx.scope.tenant_id
        and r.get("domain") == ctx.scope.security_domain
        and r.get("invocationId") == value.invocation_id
        and r.get("modelInputSource") == value.input_source
        and r.get("terminalObservationId") == value.terminal_observation_id
        and r.get("frameDigest")
        == (value.conversation_route or {}).get("candidateFrameDigest")
        and r.get("modelEvidence") == model_evidence(value)
        and r.get("conversation")
        == (value.conversation_context or {}).get("conversationId")
        and r.get("message") == (value.conversation_context or {}).get("messageId"),
        "CATALOGUE_SELECTION_CHANGED",
    )
    if r.get("version") == INFERENCE_VERSION:
        decision = (value.conversation_route or {}).get("sourceDecision") or {}
        require(
            r.get("basis") == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION"
            and r.get("sourceDecisionDigest") == decision.get("decisionDigest")
            and decision.get("autoEligibility")
            in {
                "VERIFIED_UNIQUE_EXPLICIT_INFERENCE",
                "VERIFIED_UNIQUE_BUSINESS_INFERENCE",
            },
            "DIALOGUE_SELECTION_CHANGED",
        )
    from .owned_business_result_link import same_result_after_problem_link

    require(
        same_result_after_problem_link(
            c, ctx, value, r["aggregateVersion"], value.problem_id
        ),
        "CATALOGUE_RESULT_CHANGED",
    )
    row = c.execute(
        "SELECT f.facts,m.request_digest FROM private_conversation.messages m "
        "JOIN private_conversation.message_facts f USING(tenant_id,security_domain,"
        "conversation_id,message_id) WHERE m.tenant_id=%s AND m.security_domain=%s "
        "AND m.conversation_id=%s AND m.request_key=%s AND f.kind='OWNER_RECEIPT'",
        (
            ctx.scope.tenant_id,
            ctx.scope.security_domain,
            r["conversation"],
            "catalogue-selection:" + r["requestKey"],
        ),
    ).fetchone()
    require(
        row is not None
        and row["facts"].get("catalogueSelection") == r
        and row["request_digest"] == r["requestDigest"],
        "CATALOGUE_SELECTION_CHANGED",
    )
    proof = (value.conversation_context or {}).get("catalogueInputProvenance") or {}
    matches = [
        item
        for item in proof.get("candidates", [])
        if item.get("token") == r["candidateToken"]
    ]
    require(
        len(matches) == 1
        and {
            k: matches[0][k] for k in ("source", "sourceContentDigest", "sourceSchema")
        }
        == r["selectedBusinessSource"],
        "CATALOGUE_SELECTION_CHANGED",
    )
    return r
