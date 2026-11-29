"""Versioned v6 selection, original receipt insert/journal CAS/admission fences."""

import json

from .catalogue_multisource_protocol import REVISION
from .catalogue_multisource_restore import restore
from .catalogue_multisource_wire import INTENT_VERSION
from .catalogue_source_selection import CatalogueSourceSelection, model_evidence
from .conversation_catalogue_input import require
from .draft_assistance import DraftInvocationState, DraftResultKind
from .private_conversation import digest

VERSION = "catalogue-source-selection.v3-multisource"
INFERENCE_VERSION = "catalogue-source-selection.v3-multisource-inference"


class MultisourceSourceSelection(CatalogueSourceSelection):
    versions = frozenset({VERSION, INFERENCE_VERSION})
    inference_version = INFERENCE_VERSION

    def _value(self, ctx, conversation, message, command):
        require(command["version"] in self.versions, "CATALOGUE_SELECTION_VERSION")
        value = self.service.read(ctx, command["invocationId"]).invocation
        require(
            value.state is DraftInvocationState.SUCCEEDED
            and value.result_kind is DraftResultKind.DRAFT_READY
            and value.problem_id is None
            and value.input_source is None
            and value.snapshot is not None
            and value.snapshot.adapter_revision == REVISION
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
            x
            for x in binding.frame["candidates"]
            if x["token"] == command["candidateToken"]
        ]
        require(len(matches) == 1, "CATALOGUE_CANDIDATE_CHANGED")
        route = value.conversation_route or {}
        expected = (
            "CURRENT_UNSTARTED_GOAL" if binding.dialogue["prior"] else "INDEPENDENT"
        )
        require(
            route.get("relation") == expected and route.get("intent") == "TASK",
            "DIALOGUE_ORIGINAL_GOAL_CHANGED",
        )
        if command["version"] == INFERENCE_VERSION:
            self._inference(value, binding, command)
        return value, binding, matches[0]

    def _inference(self, value, binding, command):
        decision = (value.conversation_route or {}).get("sourceDecision") or {}
        frame = binding.frame
        verify_grounding(binding, decision)
        rows = decision.get("verifiedComparisons") or []
        matches = [r for r in rows if r.get("match") == "MATCH"]
        require(
            value.snapshot.adapter_revision == REVISION
            and frame["complete"]
            and not frame["truncated"]
            and frame["authorityState"] == "CURRENT_VERIFIED"
            and decision.get("version") == INTENT_VERSION
            and decision.get("decisionDigest") == command["sourceDecisionDigest"]
            and decision.get("decisionDigest")
            == digest({k: v for k, v in decision.items() if k != "decisionDigest"})
            and decision.get("intent")
            in {"AUTO_USE_EXPLICIT_UNIQUE", "AUTO_USE_RELEVANT_UNIQUE"}
            and decision.get("autoEligibility")
            == "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE"
            and decision.get("comparisonState") == "ALL_SENT_CANDIDATES_COMPARED"
            and len(rows) == len(frame["candidates"])
            and len(matches) == 1
            and {r.get("token") for r in rows}
            == {r["token"] for r in frame["candidates"]}
            and all(r.get("match") in {"MATCH", "NOT_MATCH"} for r in rows)
            and matches[0].get("token") == command["candidateToken"]
            and not decision.get("criticalUnknowns")
            and decision.get("token") == command["candidateToken"]
            and decision.get("frameDigest") == frame["frameDigest"]
            and decision.get("dialogueDigest") == binding.dialogue["dialogueDigest"]
            and decision.get("basis")
            == command.get("basis")
            == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
            "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
        )


def stored_selection(c, ctx, value, selection):
    """Verify the actual append-only fact, not a browser-authored journal object."""
    require(
        value.snapshot is not None and value.snapshot.adapter_revision == REVISION,
        "MULTISOURCE_PROFILE_REQUIRED",
    )
    require(isinstance(selection, dict), "CATALOGUE_SELECTION_REQUIRED")
    r = selection.get("receipt")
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
                "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE",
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


def verify_grounding(binding, decision):
    """Recheck literal/metadata grounding, never claim semantic correctness."""
    from .catalogue_multisource_wire import metadata_values, verify_comparisons

    user_map = {
        x["id"]: x["text"]
        for x in binding.snapshot["input"].get("serverUserMessages", [])
    }
    current = json.loads(binding.content)["messages"]
    user_map.update({x["id"]: x["text"] for x in current})
    rows = decision.get("verifiedComparisons")
    require(isinstance(rows, list), "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE")
    keys = {
        "token",
        "frameDigest",
        "match",
        "reason",
        "userEvidence",
        "metadataEvidence",
    }
    raw = [
        {k: r[k] for k in keys}
        for r in rows
        if isinstance(r, dict)
        and set(r)
        == keys | {"verifiedEvidence", "verifiedMetadataEvidence", "evidenceState"}
    ]
    require(
        len(raw) == len(rows)
        and verify_comparisons(raw, binding.frame, user_map) == rows
        and all(
            r["verifiedEvidence"]
            and r["verifiedMetadataEvidence"]
            and r["evidenceState"] == "VERIFIED_LITERAL_USER_SPANS"
            for r in rows
        ),
        "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
    )
    checked = decision.get("verifiedEvidence")
    require(
        isinstance(checked, list)
        and 0 < len(checked) <= 2
        and decision.get("evidenceState") == "VERIFIED_LITERAL_USER_SPANS"
        and len(checked) == len(decision.get("evidence", [])),
        "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
    )
    for span, raw_span in zip(checked, decision["evidence"], strict=True):
        require(
            isinstance(span, dict)
            and set(span) == {"messageId", "text", "start", "end"}
            and raw_span == {k: span[k] for k in ("messageId", "text")}
            and span["messageId"] in user_map
            and isinstance(span["text"], str)
            and 0 < len(span["text"]) <= 400
            and type(span["start"]) is int
            and type(span["end"]) is int
            and span["start"] >= 0
            and span["end"] > span["start"]
            and user_map[span["messageId"]][span["start"] : span["end"]] == span["text"]
            and user_map[span["messageId"]].count(span["text"]) == 1,
            "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
        )
    require(
        any(
            x["messageId"] == "user:" + binding.frame["binding"]["message"]
            for x in checked
        ),
        "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
    )
    chosen = next(
        (x for x in binding.frame["candidates"] if x["token"] == decision.get("token")),
        None,
    )
    require(chosen is not None, "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE")
    values = metadata_values(chosen)
    metadata = decision.get("verifiedMetadataEvidence")
    require(
        isinstance(metadata, list)
        and 0 < len(metadata) <= 4
        and metadata == decision.get("metadataEvidence")
        and all(
            isinstance(e, dict)
            and set(e) == {"path", "valueDigest"}
            and e["path"] in values
            and digest(values[e["path"]]) == e["valueDigest"]
            for e in metadata
        ),
        "MULTISOURCE_AUTOMATIC_SELECTION_UNAVAILABLE",
    )
