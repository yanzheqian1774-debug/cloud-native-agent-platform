"""Explicit dialogue relation and model intent, not a source/admission authority."""

import copy
import json

from .catalogue_multisource_protocol import validate_frame
from .catalogue_understanding_wire import INSTRUCTIONS as PREDECESSOR
from .conversation_catalogue_input import require
from .private_conversation import digest
from .structured_understanding_wire import (
    compile_schema as legacy_schema,
)
from .structured_understanding_wire import (
    decode_request as legacy_decode,
)

INTENT_VERSION = "catalogue-source-intent.v3-multisource-comparison"
AUTO_ELIGIBILITIES = {
    "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE",
}
RELATION = "CURRENT_UNSTARTED_GOAL"
INSTRUCTIONS = (
    PREDECESSOR
    + """
VERSIONED MULTISOURCE COMPARISON V6. Each genuine current user message has \
one understanding
call. SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION is prior model output, not a user
statement. Only canonical serverUserMessages/current actual user text may support
USER_STATEMENT. Maintain confirmed scope unless the real user corrects it. A new
frame may differ from the previous frame; never claim a pending request used it.
A prior DIRECT_ANSWER with no actual Goal is conversation context, not a task or
pending question. Keep that canonical answer and user messages; use INDEPENDENT
or AMBIGUOUS, not CURRENT_UNSTARTED_GOAL. Ordinary QA never selects a source.
CURRENT_UNSTARTED_GOAL denotes the SAME original goal before Problem/Run creation;
it is not CURRENT_WORK or a fabricated pending question. If a true prior question
exists, bind its currentQuestionToken. Distinguish material names, periods and
normative sources only where real metadata provides them. Ask at most the needed
business distinction; never demand technical names/IDs/permissions.
sourceDecision is a bounded MODEL INFERENCE, not user confirmation or authority.
Completeness concerns only frame.scopeBasis, never all tenant data. The static
policy scope means the current configured exact Knowledge target set. Its
enumerationCoverage and truncationReasons describe bounded discovery; missing or
expired READ is not a semantic NOT_MATCH. Never infer that hidden/out-of-scope
materials do not exist.
If no source token is chosen, metadataEvidence must be empty.
Use CORRECT_PREEXECUTION for real 'not this material / last month first' corrections
of this unstarted goal, suggesting tokens from THIS frame only. Date reasoning
may use the actual messageTimeBasis, which is never a recurring schedule. Never
create a schedule because ordinary analysis mentions a data month.
AUTO_USE_EXPLICIT_UNIQUE is only for a clear user specification supported by exact
verbatim evidence from canonical actual user messages and the complete, untruncated
full authorized scope with exactly one grounded MATCH and no UNCERTAIN \
judgments. Exact resource names are NOT required for ordinary requests.
AUTO_USE_RELEVANT_UNIQUE may infer a suitable source from the actual business
utterance and actual candidate metadata: cite both literal user evidence and
metadataEvidence (path/valueDigest), report relevance DIRECT_USER_GOAL_MATCH, and
list criticalUnknowns. This is a model inference, never a verified user fact.
Do not infer a task environment from normative scope, a period from mere uniqueness,
or source use from an explanation-only question. If entity/period/environment is
necessary and not grounded, list it in criticalUnknowns and ask that business
question. selectionReason explains the inferred material scope, not an invented
recommendation fact. Unique alone is insufficient. When unsure use \
ASK_BUSINESS_CHOICE.
documentMetadata roles/scopes are actual dataset declarations, never a confirmed
task environment. A POLICY production scope cannot establish the SUBMISSION or
user's intended environment. Keep materials and reference policies separate.
Prepare a meaningful goal without front-loading details the existing execution
owner will necessarily ask once; never fabricate a current Run question.
No decision grants source use, model purpose, execution or external writes. A Run
or existing result is never rebound through this contract. Ordinary QA may answer
normally when a catalogue is empty, slow or unavailable; absence is not proven.
"""
)


