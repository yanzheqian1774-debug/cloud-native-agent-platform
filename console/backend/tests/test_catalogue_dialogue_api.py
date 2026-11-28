# ruff: noqa: F401,F811 -- Shared isolated fixtures; actual owner tests separately.
"""Versioned HTTP opt-in and original-key lifecycle, without network/provider."""

from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console import (
    catalogue_derived_read,
    conversation_actions,
    conversation_answer_retention,
)
from agent_console import catalogue_invocation_provenance as provenance
from agent_console import draft_assistance_api as api
from agent_console.catalogue_dialogue_input import DialogueMetadataPort
from agent_console.conversation_catalogue_input import current_catalogue
from agent_console.workbench_bff import PREFIX
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_catalogue_dialogue_adapter import dialogue
from test_structured_understanding_adapter import prepared


@pytest.mark.parametrize(
    "mode",
    [
        "new",
        "REQUESTED",
        "AUTHORIZATION_PENDING",
        "OUTCOME_UNKNOWN",
        "SUCCEEDED",
        "REQUESTED_EXPIRED",
        "SUCCEEDED_EXPIRED",
    ],
)
def test_exact_protocol_same_key_pending_and_dispatched_history(
    dialogue, monkeypatch, mode
):
    d = dialogue
    calls = []
    state = mode.removesuffix("_EXPIRED")
    old = (
        None
        if mode == "new"
        else NS(
            invocation_id="old",
            profile_revision_id=d.profile.profile_revision_id,
            state=NS(value=state),
            snapshot=None,
            conversation_context={
                "conversationId": "chat",
                "messageId": "1",
                "contextDigest": d.binding.snapshot["contextDigest"],
            },
        )
    )
    repo = NS(get_by_key=lambda *a: old, get=lambda *a: old)

    def begin(ctx, **kwargs):
        assert current_catalogue().frame == d.binding.frame
        assert kwargs["content"] == d.binding.content
        calls.append("begin")
        return {"invocationId": "new", "state": "SUCCEEDED"}

    selected = NS(
        profile=d.profile,
        repository=repo,
        begin=begin,
        authorization=NS(context_admission=None),
        read=lambda *a: {"invocationId": "old", "state": state},
        authorize_stream=lambda *a: None,
    )
    port = object.__new__(DialogueMetadataPort)
    port.policy = (
        replace(d.binding.port.policy, expires_at=d.binding.port.clock())
        if mode.endswith("_EXPIRED")
        else d.binding.port.policy
    )
    port.clock = d.binding.port.clock
    port.service = selected
    port.prepare = lambda *a: calls.append("discover") or d.binding
    if old:
        port.prepare = lambda *a: pytest.fail("old key must not rediscover")
    monkeypatch.setattr(
        provenance, "restore", lambda *a, **kw: calls.append("restore") or d.binding
    )
    prior = NS(
        profile=NS(
            profile_revision_id="old-v4", adapter_revision="v4-structured-conversation"
        ),
        repository=repo,
        authorize_stream=lambda *a: None,
    )
    app = FastAPI()
    app.state.conversation_catalogue_input = port
    app.state.conversation_actions = object()
    monkeypatch.setattr(api, "_payload", lambda v: {"result": v})
    monkeypatch.setattr(
        conversation_answer_retention, "require_target", lambda *a: None
    )
    monkeypatch.setattr(
        catalogue_derived_read, "retain_catalogue_response", lambda *a, **kw: a[3]
    )
    monkeypatch.setattr(
        catalogue_derived_read, "project_catalogue_response", lambda *a, **kw: a[2]
    )
    monkeypatch.setattr(
        conversation_actions,
        "original_action",
        lambda req, ctx, kind, body, invoke: invoke(),
    )
    api.install_draft_assistance_routes(prior)(
        app, lambda req: (object(), d.binding.context), lambda *a: None, None
    )
    with TestClient(app) as client:
        response = client.post(
            PREFIX + "/draft-assistance/invocations",
            json=dict(
                idempotencyKey="same",
                content="not trusted as canonical history",
                conversationId="chat",
                conversationMessageId="1",
                conversationProtocol="catalogue-dialogue.v1",
                conversationRouting=True,
            ),
        )
    if mode == "REQUESTED_EXPIRED":
        assert response.status_code == 403, response.text
        assert response.json()["reasonCode"] == "DIALOGUE_PURPOSE_CHANGED"
        assert calls == []
    else:
        assert response.status_code == 201, response.text
        assert calls == (
            ["discover", "begin"]
            if mode == "new"
            else ["restore", "begin"]
            if state in {"REQUESTED", "AUTHORIZATION_PENDING"}
            else []
        )
