"""Pure v2 admission -> persisted fact -> WorkReader, real owner checks, no DB."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.catalogue_business_admission import CatalogueBusinessAdmission
from agent_console.catalogue_business_work_reader import CatalogueBusinessWorkReader
from agent_console.catalogue_invocation_provenance import KEY, VERSION
from agent_console.catalogue_source_selection import VERSION as SELECTION_VERSION
from agent_console.conversation_catalogue_input import dependency_digest, identity
from agent_console.draft_assistance import (
    DraftInvocationState,
    DraftResultKind,
    DraftScope,
)
from agent_console.owned_business_policy import OwnedBusinessPolicy
from agent_console.plan_suggestion_domain import ExactReference
from agent_console.private_conversation import digest
from agent_console.resource_automation_policy import source_digest
from agent_console.resource_use_domain import canonical_digest
from test_conversation_source_reads import readable_source  # noqa: F401
from test_draft_assistance import build
from test_owned_business_policy import document


@pytest.fixture
def binding(readable_source, tmp_path, monkeypatch):  # noqa: F811
    from agent_console import catalogue_business_admission as a
    from agent_console import catalogue_business_work_reader as w
    from agent_console import (
        conversation_goal_selection,
        draft_assistance_postgres,
        ontology_action_correction,
        owned_resource_assembly,
    )

    raw = document()
    now = datetime.now(UTC)
    raw.update(enabled=True, expiresAt=(now + timedelta(minutes=20)).isoformat())
    source = dict(resource_id="knowledge:docs", revision_id="1", digest="a" * 64)
    content = readable_source.content
    raw["scopes"][0].update(source=source, sourceContentDigest=source_digest(content))
    raw["scopes"][0]["documentRules"]["source"] = source
    path = tmp_path / "standing-policy.json"
    path.write_text(json.dumps(raw))
    path.chmod(0o600)
    policy = OwnedBusinessPolicy.load(path)
    ctx = NS(
        principal_id=policy.subjectId,
        scope=NS(tenant_id=policy.tenantId, security_domain=policy.securityDomain),
    )
    old, *_ = build()
    v = old.begin(
        __import__("test_draft_assistance").context(),
        key="one",
        content="review materials",
    ).invocation
    selected = dict(
        source=source,
        sourceContentDigest=source_digest(content),
        sourceSchema="document-review-source.v1",
    )
    candidate = {**selected, "token": "t" * 64}
    bound = identity(ctx, "chat", "message", 2)
    proof = dict(
        version=VERSION,
        inputVersion="SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1",
        frameDigest="f" * 64,
        dependenciesDigest=dependency_digest([candidate]),
        purposePolicyDigest="e" * 64,
        binding=bound,
        status="AVAILABLE",
        truncated=False,
        candidates=[candidate],
    )
    v = replace(
        v,
        scope=DraftScope.from_context(ctx),
        initiating_principal_id=ctx.principal_id,
        state=DraftInvocationState.SUCCEEDED,
        result_kind=DraftResultKind.DRAFT_READY,
        snapshot=NS(
            adapter_revision="v5-catalogue-understanding", profile_digest="c" * 64
        ),
        profile_revision_id="profile:v5",
        conversation_context={
            KEY: proof,
            "conversationId": "chat",
            "messageId": "message",
        },
        conversation_route=dict(
            candidateFrameDigest="f" * 64,
            candidateDependenciesDigest=proof["dependenciesDigest"],
        ),
    )
    receipt = dict(
        version=SELECTION_VERSION,
        actor=ctx.principal_id,
        tenant=policy.tenantId,
        domain=policy.securityDomain,
        conversation="chat",
        message="message",
        goalId=None,
        requestKey="choose",
        requestDigest="d" * 64,
        invocationId=v.invocation_id,
        aggregateVersion=v.aggregate_version,
        terminalObservationId=v.terminal_observation_id,
        frameDigest="f" * 64,
        candidateToken="t" * 64,
        selectedBusinessSource=selected,
        modelInputSource=None,
        modelEvidence="AS_SENT_CATALOGUE_METADATA_NOT_SOURCE_BODY",
        previousSelectionDigest=None,
        journalVersionBefore=3,
    )
    sel = dict(recordDigest=digest(receipt), receipt=receipt)
    config = dict(profile_revision_id=v.profile_revision_id, profile_digest="c" * 64)
    record = dict(
        configuration=config,
        conversation_id="chat",
        account_id=policy.accountId,
        budget_allowance_id=policy.allowanceId,
        experience_policy_digest=policy.rootPolicyDigest,
        owned_understanding_policy_digest="e" * 64,
        question_only=False,
    )
    row = dict(
        context_id=v.context_id,
        tenant_id=policy.tenantId,
        security_domain=policy.securityDomain,
        subject_id=policy.subjectId,
        record=record,
    )
    db = NS(
        value=v,
        stored=None,
        bound=False,
        allowed=True,
        revoked=False,
        selection=sel,
        journal=dict(
            version=4,
            state=dict(
                phase="CREATE",
                draft=dict(invocationId=v.invocation_id, inputSource=None),
                catalogueSelection=sel,
            ),
        ),
    )
    problem = ExactReference(
        resource_id="problem", revision_id="problem:1", digest="9" * 64
    )

    class C:
        def execute(self, sql, args=()):
            result = None
            if "to_regclass" in sql:
                result = {"name": True}
            elif "context_call_requests" in sql:
                result = row
            elif "SELECT f.facts" in sql:
                result = dict(
                    facts={"catalogueSelection": receipt}, request_digest="d" * 64
                )
            elif (
                "SELECT owner_id,archived_at FROM private_conversation.conversations"
                in sql
            ):
                result = dict(owner_id=policy.subjectId, archived_at=None)
            elif "SELECT principal_id,tenant_id,security_domain,status" in sql:
                result = dict(
                    principal_id=policy.subjectId,
                    tenant_id=policy.tenantId,
                    security_domain=policy.securityDomain,
                    status="ENABLED",
                )
            elif "FROM authorization_admin.active_generation" in sql:
                result = dict(generation=36, recovery_epoch=0)
            elif "FROM authorization_admin.owned_business_admissions" in sql:
                result = db.stored
            elif sql.startswith(
                "INSERT INTO authorization_admin.owned_business_admissions"
            ):
                db.stored = dict(
                    admission_id=args[0], record_digest=args[-2], record=args[-1].obj
                )
            elif "FROM authorization_admin.context_call_objects" in sql:
                result = (
                    dict(
                        invocation_id=v.invocation_id,
                        context_id=v.context_id,
                        resource_id="problem",
                    )
                    if db.bound
                    else None
                )
            elif "FROM business_problem_authority.problems" in sql:
                result = dict(
                    owner_id=policy.subjectId,
                    current_revision_id=problem.revision_id,
                    digest=problem.digest,
                )
            elif (
                "context_call_revocations" in sql or "owned_business_revocations" in sql
            ):
                result = {"revoked": True} if db.revoked else None
            elif "pg_advisory_xact_lock" in sql or sql.startswith(
                "SELECT 1 FROM draft_assistance"
            ):
                pass
            else:
                pytest.fail("unexpected SQL " + sql)
            return NS(fetchone=lambda: copy.deepcopy(result))

    c = C()

    def grants(context, members, **kwargs):
        assert (
            context is ctx
            and kwargs["connection"] is c
            and not kwargs["configure_transaction"]
        )
        return [db.allowed] * len(members)

    auth = NS(has_current_grants=grants)
    admission = NS(
        configuration=config,
        experience=NS(
            understanding_policy_digest="e" * 64,
            _require=lambda *a: None,
            require_record=lambda *a: None,
        ),
    )

    def published(connection, scope, kind, ref, **kwargs):
        assert connection is c and kind == "KNOWLEDGE" and ref.model_dump() == source
        assert kwargs == {"_published_binding": True}
        return content, "Synthetic document"

    monkeypatch.setattr(a, "read_published", published)
    monkeypatch.setattr(w, "read_published", published)
    monkeypatch.setattr(
        draft_assistance_postgres.PostgresDraftAssistanceRepository,
        "_latest",
        lambda *a: db.value,
    )
    monkeypatch.setattr(
        conversation_goal_selection,
        "journal_for_invocation",
        lambda *a, **k: (None, db.journal),
    )
    monkeypatch.setattr(
        conversation_goal_selection, "selected_journal", lambda *a, **k: db.journal
    )
    monkeypatch.setattr(
        ontology_action_correction, "project", lambda self, c, ctx, b: b
    )
    monkeypatch.setattr(
        owned_resource_assembly, "project", lambda self, c, ctx, b, plan: b
    )
    reader = CatalogueBusinessWorkReader(
        path, auth, 36, 0, catalogue_admission=admission, selection=None
    )
    owner = object.__new__(CatalogueBusinessAdmission)
    owner.policy, owner.path, owner.catalogue_admission = policy, path, admission
    owner.work_reader = reader
    owner.grants = NS(
        authorization=auth, generation=NS(generation=36), recovery_epoch=0
    )
    owner.selection = NS(
        records=None,
        port=NS(policy=NS(permits=lambda *a: True), clock=lambda: now),
        service=NS(profile=None),
    )
    # Original policy/identity grant gate is mocked at its existing trusted boundary.
    owner._policy = lambda *a: (
        dict(account_id=policy.accountId),
        now,
        policy.expiresAt,
    )
    return NS(
        owner=owner,
        reader=reader,
        c=c,
        ctx=ctx,
        db=db,
        problem=problem,
        source=selected,
        policy=policy,
    )


def test_admission_then_work_uses_selected_body_without_forging_model_input(binding):
    e = binding
    e.owner.admit(e.c, e.ctx, e.db.value.invocation_id)
    r = e.db.stored["record"]
    assert r["schemaVersion"] == "owned-business-admission.v2-catalogue"
    assert r["modelInputSource"] is None and e.db.value.input_source is None
    assert r["selectedBusinessSource"] == r["inputSource"] == e.source
    assert r["modelEvidence"] == "AS_SENT_CATALOGUE_METADATA_NOT_SOURCE_BODY"
    assert canonical_digest(r) == e.db.stored["record_digest"]
    e.db.bound = True
    b = e.reader.work(e.c, e.ctx, e.problem)
    assert b.scope == e.policy.scopes[0] and not b.history_only
    assert e.db.value.input_source is None


@pytest.mark.parametrize(
    "fault", ["scope", "revoke", "read", "fact", "model_source", "context", "result"]
)
def test_v2_business_binding_fails_closed(binding, fault):
    e = binding
    e.owner.admit(e.c, e.ctx, e.db.value.invocation_id)
    e.db.bound = True
    if fault == "scope":
        e.db.stored["record"]["inputSource"]["sourceContentDigest"] = "0" * 64
        e.db.stored["record_digest"] = canonical_digest(e.db.stored["record"])
    elif fault == "revoke":
        e.db.revoked = True
    elif fault == "read":
        e.db.allowed = False
    elif fault == "fact":
        e.db.stored["record"]["catalogueSelection"]["receipt"]["requestKey"] = "fake"
        e.db.stored["record_digest"] = canonical_digest(e.db.stored["record"])
    elif fault == "model_source":
        e.db.value = replace(e.db.value, input_source=e.source)
    elif fault == "context":
        e.db.value = replace(e.db.value, context_id="other")
    elif fault == "result":
        e.db.value = replace(e.db.value, state=DraftInvocationState.OUTCOME_UNKNOWN)
    with pytest.raises((AuthorityError, ValueError)):
        e.reader.work(e.c, e.ctx, e.problem)


def test_admission_rechecks_current_model_purpose_even_after_choice(binding):
    e = binding
    e.owner.selection.port.policy.permits = lambda *args: False
    with pytest.raises(AuthorityError, match="PURPOSE_CHANGED"):
        e.owner.admit(e.c, e.ctx, e.db.value.invocation_id)
    assert e.db.stored is None and e.db.value.input_source is None


def test_legacy_work_record_delegates_original_owner_instead_of_v2(
    binding, monkeypatch
):
    from agent_console.owned_business_work_reader import OwnedBusinessWorkReader

    e = binding
    e.db.bound = True
    e.db.stored = {
        "admission_id": "legacy",
        "record": {"schemaVersion": "owned-business-admission.v1"},
    }
    e.db.stored["record_digest"] = canonical_digest(e.db.stored["record"])
    expected = object()
    calls = []
    monkeypatch.setattr(
        OwnedBusinessWorkReader,
        "work",
        lambda self, *a, **k: calls.append((a, k)) or expected,
    )
    assert (
        e.reader.work(e.c, e.ctx, e.problem, source_digest="original", history=True)
        is expected
    )
    assert calls == [
        ((e.c, e.ctx, e.problem), {"source_digest": "original", "history": True})
    ]
