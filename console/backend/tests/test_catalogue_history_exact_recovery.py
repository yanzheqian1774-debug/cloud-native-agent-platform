# ruff: noqa: F401,F811 -- Imported isolated PostgreSQL fixture injection.
"""Actual exact grant expiry/recovery; synthetic stored records, no model dispatch."""

import copy
import hashlib
import os
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from agent_console.authority_configuration import (
    CredentialConfiguration,
    RequestabilityRule,
    StaticGrant,
)
from agent_console.authority_contracts import (
    AuthorityError,
    CredentialId,
    ExactGrant,
    GrantSource,
)
from agent_console.catalogue_history_access import recover_inputs
from agent_console.conversation_actions import reference as source_reference
from agent_console.draft_assistance import DraftAssistanceError, DraftResponse
from agent_console.draft_assistance_api import _payload
from agent_console.grant_administration_application import (
    GrantAdministrationService,
    GrantRevocationCommand,
)
from agent_console.plan_suggestion_domain import PlanningError
from agent_console.private_conversation import digest
from agent_console.test_resource_read_access import prepare
from agent_console.test_resource_read_policy import TestReadPolicy
from agent_console.workbench_prepared_resources import (
    PreparedResourceTargets,
    reference,
)
from catalogue_history_stored_support import append_followup, stored
from psycopg.types.json import Jsonb
from test_development_administrator import setup

pytestmark = pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)


@pytest.fixture
def recovery(stored, tmp_path):
    e = stored
    gen = e.generation[0]
    target = e.proofdata["candidates"][0]
    ref = target["source"]
    knowledge = ExactGrant(
        "KNOWLEDGE",
        "READ_RESOURCE",
        reference("knowledge", ref["resource_id"], ref["revision_id"]),
    )
    raw = "synthetic-history-policy-credential"
    secret = tmp_path / "issuer.secret"
    secret.write_text(raw)
    secret.chmod(0o600)
    cred = CredentialConfiguration(
        CredentialId("history-policy"),
        hashlib.sha256(raw.encode()).hexdigest(),
        "service:history-test-read",
        e.owner.scope,
        e.stamp + timedelta(hours=4),
        GrantSource.SERVICE_ONLY,
        (
            StaticGrant(
                ExactGrant(
                    "GRANT_ADMIN",
                    "DECIDE",
                    "grant-scope:"
                    + e.owner.scope.tenant_id
                    + ":"
                    + e.owner.scope.security_domain,
                ),
                GrantSource.STATIC_META,
            ),
        ),
    )
    # DRAFT leases stay effective; only the Knowledge lease will expire.
    accounts = tuple(
        replace(a, grants=tuple(g for g in a.grants if g.grant != knowledge))
        if a.principal_id == e.owner.principal_id
        else a
        for a in gen.local_accounts
    )
    e.generation[0] = replace(
        gen,
        credentials=(*gen.credentials, cred),
        local_accounts=accounts,
        requestability=(
            *gen.requestability,
            RequestabilityRule(
                "KNOWLEDGE", "READ_RESOURCE", "knowledge:", "READONLY_WORK_EXECUTION"
            ),
        ),
    )
    grants = GrantAdministrationService(
        e.repo,
        e.reader,
        lambda: e.generation[0],
        continuation_owner=None,
        target_validator=PreparedResourceTargets(),
        recovery_epoch=1,
    )
    policy = TestReadPolicy(
        schemaVersion="test-resource-read-policy.v1",
        policyId="history-test",
        policyVersion="1",
        enabled=True,
        tenant=e.owner.scope.tenant_id,
        securityDomain=e.owner.scope.security_domain,
        subjects=(e.owner.principal_id,),
        issuer=cred.principal_id,
        credentialPath=secret,
        expiresAt=e.stamp + timedelta(hours=1),
        grantTTLSeconds=120,
        targets=[
            dict(
                owner="KNOWLEDGE",
                action="READ_RESOURCE",
                resource=knowledge.exact_resource,
                digest=ref["digest"],
                purpose="READONLY_WORK_EXECUTION",
            )
        ],
    )
    with e.repo.connection_scope() as c:
        first = prepare(policy, grants, e.owner, c, "original-knowledge-read")
    assert first["items"][0]["state"] == "APPROVED"
    assert (
        e.records.read_messages(e.owner, e.chat)["messages"][-1]["content"]
        == e.original_body
    )
    with e.repo.connection_scope() as c:
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=now()-i"
            "nterval '2 hours', expires_at=now()-interval '1 hour' WH"
            "ERE owner='KNOWLEDGE'"
        )
    e.grants, e.read_policy = grants, policy
    e.original = copy.deepcopy(_payload(DraftResponse(e.value)))
    e.sources = [source_reference("DRAFT", e.original["result"])]

    def run(policy0=policy, ctx=None):
        with e.repo.connection_scope() as c:
            return recover_inputs(
                c, ctx or e.owner, e.chat, e.service, e.sources, policy0, grants
            )

    e.run = run
    return e


