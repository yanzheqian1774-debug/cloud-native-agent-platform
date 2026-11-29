"""Normal v6 POST binding; exact current READ, no client resource discovery input."""

import copy

from psycopg import OperationalError

from .authority_contracts import AuthorityError
from .catalogue_dialogue_context import canonical_content, human
from .catalogue_dialogue_input import DialogueBinding
from .catalogue_multisource_owner import MultisourceFrameOwner
from .catalogue_multisource_protocol import project, validate_frame
from .conversation_catalogue_input import ConversationCatalogueInput, identity, require
from .plan_suggestion_domain import PlanningError
from .private_conversation import ConversationError, digest


def bind_snapshot(snapshot, frame, proof):
    snapshot = copy.deepcopy(snapshot)
    snapshot["input"].update(
        catalogueFrameDigest=frame["frameDigest"],
        dialogueDigest=proof["dialogueDigest"],
        dialoguePrior=proof["prior"] is not None,
        dialogueUserMessageIds=[
            "server-message:" + x for x in proof["userMessageIds"][:-1]
        ]
        + ["user:" + proof["messageId"]],
        dialogueUserMessageDigest=proof["userMessageDigest"],
    )
    snapshot["contextDigest"] = digest(
        dict(
            snapshot=snapshot["contextDigest"],
            catalogue=frame["frameDigest"],
            dialogue=proof["dialogueDigest"],
        )
    )
    return snapshot


class MultisourceMetadataPort(MultisourceFrameOwner, ConversationCatalogueInput):
    def __init__(self, access, policy, service, reader, *, clock, test_read_policy):
        super().__init__(
            access, policy, service, clock=clock, test_read_policy=test_read_policy
        )
        self.reader = reader

    def prepare(self, context, conversation, message):
        snapshot, proof = self.reader.prepare(context, conversation, message)
        try:
            frame = self.prepare_for_new_turn(context, proof)
        except (
            AuthorityError,
            PlanningError,
            ConversationError,
            OperationalError,
            OSError,
        ):
            # Metadata failure is not proof of an empty corpus. Re-prove the
            # actual actor/purpose/unclaimed Goal outside the rolled-back UoW;
            # only a source-independent answer may then succeed in one call.
            self.access.execute(
                context,
                conversation,
                lambda call: self._recheck_context(call, proof, check_unclaimed=True),
            )
            frame = project(
                [],
                identity(context, conversation, message, proof["journalVersion"]),
                self.policy,
                status="UNAVAILABLE",
                scan_complete=False,
                authority_state="UNAVAILABLE",
                truncation_reasons=["AUTHORITY_UNAVAILABLE"],
            )
        with self.access.records.connect() as c:
            user = human(c, self.access.records, context, conversation, message)
        require(
            digest(user) == proof["userMessageDigest"], "MULTISOURCE_MESSAGE_CHANGED"
        )
        return DialogueBinding(
            self,
            context,
            frame,
            bind_snapshot(snapshot, frame, proof),
            proof,
            canonical_content(user, proof["journalVersion"]),
        )

    def recheck_context(self, call, proof, *, read_only=False):
        return self._recheck_context(call, proof, read_only=read_only)

    def recheck(self, binding, selected, *, all_inputs=False):
        from .conversation_source_input import read_selected

        frame = validate_frame(binding.frame)
        ctx, key = binding.context, frame["binding"]
        require(
            self.policy.permits(ctx, self.service.profile, self.clock()),
            "MULTISOURCE_PURPOSE_CHANGED",
        )
        require(
            key
            == identity(ctx, key["conversation"], key["message"], key["journalVersion"])
            and frame["purposePolicyDigest"] == self.policy.policy_digest,
            "MULTISOURCE_CONTEXT_CHANGED",
        )
        require(
            len(selected) <= (16 if all_inputs else 2)
            and len(set(selected)) == len(selected),
            "MULTISOURCE_SUGGESTION_INVALID",
        )
        candidates = {x["token"]: x for x in frame["candidates"]}

        def read(call):
            self.recheck_context(call, binding.dialogue)
            for token in selected:
                require(token in candidates, "MULTISOURCE_SUGGESTION_INVALID")
                read_selected(
                    self.access.automation, call, candidates[token], frozen_binding=True
                )

        self.access.execute(ctx, key["conversation"], read)
        return [
            dict(
                token=t,
                frameDigest=frame["frameDigest"],
                state="CURRENT_READ_VERIFIED",
                source=candidates[t]["source"],
                sourceContentDigest=candidates[t]["sourceContentDigest"],
            )
            for t in selected
        ]
