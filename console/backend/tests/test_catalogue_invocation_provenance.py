"""Original typed repository/CAS and JSON codec; no SQL or extra storage."""

import copy
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_invocation_provenance import (
    KEY,
    RESUMABLE,
    CatalogueInvocationRepository,
    provenance,
    restore,
)
from agent_console.conversation_catalogue_input import REVISION, VERSION, bind_catalogue
from agent_console.conversation_relation_context import (
    bind_snapshot,
    metadata_for_snapshot,
)
from agent_console.draft_assistance import (
    AuthorizationState,
    DraftAssistanceError,
    DraftInvocationState,
    DraftScope,
    InMemoryDraftAssistanceRepository,
)
from agent_console.draft_assistance_postgres import _invocation, _record
from test_conversation_catalogue_input import owner  # noqa: F401
from test_conversation_source_reads import readable_source  # noqa: F401
from test_draft_assistance import build, context


@pytest.fixture
def saved(owner):  # noqa: F811
    b = owner.port.prepare(owner.context, "chat", "message")
    service, *_ = build(authorization_state=AuthorizationState.PENDING)
    original = service.begin(
        context(), key="original", content="Original exact content"
    ).invocation
    candidate = replace(
        original,
        scope=DraftScope.from_context(owner.context),
        initiating_principal_id=owner.context.principal_id,
        profile_revision_id=owner.service.profile.profile_revision_id,
        conversation_context=metadata_for_snapshot(b.snapshot),
    )
    repository = CatalogueInvocationRepository(
        InMemoryDraftAssistanceRepository(), candidate.profile_revision_id
    )
    with bind_catalogue(b):
        value, won = repository.claim(candidate)
    assert won
    return NS(
        owner=owner,
        binding=b,
        candidate=candidate,
        recorded=value,
        repository=repository,
    )


def test_original_repository_codec_retains_only_noncontent_provenance_before_prepare(
    saved,
):
    s = saved
    encoded = _record(s.recorded)
    restored = _invocation(encoded)
    assert restored.conversation_context[KEY] == provenance(s.binding)
    assert restored.state is DraftInvocationState.AUTHORIZATION_PENDING
    proof_text = str(restored.conversation_context[KEY])
    assert "Readable document" not in proof_text
    assert "originalContent" not in proof_text and "credential" not in proof_text
    with bind_catalogue(s.binding):
        replay, won = s.repository.claim(s.candidate)
    assert not won and replay == s.recorded


def test_restore_reads_original_tuple_never_reenumerates_and_matches_original_frame(
    saved, monkeypatch
):
    s = saved
    from agent_console import conversation_sources

    monkeypatch.setattr(
        conversation_sources,
        "identities",
        lambda *args: pytest.fail("must not rediscover"),
    )
    binding = restore(
        s.owner.port,
        s.owner.context,
        _invocation(_record(s.recorded)),
        conversation="chat",
        message="message",
    )
    assert binding.frame == s.binding.frame
    assert binding.snapshot == s.binding.snapshot
    assert len(s.owner.f.loaded) == 2


@pytest.mark.parametrize("fault", ["purpose", "journal", "frame", "actor", "revoke"])
def test_restore_refuses_changed_facts_without_replacing_original_frame(saved, fault):
    s = saved
    original = copy.deepcopy(s.recorded.conversation_context)
    record = s.recorded
    if fault == "purpose":
        s.owner.port.policy = replace(
            s.owner.port.policy, authorization_reference_digest="0" * 64
        )
    elif fault == "journal":
        s.owner.port._version = lambda *args: 4
    elif fault == "frame":
        changed = copy.deepcopy(record.conversation_context)
        changed[KEY]["frameDigest"] = "0" * 64
        record = replace(record, conversation_context=changed)
    elif fault == "actor":
        record = replace(record, initiating_principal_id="other")
    else:
        s.owner.f.allowed.clear()
    from agent_console.authority_contracts import AuthorityError

    with pytest.raises((DraftAssistanceError, AuthorityError, ValueError)):
        restore(
            s.owner.port,
            s.owner.context,
            record,
            conversation="chat",
            message="message",
        )
    assert s.recorded.conversation_context == original


