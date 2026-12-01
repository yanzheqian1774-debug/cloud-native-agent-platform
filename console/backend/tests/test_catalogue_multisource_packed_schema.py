"""Lossless wire encoding; no provider or database calls."""

import copy
import json
from dataclasses import replace

import pytest
from agent_console.catalogue_multisource_wire import (
    INSTRUCTIONS,
    packed_schema,
    prepared_parts,
    schema,
)
from agent_console.conversation_catalogue_input import bind_catalogue
from agent_console.draft_assistance import DraftAssistanceError
from test_catalogue_multisource import build  # noqa: F401
from test_structured_understanding_adapter import prepared  # noqa: F401


def expand(item, definitions):
    if isinstance(item, dict):
        if "$ref" in item:
            assert set(item) == {"$ref"}
            return expand(
                definitions[item["$ref"].removeprefix("#/$defs/")], definitions
            )
        return {k: expand(v, definitions) for k, v in item.items() if k != "$defs"}
    if isinstance(item, list):
        return [expand(v, definitions) for v in item]
    return item


def test_exact_sharing_and_old_new_prepared_parts(build):  # noqa: F811
    case = build(count=11, prior_text="Canonical prior output " * 150)
    document = json.loads(case.request.payload)
    logical = schema(case.binding.snapshot["input"], case.binding.frame)
    packed = document["text"]["format"]["schema"]
    assert packed == packed_schema(logical)
    assert expand(packed, packed["$defs"]) == logical
    assert document["instructions"] == INSTRUCTIONS
    assert json.loads(document["input"][1]["content"][0]["text"]) == case.binding.frame
    assert (
        json.loads(document["input"][2]["content"][0]["text"])
        == case.binding.snapshot["input"]
    )
    new_parts = prepared_parts(case.request.payload)
    document["text"]["format"]["schema"] = logical
    old_parts = prepared_parts(json.dumps(document).encode())
    assert new_parts[1:] == old_parts[1:]
    assert packed_schema(logical) == packed_schema(copy.deepcopy(logical))


@pytest.mark.parametrize(
    "change", ["unknown", "cycle", "constraint", "extra_definition"]
)
def test_only_exact_canonical_or_exact_pack_is_accepted(build, change):  # noqa: F811
    case = build()
    document = json.loads(case.request.payload)
    packed = document["text"]["format"]["schema"]
    name = next(iter(packed["$defs"]))
    if change == "unknown":
        packed["$defs"][name] = {"$ref": "#/$defs/unknown"}
    elif change == "cycle":
        packed["$defs"][name] = {"$ref": "#/$defs/" + name}
    elif change == "constraint":
        packed["$defs"][name] = {"type": "null"}
    else:
        packed["$defs"]["unexpected"] = {"type": "null"}
    with pytest.raises(DraftAssistanceError, match="DIALOGUE_PREPARED_CHANGED"):
        prepared_parts(json.dumps(document).encode())


def test_actual_byte_bound_is_not_relaxed(build):  # noqa: F811
    case = build()
    configuration = replace(case.transport.configuration, maximum_input_tokens=1)
    transport = type(case.transport)(configuration)
    with (
        bind_catalogue(case.binding),
        pytest.raises(DraftAssistanceError, match="PROVIDER_INPUT_BOUND_EXCEEDED"),
    ):
        transport.prepare(
            invocation_id="never-dispatched",
            content=case.binding.content,
            profile=case.profile,
        )
    assert transport.dispatch_count == 0


def test_default_bound_rejects_jointly_large_valid_frame_and_context(build):  # noqa: F811
    from test_catalogue_multisource import items

    data = items(16)
    for index, item in enumerate(data):
        title = str(index) + "T" * 199
        item["sourceTitle"] = title
        item["documentTitles"] = [title]
        item["documentMetadata"][0]["title"] = title
    case = build(data=data)
    snapshot = copy.deepcopy(case.binding.snapshot)
    snapshot["input"].update(
        priorUnderstanding={
            "kind": "SERVER_CANONICAL_PRIOR_MODEL_OBSERVATION",
            "answer": "P" * 20000,
        },
        serverUserMessages=[{"id": "server-message:previous", "text": "Business goal"}],
        dialoguePrior=True,
        stage="UNSTARTED_GOAL_DIALOGUE",
    )
    assert len(str(snapshot["input"]).encode()) <= 24000
    assert len(json.dumps(case.binding.frame, ensure_ascii=False).encode()) <= 24000
    assert len(case.binding.frame["candidates"]) == 16
    assert not case.binding.frame["truncated"]
    assert case.transport.configuration.maximum_input_tokens == 65536
    with (
        bind_catalogue(replace(case.binding, snapshot=snapshot)),
        pytest.raises(DraftAssistanceError, match="PROVIDER_INPUT_BOUND_EXCEEDED"),
    ):
        case.transport.prepare(
            invocation_id="offline-joint-bound",
            content=case.binding.content,
            profile=case.profile,
        )
    assert case.transport.dispatch_count == 0
