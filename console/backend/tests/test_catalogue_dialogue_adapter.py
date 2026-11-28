# ruff: noqa: RUF001 -- Actual Chinese conversation fragments.
"""One response, versioned source intent and exact literal evidence, no network."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_dialogue_adapter import DialogueUnderstandingTransport
from agent_console.catalogue_dialogue_input import DialogueBinding
from agent_console.catalogue_dialogue_protocol import (
    REVISION,
    WIRE,
    DialoguePurposePolicy,
    project,
)
from agent_console.catalogue_dialogue_wire import (
    INTENT_VERSION,
    RELATION,
    prepared_parts,
)
from agent_console.conversation_catalogue_input import bind_catalogue, identity
from agent_console.conversation_relation_context import sealed_snapshot
from agent_console.draft_assistance import DraftAssistanceError, ObservationState
from agent_console.private_conversation import digest
from test_openai_responses_draft_adapter import _completed
from test_structured_understanding_adapter import prepared  # noqa: F401


@pytest.fixture
def dialogue(prepared):  # noqa: F811
    old = prepared
    p = replace(
        old.profile,
        adapter_revision=REVISION,
        output_schema_version=WIRE,
        profile_revision_id="profile:dialogue",
    )
    ctx = NS(
        principal_id="actor", scope=NS(tenant_id="tenant", security_domain="domain")
    )
    now = datetime.now(UTC)
    policy = DialoguePurposePolicy(
        True,
        "actor",
        "tenant",
        "domain",
        p.profile_revision_id,
        p.profile_digest,
        "d" * 64,
        now + timedelta(hours=1),
    )
    user = {
        "messageId": "1",
        "text": "请检查《园区停水通知核对材料》。",
        "createdAt": now.isoformat(),
    }
    frame = project(
        [
            dict(
                source=dict(
                    resource_id="knowledge:notice", revision_id="r1", digest="a" * 64
                ),
                sourceContentDigest="b" * 64,
                sourceSchema="document-review-source.v1",
                synthetic=True,
                name="园区停水通知核对材料",
            )
        ],
        identity(ctx, "chat", "1", 2),
        policy,
        complete=True,
    )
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
    content = copy.deepcopy(old.envelope)
    content["messages"] = [{"id": "user:1", "text": user["text"]}]
    content["previousAssistantResponse"] = None
    content = json.dumps(content, ensure_ascii=False)
    port = NS(policy=policy, clock=lambda: now)
    binding = DialogueBinding(port, ctx, frame, snap, {}, content)
    transport = DialogueUnderstandingTransport(old.transport.configuration)
    transport.isolation_enabled = False
    with bind_catalogue(binding):
        request = transport.prepare(invocation_id="one", content=content, profile=p)
    value = copy.deepcopy(old.value)
    value.update(relation="INDEPENDENT", currentQuestionToken=None)
    for slot in value["understanding"].values():
        if isinstance(slot, dict):
            slot["sourceRefs"] = ["user:1"]
    token = frame["candidates"][0]["token"]
    result = dict(
        result=value,
        candidateSuggestions=[dict(token=token, frameDigest=frame["frameDigest"])],
        sourceDecision=dict(
            relevance="UNDETERMINED",
            metadataEvidence=[],
            criticalUnknowns=[],
            selectionReason="",
            version=INTENT_VERSION,
            intent="AUTO_USE_EXPLICIT_UNIQUE",
            token=token,
            frameDigest=frame["frameDigest"],
            dialogueDigest="e" * 64,
            userMessageDigest=digest(user),
            evidence=[dict(messageId="user:1", text=user["text"])],
        ),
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


def response(c, value):
    calls = []
    body = _completed(value)
    body["model"] = "gpt-6.1-sol"

    def exchange(**kwargs):
        calls.append(kwargs["request"].payload)
        return 200, json.dumps(body).encode(), "one-response", 1

    c.transport.exchange = exchange
    with bind_catalogue(c.binding):
        observed = c.transport.dispatch(
            invocation_id="one", request=c.request, credential=None, profile=c.profile
        )
    return observed, calls


def test_single_call_actual_full_metering_and_unique_is_inference_not_confirmation(
    dialogue,
):
    c = dialogue
    observed, calls = response(c, c.result)
    assert len(calls) == 1 and calls[0] == c.request.payload
    assert c.request.quote.input_token_upper_bound == len(c.request.payload)
    assert observed.state is ObservationState.SUCCEEDED
    d = observed.conversation_route["sourceDecision"]
    assert d["autoEligibility"] == "VERIFIED_UNIQUE_EXPLICIT_INFERENCE"
    assert d["basis"] == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION"
    assert d["verifiedEvidence"][0]["start"] == 0
    assert observed.conversation_route["dialogueDigest"] == "e" * 64
    sent, frame, base = prepared_parts(c.request.payload)
    assert (
        sent["tools"] == []
        and sent["tool_choice"] == "none"
        and len(base["input"]) == 2
    )
    assert frame["complete"] is True


def test_unique_without_literal_user_specification_needs_business_choice(dialogue):
    c = dialogue
    raw = copy.deepcopy(c.result)
    raw["sourceDecision"]["evidence"][0]["text"] = "a name invented by the model"
    observed, calls = response(c, raw)
    assert len(calls) == 1 and observed.state is ObservationState.SUCCEEDED
    d = observed.conversation_route["sourceDecision"]
    assert d["autoEligibility"] == "NO_AUTOMATIC_ADOPTION" and not d["verifiedEvidence"]
    assert d["evidenceState"] == "UNVERIFIED_MODEL_QUOTE"


@pytest.mark.parametrize(
    "fault", ["token", "frame", "dialogue", "message", "scope", "extra"]
)
def test_wrong_source_or_user_binding_cannot_become_automatic_adoption(dialogue, fault):
    c = dialogue
    raw = copy.deepcopy(c.result)
    if fault == "token":
        raw["sourceDecision"]["token"] = "0" * 64
    elif fault == "frame":
        raw["sourceDecision"]["frameDigest"] = "0" * 64
    elif fault == "dialogue":
        raw["sourceDecision"]["dialogueDigest"] = "0" * 64
    elif fault == "message":
        raw["sourceDecision"]["userMessageDigest"] = "0" * 64
    elif fault == "scope":
        raw["sourceDecision"]["evidence"][0]["messageId"] = "someone-else"
    else:
        raw["sourceDecision"]["execute"] = True
    observed, calls = response(c, raw)
    assert len(calls) == 1 and observed.state is ObservationState.FAILED
    assert observed.conversation_route is None


def test_raw_client_history_cannot_replace_true_canonical_user_content(dialogue):
    c = dialogue
    with (
        bind_catalogue(c.binding),
        pytest.raises(DraftAssistanceError, match="CANONICAL_CONTENT"),
    ):
        c.transport.prepare(
            invocation_id="one", content="forged earlier user", profile=c.profile
        )


def test_incomplete_catalogue_never_becomes_automatic_even_if_model_says_unique(
    dialogue,
):
    c = dialogue
    frame = copy.deepcopy(c.binding.frame)
    frame["complete"] = False
    frame["frameDigest"] = digest(
        {k: v for k, v in frame.items() if k != "frameDigest"}
    )
    snap = copy.deepcopy(c.binding.snapshot)
    snap["input"]["catalogueFrameDigest"] = frame["frameDigest"]
    c.binding = replace(c.binding, frame=frame, snapshot=snap)
    with bind_catalogue(c.binding):
        c.request = c.transport.prepare(
            invocation_id="one", content=c.binding.content, profile=c.profile
        )
    raw = copy.deepcopy(c.result)
    raw["candidateSuggestions"][0]["frameDigest"] = frame["frameDigest"]
    raw["sourceDecision"]["frameDigest"] = frame["frameDigest"]
    observed, _ = response(c, raw)
    assert observed.state is ObservationState.SUCCEEDED
    assert (
        observed.conversation_route["sourceDecision"]["autoEligibility"]
        == "NO_AUTOMATIC_ADOPTION"
    )


def fragment_request(c, text, title):
    """Controlled provider contract probe, not proof of a real model's relevance."""
    frame = project(
        [
            dict(
                source=dict(
                    resource_id="knowledge:notice", revision_id="r1", digest="a" * 64
                ),
                sourceContentDigest="b" * 64,
                sourceSchema="document-review-source.v1",
                synthetic=True,
                name=title,
            )
        ],
        c.binding.frame["binding"],
        c.binding.port.policy,
        complete=True,
    )
    snap = copy.deepcopy(c.binding.snapshot)
    snap["input"]["catalogueFrameDigest"] = frame["frameDigest"]
    snap["input"]["dialogueUserMessageDigest"] = digest(text)
    content = json.loads(c.binding.content)
    content["messages"][0]["text"] = text
    c.binding = replace(
        c.binding,
        frame=frame,
        snapshot=snap,
        content=json.dumps(content, ensure_ascii=False),
    )
    with bind_catalogue(c.binding):
        c.request = c.transport.prepare(
            invocation_id="one", content=c.binding.content, profile=c.profile
        )
    raw = copy.deepcopy(c.result)
    token = frame["candidates"][0]["token"]
    raw["candidateSuggestions"] = [dict(token=token, frameDigest=frame["frameDigest"])]
    raw["sourceDecision"].update(
        intent="AUTO_USE_RELEVANT_UNIQUE",
        token=token,
        frameDigest=frame["frameDigest"],
        userMessageDigest=digest(text),
        evidence=[dict(messageId="user:1", text=text)],
        relevance="DIRECT_USER_GOAL_MATCH",
        metadataEvidence=[dict(path="name", valueDigest=digest(title))],
        selectionReason="按当前业务问题推断采用这份材料，可更正。",
    )
    return raw


