# ruff: noqa: F811 -- Imported pytest fixture parameters.
"""Pure in-process route join; owner/source semantics covered separately."""

from types import SimpleNamespace as NS

import pytest
from agent_console import catalogue_invocation_provenance as provenance
from agent_console import conversation_actions, conversation_answer_retention
from agent_console.conversation_catalogue_input import current_catalogue
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.workbench_bff import PREFIX
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_conversation_catalogue_input import owner  # noqa: F401
from test_conversation_source_reads import readable_source  # noqa: F401


@pytest.mark.parametrize(
    "mode",
    [
        "new",
        "AUTHORIZATION_PENDING",
        "OUTCOME_UNKNOWN",
        "AUTHORIZATION_PENDING_EXPIRED",
        "SUCCEEDED_EXPIRED",
    ],
)
def test_opt_in_first_request_or_same_snapshot_resume_and_unknown_is_read_only(
    owner, monkeypatch, mode
):
    from agent_console import draft_assistance_api as api

    binding = owner.port.prepare(owner.context, "chat", "message")
    calls = []
    expired = mode.endswith("_EXPIRED")
    state = mode.removesuffix("_EXPIRED")
    if expired:
        from dataclasses import replace

        owner.port.policy = replace(owner.port.policy, expires_at=owner.port.clock())
    old = (
        None
        if mode == "new"
        else NS(
            invocation_id="old",
            profile_revision_id="profile:new",
            state=NS(value=state),
            conversation_context={
                "conversationId": "chat",
                "messageId": "message",
                "contextDigest": binding.snapshot["contextDigest"],
            },
            snapshot=None,
        )
    )
    repository = NS(get=lambda *args: old, get_by_key=lambda *args: old)

    def begin(context, **kwargs):
        assert context is owner.context
        assert current_catalogue().frame == binding.frame
        calls.append("begin")
        return {"invocationId": "new", "state": "SUCCEEDED"}

    selected = NS(
        profile=owner.service.profile,
        repository=repository,
        authorization=NS(context_admission=None),
        begin=begin,
        read=lambda *args: {"invocationId": "old", "state": state},
        authorize_stream=lambda *args: None,
    )
    owner.port.service = selected
    if mode == "new":
        owner.port.prepare = lambda *args: calls.append("discover") or binding
    else:
        owner.port.prepare = lambda *args: pytest.fail("do not rediscover existing key")
        monkeypatch.setattr(
            provenance,
            "restore",
            lambda *args, **kwargs: calls.append("restore") or binding,
        )
    prior = NS(
        profile=NS(
            profile_revision_id="prior", adapter_revision="v4-structured-conversation"
        ),
        repository=repository,
        authorize_stream=lambda *args: None,
    )
    app = FastAPI()
    app.state.conversation_catalogue_input = owner.port
    app.state.conversation_actions = object()
    monkeypatch.setattr(api, "_payload", lambda value: {"result": value})
    monkeypatch.setattr(
        conversation_answer_retention, "require_target", lambda *args: None
    )
    monkeypatch.setattr(
        conversation_answer_retention, "retain", lambda *args, **kwargs: args[-1]
    )
    monkeypatch.setattr(
        conversation_actions,
        "original_action",
        lambda request, context, kind, body, invoke: invoke(),
    )
    install_draft_assistance_routes(prior)(
        app, lambda request: (object(), owner.context), lambda *args: None, None
    )
    with TestClient(app) as client:
        response = client.post(
            PREFIX + "/draft-assistance/invocations",
            json={
                "idempotencyKey": "same-key",
                "content": "Original request",
                "conversationId": "chat",
                "conversationMessageId": "message",
            },
        )
        if mode == "OUTCOME_UNKNOWN":
            readback = client.post(
                PREFIX + "/draft-assistance/invocations/old/resubmit",
                json={"idempotencyKey": "same-key", "content": "Original request"},
            )
            assert readback.status_code == 200
            assert readback.json()["result"]["state"] == "OUTCOME_UNKNOWN"
    if mode == "AUTHORIZATION_PENDING_EXPIRED":
        assert response.status_code == 404
        assert response.json()["reasonCode"] == "CATALOGUE_PURPOSE_CHANGED"
        assert calls == []
        return
    assert response.status_code == 201, response.text
    if mode == "new":
        assert calls == ["discover", "begin"]
    elif mode == "AUTHORIZATION_PENDING":
        assert calls == ["restore", "begin"]
    else:
        assert calls == [] and response.json()["result"]["state"] == state