def test_effective_draft_expired_knowledge_recovers_only_original_exact_input(recovery):
    e = recovery
    masked = e.records.read_messages(e.owner, e.chat)["messages"][-1]
    assert masked["facts"]["readState"] == "ACCESS_RESTRICTED"
    result = e.run()
    assert [r["state"] for r in result] == ["APPROVED"]
    page = e.records.read_messages(e.owner, e.chat)
    assert page["messages"][-1]["content"] == e.original_body
    assert [r["state"] for r in e.run()] == ["EFFECTIVE"]
    assert _payload(e.service.read(e.owner, e.value.invocation_id)) == e.original
    with e.repo.connection_scope() as c:
        rows = c.execute(
            "SELECT owner,action,count(*) n FROM authorization_admin."
            "grants GROUP BY owner,action"
        ).fetchall()
        assert rows == [{"owner": "KNOWLEDGE", "action": "READ_RESOURCE", "n": 2}]
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == 1
        )


@pytest.mark.parametrize(
    "fault",
    ["missing-policy", "wrong-digest", "missing-target", "archived", "wrong-actor"],
)
def test_invalid_or_unavailable_exact_recovery_writes_nothing(recovery, fault):
    e = recovery
    policy = e.read_policy
    ctx = e.owner
    if fault == "missing-policy":
        policy = None
    if fault == "wrong-digest":
        policy = policy.model_copy(
            update={
                "targets": (policy.targets[0].model_copy(update={"digest": "f" * 64}),)
            }
        )
    if fault == "missing-target":
        policy = policy.model_copy(update={"targets": ()})
    if fault == "archived":
        with e.repo.connection_scope() as c:
            c.execute(
                "UPDATE knowledge_operation.knowledge SET record=jsonb_se"
                "t(record,'{archived}','true')"
            )
    if fault == "wrong-actor":
        ctx = e.admin
    expected = {
        "missing-policy": (
            AuthorityError,
            "CONVERSATION_HISTORY_INPUT_POLICY_UNAVAILABLE",
        ),
        "wrong-digest": (AuthorityError, "CONVERSATION_HISTORY_INPUT_NOT_CONFIGURED"),
        "missing-target": (AuthorityError, "CONVERSATION_HISTORY_INPUT_NOT_CONFIGURED"),
        "archived": (PlanningError, "CANDIDATE_VERSION_UNAVAILABLE"),
        "wrong-actor": (AuthorityError, "CONVERSATION_HISTORY_INPUT_MISMATCH"),
    }[fault]
    with pytest.raises(expected[0], match=expected[1]):
        e.run(policy, ctx)
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == 1
        )
    assert (
        e.records.read_messages(e.owner, e.chat)["messages"][-1]["facts"]["readState"]
        == "ACCESS_RESTRICTED"
    )


def test_two_stored_turns_keep_original_prior_chain_and_restore_exact_knowledge(
    recovery,
):
    e = recovery
    value = append_followup(e)
    # The independently persisted second DRAFT is currently readable too;
    # Knowledge remains the sole expired member of both result READ closures.
    generation = e.generation[0]
    from agent_console.draft_assistance_authorization import read_grant

    e.generation[0] = replace(
        generation,
        local_accounts=tuple(
            replace(
                a,
                grants=(
                    *a.grants,
                    StaticGrant(read_grant(value), GrantSource.BROWSER_BOOTSTRAP),
                ),
            )
            if a.principal_id == e.owner.principal_id
            else a
            for a in generation.local_accounts
        ),
    )
    second = source_reference("DRAFT", _payload(DraftResponse(value))["result"])
    facts = {
        **e.facts,
        "source": second,
        "userMessageId": value.conversation_context["messageId"],
        "requestKey": "second-answer",
        "response": {
            **_payload(DraftResponse(value))["result"],
            "answer": "Second original result",
        },
    }
    with e.repo.connection_scope() as c:
        c.execute(
            "INSERT INTO private_conversation.messages(tenant_id,secu"
            "rity_domain,conversation_id,message_id,sequence,author_i"
            "d,content,disposition,request_key,request_digest) VALUES"
            "(%s,%s,%s,'second-assistant',4,%s,'Second original resul"
            "t','RECORDED','second-assistant',%s)",
            (*e.records.scope(e.owner), e.chat, e.owner.principal_id, "c" * 64),
        )
        c.execute(
            "INSERT INTO private_conversation.message_facts VALUES(%s"
            ",%s,%s,'second-assistant','SOURCE',%s)",
            (*e.records.scope(e.owner), e.chat, Jsonb(facts)),
        )
    e.sources.append(second)
    before = e.records.read_messages(e.owner, e.chat)
    assert before["messages"][1]["facts"]["readState"] == "ACCESS_RESTRICTED"
    assert before["messages"][3]["facts"]["readState"] == "ACCESS_RESTRICTED"
    original = digest(_payload(DraftResponse(value)))
    assert [x["state"] for x in e.run()] == ["APPROVED"]
    page = e.records.read_messages(e.owner, e.chat)
    assert page["messages"][1]["content"] == e.original_body
    assert page["messages"][3]["content"] == "Second original result"
    assert digest(_payload(e.service.read(e.owner, value.invocation_id))) == original
    with e.repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == 2
        )
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == 2
        )


