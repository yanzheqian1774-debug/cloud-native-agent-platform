"""The synthetic provider binds its answer to the actual transmitted request."""

import json
from types import SimpleNamespace

import pytest
from agent_console.catalogue_multisource_wire import decode, prepared_parts
from agent_console.draft_assistance import DraftAssistanceError
from test_catalogue_multisource import build  # noqa: F401
from test_structured_understanding_adapter import prepared  # noqa: F401
from test_subject_transport_support import response_for, response_for_request


def test_provider_fixture_tracks_changed_frame_without_weakening_decoder(build):  # noqa: F811
    earlier = build(1)
    actual = build(2)
    _, old_frame, old_base = prepared_parts(earlier.request.payload)
    old_snapshot = json.loads(old_base["input"][-1]["content"][0]["text"])
    pre_read = SimpleNamespace(
        frame=old_frame,
        dialogue={
            "dialogueDigest": old_snapshot["dialogueDigest"],
            "userMessageDigest": old_snapshot["dialogueUserMessageDigest"],
        },
    )
    stale = response_for(pre_read, "1", "Synthetic question")
    with pytest.raises(DraftAssistanceError, match="DIALOGUE_OUTPUT_INVALID"):
        decode(json.dumps(stale), actual.request.payload, frozenset({"user:1"}))
    response = response_for_request(
        json.loads(actual.request.payload), "1", "Synthetic question"
    )
    text = response["output"][0]["content"][0]["text"]
    decoded = decode(text, actual.request.payload, frozenset({"user:1"}))
    assert decoded[0]["kind"] == "DIRECT_ANSWER"
    wrong_identity = json.loads(text)
    wrong_identity["sourceDecision"]["userMessageDigest"] = "0" * 64
    with pytest.raises(DraftAssistanceError, match="DIALOGUE_OUTPUT_INVALID"):
        decode(
            json.dumps(wrong_identity), actual.request.payload, frozenset({"user:1"})
        )
