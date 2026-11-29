# ruff: noqa: F401,F811 -- Explicit pytest fixtures used by imported fixture functions.
"""Route protocol joins only; no database, provider or authorization shortcuts."""

from types import SimpleNamespace as NS

import pytest
from agent_console import (
    catalogue_derived_read,
    conversation_actions,
    conversation_answer_retention,
)
from agent_console.catalogue_dialogue_input import DialogueMetadataPort
from agent_console.catalogue_multisource_input import MultisourceMetadataPort
from agent_console.conversation_catalogue_input import current_catalogue
from agent_console.draft_assistance_api import install_draft_assistance_routes
from agent_console.workbench_bff import PREFIX
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_catalogue_dialogue_adapter import dialogue
from test_catalogue_multisource import build
from test_conversation_catalogue_input import owner
from test_conversation_source_reads import readable_source
from test_structured_understanding_adapter import prepared


@pytest.mark.parametrize(
    "port_version,requested,expected",
    [
        ("legacy", None, "catalogue"),
        ("v5", "catalogue-dialogue.v1", "dialogue"),
        ("v6", "catalogue-multisource.v1", "dialogue"),
        ("v5", None, "root"),
        ("v6", None, "root"),
        ("v5", "catalogue-multisource.v1", "reject"),
        ("v6", "catalogue-dialogue.v1", "reject"),
        ("legacy", "catalogue-dialogue.v1", "reject"),
        ("v6", "not-a-public-protocol", "schema"),
    ],
)
def test_only_explicit_supported_matching_protocol_uses_dialogue(
    owner, dialogue, build, monkeypatch, port_version, requested, expected
):
    from agent_console import draft_assistance_api as api

    calls = []
    if port_version == "legacy":
        binding = owner.port.prepare(owner.context, "chat", "message")
        # Real old CatalogueBinding deliberately has no content attribute.
        assert not hasattr(binding, "content")
        port, context = owner.port, owner.context
        profile, message = owner.service.profile, "message"
    else:
        fixture = dialogue if port_version == "v5" else build(count=2)
        binding, profile = fixture.binding, fixture.profile
        context, message = binding.context, "1"
        port = object.__new__(
            DialogueMetadataPort if port_version == "v5" else MultisourceMetadataPort
        )
        port.policy, port.clock = binding.port.policy, binding.port.clock
    repo = NS(get_by_key=lambda *a: None)

    def selected_begin(ctx, **kwargs):
        assert ctx is context
        assert current_catalogue().frame == binding.frame
        calls.append(("catalogue", kwargs["content"]))
        return {"invocationId": "selected", "state": "SUCCEEDED"}

    def root_begin(ctx, **kwargs):
        assert ctx is context
        calls.append(("root", kwargs["content"]))
        return {"invocationId": "root", "state": "SUCCEEDED"}

    port.service = NS(
        profile=profile,
        repository=repo,
        authorization=NS(context_admission=None),
        begin=selected_begin,
        authorize_stream=lambda *a: None,
    )
    port.prepare = lambda *a: calls.append(("discover", None)) or binding
    prior = NS(
        profile=NS(
            profile_revision_id="prior", adapter_revision="v4-structured-conversation"
        ),
        repository=repo,
        authorization=NS(context_admission=None),
        begin=root_begin,
        authorize_stream=lambda *a: None,
    )
    app = FastAPI()
    app.state.conversation_catalogue_input = port
    app.state.conversation_actions = object()
    monkeypatch.setattr(api, "_payload", lambda v: {"result": v})
    monkeypatch.setattr(
        conversation_answer_retention, "require_target", lambda *a: None
    )
    monkeypatch.setattr(conversation_answer_retention, "retain", lambda *a, **kw: a[3])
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
    install_draft_assistance_routes(prior)(
        app, lambda req: (object(), context), lambda *a: None, None
    )
    body = dict(
        idempotencyKey="one",
        content="Original request",
        conversationId="chat",
        conversationMessageId=message,
    )
    if requested is not None:
        body["conversationProtocol"] = requested
    with TestClient(app) as client:
        result = client.post(PREFIX + "/draft-assistance/invocations", json=body)
    if expected in {"reject", "schema"}:
        assert result.status_code == (422 if expected == "schema" else 403), result.text
        assert calls == []
    else:
        assert result.status_code == 201, result.text
        expected_content = (
            binding.content if expected == "dialogue" else "Original request"
        )
        assert calls == (
            [("root", expected_content)]
            if expected == "root"
            else [("discover", None), ("catalogue", expected_content)]
        )
