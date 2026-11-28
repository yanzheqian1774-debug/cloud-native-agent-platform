"""All sent inputs gate free text and private history, even with no proposal."""

import json
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_derived_read import (
    project_catalogue_response,
    retain_catalogue_response,
)
from agent_console.catalogue_invocation_provenance import KEY
from agent_console.catalogue_understanding_service import (
    CatalogueDraftAssistanceService,
    verify_proposals,
)
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftInvocationState,
    DraftResponse,
    DraftResultKind,
    ObservationState,
    ProviderObservation,
)
from agent_console.draft_assistance_api import _payload, install_draft_assistance_routes
from fastapi import FastAPI
from test_catalogue_invocation_provenance import saved  # noqa: F401
from test_conversation_catalogue_input import owner  # noqa: F401
from test_conversation_source_reads import readable_source  # noqa: F401


@pytest.fixture
def guarded(saved):  # noqa: F811
    e = saved
    proof = e.recorded.conversation_context[KEY]
    value = replace(
        e.recorded,
        state=DraftInvocationState.SUCCEEDED,
        result_kind=DraftResultKind.DIRECT_ANSWER,
        conversation_route={
            "candidateFrameDigest": proof["frameDigest"],
            "candidateDependenciesDigest": proof["dependenciesDigest"],
        },
    )
    service = object.__new__(CatalogueDraftAssistanceService)
    service.profile = e.owner.service.profile
    service.repository = NS(get=lambda *args: value)
    service.catalogue_input = e.owner.port
    service._read_receipt = lambda ctx, identity: DraftResponse(value)
    e.owner.port.service = service
    return NS(e=e, value=value, service=service)


def test_free_text_uses_revoked_unsuggested_candidate_and_is_never_public_qa(guarded):
    g = guarded
    observation = ProviderObservation(
        "one",
        ObservationState.SUCCEEDED,
        result_kind=DraftResultKind.DIRECT_ANSWER,
        answer="Readable document contains a responsibility gap.",
        conversation_route={
            "candidateFrameDigest": g.e.binding.frame["frameDigest"],
            "candidateDependenciesDigest": g.e.recorded.conversation_context[KEY][
                "dependenciesDigest"
            ],
            "candidateSuggestionTokens": [],
        },
    )
    g.e.owner.f.allowed.clear()
    checked = verify_proposals(g.e.binding, observation)
    assert checked.answer == observation.answer  # Preserve original owner result.
    assert checked.conversation_route["candidateSuggestions"] == []
    assert (
        checked.conversation_route["catalogueDerivedReadability"]
        == "SOURCE_ACCESS_UNAVAILABLE"
    )
    raw = _payload(DraftResponse(g.value, answer=observation.answer))["result"]
    visible = project_catalogue_response(g.e.owner.port, g.e.owner.context, raw)
    assert visible["answer"] is None
    assert visible["conversationDelivery"]["state"] == "ACCESS_RESTRICTED"
    assert "Readable document" not in json.dumps(visible)
    assert g.value.state is DraftInvocationState.SUCCEEDED