@pytest.mark.parametrize(
    "text,title",
    [
        ("交接材料帮我看看", "服务移交记录与核对规范（合成）"),
        ("帮我看看哪些采购订单还没交", "十一月采购订单及到货记录（合成）"),
        ("停水通知有没有容易误解的地方", "园区临时供水维护通知与参照说明（合成）"),
    ],
)
def test_business_fragments_do_not_require_exact_resource_name(dialogue, text, title):
    raw = fragment_request(dialogue, text, title)
    observed, calls = response(dialogue, raw)
    assert observed.state is ObservationState.SUCCEEDED and len(calls) == 1
    decision = observed.conversation_route["sourceDecision"]
    assert decision["autoEligibility"] == "VERIFIED_UNIQUE_BUSINESS_INFERENCE"
    assert decision["basis"] == "SYSTEM_INFERENCE_NOT_USER_CONFIRMATION"
    assert (
        decision["verifiedMetadataEvidence"]
        == raw["sourceDecision"]["metadataEvidence"]
    )
    assert title not in text


@pytest.mark.parametrize(
    "fault", ["period", "entity", "environment", "no-relevance", "no-metadata"]
)
def test_unique_does_not_resolve_critical_business_uncertainty(dialogue, fault):
    raw = fragment_request(dialogue, "交接材料帮我看看", "移交记录（合成）")
    if fault in {"period", "entity", "environment"}:
        raw["sourceDecision"]["criticalUnknowns"] = [fault.upper()]
    elif fault == "no-relevance":
        raw["sourceDecision"]["relevance"] = "UNDETERMINED"
    else:
        raw["sourceDecision"]["metadataEvidence"] = []
    observed, calls = response(dialogue, raw)
    assert observed.state is ObservationState.SUCCEEDED and len(calls) == 1
    assert (
        observed.conversation_route["sourceDecision"]["autoEligibility"]
        == "NO_AUTOMATIC_ADOPTION"
    )