@pytest.mark.parametrize("blocked", ["REVOKED", "DENIED", "DISABLED"])
def test_expired_original_read_does_not_override_revocation_denial_or_disabled_source(
    recovery, blocked
):
    e = recovery
    from agent_console.grant_administration_application import (
        GrantDecisionCommand,
        GrantRequestCommand,
    )

    if blocked == "REVOKED":
        with e.repo.connection_scope() as c:
            identity = c.execute(
                "SELECT grant_id FROM authorization_admin.grants"
            ).fetchone()["grant_id"]
        e.grants.revoke_grant(
            e.owner,
            GrantRevocationCommand(identity, "USER_REQUESTED", "revoke-original", True),
        )
    elif blocked == "DENIED":
        target = e.read_policy.targets[0]
        issuer, _ = e.read_policy.authenticate(e.grants, e.owner)
        request = e.grants.submit_request(
            e.owner,
            GrantRequestCommand(target.purpose, (target.grant,), "deny-original"),
        )
        e.grants.decide_request(
            issuer,
            GrantDecisionCommand(
                request.request_id,
                False,
                "CONTROLLED_REVIEW",
                "POLICY",
                "synthetic:deny-original",
                None,
                None,
                "deny-original",
                expected_version=1,
            ),
        )
    else:
        with e.repo.connection_scope() as c:
            c.execute(
                "UPDATE knowledge_operation.knowledge SET record=jsonb_se"
                "t(record,'{enabled}','false')"
            )
    if blocked == "DISABLED":
        with pytest.raises(PlanningError, match="CANDIDATE_VERSION_UNAVAILABLE"):
            e.run()
    else:
        assert [r["state"] for r in e.run()] == [blocked]
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == 1
        )
    assert (
        e.records.read_messages(e.owner, e.chat)["messages"][-1]["facts"]["readState"]
        == "ACCESS_RESTRICTED"
    )


def test_exact_subset_never_resolves_or_validates_unrelated_policy_snapshots(recovery):
    e = recovery
    from agent_console.test_resource_read_policy import TestReadTarget

    unrelated = TestReadTarget(
        owner="KNOWLEDGE",
        action="READ_RESOURCE",
        resource="knowledge:prepared-resource:knowledge:unrelated:revision:missing",
        digest="e" * 64,
        purpose="READONLY_WORK_EXECUTION",
    )
    policy = e.read_policy.model_copy(
        update={
            "targets": (*e.read_policy.targets, unrelated),
            "publishedOntologyIds": ("unrelated-discovery-must-not-run",),
        }
    )
    assert [r["state"] for r in e.run(policy)] == ["APPROVED"]
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == 2
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM authorization_admin.grants WHERE "
                "exact_resource=%s",
                (unrelated.resource,),
            ).fetchone()["n"]
            == 0
        )
    assert (
        e.records.read_messages(e.owner, e.chat)["messages"][-1]["content"]
        == e.original_body
    )