def test_original_private_pipeline_selects_v5_and_masks_retained_body(
    guarded, monkeypatch
):
    import copy
    from contextlib import nullcontext

    from agent_console import private_conversation_api as private_api
    from agent_console.conversation_actions import reference
    from agent_console.private_conversation import PrivateConversations

    g = guarded
    app = FastAPI()
    app.state.conversation_catalogue_input = g.e.owner.port
    prior = NS(
        repository=g.service.repository,
        profile=NS(
            profile_revision_id="old", adapter_revision="v4-structured-conversation"
        ),
    )
    install_draft_assistance_routes(prior)(
        app, lambda request: (None, g.e.owner.context), None, None
    )
    source = reference("DRAFT", _payload(DraftResponse(g.value))["result"])
    original = "Readable document original private answer"
    stored_message = {
        "message_id": "assistant",
        "sequence": 1,
        "author_id": "assistant",
        "content": original,
        "focus_link_id": None,
        "disposition": "RECORDED",
        "created_at": g.value.created_at,
        "request_key": "kept",
    }
    stored_fact = {
        "message_id": "assistant",
        "kind": "SOURCE",
        "facts": {
            "assistantResponse": True,
            "state": "SUCCEEDED",
            "source": source,
            "response": {"answer": original},
        },
    }
    row = {
        "conversation_id": "chat",
        "title": "Test",
        "version": 1,
        "created_at": g.value.created_at,
        "archived_at": None,
        "owner_id": g.e.owner.context.principal_id,
    }

    class C:
        def pipeline(self):
            return nullcontext()

        def execute(self, sql, params=()):
            assert not any(x in sql for x in ("INSERT", "UPDATE", "DELETE"))
            if "to_regclass" in sql:
                return NS(fetchone=lambda: {"t": None})
            if "FROM private_conversation.messages " in sql:
                values = [stored_message]
            elif "FROM private_conversation.message_facts " in sql:
                values = [stored_fact]
            elif (
                "private_conversation.links" in sql
                or "private_conversation.action_intents" in sql
            ):
                values = []
            else:
                pytest.fail("unexpected SQL in bounded pure fixture")
            return NS(fetchall=lambda: copy.deepcopy(values))

    @contextmanager
    def connect():
        yield C()

    records = PrivateConversations("not-a-connection", lambda *args: None)
    records.connect = connect
    records.owned = lambda *args: row
    monkeypatch.setattr(private_api, "PrivateConversations", lambda *args: records)
    from agent_console import conversation_journey

    monkeypatch.setattr(
        conversation_journey, "install", lambda *args: None
    )  # Schema/unused route setup only, not source_read or mask.
    private_api.install_private_conversations(app, None, None, NS(), (), "pure-fixture")
    assert app.state.conversation_actions.records is records
    assert records.read(g.e.owner.context, "chat")["messages"][0]["content"] == original
    # Actual private API source_read closure -> dynamic DRAFT reader -> v5 READ
    # closure -> original PrivateConversations._read mask; no helper substituted.
    g.e.owner.f.allowed.clear()
    hidden = records.read(g.e.owner.context, "chat")["messages"][0]
    assert hidden["facts"]["readable"] is False
    assert "Readable document" not in hidden["content"] + json.dumps(hidden["facts"])
    assert stored_message["content"] == original
    assert stored_fact["facts"]["response"]["answer"] == original
    g.e.owner.f.allowed.add("human:ordinary")
    assert records.read(g.e.owner.context, "chat")["messages"][0]["content"] == original


def test_private_fact_retains_original_result_but_public_source_read_stays_denied(
    guarded,
):
    g = guarded
    raw = _payload(DraftResponse(g.value, answer="Readable document original answer"))[
        "result"
    ]
    inserted = []

    class C:
        def execute(self, sql, params):
            return NS(fetchone=lambda: None)

    @contextmanager
    def connect():
        yield C()

    records = NS(
        connect=connect,
        scope=lambda ctx: ("tenant", "domain"),
        owned=lambda *args: {"archived_at": None},
    )

    def source_read(ctx, source):
        return g.service.read(ctx, source["invocationId"])

    def insert(c, ctx, row, key, content, kind, facts, digest):
        inserted.append({"content": content, "kind": kind, "facts": facts})
        return "message:kept"

    actions = NS(records=records, source_read=source_read, insert=insert)
    g.e.owner.f.allowed.clear()
    result = retain_catalogue_response(
        actions,
        g.e.owner.context,
        "chat",
        raw,
        request_key="original",
        message_id="message",
        service=g.service,
    )
    assert result["conversationDelivery"]["state"] == "SAVED"
    assert inserted[0]["content"] == raw["answer"]
    assert inserted[0]["facts"]["response"]["answer"] == raw["answer"]
    with pytest.raises(DraftAssistanceError):
        actions.source_read(g.e.owner.context, inserted[0]["facts"]["source"])
    assert (
        project_catalogue_response(g.e.owner.port, g.e.owner.context, result)["answer"]
        is None
    )
    # Restoration of exact READ can reveal the original retained facts; no new
    # model or source selection is needed or invoked.
    g.e.owner.f.allowed.add("human:ordinary")
    assert (
        project_catalogue_response(g.e.owner.port, g.e.owner.context, result)["answer"]
        == raw["answer"]
    )
    assert len(inserted) == 1