@pytest.mark.parametrize(
    "fault", ["invented-value", "policy-environment", "unknown-path"]
)
def test_metadata_evidence_cannot_invent_facts_or_use_norm_as_task_environment(
    dialogue, fault
):
    raw = fragment_request(dialogue, "交接材料帮我看看", "移交记录（合成）")
    if fault == "invented-value":
        raw["sourceDecision"]["metadataEvidence"][0]["valueDigest"] = "0" * 64
    else:
        raw["sourceDecision"]["metadataEvidence"][0]["path"] = (
            "documentMetadata/0/scope"
            if fault == "policy-environment"
            else "inventedSummary"
        )
    observed, calls = response(dialogue, raw)
    assert observed.state is ObservationState.FAILED and len(calls) == 1
    assert observed.conversation_route is None


@pytest.mark.parametrize("uncertain", [False, True])
def test_selection_owner_requires_verified_model_decision_not_unique_alone(
    dialogue, uncertain
):
    from agent_console.catalogue_source_selection import CatalogueSourceSelection

    c = dialogue
    raw = fragment_request(c, "交接材料帮我看看", "移交记录(合成)")
    if uncertain:
        raw["sourceDecision"]["criticalUnknowns"] = ["PERIOD"]
    observed, _ = response(c, raw)
    decision = observed.conversation_route["sourceDecision"]
    actual = NS(
        snapshot=NS(adapter_revision=c.profile.adapter_revision),
        conversation_route=observed.conversation_route,
    )
    binding = replace(c.binding, dialogue={"dialogueDigest": "e" * 64})
    command = dict(
        sourceDecisionDigest=decision["decisionDigest"],
        candidateToken=decision["token"],
        basis="SYSTEM_INFERENCE_NOT_USER_CONFIRMATION",
    )
    owner = object.__new__(CatalogueSourceSelection)
    if uncertain:
        with pytest.raises(
            DraftAssistanceError, match="AUTOMATIC_SELECTION_UNAVAILABLE"
        ):
            owner._inference(actual, binding, command)
    else:
        owner._inference(actual, binding, command)
        command["basis"] = "USER_CONFIRMED"
        with pytest.raises(
            DraftAssistanceError, match="AUTOMATIC_SELECTION_UNAVAILABLE"
        ):
            owner._inference(actual, binding, command)


