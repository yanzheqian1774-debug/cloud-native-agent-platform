"""One new user turn, canonical goal context and bounded authorized metadata."""

import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .catalogue_dialogue_context import DialogueContextReader, human
from .catalogue_dialogue_protocol import REVISION, WIRE, DialoguePurposePolicy, project
from .conversation_catalogue_input import ConversationCatalogueInput, identity, require
from .conversation_goal_selection import journal_for_message
from .draft_assistance import DraftAssistanceError
from .private_conversation import digest


@dataclass(frozen=True)
class DialogueBinding:
    port: object
    context: object
    frame: dict
    snapshot: dict
    dialogue: dict
    content: str = field(repr=False)


class DialogueMetadataPort(ConversationCatalogueInput):
    protocol = "catalogue-dialogue.v1"

    def __init__(
        self,
        access,
        policy,
        service,
        reader: DialogueContextReader,
        *,
        clock=lambda: datetime.now(UTC),
    ):
        require(isinstance(policy, DialoguePurposePolicy), "DIALOGUE_PURPOSE_REQUIRED")
        require(
            (service.profile.adapter_revision, service.profile.output_schema_version)
            == (REVISION, WIRE),
            "DIALOGUE_PROFILE_REQUIRED",
        )
        self.access, self.policy, self.service, self.reader, self.clock = (
            access,
            policy,
            service,
            reader,
            clock,
        )

    def prepare(self, ctx, conversation, message):
        from .conversation_sources import sources

        require(
            self.policy.permits(ctx, self.service.profile, self.clock()),
            "DIALOGUE_PURPOSE_CHANGED",
        )
        snapshot, proof = self.reader.prepare(ctx, conversation, message)
        base = identity(ctx, conversation, message, proof["journalVersion"])

        def read(call):
            call.connection.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (str(self.policy.statement_timeout_ms),),
            )
            self.recheck_context(call, proof)
            observation = {"registeredSchemaScan": True}
            items = sources(
                self.access.automation,
                call,
                catalogue_limit=self.policy.maximum_scan_rows + 1,
                # statement_timeout bounds each SQL, not the whole authorized
                # catalogue. Row count remains separately bounded; expensive
                # unrelated member scans must not choose an arbitrary prefix.
                catalogue_observation=observation,
            )
            self.recheck_context(call, proof)
            frame = project(
                items,
                base,
                self.policy,
                complete=bool(
                    observation.get("scanComplete")
                    and not observation.get("scanLimitReached")
                ),
            )
            if observation.get("scanLimitReached"):
                frame["truncated"] = True
                frame["complete"] = False
                frame["frameDigest"] = digest(
                    {k: v for k, v in frame.items() if k != "frameDigest"}
                )
            return frame

        try:
            frame = self.access.execute(ctx, conversation, read)
        except DraftAssistanceError:
            raise
        except Exception:
            frame = project([], base, self.policy, status="UNAVAILABLE", complete=False)
        snapshot = copy.deepcopy(snapshot)
        snapshot["input"].update(
            catalogueFrameDigest=frame["frameDigest"],
            dialogueDigest=proof["dialogueDigest"],
            dialoguePrior=proof["prior"] is not None,
            dialogueUserMessageIds=[
                "server-message:" + x for x in proof["userMessageIds"][:-1]
            ]
            + ["user:" + message],
            dialogueUserMessageDigest=proof["userMessageDigest"],
        )
        snapshot["contextDigest"] = digest(
            {
                "snapshot": snapshot["contextDigest"],
                "catalogue": frame["frameDigest"],
                "dialogue": proof["dialogueDigest"],
            }
        )
        from .catalogue_dialogue_context import canonical_content

        with self.access.records.connect() as c:
            current_user = human(c, self.access.records, ctx, conversation, message)
        require(
            digest(current_user) == proof["userMessageDigest"],
            "DIALOGUE_MESSAGE_CHANGED",
        )
        return DialogueBinding(
            self,
            ctx,
            frame,
            snapshot,
            proof,
            canonical_content(current_user, proof["journalVersion"]),
        )

    def recheck_context(self, call, proof, *, read_only=False):
        from .catalogue_derived_read import dependencies
        from .catalogue_dialogue_context import validate_proof
        from .conversation_source_input import read_selected
        from .draft_assistance import DraftScope
        from .draft_assistance_postgres import PostgresDraftAssistanceRepository

        validate_proof(proof, call.context)
        c, ctx = call.connection, call.context
        if not read_only:
            require(
                self.policy.permits(ctx, self.service.profile, self.clock()),
                "DIALOGUE_PURPOSE_CHANGED",
            )
            goal, journal = journal_for_message(
                c, self.access.records, ctx, proof["conversationId"], proof["messageId"]
            )
            require(
                goal == proof["goalId"] and digest(journal) == proof["journalDigest"],
                "DIALOGUE_JOURNAL_CHANGED",
            )
        current = human(
            c, self.access.records, ctx, proof["conversationId"], proof["messageId"]
        )
        require(
            digest(current) == proof["userMessageDigest"], "DIALOGUE_MESSAGE_CHANGED"
        )
        messages = [
            human(c, self.access.records, ctx, proof["conversationId"], mid)
            for mid in proof["userMessageIds"]
        ]
        require(
            digest(messages) == proof["userMessagesDigest"], "DIALOGUE_MESSAGE_CHANGED"
        )
        prior = proof["prior"]
        if prior:
            value = PostgresDraftAssistanceRepository._latest(
                c, DraftScope.from_context(ctx), prior["invocationId"]
            )
            require(
                value is not None
                and value.aggregate_version == prior["aggregateVersion"]
                and value.terminal_observation_id == prior["terminalObservationId"]
                and value.profile_revision_id == prior["profileRevisionId"],
                "DIALOGUE_PRIOR_CHANGED",
            )
            # Recheck the actual invocation READ in this same owner transaction.
            from .draft_assistance_authorization import read_grant
            from .workbench_business_problem import OwnerPrincipal

            g = read_grant(value)
            call.authority.require(
                OwnerPrincipal(
                    ctx.principal_id, ctx.scope.tenant_id, ctx.scope.security_domain
                ),
                g.owner,
                g.action,
                g.exact_resource,
            )
            for ancestor in proof["priorDrafts"]:
                original = PostgresDraftAssistanceRepository._latest(
                    c, DraftScope.from_context(ctx), ancestor["invocationId"]
                )
                require(
                    original is not None
                    and original.aggregate_version == ancestor["aggregateVersion"]
                    and original.terminal_observation_id
                    == ancestor["terminalObservationId"]
                    and original.initiating_principal_id == ctx.principal_id,
                    "DIALOGUE_PRIOR_CHANGED",
                )
                exact = read_grant(original)
                call.authority.require(
                    OwnerPrincipal(
                        ctx.principal_id, ctx.scope.tenant_id, ctx.scope.security_domain
                    ),
                    exact.owner,
                    exact.action,
                    exact.exact_resource,
                )
            _, inputs = dependencies(ctx, value)
            require(inputs == proof["priorInputs"], "DIALOGUE_PRIOR_CHANGED")
            saved = c.execute(
                "SELECT facts FROM private_conversation.message_facts "
                "WHERE tenant_id=%s "
                "AND security_domain=%s AND conversation_id=%s AND message_id=%s",
                (
                    *self.access.records.scope(ctx),
                    proof["conversationId"],
                    prior["factMessageId"],
                ),
            ).fetchone()
            require(
                saved is not None and digest(saved["facts"]) == prior["factDigest"],
                "DIALOGUE_PRIOR_CHANGED",
            )
        for source in proof["priorInputs"]:
            read_selected(self.access.automation, call, source, frozen_binding=True)
        return messages

    def recheck(self, binding, tokens, *, all_inputs=False):
        require(binding.port is self and len(tokens) <= (8 if all_inputs else 2))
        matches = [x for x in binding.frame["candidates"] if x["token"] in tokens]
        require(
            len(matches) == len(set(tokens)) == len(tokens),
            "DIALOGUE_CANDIDATE_CHANGED",
        )

        def read(call):
            from .conversation_source_input import read_selected

            self.recheck_context(call, binding.dialogue)
            for item in matches:
                read_selected(self.access.automation, call, item, frozen_binding=True)
            return [
                {
                    **item,
                    "frameDigest": binding.frame["frameDigest"],
                    "state": "CURRENT_READ_VERIFIED",
                }
                for item in matches
            ]

        return self.access.execute(
            binding.context, binding.dialogue["conversationId"], read
        )