def test_retained_policy_selects_only_explicit_current_catalogue_admission(monkeypatch):
    from agent_console import conversation_history_access as history
    from agent_console.authority_contracts import AuthorityError

    original = NS(experience=NS(understanding_policy_digest="original"))
    old = NS(experience=NS(understanding_policy_digest="old"))
    catalogue_owner = NS(experience=NS(understanding_policy_digest="dialogue"))
    original.conversation_relation = old
    original.retained_conversation_relations = ()
    catalogue = NS(authorization=NS(context_admission=catalogue_owner))
    monkeypatch.setattr(
        history,
        "request_row",
        lambda c, i: {"record": {"owned_understanding_policy_digest": "dialogue"}},
    )
    source = {"kind": "DRAFT", "contextId": "original-context"}
    with pytest.raises(AuthorityError, match="CONVERSATION_HISTORY_SOURCE_MISMATCH"):
        history.retained_policy(original, None, source, general=True)
    assert (
        history.retained_policy(
            original, None, source, general=True, catalogue=catalogue
        )
        is catalogue_owner
    )
    monkeypatch.setattr(
        history,
        "request_row",
        lambda c, i: {
            "record": {"owned_understanding_policy_digest": "not-configured"}
        },
    )
    with pytest.raises(AuthorityError, match="CONVERSATION_HISTORY_SOURCE_MISMATCH"):
        history.retained_policy(
            original, None, source, general=True, catalogue=catalogue
        )


def test_two_turns_restore_two_different_expired_as_sent_knowledge_revisions(recovery):
    import json

    from agent_console.draft_assistance_authorization import read_grant
    from agent_console.plan_suggestion_domain import ExactReference
    from agent_console.planning_candidates import read_published
    from agent_console.resource_automation_policy import source_digest
    from agent_console.resource_policy_contract import PolicyReview
    from agent_console.test_resource_read_policy import TestReadTarget
    from test_native_document_tools import SOURCE

    e = recovery
    created = e.lifecycle.create(
        e.scope,
        e.owner.principal_id,
        "Second synthetic document",
        dict(
            sourceId="synthetic:second-document",
            documentId="second",
            provenance="synthetic:isolated-history-expiry-fixture",
            content=json.dumps(SOURCE),
        ),
    )["knowledge"]
    kid = created["knowledgeId"]
    v = e.lifecycle.validate(e.scope, kid, e.owner.principal_id, 1)["knowledge"]
    h = v["revisions"][-1]["digest"]
    basis = PolicyReview(
        "synthetic:isolated-test",
        "1",
        "a" * 64,
        "synthetic:second-read-fixture",
        "service:fixture",
        e.owner.principal_id,
        "b" * 64,
    )
    e.lifecycle.review(e.scope, kid, basis.issuer, 2, h, policy_basis=basis)
    v = e.lifecycle.publish(e.scope, kid, basis.issuer, 3, h)["knowledge"]
    ref = dict(resource_id=kid, revision_id=v["publishedRevisionId"], digest=h)
    with e.repo.connection_scope() as c:
        content, _ = read_published(
            c, e.scope, "KNOWLEDGE", ExactReference.model_validate(ref)
        )
    candidate = {
        **e.frame["candidates"][0],
        "source": ref,
        "sourceContentDigest": source_digest(content),
        "name": "Second synthetic document",
    }
    target = TestReadTarget(
        owner="KNOWLEDGE",
        action="READ_RESOURCE",
        resource=reference("knowledge", kid, ref["revision_id"]),
        digest=h,
        purpose="READONLY_WORK_EXECUTION",
    )
    e.read_policy = e.read_policy.model_copy(
        update={"targets": (*e.read_policy.targets, target)}
    )
    with e.repo.connection_scope() as c:
        assert (
            len(
                prepare(
                    e.read_policy, e.grants, e.owner, c, "original-two-source-reads"
                )["items"]
            )
            == 2
        )
    value = append_followup(e, [candidate])
    generation = e.generation[0]
    e.generation[0] = replace(
        generation,
        local_accounts=tuple(
            replace(
                a,
                grants=(
                    *a.grants,
                    StaticGrant(read_grant(value), GrantSource.BROWSER_BOOTSTRAP),
                ),
            )
            if a.principal_id == e.owner.principal_id
            else a
            for a in generation.local_accounts
        ),
    )
    second = source_reference("DRAFT", _payload(DraftResponse(value))["result"])
    e.sources.append(second)
    original = digest(_payload(DraftResponse(value)))
    assert digest(_payload(e.service.read(e.owner, value.invocation_id))) == original
    with e.repo.connection_scope() as c:
        c.execute(
            "UPDATE authorization_admin.grants SET not_before=now()-i"
            "nterval '2 hours',expires_at=now()-interval '1 hour' WHE"
            "RE owner='KNOWLEDGE'"
        )
        before = c.execute(
            "SELECT count(*) n FROM authorization_admin.grants"
        ).fetchone()["n"]
    with pytest.raises(AuthorityError, match="AUTHORIZATION_NOT_FOUND"):
        e.service.read(e.owner, value.invocation_id)
    result = e.run(e.read_policy)
    assert len(result) == 2 and all(r["state"] == "APPROVED" for r in result)
    assert {r["resource"] for r in result} == {
        t.resource for t in e.read_policy.targets
    }
    assert digest(_payload(e.service.read(e.owner, value.invocation_id))) == original
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == before + 2
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == 2
        )