INSTRUCTIONS += """
For a TASK, compare every candidate in THIS frame in the SAME understanding call.
Return candidateComparisons with the exact token/frameDigest, MATCH, NOT_MATCH or
UNCERTAIN, a short business reason, actual userEvidence and metadataEvidence.
MATCH means relevant to the user's current business goal, NOT executable or user
confirmed. NOT_MATCH requires grounded business comparison, not ordering/newness.
Use UNCERTAIN if metadata cannot resolve relevance; do not discard such candidates
to create uniqueness. For ordinary QA use sourceDecision NONE and comparisons [].
Only all sent candidates judged with exact1 MATCH and no UNCERTAIN/criticalUnknown
in the complete untruncated FULL scope may be automatic model inference. Missing
judgments or availability failure never prove absence/uniqueness. Metadata/source
citations prove their input identity, NOT the model's semantic correctness.
"""


def metadata_values(candidate):
    """Only actual business metadata; policy scope is not task-environment evidence."""
    result = {}
    for key in ("name", "sourceTitle", "label"):
        if isinstance(candidate.get(key), str) and candidate[key]:
            result[key] = candidate[key]
    for key in ("periods", "documentTitles"):
        for i, value in enumerate(candidate.get(key, [])):
            if isinstance(value, str) and value:
                result[f"{key}/{i}"] = value
    for i, document in enumerate(candidate.get("documentMetadata", [])):
        if document.get("role") == "SUBMISSION" and isinstance(
            document.get("title"), str
        ):
            result[f"documentMetadata/{i}/title"] = document["title"]
    return result


def _legacy_relation(snapshot):
    return (
        "CURRENT_QUESTION"
        if snapshot.get("currentQuestion")
        and snapshot.get("currentQuestionType") == "UNDERSTANDING"
        else "CURRENT_WORK"
    )


def schema(snapshot, frame):
    validate_frame(frame)
    value = copy.deepcopy(legacy_schema(snapshot))
    prior = bool(snapshot.get("dialoguePrior"))
    qa_context = snapshot.get("stage") == "CONVERSATION_CONTINUATION"
    branches = []
    for branch in value["properties"]["result"]["anyOf"]:
        relation = branch["properties"]["relation"]["enum"][0]
        if relation in {"CURRENT_WORK", "CURRENT_QUESTION"}:
            if not prior or qa_context or relation != _legacy_relation(snapshot):
                continue
            branch["properties"]["relation"] = {"type": "string", "enum": [RELATION]}
        branches.append(branch)
    value["properties"]["result"]["anyOf"] = branches
    tokens = [x["token"] for x in frame["candidates"]]
    token_schema = {"type": "string", "enum": tokens} if tokens else {"type": "null"}
    value["properties"]["candidateSuggestions"] = {
        "type": "array",
        "maxItems": min(2, len(tokens)),
        "items": {
            "type": "object",
            "properties": {
                "token": token_schema,
                "frameDigest": {"type": "string", "enum": [frame["frameDigest"]]},
            },
            "required": ["token", "frameDigest"],
            "additionalProperties": False,
        },
    }
    message_ids = snapshot["dialogueUserMessageIds"]
    decision = {
        "version": {"type": "string", "enum": [INTENT_VERSION]},
        "intent": {
            "type": "string",
            "enum": [
                "NONE",
                "RECOMMEND",
                "ASK_BUSINESS_CHOICE",
                "CORRECT_PREEXECUTION",
                "AUTO_USE_EXPLICIT_UNIQUE",
                "AUTO_USE_RELEVANT_UNIQUE",
            ],
        },
        "token": {"anyOf": [token_schema, {"type": "null"}]},
        "frameDigest": {"type": "string", "enum": [frame["frameDigest"]]},
        "dialogueDigest": {"type": "string", "enum": [snapshot["dialogueDigest"]]},
        "userMessageDigest": {
            "type": "string",
            "enum": [snapshot["dialogueUserMessageDigest"]],
        },
        "evidence": {
            "type": "array",
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "messageId": {"type": "string", "enum": message_ids},
                    "text": {"type": "string", "minLength": 1, "maxLength": 400},
                },
                "required": ["messageId", "text"],
                "additionalProperties": False,
            },
        },
    }
    metadata_paths = sorted(
        {p for c in frame["candidates"] for p in metadata_values(c)}
    )
    decision.update(
        relevance={
            "type": "string",
            "enum": ["UNDETERMINED", "DIRECT_USER_GOAL_MATCH"],
        },
        metadataEvidence={
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "enum": metadata_paths}
                    if metadata_paths
                    else {"type": "string", "enum": ["UNAVAILABLE"]},
                    "valueDigest": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                },
                "required": ["path", "valueDigest"],
                "additionalProperties": False,
            },
        },
        criticalUnknowns={
            "type": "array",
            "maxItems": 3,
            "items": {"type": "string", "enum": ["ENTITY", "PERIOD", "ENVIRONMENT"]},
        },
        selectionReason={"type": "string", "maxLength": 400},
    )
    value["properties"]["sourceDecision"] = {
        "type": "object",
        "properties": decision,
        "required": list(decision),
        "additionalProperties": False,
    }
    comparison = {
        "token": token_schema,
        "frameDigest": {"type": "string", "enum": [frame["frameDigest"]]},
        "match": {"type": "string", "enum": ["MATCH", "NOT_MATCH", "UNCERTAIN"]},
        "reason": {"type": "string", "minLength": 1, "maxLength": 240},
        "userEvidence": copy.deepcopy(decision["evidence"]),
        "metadataEvidence": copy.deepcopy(decision["metadataEvidence"]),
    }
    value["properties"]["candidateComparisons"] = {
        "type": "array",
        "maxItems": len(tokens),
        "items": {
            "type": "object",
            "properties": comparison,
            "required": list(comparison),
            "additionalProperties": False,
        },
    }
    value["required"] += [
        "candidateSuggestions",
        "sourceDecision",
        "candidateComparisons",
    ]
    return value


