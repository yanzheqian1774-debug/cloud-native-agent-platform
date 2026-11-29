"""Measure actual serialized provider requests, without credentials or network."""

import json
from pathlib import Path
from types import SimpleNamespace as NS

from agent_console import native_loop_provider as provider
from agent_console.native_semantic_document_tools import CRITERIA
from agent_runtime.native_loop import Limits
from test_native_semantic_document import GOAL, library, proposal, report


class Captured(Exception):
    pass


def capture(
    monkeypatch, env, observations, *, maximum=16384, semantic=True, native_limit=65536
):
    payloads = []

    def exchange(**kwargs):
        payloads.append(kwargs["request"].payload)
        raise Captured

    monkeypatch.setattr(provider, "planning_transport", lambda _: NS(exchange=exchange))
    monkeypatch.setattr(
        provider, "planning_credentials", lambda *_: NS(resolve=lambda *_: object())
    )
    monkeypatch.setattr(provider, "budget_quote", lambda _: object())
    context = dict(
        identity="exact-invocation",
        goal=GOAL,
        criteria=CRITERIA,
        context=dict(
            domain="DOCUMENT_REVIEW",
            answerSchema=env.lib.answer_schema,
            documentInventory=env.lib.inventory(),
            questionContracts=env.lib.question_contracts(),
            **(
                {"documentSemanticMode": "document-semantic-advice.v1"}
                if semantic
                else {}
            ),
        ),
        tools=[t.descriptor() for t in env.lib.tools],
        limits=vars(Limits()),
        observations=observations,
    )
    config = NS(
        native_model_id="same-model",
        maximum_output_tokens=8192,
        maximum_input_tokens=native_limit,
        maximum_response_bytes=64000,
        planning_model_policy=True,
    )
    job = provider.NativeDecisionJob(
        config, NS(maximum_input_bytes=maximum), "exact-invocation", context
    )
    try:
        result = job.run(lambda _: None)
    except Captured:
        return payloads[0]
    assert not payloads
    return result


def test_water_serialized_all_five_decision_inputs_and_limits(monkeypatch, tmp_path):
    fixture = json.loads(
        Path(__file__).with_name("semantic_document_water_fixture.json").read_text()
    )
    env = library(fixture["source"], fixture["rules"])
    p = proposal(env, 21)
    r, ctx = report(env, p)
    sizes = []
    for observations in [
        [],
        env.observations[:1],
        env.observations[:2],
        env.observations,
        ctx["observations"],
    ]:
        payload = capture(monkeypatch, env, observations)
        assert isinstance(payload, bytes), payload
        doc = json.loads(payload)
        data = json.loads(doc["input"])
        assert data["observations"] == observations
        assert all("inputSchema" not in t for t in data["tools"])
        assert doc["text"]["format"]["schema"]["properties"]["decision"]["anyOf"]
        sizes.append(len(payload))
    assert max(sizes) <= 65536
    assert max(sizes) > 16384
    assert capture(monkeypatch, env, env.observations, native_limit=16384) == {
        "failure": "NATIVE_DECISION_INPUT_LIMIT"
    }
    (tmp_path / "sizes.json").write_text(
        json.dumps(
            dict(
                requestBytes=sizes,
                proposalBytes=len(json.dumps(p).encode()),
                reportBytes=len(json.dumps(r).encode()),
            )
        )
    )
    print("SERIALIZED_REQUEST_BYTES", sizes)


def test_oversize_stops_before_credentials_or_send_and_legacy_is_unchanged(monkeypatch):
    env = library()
    observations = [{"kind": "TOOL_RESULT", "output": "x" * 70000}]
    assert capture(monkeypatch, env, observations) == {
        "failure": "NATIVE_DECISION_INPUT_LIMIT"
    }
    legacy = json.loads(
        capture(
            monkeypatch,
            env,
            [{"kind": "TOOL_RESULT", "output": "x" * 20000}],
            semantic=False,
        )
    )
    assert all("inputSchema" in t for t in json.loads(legacy["input"])["tools"])


def test_draft_content_bound_is_separate_from_native_wire_bound(monkeypatch):
    import pytest
    from agent_console.draft_assistance import (
        DraftAssistanceError,
        DraftAssistanceService,
    )

    draft = NS(profile=NS(maximum_input_bytes=16384))
    DraftAssistanceService._validate_content(draft, "content-key", "x" * 16384)
    with pytest.raises(DraftAssistanceError, match="DRAFT_CONTENT_INVALID"):
        DraftAssistanceService._validate_content(draft, "content-key", "x" * 16385)
    env = library()
    # This Native request exceeds the draft-content bound, yet fits its real
    # configured conservative65536-byte token upper bound.
    wire = capture(monkeypatch, env, [{"kind": "TOOL_RESULT", "output": "x" * 20000}])
    assert isinstance(wire, bytes) and 16384 < len(wire) < 65536