def test_failed_claim_stops_original_service_before_prepare_or_provider(saved):
    s = saved
    service, _, _, transport, *_ = build()

    class RejectingRepository:
        def get_by_key(self, *args):
            return None

        def claim(self, candidate):
            raise OSError("durable store unavailable")

    service.repository = RejectingRepository()
    service.profile = replace(
        service.profile, adapter_revision=REVISION, output_schema_version=VERSION
    )
    with (
        pytest.raises(OSError),
        bind_catalogue(s.binding),
        bind_snapshot(s.binding.snapshot),
    ):
        service.begin(
            context(), key="new", content="Do not dispatch before saved provenance"
        )
    assert transport.dispatch_count == 0


def test_unknown_and_dispatched_states_are_not_resume_candidates():
    for state in (
        DraftInvocationState.OUTCOME_UNKNOWN,
        DraftInvocationState.DISPATCH_RECORDED,
        DraftInvocationState.SUCCEEDED,
    ):
        assert state.value not in RESUMABLE
    assert {
        "AUTHORIZATION_PENDING",
        "REQUESTED",
        "REQUESTED_AWAITING_CONTENT",
    } == RESUMABLE


def test_real_service_claim_and_guard_exit_precede_proposal_read_owner():
    from contextlib import contextmanager
    from datetime import timedelta

    from agent_console.catalogue_understanding_service import (
        CatalogueDraftAssistanceService,
    )
    from agent_console.conversation_catalogue_input import (
        CatalogueBinding,
        CataloguePurposePolicy,
        identity,
        project,
    )
    from agent_console.conversation_relation_context import sealed_snapshot
    from agent_console.private_conversation import digest

    old, authorization, credentials, transport, resource_use, evidence = build()
    old.profile = replace(
        old.profile, adapter_revision=REVISION, output_schema_version=VERSION
    )
    ctx = context()
    policy = CataloguePurposePolicy(
        True,
        ctx.principal_id,
        ctx.scope.tenant_id,
        ctx.scope.security_domain,
        old.profile.profile_revision_id,
        old.profile.profile_digest,
        "d" * 64,
        old.clock() + timedelta(hours=1),
    )
    frame = project(
        [
            {
                "source": {
                    "resource_id": "knowledge:test",
                    "revision_id": "1",
                    "digest": "a" * 64,
                },
                "sourceContentDigest": "b" * 64,
                "sourceSchema": "document-review-source.v1",
                "synthetic": True,
            }
        ],
        identity(ctx, "chat", "message", 0),
        policy,
    )
    snapshot = sealed_snapshot(
        "chat",
        "message",
        None,
        {"currentQuestion": None, "catalogueFrameDigest": frame["frameDigest"]},
    )
    snapshot["contextDigest"] = digest(
        {"snapshot": snapshot["contextDigest"], "catalogue": frame["frameDigest"]}
    )
    inside, reads = [], []

    @contextmanager
    def guard(*args):
        inside.append(True)
        try:
            yield
        finally:
            inside.pop()

    old.budget.dispatch_guard = guard

    def recheck(binding, tokens, **kwargs):
        assert not inside, "must not acquire owner connection inside dispatch guard"
        reads.append(True)
        return []

    binding = CatalogueBinding(NS(recheck=recheck), ctx, frame, snapshot)
    dispatch = transport.dispatch

    from agent_console.conversation_catalogue_input import dependency_digest

    def response(**kwargs):
        assert inside
        assert (
            KEY
            in service.repository.get_by_key(
                DraftScope.from_context(ctx), ctx.principal_id, "one"
            ).conversation_context
        )
        observation = dispatch(**kwargs)
        return replace(
            observation,
            conversation_route={
                "relation": "INDEPENDENT",
                "currentQuestionToken": None,
                "candidateFrameDigest": frame["frameDigest"],
                "candidateDependenciesDigest": dependency_digest(frame["candidates"]),
                "candidateSuggestionTokens": [],
            },
        )

    transport.dispatch = response
    service = CatalogueDraftAssistanceService(
        CatalogueInvocationRepository(old.repository, old.profile.profile_revision_id),
        old.profile,
        authorization,
        old.model_resolver,
        old.peppers,
        credentials,
        transport,
        resource_use,
        evidence,
        old.budget,
        clock=old.clock,
        identity_factory=old.identity_factory,
    )
    with bind_catalogue(binding), bind_snapshot(snapshot):
        result = service.begin(
            ctx,
            key="one",
            content="A clear original business question with requirements",
        )
    assert result.invocation.state is DraftInvocationState.SUCCEEDED
    assert reads == [True] and transport.dispatch_count == 1
    assert (
        result.invocation.conversation_route["candidateSuggestionState"]
        == "READ_VERIFIED_AT_OBSERVATION_PROPOSAL_ONLY"
    )
