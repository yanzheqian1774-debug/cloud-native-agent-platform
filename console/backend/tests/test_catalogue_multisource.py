"""New versioned full wire/comparison contract; no network/model/registry calls."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_dialogue_input import DialogueBinding
from agent_console.catalogue_multisource_adapter import (
    MultisourceUnderstandingTransport,
)
from agent_console.catalogue_multisource_protocol import (
    REVISION,
    WIRE,
    MultisourcePurposePolicy,
    project,
    validate_frame,
)
from agent_console.catalogue_multisource_wire import (
    INTENT_VERSION,
    decode,
    prepared_parts,
)
from agent_console.conversation_catalogue_input import bind_catalogue, identity
from agent_console.conversation_relation_context import sealed_snapshot
from agent_console.draft_assistance import DraftAssistanceError, ObservationState
from agent_console.private_conversation import digest
from test_openai_responses_draft_adapter import _completed
from test_structured_understanding_adapter import prepared  # noqa: F401


def items(count):
    return [
        dict(
            source=dict(resource_id=f"source:{i}", revision_id="r1", digest=digest(i)),
            sourceContentDigest=digest([i, "content"]),
            sourceSchema="document-review-source.v1",
            synthetic=True,
            name=f"Dataset {i}",
            sourceTitle=f"Actual document {i}",
            label="Published synthetic text",
            periods=["2026-11"],
            documentTitles=[f"Text {i}"],
            documentMetadata=[dict(id=f"d{i}", title=f"Text {i}", role="SUBMISSION")],
        )
        for i in range(count)
    ]


@pytest.fixture
def build(prepared):  # noqa: F811
    old = prepared

    def make(
        count=3,
        *,
        data=None,
        complete=True,
        authority="CURRENT_VERIFIED",
        prior_text="",
        configured_scope=False,
    ):
        p = replace(
            old.profile,
            adapter_revision=REVISION,
            output_schema_version=WIRE,
            profile_revision_id="profile:offline-multisource-not-registered",
        )
        ctx = NS(
            principal_id="actor", scope=NS(tenant_id="tenant", security_domain="domain")
        )
        now = datetime.now(UTC)
        policy = MultisourcePurposePolicy(
            True,
            "actor",
            "tenant",
            "domain",
            p.profile_revision_id,
            p.profile_digest,
            "d" * 64,
            now + timedelta(hours=1),
        )
        frame = project(
            items(count) if data is None else data,
            identity(ctx, "chat", "1", 0),
            policy,
            scan_complete=complete,
            authority_state=authority,
            scope_basis=(
                {
                    "kind": "CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS",
                    "policyDigest": "5" * 64,
                }
                if configured_scope
                else None
            ),
            enumeration_coverage=(
                {
                    "configuredCount": len(items(count) if data is None else data),
                    "inspectedCount": len(items(count) if data is None else data),
                    "currentHeadCount": len(items(count) if data is None else data),
                }
                if configured_scope
                else None
            ),
        )
        user = {
            "messageId": "1",
            "text": "Check the notice for project Alpha.",
            "createdAt": now.isoformat(),
        }
        snap = sealed_snapshot(
            "chat",
            "1",
            None,
            dict(
                currentQuestion=None,
                stage="INITIAL_UNDERSTANDING",
                catalogueFrameDigest=frame["frameDigest"],
                dialogueDigest="e" * 64,
                dialoguePrior=False,
                dialogueUserMessageIds=["user:1"],
                dialogueUserMessageDigest=digest(user),
            ),
        )
        if prior_text:
            snap["input"]["priorUnderstanding"] = {
                "kind": "SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION",
                "answer": prior_text,
            }
            snap["input"]["serverUserMessages"] = [
                {"id": "server-message:previous", "text": "Original business goal"}
            ]
            snap["input"]["dialoguePrior"] = True
            snap["input"]["stage"] = "UNSTARTED_GOAL_DIALOGUE"
        envelope = copy.deepcopy(old.envelope)
        envelope["messages"] = [{"id": "user:1", "text": user["text"]}]
        envelope["previousAssistantResponse"] = None
        content = json.dumps(envelope, ensure_ascii=False)
        binding = DialogueBinding(
            NS(policy=policy, clock=lambda: now), ctx, frame, snap, {}, content
        )
        transport = MultisourceUnderstandingTransport(old.transport.configuration)
        transport.isolation_enabled = False
        with bind_catalogue(binding):
            request = transport.prepare(
                invocation_id="offline-one", content=content, profile=p
            )
        value = copy.deepcopy(old.value)
        value.update(relation="INDEPENDENT", currentQuestionToken=None)
        for slot in value["understanding"].values():
            if isinstance(slot, dict):
                slot["sourceRefs"] = ["user:1"]
        evidence = [dict(messageId="user:1", text=user["text"])]
        chosen = frame["candidates"][0] if frame["candidates"] else None
        result = dict(
            result=value,
            candidateSuggestions=[]
            if chosen is None
            else [dict(token=chosen["token"], frameDigest=frame["frameDigest"])],
            sourceDecision=dict(
                version=INTENT_VERSION,
                intent="NONE" if chosen is None else "AUTO_USE_RELEVANT_UNIQUE",
                token=chosen["token"] if chosen else None,
                frameDigest=frame["frameDigest"],
                dialogueDigest="e" * 64,
                userMessageDigest=digest(user),
                evidence=evidence,
                relevance="DIRECT_USER_GOAL_MATCH",
                metadataEvidence=[]
                if chosen is None
                else [dict(path="name", valueDigest=digest(chosen["name"]))],
                criticalUnknowns=[],
                selectionReason="Model business inference over actual metadata",
            ),
            candidateComparisons=[
                dict(
                    token=c["token"],
                    frameDigest=frame["frameDigest"],
                    match="MATCH" if i == 0 else "NOT_MATCH",
                    reason="Model comparison only, not a semantic proof",
                    userEvidence=evidence,
                    metadataEvidence=[dict(path="name", valueDigest=digest(c["name"]))],
                )
                for i, c in enumerate(frame["candidates"])
            ],
        )
        return NS(
            profile=p,
            binding=binding,
            request=request,
            transport=transport,
            result=result,
            user=user,
            old=old,
        )

    return make


def decoded(c, raw=None):
    return decode(
        json.dumps(c.result if raw is None else raw),
        c.request.payload,
        frozenset({"user:1"}),
    )


def test_full_sixteen_wire_is_metered_and_exact_one_comparison_match(build):
    c = build(16)
    _, tokens, _, _, _, decision = decoded(c)
    sent, frame, base = prepared_parts(c.request.payload)
    assert len(frame["candidates"]) == 16 and frame["complete"] is True
    assert len(decision["verifiedComparisons"]) == 16 and len(tokens) == 1
    assert decision["autoEligibility"] == "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE"
    assert (
        decision["relevanceBasis"]
        == "MODEL_INFERENCE_OVER_VERIFIED_INPUTS_NOT_SEMANTIC_PROOF"
    )
    assert c.request.quote.input_token_upper_bound == len(c.request.payload) <= 65536
    assert c.request.quote.output_token_ceiling == 8192
    assert (
        sent["tools"] == []
        and sent["tool_choice"] == "none"
        and len(base["input"]) == 2
    )
    assert c.transport.dispatch_count == 0


@pytest.mark.parametrize(
    "fault",
    [
        "two-matches",
        "uncertain",
        "missing-comparison",
        "critical-unknown",
        "unverified-quote",
        "unavailable",
        "partial",
    ],
)
def test_incomplete_or_uncertain_comparison_never_automatically_selects(build, fault):
    c = build(
        3,
        authority="UNAVAILABLE" if fault == "unavailable" else "CURRENT_VERIFIED",
        complete=fault != "partial",
    )
    raw = copy.deepcopy(c.result)
    if fault == "two-matches":
        raw["candidateComparisons"][1]["match"] = "MATCH"
    if fault == "uncertain":
        raw["candidateComparisons"][1]["match"] = "UNCERTAIN"
    if fault == "missing-comparison":
        raw["candidateComparisons"].pop()
    if fault == "critical-unknown":
        raw["sourceDecision"]["criticalUnknowns"] = ["PERIOD"]
    if fault == "unverified-quote":
        raw["candidateComparisons"][1]["userEvidence"][0]["text"] = (
            "not an actual user span"
        )
    assert decoded(c, raw)[-1]["autoEligibility"] == "NO_AUTOMATIC_ADOPTION"


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "foreign-token",
        "foreign-frame",
        "wrong-path",
        "wrong-digest",
        "unknown-version",
        "extra",
    ],
)
def test_model_comparison_cannot_forge_frame_or_metadata_evidence(build, fault):
    c = build()
    raw = copy.deepcopy(c.result)
    row = raw["candidateComparisons"][0]
    if fault == "duplicate":
        raw["candidateComparisons"][1] = copy.deepcopy(row)
    if fault == "foreign-token":
        row["token"] = "f" * 64
    if fault == "foreign-frame":
        row["frameDigest"] = "f" * 64
    if fault == "wrong-path":
        row["metadataEvidence"][0]["path"] = "credential"
    if fault == "wrong-digest":
        row["metadataEvidence"][0]["valueDigest"] = "f" * 64
    if fault == "unknown-version":
        raw["sourceDecision"]["version"] = "catalogue-source-intent.v99"
    if fault == "extra":
        row["semanticProof"] = True
    with pytest.raises(DraftAssistanceError):
        decoded(c, raw)


def test_seventeenth_or_lost_metadata_cannot_manufacture_uniqueness(build):
    c = build(17)
    assert (
        len(c.binding.frame["candidates"]) == 16
        and c.binding.frame["truncated"] is True
    )
    assert decoded(c)[-1]["autoEligibility"] == "NO_AUTOMATIC_ADOPTION"
    raw = items(1)
    raw[0]["sourceTitle"] = "x" * 401
    c = build(data=raw)
    assert c.binding.frame["complete"] is False
    assert decoded(c)[-1]["autoEligibility"] == "NO_AUTOMATIC_ADOPTION"


def test_original_v5_never_accepts_new_frame_and_new_digest_is_exact(build):
    from agent_console.catalogue_dialogue_protocol import validate_frame as old

    frame = copy.deepcopy(build(16).binding.frame)
    with pytest.raises(DraftAssistanceError):
        old(frame)
    frame["candidates"][0]["name"] = "changed"
    with pytest.raises(DraftAssistanceError):
        validate_frame(frame)


def test_mocked_single_exchange_decodes_same_full_request_without_second_judge(build):
    c = build(11)
    calls = []
    body = _completed(c.result)
    body["model"] = "gpt-6.1-sol"

    def exchange(**kwargs):
        calls.append(kwargs["request"].payload)
        return 200, json.dumps(body).encode(), "offline-single-response", 1

    c.transport.exchange = exchange
    with bind_catalogue(c.binding):
        observed = c.transport.dispatch(
            invocation_id="offline-one",
            request=c.request,
            credential=None,
            profile=c.profile,
        )
    assert calls == [c.request.payload] and observed.state is ObservationState.SUCCEEDED
    assert (
        observed.conversation_route["sourceDecision"]["autoEligibility"]
        == "VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE"
    )


def test_oversized_final_request_is_rejected_before_dispatch_without_lowering_scope(
    build,
):
    case = build(16, prior_text="P" * 12000)
    case.transport.configuration = replace(
        case.transport.configuration, maximum_input_tokens=len(case.request.payload) - 1
    )
    with (
        bind_catalogue(case.binding),
        pytest.raises(DraftAssistanceError, match="PROVIDER_INPUT_BOUND_EXCEEDED"),
    ):
        case.transport.prepare(
            invocation_id="offline-bound",
            content=case.binding.content,
            profile=case.profile,
        )
    assert case.transport.dispatch_count == 0
    assert len(case.binding.frame["candidates"]) == 16


def test_new_48_dependency_contract_and_old_24_contract_are_not_aliased():
    from agent_console.catalogue_multisource_provenance import merge_dependencies

    groups = [items(16), items(16), items(16)]
    for n, group in enumerate(groups):
        for i, x in enumerate(group):
            x["source"]["resource_id"] = f"group:{n}:source:{i}"
            x["token"] = digest([n, i, "frame"])
    assert len(merge_dependencies(*groups)) == 48
    with pytest.raises(
        DraftAssistanceError, match="MULTISOURCE_DEPENDENCY_BOUND_EXCEEDED"
    ):
        merge_dependencies(
            *groups,
            [
                {
                    **groups[0][0],
                    "source": {
                        **groups[0][0]["source"],
                        "resource_id": "another-source",
                    },
                }
            ],
        )
    assert len(merge_dependencies(groups[0], groups[0])) == 16


def test_actual_authority_unavailable_never_becomes_known_deny_or_empty_complete(
    monkeypatch,
):
    from agent_console import catalogue_multisource_reader as reader
    from agent_console.authority_contracts import AuthorityError

    raw = items(1)[0]
    monkeypatch.setattr(
        reader,
        "identities",
        lambda *a, **kw: [
            dict(
                identity=raw["source"]["resource_id"],
                revision="r1",
                digest=raw["source"]["digest"],
            )
        ],
    )
    reads = []
    monkeypatch.setattr(
        reader, "read_published", lambda *a, **kw: reads.append("forbidden")
    )
    ctx = NS(
        principal_id="actor", scope=NS(tenant_id="tenant", security_domain="domain")
    )

    def unavailable(probes):
        raise AuthorityError("AUTHORIZATION_STATE_UNAVAILABLE")

    from contextlib import nullcontext

    call = NS(
        context=ctx,
        connection=NS(transaction=nullcontext),
        authority=NS(current_action_grants=unavailable),
    )
    automation = NS(
        bound_app=lambda c: NS(
            scope=lambda p: NS(namespace="tenant", security_domain="domain")
        )
    )
    found, obs = reader.discover(automation, call, NS(maximum_scan_rows=64))
    assert (
        found == []
        and reads == []
        and obs["authorityState"] == "UNAVAILABLE"
        and obs["scanComplete"] is False
    )
    call.authority.current_action_grants = lambda probes: (False,)
    found, obs = reader.discover(automation, call, NS(maximum_scan_rows=64))
    assert found == [] and reads == [] and obs["scanComplete"] is False
    monkeypatch.setattr(reader, "explicitly_denied", lambda *a: True)
    found, obs = reader.discover(automation, call, NS(maximum_scan_rows=64))
    assert found == [] and reads == [] and obs["deniedCount"] == 1
    assert obs["authorityState"] == "CURRENT_VERIFIED" and obs["scanComplete"] is True
    monkeypatch.setattr(reader, "explicitly_denied", lambda *a: False)
    found, obs = reader.discover(automation, call, NS(maximum_scan_rows=64))
    assert obs["scanComplete"] is False and obs["readEligibilityUnknownCount"] == 1


def test_unknown_or_unconfigured_capability_is_not_enabled_by_presence_of_codec(build):
    from agent_console.catalogue_multisource_owner import (
        MultisourceFrameOwner,
        capabilities,
    )

    c = build()
    app = NS(state=NS())
    assert capabilities(app, c.binding.context) is None
    app.state.conversation_multisource_input = NS(policy=NS(enabled=True))
    assert capabilities(app, c.binding.context) is None
    owner = MultisourceFrameOwner(
        NS(), c.binding.port.policy, NS(profile=c.profile), clock=c.binding.port.clock
    )
    app.state.conversation_multisource_input = owner
    cap = capabilities(app, c.binding.context)
    assert cap["sourceSelectionVersions"] == [] and cap["selectionEnabled"] is False
    assert cap["maximumCandidates"] == 16 and cap["maximumDependencies"] == 48


def test_new_provenance_exact_scope_and_current_all_sent_dependencies(build):
    from agent_console.catalogue_dialogue_context import DialogueContextReader
    from agent_console.catalogue_multisource_provenance import (
        CONTEXT_KEY,
        CONTEXT_VERSION,
        KEY,
        dependencies,
        provenance,
    )

    c = build(16)
    ctx = c.binding.context
    proof = DialogueContextReader._proof(
        ctx,
        "chat",
        "1",
        None,
        {"version": 0, "state": None},
        c.user,
        root="1",
        prior=None,
        selection=None,
        messages=[c.user],
    )
    proof["version"] = CONTEXT_VERSION
    proof["dialogueDigest"] = digest(
        {k: v for k, v in proof.items() if k != "dialogueDigest"}
    )
    binding = replace(c.binding, dialogue=proof)
    data = provenance(binding)
    invocation = NS(
        initiating_principal_id=ctx.principal_id,
        input_source=None,
        state=NS(value="SUCCEEDED"),
        conversation_context={KEY: data, CONTEXT_KEY: proof},
        conversation_route=dict(
            candidateFrameDigest=data["frameDigest"],
            candidateDependenciesDigest=data["dependenciesDigest"],
            dialogueDigest=proof["dialogueDigest"],
        ),
    )
    chat, inputs = dependencies(ctx, invocation)
    assert chat == "chat" and len(inputs) == 16
    assert all(
        set(x) == {"source", "sourceContentDigest", "sourceSchema", "token"}
        for x in inputs
    )
    with pytest.raises(DraftAssistanceError):
        dependencies(NS(principal_id="foreign", scope=ctx.scope), invocation)
    invocation.conversation_route["dialogueDigest"] = "f" * 64
    with pytest.raises(DraftAssistanceError):
        dependencies(ctx, invocation)


def test_explicit_v6_parser_keeps_transport_perimeter_and_does_not_accept_v5(tmp_path):
    from agent_console.catalogue_multisource_composition import (
        parse_registered_profile,
        policy_digest,
    )
    from agent_console.catalogue_multisource_wire import codec_contract
    from agent_console.model_governance import canonical_digest
    from test_openai_responses_draft_adapter import _real_runtime_document

    document = _real_runtime_document(NS(server_port=1), tmp_path / "unused", tmp_path)
    document.update(
        executionClass="REAL_PROVIDER",
        responsesUrl="https://example.invalid/v1/responses",
        nativeModelId="gpt-6.1-sol",
        maximumInputTokens=65536,
        maximumOutputTokens=8192,
        outputSchemaVersion=WIRE,
        policyDigest=policy_digest(),
        tls={"caFile": None},
    )
    document["adapter"]["revision"] = REVISION
    document.pop("profileDigest")
    document["profileDigest"] = canonical_digest(document)
    profile, _pepper, configuration, budget = parse_registered_profile(document)
    assert (
        profile.adapter_revision == REVISION and profile.output_schema_version == WIRE
    )
    assert (
        configuration.maximum_input_tokens == 65536
        and configuration.maximum_output_tokens == 8192
    )
    assert (
        budget["callCap"] == document["budget"]["callCap"]
        and configuration.native_model_id == "gpt-6.1-sol"
    )
    assert codec_contract()["maximumFrameBytes"] == 24000
    old = copy.deepcopy(document)
    old["adapter"]["revision"] = "v5-catalogue-dialogue"
    with pytest.raises(DraftAssistanceError, match="MULTISOURCE_PROFILE_REQUIRED"):
        parse_registered_profile(old)


def test_ordinary_qa_with_many_metadata_candidates_does_not_choose_task_source(build):
    c = build(16)
    raw = copy.deepcopy(c.result)
    raw["result"].update(
        kind="DIRECT_ANSWER",
        intent="ANSWER",
        relation="INDEPENDENT",
        understanding=[],
        title=None,
        description=None,
        answer="An ordinary explanation, not business execution.",
    )
    raw["candidateSuggestions"] = []
    raw["candidateComparisons"] = []
    raw["sourceDecision"].update(
        intent="NONE",
        token=None,
        evidence=[],
        metadataEvidence=[],
        selectionReason="",
        relevance="UNDETERMINED",
    )
    decision = decoded(c, raw)[-1]
    assert (
        decision["autoEligibility"] == "NO_AUTOMATIC_ADOPTION"
        and decision["token"] is None
    )


@pytest.mark.parametrize("blocked", ["claimed", "problem", "planning", "unknown"])
def test_frame_owner_never_rediscovers_claimed_or_started_work(
    build, monkeypatch, blocked
):
    from agent_console import catalogue_multisource_owner as module
    from agent_console.catalogue_dialogue_context import DialogueContextReader
    from agent_console.catalogue_multisource_provenance import CONTEXT_VERSION

    c = build()
    ctx = c.binding.context
    journal = {"version": 0, "state": None}
    if blocked != "claimed":
        journal["state"] = {
            "phase": "CLARIFY",
            {"problem": "problem", "planning": "planning", "unknown": "error"}[
                blocked
            ]: {"original": "kept"},
        }
    proof = DialogueContextReader._proof(
        ctx,
        "chat",
        "1",
        None,
        journal,
        c.user,
        root="1",
        prior=None,
        selection=None,
        messages=[c.user],
    )
    proof["version"] = CONTEXT_VERSION
    proof["dialogueDigest"] = digest(
        {k: v for k, v in proof.items() if k != "dialogueDigest"}
    )
    scans = []
    monkeypatch.setattr(module, "discover", lambda *a: scans.append("forbidden"))
    monkeypatch.setattr(module, "journal_for_message", lambda *a, **kw: (None, journal))
    # The claim predicate has its own schema/SQL cases. This owner test isolates
    # refusal before discovery, preserving the original claimed/started cases.
    monkeypatch.setattr(module, "message_is_unclaimed", lambda *a, **kw: False)
    connection = NS()
    call = NS(context=ctx, connection=connection)
    access = NS(records=NS(), execute=lambda context, chat, handler: handler(call))
    owner = module.MultisourceFrameOwner(
        access, c.binding.port.policy, NS(profile=c.profile), clock=c.binding.port.clock
    )
    reason = (
        "MULTISOURCE_ORIGINAL_REQUEST_REQUIRES_READ"
        if blocked == "claimed"
        else "MULTISOURCE_UNSTARTED_GOAL_REQUIRED"
    )
    with pytest.raises(DraftAssistanceError, match=reason):
        owner.prepare_frame(ctx, proof)
    assert scans == [] and journal["version"] == 0


@pytest.mark.parametrize(
    "fault", ["falseScope", "badPolicyDigest", "badCounts", "hiddenReason"]
)
def test_scope_basis_and_enumeration_are_closed_contract(build, fault):
    frame = copy.deepcopy(build().binding.frame)
    if fault == "falseScope":
        frame["scopeBasis"] = {"kind": "ALL_TENANT_DATA"}
    elif fault == "badPolicyDigest":
        frame["scopeBasis"] = {
            "kind": "CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS",
            "policyDigest": "not-a-hash",
        }
    elif fault == "badCounts":
        frame["enumerationCoverage"] = {"observedCount": True}
    else:
        frame["truncationReasons"] = ["UNKNOWN_UNREVIEWED_REASON"]
    frame["frameDigest"] = digest(
        {k: v for k, v in frame.items() if k != "frameDigest"}
    )
    with pytest.raises(DraftAssistanceError, match="MULTISOURCE_SCOPE_INVALID"):
        validate_frame(frame)
