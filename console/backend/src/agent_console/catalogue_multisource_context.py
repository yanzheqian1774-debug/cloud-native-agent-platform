"""Explicit v6 canonical reader; old profile history stays on its real service."""

import copy

from .catalogue_dialogue_context import (
    KEY as OLD_CONTEXT_KEY,
)
from .catalogue_dialogue_context import (
    DialogueContextReader,
    canonical_fact,
    human,
)
from .catalogue_dialogue_context import (
    validate_proof as old_validate,
)
from .catalogue_multisource_provenance import (
    CONTEXT_KEY,
    CONTEXT_VERSION,
    validate_context,
)
from .conversation_catalogue_input import require
from .conversation_goal_selection import goal_for_invocation, journal_for_message
from .conversation_relation_context import sealed_snapshot
from .draft_assistance import DraftInvocationState, DraftResultKind
from .draft_assistance_api import _payload
from .private_conversation import digest


class MultisourceContextReader(DialogueContextReader):
    """Same actual messages/Goal/settled facts, independently versioned48 inputs.

    service_for must be the normally configured exact profile READ dispatcher;
    a v6 registration must not substitute its profile for saved Model9 requests.
    """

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
        previous_proof = metadata.get(CONTEXT_KEY)
        if previous_proof is not None:
            validate_context(previous_proof, ctx)
        elif metadata.get(OLD_CONTEXT_KEY) is not None:
            previous_proof = metadata[OLD_CONTEXT_KEY]
            old_validate(previous_proof, ctx)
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
        from .catalogue_multisource_owner import any_dependencies

        _, inputs = any_dependencies(ctx, value)
        require(len(inputs) <= 48, "MULTISOURCE_DEPENDENCY_BOUND_EXCEEDED")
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
        validate_context(proof, ctx)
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
    def _proof(*args, **kwargs):
        proof = DialogueContextReader._proof(*args, **kwargs)
        proof["version"] = CONTEXT_VERSION
        proof["dialogueDigest"] = digest(
            {k: v for k, v in proof.items() if k != "dialogueDigest"}
        )
        return proof