@pytest.mark.parametrize("wrong_work_relation", [False, True])
def test_qa_continuation_keeps_prior_answer_without_claiming_an_unstarted_task(
    dialogue, wrong_work_relation
):
    c = dialogue
    snap = copy.deepcopy(c.binding.snapshot)
    snap["input"].update(
        dialoguePrior=True,
        stage="CONVERSATION_CONTINUATION",
        goal=None,
        priorUnderstanding={
            "kind": "SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION",
            "resultKind": "DIRECT_ANSWER",
            "answer": "审批是对业务事项作决定。",
        },
    )
    c.binding = replace(c.binding, snapshot=snap)
    with bind_catalogue(c.binding):
        c.request = c.transport.prepare(
            invocation_id="one", content=c.binding.content, profile=c.profile
        )
    raw = copy.deepcopy(c.result)
    raw["result"].update(
        kind="DIRECT_ANSWER",
        intent="ANSWER",
        relation=RELATION if wrong_work_relation else "INDEPENDENT",
        understanding=[],
        title=None,
        description=None,
        answer="审核侧重核对资料与要求是否相符。",
    )
    raw["candidateSuggestions"] = []
    raw["sourceDecision"].update(intent="NONE", token=None, evidence=[])
    observed, calls = response(c, raw)
    assert len(calls) == 1
    if wrong_work_relation:
        assert observed.state is ObservationState.FAILED
    else:
        assert observed.state is ObservationState.SUCCEEDED
        assert observed.result_kind.value == "DIRECT_ANSWER"
        assert observed.conversation_route["intent"] == "ANSWER"
        assert (
            observed.conversation_route["sourceDecision"]["autoEligibility"]
            == "NO_AUTOMATIC_ADOPTION"
        )
        sent, _, _ = prepared_parts(c.request.payload)
        saved = json.loads(sent["input"][-1]["content"][0]["text"])
        assert (
            saved["goal"] is None
            and saved["priorUnderstanding"]["answer"] == "审批是对业务事项作决定。"
        )