def test_actual_empty_catalogue_qa_does_not_depend_on_source_owner_availability(
    guarded,
):
    g = guarded
    context = dict(g.value.conversation_context)
    from agent_console.catalogue_invocation_provenance import provenance
    from agent_console.conversation_catalogue_input import project

    frame = project(
        [], g.e.binding.frame["binding"], g.e.owner.port.policy, status="UNAVAILABLE"
    )
    from agent_console.conversation_relation_context import (
        metadata_for_snapshot,
        sealed_snapshot,
    )
    from agent_console.private_conversation import digest

    snapshot = sealed_snapshot(
        "chat",
        "message",
        None,
        {
            "goal": None,
            "scope": None,
            "stage": "INITIAL_UNDERSTANDING",
            "currentQuestion": None,
        },
    )
    snapshot["input"]["catalogueFrameDigest"] = frame["frameDigest"]
    snapshot["contextDigest"] = digest(
        {"snapshot": snapshot["contextDigest"], "catalogue": frame["frameDigest"]}
    )
    proof = provenance(replace(g.e.binding, frame=frame, snapshot=snapshot))
    context = metadata_for_snapshot(snapshot)
    context[KEY] = proof
    value = replace(
        g.value,
        conversation_context=context,
        input_source=None,
        conversation_route={
            "candidateFrameDigest": proof["frameDigest"],
            "candidateDependenciesDigest": proof["dependenciesDigest"],
        },
    )
    g.service._read_receipt = lambda *args: DraftResponse(value)
    g.e.owner.port.access.execute = lambda *args: pytest.fail(
        "empty catalogue QA must not read resource directory"
    )
    raw = _payload(DraftResponse(value, answer="Correlation alone is not causation."))[
        "result"
    ]
    visible = project_catalogue_response(g.e.owner.port, g.e.owner.context, raw)
    assert visible["answer"] == raw["answer"]
    assert visible["catalogueObservation"]["state"] == "AS_SENT_METADATA_CURRENT_READ"


def test_existing_get_exposes_exact_v5_metadata_but_never_reads_legacy_as_v5(guarded):
    from agent_console.workbench_bff import PREFIX

    g = guarded
    app = FastAPI()
    app.state.conversation_catalogue_input = g.e.owner.port
    legacy = replace(
        g.value,
        invocation_id="legacy",
        profile_revision_id="old",
        conversation_context=None,
        conversation_route=None,
    )
    g.service.repository.get = lambda scope, identity: (
        legacy if identity == "legacy" else g.value
    )
    prior = NS(
        repository=g.service.repository,
        profile=NS(
            profile_revision_id="old", adapter_revision="v4-structured-conversation"
        ),
        read=lambda *args: DraftResponse(legacy),
    )
    install_draft_assistance_routes(prior)(
        app, lambda request: (None, g.e.owner.context), None, None
    )
    get = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", "")
        == PREFIX + "/draft-assistance/invocations/{invocation_id}"
        and "GET" in route.methods
    )
    result = get(g.value.invocation_id, NS(app=app))["result"]
    observed = result["catalogueObservation"]
    assert observed["state"] == "AS_SENT_METADATA_CURRENT_READ"
    assert observed["frameDigest"] == g.e.binding.frame["frameDigest"]
    assert observed["candidates"][0]["name"] == "Readable document"
    assert (
        observed["candidates"][0]["token"]
        == g.e.binding.frame["candidates"][0]["token"]
    )
    assert (
        "role" not in observed["candidates"][0]
        and observed["adoption"] == "NOT_ADOPTED"
    )
    g.e.owner.port.access.execute = lambda *args: pytest.fail(
        "legacy must keep original reader"
    )
    assert "catalogueObservation" not in get("legacy", NS(app=app))["result"]


def test_generation_purpose_expiry_does_not_reauthorize_or_hide_readable_history(
    guarded,
):
    from agent_console.catalogue_invocation_provenance import restore

    g = guarded
    g.e.owner.port.policy = replace(
        g.e.owner.port.policy, expires_at=g.e.owner.port.clock()
    )
    g.e.owner.port.access.execute = lambda *args: pytest.fail(
        "history must not enter generation admission"
    )
    value = _payload(DraftResponse(g.value, answer="Original readable answer"))[
        "result"
    ]
    visible = project_catalogue_response(g.e.owner.port, g.e.owner.context, value)
    assert visible["answer"] == value["answer"]
    assert visible["catalogueObservation"]["state"] == "AS_SENT_METADATA_CURRENT_READ"
    with pytest.raises(DraftAssistanceError, match="PURPOSE_CHANGED"):
        restore(
            g.e.owner.port,
            g.e.owner.context,
            g.value,
            conversation="chat",
            message="message",
        )
    g.e.owner.f.allowed.clear()
    assert (
        project_catalogue_response(g.e.owner.port, g.e.owner.context, value)["answer"]
        is None
    )