def packed_schema(value):
    """Share exact repeated schema objects; never alter the logical schema."""

    def encoded(item):
        return json.dumps(
            item, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()

    counts, nodes = {}, {}

    def count(item):
        if isinstance(item, dict):
            if any(key in item for key in ("type", "anyOf", "allOf")):
                key = encoded(item)
                counts[key] = counts.get(key, 0) + 1
                nodes[key] = item
            for child in item.values():
                count(child)
        elif isinstance(item, list):
            for child in item:
                count(child)

    count(value)
    selected = {
        key: f"s{index}"
        for index, key in enumerate(
            sorted(
                (key for key, count in counts.items() if count > 1 and len(key) > 120),
                key=lambda key: (len(key), key),
            )
        )
    }

    def project(item, root=None):
        if isinstance(item, dict):
            key = encoded(item)
            if key in selected and key != root:
                return {"$ref": "#/$defs/" + selected[key]}
            return {name: project(child) for name, child in item.items()}
        if isinstance(item, list):
            return [project(child) for child in item]
        return item

    result = project(value)
    if selected:
        result["$defs"] = {
            name: project(nodes[key], root=key) for key, name in selected.items()
        }
    return result


def prepared_parts(payload):
    sent = json.loads(payload)
    frames = sent["input"]
    require(len(frames) == 3, "DIALOGUE_INPUT_INVALID")
    frame = validate_frame(json.loads(frames[1]["content"][0]["text"]))
    snapshot = json.loads(frames[-1]["content"][0]["text"])
    require(
        sent["instructions"] == INSTRUCTIONS
        and sent["text"]["format"]["schema"]
        in (schema(snapshot, frame), packed_schema(schema(snapshot, frame))),
        "DIALOGUE_PREPARED_CHANGED",
    )
    base = copy.deepcopy(sent)
    del base["input"][1]
    base["text"]["format"]["schema"] = legacy_schema(snapshot)
    return sent, frame, base


def unique(pairs):
    value = {}
    for k, v in pairs:
        require(k not in value, "DIALOGUE_OUTPUT_INVALID")
        value[k] = v
    return value


def decode(text, payload, refs):
    sent, frame, base = prepared_parts(payload)
    snapshot = json.loads(base["input"][-1]["content"][0]["text"])
    raw = json.loads(
        text, object_pairs_hook=unique, parse_constant=lambda _: require(False)
    )
    require(
        isinstance(raw, dict)
        and set(raw)
        == {"result", "candidateSuggestions", "sourceDecision", "candidateComparisons"},
        "DIALOGUE_OUTPUT_INVALID",
    )
    proposals = raw["candidateSuggestions"]
    require(
        isinstance(proposals, list) and len(proposals) <= 2, "DIALOGUE_OUTPUT_INVALID"
    )
    allowed = {x["token"]: x for x in frame["candidates"]}
    tokens = []
    for p in proposals:
        require(
            set(p) == {"token", "frameDigest"}
            and p["frameDigest"] == frame["frameDigest"]
            and p["token"] in allowed
            and p["token"] not in tokens,
            "DIALOGUE_OUTPUT_INVALID",
        )
        tokens.append(p["token"])
    decision = raw["sourceDecision"]
    require(
        isinstance(decision, dict)
        and set(decision)
        == {
            "version",
            "intent",
            "token",
            "frameDigest",
            "dialogueDigest",
            "userMessageDigest",
            "evidence",
            "relevance",
            "metadataEvidence",
            "criticalUnknowns",
            "selectionReason",
        }
        and decision["version"] == INTENT_VERSION
        and decision["intent"]
        in {
            "NONE",
            "RECOMMEND",
            "ASK_BUSINESS_CHOICE",
            "CORRECT_PREEXECUTION",
            "AUTO_USE_EXPLICIT_UNIQUE",
            "AUTO_USE_RELEVANT_UNIQUE",
        }
        and decision["frameDigest"] == frame["frameDigest"]
        and decision["dialogueDigest"] == snapshot["dialogueDigest"]
        and decision["userMessageDigest"] == snapshot["dialogueUserMessageDigest"],
        "DIALOGUE_OUTPUT_INVALID",
    )
    require(
        (decision["token"] is None or decision["token"] in tokens)
        and (
            decision["intent"]
            not in {
                "RECOMMEND",
                "CORRECT_PREEXECUTION",
                "AUTO_USE_EXPLICIT_UNIQUE",
                "AUTO_USE_RELEVANT_UNIQUE",
            }
            or decision["token"] is not None
        ),
        "DIALOGUE_OUTPUT_INVALID",
    )
    evidence = decision["evidence"]
    require(
        isinstance(evidence, list) and len(evidence) <= 2, "DIALOGUE_OUTPUT_INVALID"
    )
    user_map = {x["id"]: x["text"] for x in snapshot.get("serverUserMessages", [])}
    current = json.loads(sent["input"][0]["content"][0]["text"])["messages"]
    user_map.update({x["id"]: x["text"] for x in current})
    checked = []
    for e in evidence:
        require(
            isinstance(e, dict)
            and set(e) == {"messageId", "text"}
            and e["messageId"] in user_map
            and isinstance(e["text"], str)
            and 0 < len(e["text"]) <= 400,
            "DIALOGUE_OUTPUT_INVALID",
        )
        actual = user_map[e["messageId"]]
        if actual.count(e["text"]) != 1:
            continue  # Never turn a model quote into a user fact or automatic choice.
        checked.append(
            {
                **e,
                "start": actual.index(e["text"]),
                "end": actual.index(e["text"]) + len(e["text"]),
            }
        )
    result = copy.deepcopy(raw["result"])
    relation = result.get("relation")
    require(
        relation
        in (
            {"INDEPENDENT", "AMBIGUOUS", RELATION}
            if snapshot.get("dialoguePrior")
            and snapshot.get("stage") != "CONVERSATION_CONTINUATION"
            else {"INDEPENDENT", "AMBIGUOUS"}
        ),
        "DIALOGUE_OUTPUT_INVALID",
    )
    if relation == RELATION:
        result["relation"] = _legacy_relation(snapshot)
    projected = json.dumps({"result": result}, ensure_ascii=False)
    decoded = legacy_decode(projected, json.dumps(base), refs)
    chosen = allowed.get(decision["token"])
    current_ids = {x["id"] for x in current}
    current_text = "\n".join(x["text"] for x in current)
    # Narrow automatic inference, not an NLP authority system. A negative or
    # comparative current utterance keeps the normal business-choice path.
    negative = any(
        x in current_text.casefold()
        for x in ("不", "别", "排除", "除外", " not ", "don't", "do not")
    )
    names = (
        (
            [chosen.get("name"), chosen.get("sourceTitle")]
            + [
                d["title"]
                for d in chosen.get("documentMetadata", [])
                if d.get("role") == "SUBMISSION"
            ]
        )
        if chosen
        else []
    )
    names = [x for x in names if isinstance(x, str) and x]
    metadata = decision["metadataEvidence"]
    unknowns = decision["criticalUnknowns"]
    require(
        decision["relevance"] in {"UNDETERMINED", "DIRECT_USER_GOAL_MATCH"}
        and isinstance(metadata, list)
        and len(metadata) <= 4
        and isinstance(unknowns, list)
        and len(unknowns) <= 3
        and len(set(unknowns)) == len(unknowns)
        and all(x in {"ENTITY", "PERIOD", "ENVIRONMENT"} for x in unknowns)
        and isinstance(decision["selectionReason"], str)
        and len(decision["selectionReason"]) <= 400,
        "DIALOGUE_OUTPUT_INVALID",
    )
    values = metadata_values(chosen) if chosen else {}
    checked_metadata = []
    for m in metadata:
        require(
            isinstance(m, dict)
            and set(m) == {"path", "valueDigest"}
            and m["path"] in values
            and m["valueDigest"] == digest(values[m["path"]]),
            "DIALOGUE_OUTPUT_INVALID",
        )
        require(m not in checked_metadata, "DIALOGUE_OUTPUT_INVALID")
        checked_metadata.append(m)
    literal = bool(
        decision["intent"] == "AUTO_USE_EXPLICIT_UNIQUE"
        and not negative
        and names
        and any(
            e["messageId"] in current_ids and any(name in e["text"] for name in names)
            for e in checked
        )
    )
    business = bool(
        decision["intent"] == "AUTO_USE_RELEVANT_UNIQUE"
        and decision["relevance"] == "DIRECT_USER_GOAL_MATCH"
        and checked_metadata
        and decision["selectionReason"].strip()
        and any(e["messageId"] in current_ids for e in checked)
    )
    comparisons = verify_comparisons(raw["candidateComparisons"], frame, user_map)
    matches = [x for x in comparisons if x["match"] == "MATCH"]
    recommended = {
        x["token"]
        for x in matches
        if x["verifiedEvidence"]
        and x["verifiedMetadataEvidence"]
        and x["evidenceState"] == "VERIFIED_LITERAL_USER_SPANS"
    }
    tokens = [token for token in tokens if token in recommended]
    compared_all = len(comparisons) == len(allowed) and all(
        x["evidenceState"] == "VERIFIED_LITERAL_USER_SPANS"
        and x["verifiedEvidence"]
        and x["verifiedMetadataEvidence"]
        for x in comparisons
    )
    auto = bool(
        (literal or business)
        and not unknowns
        and frame["complete"]
        and not frame["truncated"]
        and frame["status"] == "AVAILABLE"
        and frame["authorityState"] == "CURRENT_VERIFIED"
        and compared_all
        and len(matches) == 1
        and not any(x["match"] == "UNCERTAIN" for x in comparisons)
        and matches[0]["token"] == decision["token"]
        and decoded["kind"] == "DRAFT_READY"
        and decoded["intent"] == "TASK"
        and relation == (RELATION if snapshot.get("dialoguePrior") else "INDEPENDENT")
        and chosen
        and decision["token"] in tokens
        and checked
        and len(checked) == len(evidence)
    )
    if decision["intent"] == "CORRECT_PREEXECUTION":
        require(snapshot.get("dialoguePrior"), "DIALOGUE_OUTPUT_INVALID")
    verified = {
        **decision,
        "basis": "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
        "verifiedEvidence": checked,
        "evidenceState": "VERIFIED_LITERAL_USER_SPANS"
        if len(checked) == len(evidence)
        else "UNVERIFIED_MODEL_QUOTE",
        "verifiedMetadataEvidence": checked_metadata,
        "relevanceBasis": "MODEL_INFERENCE_OVER_VERIFIED_INPUTS_NOT_SEMANTIC_PROOF",
        "comparisonState": "ALL_SENT_CANDIDATES_COMPARED"
        if compared_all
        else "INCOMPLETE_NOT_AUTOMATIC",
        "verifiedComparisons": comparisons,
        "autoEligibility": "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE"
        if auto
        else "NO_AUTOMATIC_ADOPTION",
    }
    verified["decisionDigest"] = digest(verified)
    return decoded, tokens, projected, base, relation, verified


def verify_comparisons(rows, frame, user_map):
    require(
        isinstance(rows, list) and len(rows) <= 16, "MULTISOURCE_COMPARISON_INVALID"
    )
    allowed = {x["token"]: x for x in frame["candidates"]}
    result, seen = [], set()
    for row in rows:
        require(
            isinstance(row, dict)
            and set(row)
            == {
                "token",
                "frameDigest",
                "match",
                "reason",
                "userEvidence",
                "metadataEvidence",
            }
            and row["token"] in allowed
            and row["token"] not in seen
            and row["frameDigest"] == frame["frameDigest"]
            and row["match"] in {"MATCH", "NOT_MATCH", "UNCERTAIN"}
            and isinstance(row["reason"], str)
            and 0 < len(row["reason"]) <= 240,
            "MULTISOURCE_COMPARISON_INVALID",
        )
        seen.add(row["token"])
        require(
            isinstance(row["userEvidence"], list) and len(row["userEvidence"]) <= 2,
            "MULTISOURCE_COMPARISON_INVALID",
        )
        checked = []
        for span in row["userEvidence"]:
            require(
                isinstance(span, dict)
                and set(span) == {"messageId", "text"}
                and span["messageId"] in user_map
                and isinstance(span["text"], str)
                and 0 < len(span["text"]) <= 400,
                "MULTISOURCE_COMPARISON_INVALID",
            )
            text = user_map[span["messageId"]]
            if text.count(span["text"]) == 1:
                start = text.index(span["text"])
                checked.append(
                    {**span, "start": start, "end": start + len(span["text"])}
                )
        values = metadata_values(allowed[row["token"]])
        metadata = row["metadataEvidence"]
        require(
            isinstance(metadata, list) and len(metadata) <= 4,
            "MULTISOURCE_COMPARISON_INVALID",
        )
        verified = []
        for evidence in metadata:
            require(
                isinstance(evidence, dict)
                and set(evidence) == {"path", "valueDigest"}
                and evidence["path"] in values
                and digest(values[evidence["path"]]) == evidence["valueDigest"]
                and evidence not in verified,
                "MULTISOURCE_COMPARISON_INVALID",
            )
            verified.append(evidence)
        result.append(
            {
                **row,
                "verifiedEvidence": checked,
                "verifiedMetadataEvidence": verified,
                "evidenceState": "VERIFIED_LITERAL_USER_SPANS"
                if len(checked) == len(row["userEvidence"])
                else "UNVERIFIED_MODEL_QUOTE",
            }
        )
    return result


def template_schema():
    """Upper protocol shape for exact review; requests narrow only identifiers."""
    from types import SimpleNamespace as NS

    from .catalogue_multisource_protocol import project
    from .conversation_catalogue_input import identity

    ctx = NS(
        principal_id="template",
        scope=NS(tenant_id="template", security_domain="template"),
    )
    policy = NS(
        maximum_candidates=16, maximum_frame_bytes=24000, policy_digest="0" * 64
    )
    frame = project(
        [
            dict(
                source=dict(
                    resource_id="template", revision_id="template", digest="0" * 64
                ),
                sourceContentDigest="0" * 64,
                sourceSchema="document-review-source.v1",
                synthetic=True,
                name="template",
            )
        ],
        identity(ctx, "template", "template", 0),
        policy,
        scan_complete=True,
        authority_state="CURRENT_VERIFIED",
    )
    snapshot = dict(
        kind="SERVER_CURRENT_CONVERSATION",
        currentQuestion="Template only",
        currentQuestionType="UNDERSTANDING",
        currentQuestionToken="0" * 64,
        dialoguePrior=True,
        dialogueUserMessageIds=["user:template"],
        dialogueUserMessageDigest="0" * 64,
        dialogueDigest="0" * 64,
    )
    result = schema(snapshot, frame)
    properties = result["properties"]
    hex64 = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    suggested = properties["candidateSuggestions"]["items"]["properties"]
    suggested["token"] = copy.deepcopy(hex64)
    suggested["frameDigest"] = copy.deepcopy(hex64)
    decision = properties["sourceDecision"]["properties"]
    decision["token"] = {"anyOf": [copy.deepcopy(hex64), {"type": "null"}]}
    for key in ("frameDigest", "dialogueDigest", "userMessageDigest"):
        decision[key] = copy.deepcopy(hex64)
    decision["evidence"]["items"]["properties"]["messageId"] = {
        "type": "string",
        "pattern": "^(user:|server-message:)",
        "maxLength": 256,
    }
    decision["metadataEvidence"]["items"]["properties"]["path"] = {
        "type": "string",
        "maxLength": 64,
        "pattern": (
            "^(name|sourceTitle|label|periods/[0-7]|documentTitles/[0-7]|"
            "documentMetadata/[0-3]/title)$"
        ),
    }
    comparison = properties["candidateComparisons"]["items"]["properties"]
    comparison["token"] = copy.deepcopy(hex64)
    comparison["frameDigest"] = copy.deepcopy(hex64)
    comparison["userEvidence"] = copy.deepcopy(decision["evidence"])
    comparison["metadataEvidence"] = copy.deepcopy(decision["metadataEvidence"])
    properties["candidateComparisons"]["maxItems"] = 16
    properties["candidateSuggestions"]["maxItems"] = 2
    for branch in properties["result"]["anyOf"]:
        field = branch["properties"]["currentQuestionToken"]
        if field.get("enum"):
            branch["properties"]["currentQuestionToken"] = copy.deepcopy(hex64)
    return result


def codec_contract():
    """Reviewable future publication input; this registers/enables nothing."""
    from .catalogue_multisource_protocol import KIND, PROTOCOL, REVISION, WIRE

    shape = template_schema()
    contract = dict(
        adapterRevision=REVISION,
        wireVersion=WIRE,
        protocol=PROTOCOL,
        frameVersion=KIND,
        intentVersion=INTENT_VERSION,
        maximumCandidates=16,
        maximumDependencies=48,
        maximumFrameBytes=24000,
        scopeBasisVersions=[
            "CURRENT_READ_REGISTERED_KNOWLEDGE",
            "CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS",
        ],
        coverageScope="FULL_AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_SCOPE",
        contextVersion="catalogue-multisource-context.v1",
        provenanceVersion="catalogue-invocation-provenance.v3-multisource",
        instructionsDigest=digest(INSTRUCTIONS),
        templateSchemaDigest=digest(shape),
    )
    return {**contract, "policyDigest": digest(contract)}