def test_source_get_never_grants_and_disabled_real_account_cannot_recover(recovery):
    e = recovery
    with e.repo.connection_scope() as c:
        original = c.execute(
            "SELECT count(*) n FROM authorization_admin.grants"
        ).fetchone()["n"]
    for _ in range(2):
        assert (
            e.records.read_messages(e.owner, e.chat)["messages"][-1]["facts"][
                "readState"
            ]
            == "ACCESS_RESTRICTED"
        )
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == original
        )
        c.execute(
            "UPDATE browser_identity.local_accounts SET status='DISAB"
            "LED' WHERE username='reviewer324'"
        )
    with pytest.raises(AuthorityError, match=r"^AUTHORIZATION_NOT_FOUND$"):
        e.run()
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == original
        )


@pytest.mark.parametrize("kind", ["DRAFT", "KNOWLEDGE"])
def test_static_read_revocation_cannot_be_recovered_through_history(recovery, kind):
    from agent_console.draft_assistance_authorization import read_grant

    e = recovery
    member = read_grant(e.value) if kind == "DRAFT" else e.read_policy.targets[0].grant
    generation = e.generation[0]
    account = next(
        a for a in generation.local_accounts if a.principal_id == e.owner.principal_id
    )
    e.generation[0] = replace(
        generation,
        static_grant_revocation_tombstones=frozenset(
            {
                (account.credential_id, member),
            }
        ),
    )
    reason = (
        "CONVERSATION_HISTORY_INPUT_DRAFT_READ_BLOCKED"
        if kind == "DRAFT"
        else "CONVERSATION_HISTORY_INPUT_READ_REVOKED"
    )
    with pytest.raises(AuthorityError, match=reason):
        e.run()
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM authorization_admin.grants").fetchone()[
                "n"
            ]
            == 1
        )


def test_no_knowledge_qa_still_checks_original_draft_revocation(monkeypatch):
    from agent_console import catalogue_history_access as owner

    value = NS(
        initiating_principal_id="original",
        profile_revision_id="profile",
        invocation_id="original-draft",
        conversation_context={
            "catalogueInputProvenance": {
                "version": "catalogue-invocation-provenance.v2-dialogue"
            }
        },
    )
    ctx = NS(
        principal_id="original", scope=NS(tenant_id="tenant", security_domain="domain")
    )
    monkeypatch.setattr(
        owner.PostgresDraftAssistanceRepository, "_latest", lambda *a: value
    )
    monkeypatch.setattr(owner, "dependencies", lambda *a: ("chat", []))
    monkeypatch.setattr(owner, "load_prior_values", lambda *a: [])
    monkeypatch.setattr(owner, "grants_on_connection", lambda *a: NS())
    monkeypatch.setattr(owner, "static_read_revoked", lambda *a: True)
    with pytest.raises(
        AuthorityError, match="CONVERSATION_HISTORY_INPUT_DRAFT_READ_BLOCKED"
    ):
        owner.recover_inputs(
            None,
            ctx,
            "chat",
            NS(profile=NS(profile_revision_id="profile")),
            [{"invocationId": "original-draft"}],
            None,
            NS(generation=NS()),
        )


@pytest.mark.parametrize("stored", ["legacy-v1"], indirect=True)
def test_legacy_v1_exact_provenance_recovers_knowledge_without_a_dialogue_prior(
    recovery,
):
    """Original v1 codec, inserted once; no invented v2 prior chain."""
    from agent_console.catalogue_invocation_provenance import VERSION

    e = recovery
    assert e.proofdata["version"] == VERSION
    assert "priorDrafts" not in e.proofdata
    result = e.run()
    assert [r["state"] for r in result] == ["APPROVED"]
    assert [r["state"] for r in e.run()] == ["EFFECTIVE"]
    with e.repo.connection_scope() as c:
        rows = c.execute(
            "SELECT owner,action,count(*) n FROM authorization_admin.grants "
            "GROUP BY owner,action"
        ).fetchall()
        assert rows == [{"owner": "KNOWLEDGE", "action": "READ_RESOURCE", "n": 2}]
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_assistance.invocation_versions"
            ).fetchone()["n"]
            == 1
        )
