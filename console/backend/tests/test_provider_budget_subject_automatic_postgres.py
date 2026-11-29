# ruff: noqa: F811 -- Shared pytest fixture imports.
"""Finite Experience auto owner: real authority/budget facts, no human decisions."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import AuthorityError, GrantId
from agent_console.draft_assistance import DraftAssistanceError, ProviderBudgetQuote
from agent_console.draft_assistance_bootstrap import _profile
from agent_console.draft_provider_budget_postgres import (
    PostgresProviderCallBudget,
    _digest,
)
from agent_console.grant_administration_application import (
    GenerationAuthorizationReader,
    GrantAdministrationService,
    GrantRevocationCommand,
)
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    AUTO_OWNER,
    AUTO_SCHEMA,
    PURPOSE,
    SCOPE,
    AutomaticSubjectPolicy,
    SubjectBasisGrantTargets,
    configure_subject_basis,
    expected_grants,
    issue_subject_basis_grants,
)
from agent_console.provider_profile_pricing import prepare_revision
from budget_context_adoption_fixture import M, pin
from psycopg.types.json import Jsonb
from test_provider_budget_subject_basis_postgres import (  # noqa: F401
    isolated_database,
    ready,
    rows,
)


@pytest.fixture
def automatic(ready, tmp_path, request):
    v = ready
    owner = v.owner
    e = v.e
    mode = getattr(request, "param", "ADOPTED")
    old_policy = json.loads(__import__("pathlib").Path(v.policy["path"]).read_text())
    if mode == "ROOT_EXTENSION":
        runtime = (
            pin(tmp_path, "native-planning-runtime.json", e.planning_runtime)
            if e.planning_runtime
            else e.command["oldRuntime"]
        )
        planning = bool(e.planning_runtime)
        profile, _, _, _ = _profile(
            json.loads(__import__("pathlib").Path(runtime["path"]).read_text()),
            planning=planning,
        )
        owner = PostgresProviderCallBudget(
            e.authority.pool.conninfo,
            migration_path=M / "0024_draft_provider_budget.sql",
            profile=profile,
            ledger_id=e.current.ledger_id,
            call_cap=20,
            total_cost_cap_microusd=1000000,
            input_price_microusd_per_million_tokens=e.current.input_price,
            output_price_microusd_per_million_tokens=e.current.output_price,
            allowance_id=e.current.allowance_id,
            profile_pricing_root_digest=e.current.profile_pricing_root_digest,
        )
        request.addfinalizer(owner.close)
        owner.budget_extension = e.selection
        owner.delegation_configuration = e.planning_limits if planning else e.old_limits
        with owner._connection() as c:
            prepare_revision(c, owner)
        owner.migrate_and_configure()
        source = dict(
            kind=mode,
            rootBasis=e.extension["contextBases"][-1]
            if planning
            else e.extension["contextBases"][0],
            runtime=runtime,
            planning=planning,
        )
        b = profile.binding
        old_policy.update(
            configurationDigest=_digest(owner.delegation_configuration),
            modelId=b.resource_id,
            modelRevision=b.revision_id,
            modelDigest=b.digest,
            profileRevision=profile.profile_revision_id,
            profileDigest=profile.profile_digest,
        )
    else:
        source = dict(
            kind="ADOPTED",
            predecessor=dict(
                commandId=e.command["commandId"],
                recordDigest=_digest(v.prior),
                record=pin(tmp_path, "auto-donor.json", v.prior),
            ),
        )
    document = {
        **old_policy,
        "schemaVersion": "provider-budget-subject-basis-policy.v2",
        "automaticReadBindEnabled": True,
        "automaticIssuerOwner": AUTO_OWNER,
        "grantTTLSeconds": 600,
        "source": source,
    }
    ref = pin(tmp_path, "automatic-subject-policy.json", document)
    policy = AutomaticSubjectPolicy.model_validate(document)
    # This automatic fixture has no Human DECIDE/STATIC_META/D12 privileges.
    generation = replace(
        v.owner.subject_basis_generation,
        development_administrator=False,
        local_accounts=tuple(
            replace(b, grants=())
            for b in v.owner.subject_basis_generation.local_accounts
        ),
        requestability=tuple(
            RequestabilityRule(g.owner, g.action, g.exact_resource, PURPOSE)
            for g in expected_grants(policy)
        ),
    )
    auth = GenerationAuthorizationReader(
        generation, v.authority, v.authority, recovery_epoch=1
    )
    grants = GrantAdministrationService(
        v.authority,
        auth,
        generation,
        continuation_owner=None,
        target_validator=None,
        recovery_epoch=1,
    )
    configure_subject_basis(owner, ref, generation, auth, grant_service=grants)
    assert grants.target_validator is None
    assert isinstance(
        owner.subject_basis_grant_service.target_validator, SubjectBasisGrantTargets
    )

    def invoke(subject, fields, label):
        cid = "auto-context:" + label
        iid = "auto-invocation:" + label
        created = datetime.now(UTC)
        record = dict(
            configuration=owner.delegation_configuration,
            budget_allowance_id=owner.allowance_id,
            experience_policy_digest="f" * 64,
            **fields.record_fields(),
        )
        with v.authority.connection_scope() as c:
            c.execute(
                (
                    "INSERT INTO authorization_admin.context_call_requests(context_id"
                    ",tenant_id,security_domain,subject_id,account_id,account_revisio"
                    "n,first_invocation_id,record,digest,created_at) VALUES(%s,%s,%s,"
                    "%s,%s,1,%s,%s,%s,%s)"
                ),
                (
                    cid,
                    *SCOPE,
                    subject,
                    ACCOUNTS[subject],
                    iid,
                    Jsonb(record),
                    _digest(record),
                    created,
                ),
            )
            c.execute(
                (
                    "INSERT INTO authorization_admin.context_call_decisions VALUES(%s"
                    ",%s,1,%s,%s,1,1,%s,%s,%s,%s,%s)"
                ),
                (
                    "auto-admission:" + label,
                    cid,
                    "policy:synthetic-context-only",
                    subject,
                    label,
                    _digest(record),
                    Jsonb(record),
                    created,
                    policy.expiresAt,
                ),
            )
        return NS(
            scope=owner.profile.scope,
            profile_revision_id=owner.profile.profile_revision_id,
            invocation_id=iid,
            context_id=cid,
            initiating_principal_id=subject,
        )

    return NS(v=v, owner=owner, ref=ref, policy=policy, grants=grants, invoke=invoke)


@pytest.mark.parametrize("automatic", ["ADOPTED", "ROOT_EXTENSION"], indirect=True)
def test_normal_policy_owner_auto_issues_three_and_appends_without_human(automatic):
    a = automatic
    before = rows(a.owner, "authorization_admin.grant_decisions")
    before_budget = {
        t: copy.deepcopy(rows(a.owner, "draft_provider_budget." + t))
        for t in [
            "allowances",
            "extensions",
            "extension_activations",
            "policies",
            "reservations",
            "settlements",
        ]
    }
    for subject in ACCOUNTS:
        with a.v.authority.connection_scope() as c:
            fields = issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
            assert fields.basis_schema == AUTO_SCHEMA
        with a.v.authority.connection_scope() as c:
            assert (
                issue_subject_basis_grants(c, a.owner, a.v.contexts[subject]) == fields
            )
        invocation = a.invoke(subject, fields, subject)
        quote = ProviderBudgetQuote(10, 8192, 8202)
        assert a.owner.reserve("reserve:" + subject, invocation, quote)
    decisions = [
        x
        for x in rows(a.owner, "authorization_admin.grant_decisions")
        if x not in before
    ]
    assert len(decisions) == 3 and all(
        x["issuer_principal_id"] == "policy:f3-conversation-experience"
        and x["reason_category"] == "AUTO_RULE"
        and x["basis_type"] == "POLICY"
        for x in decisions
    )
    assert all(
        x["issuer_meta_decision_id"].startswith("auto-subject-basis:")
        for x in decisions
    )
    for table, data in before_budget.items():
        if table not in {"reservations"}:
            assert rows(a.owner, "draft_provider_budget." + table) == data
    assert len(rows(a.owner, "draft_provider_budget.reservations")) == 3
    assert len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == 4


def test_revoked_auto_grant_never_renews_or_adds_basis(automatic):
    a = automatic
    subject = "human:demo323-requester"
    with a.v.authority.connection_scope() as c:
        issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    with a.v.authority.connection_scope() as c:
        grant = c.execute(
            (
                "SELECT grant_id FROM authorization_admin.grants WHERE subject_pr"
                "incipal_id=%s AND issuer_principal_id='policy:f3-conversation-ex"
                "perience' LIMIT 1"
            ),
            (subject,),
        ).fetchone()["grant_id"]
    a.grants.revoke_grant(
        a.v.contexts[subject],
        GrantRevocationCommand(
            GrantId(grant), "USER_WITHDREW", uuid4().hex, surrender=True
        ),
    )
    counts = {
        t: len(rows(a.owner, "authorization_admin." + t))
        for t in ["grant_requests", "grant_decisions", "grants"]
    }
    with a.v.authority.connection_scope() as c, pytest.raises(DraftAssistanceError):
        issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    assert counts == {t: len(rows(a.owner, "authorization_admin." + t)) for t in counts}
    assert len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == 2


@pytest.mark.parametrize("automatic", ["ADOPTED", "ROOT_EXTENSION"], indirect=True)
def test_forged_automatic_source_rolls_back_normal_grant_owner(automatic, tmp_path):
    a = automatic
    document = a.policy.model_dump(mode="json")
    if document["source"]["kind"] == "ADOPTED":
        document["source"]["predecessor"]["commandId"] = "forged-donor-command"
    else:
        document["source"]["rootBasis"]["configurationDigest"] = "f" * 64
    ref = pin(tmp_path, "forged-auto-source.json", document)
    configure_subject_basis(
        a.owner,
        ref,
        a.grants.generation,
        a.grants.authorization,
        grant_service=a.grants,
    )
    before = {
        t: copy.deepcopy(rows(a.owner, "authorization_admin." + t))
        for t in [
            "grant_requests",
            "grant_decisions",
            "grants",
            "idempotency_claims",
            "effective_grants",
            "audit_events",
        ]
    }
    from agent_console.model_governance import ModelGovernanceError

    with (
        pytest.raises((DraftAssistanceError, AuthorityError, ModelGovernanceError)),
        a.v.authority.connection_scope() as c,
    ):
        issue_subject_basis_grants(c, a.owner, a.v.contexts["human:demo323-requester"])
    assert before == {t: rows(a.owner, "authorization_admin." + t) for t in before}
    assert len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == 1


def test_decision_rollback_and_concurrent_retry_are_atomic(automatic, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import agent_console.provider_budget_context_adoption as module

    a = automatic
    subject = "human:demo323-requester"
    before = {
        t: copy.deepcopy(rows(a.owner, "authorization_admin." + t))
        for t in [
            "grant_requests",
            "grant_decisions",
            "grants",
            "idempotency_claims",
            "effective_grants",
            "audit_events",
        ]
    }
    original = module.prepare

    def stop(*args, **kwargs):
        raise RuntimeError("synthetic-after-authority-before-basis")

    with monkeypatch.context() as patch:
        patch.setattr(module, "prepare", stop)
        with (
            pytest.raises(RuntimeError, match="synthetic-after-authority-before-basis"),
            a.v.authority.connection_scope() as c,
        ):
            issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    assert module.prepare is original
    assert before == {t: rows(a.owner, "authorization_admin." + t) for t in before}

    def issue(_):
        with a.v.authority.connection_scope() as c:
            return issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(issue, range(2)))
    assert results[0] == results[1]
    assert (
        len(rows(a.owner, "authorization_admin.grant_decisions"))
        == len(before["grant_decisions"]) + 1
    )
    assert len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == 2


def test_automatic_three_subjects_share_last_global_slot_and_keep_original_unknown(
    automatic,
):
    from concurrent.futures import ThreadPoolExecutor

    from agent_console.draft_assistance import ObservationState, ProviderObservation

    a = automatic
    quote = ProviderBudgetQuote(10, 8192, 8202)
    invocations = []
    for subject in ACCOUNTS:
        with a.v.authority.connection_scope() as c:
            fields = issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
        invocations.append(a.invoke(subject, fields, "last:" + subject))
    for ordinal in range(199):
        a.v.e.original.reserve(
            "original:" + str(ordinal),
            NS(
                scope=a.v.e.original.profile.scope,
                profile_revision_id=a.v.e.original.profile.profile_revision_id,
                invocation_id="original:" + str(ordinal),
            ),
            quote,
        )
    held = copy.deepcopy(rows(a.owner, "draft_provider_budget.reservations"))
    a.v.e.original.record_usage(
        "old-unknown",
        held[0]["reservation_id"],
        ProviderObservation("old-unknown", ObservationState.UNKNOWN),
    )
    assert not rows(a.owner, "draft_provider_budget.settlements")

    def reserve(invocation):
        try:
            return a.owner.reserve(invocation.invocation_id, invocation, quote)
        except DraftAssistanceError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=3) as pool:
        answers = list(pool.map(reserve, invocations))
    assert sum("EXHAUSTED" in value for value in answers) == 2
    current = rows(a.owner, "draft_provider_budget.reservations")
    assert len(current) == 200 and all(row in current for row in held)
    assert len({row["ledger_id"] for row in current}) == 1
    assert not rows(a.owner, "draft_provider_budget.settlements")


def test_automatic_exact_v6_adopted_donor_uses_real_publication_and_basis(
    isolated_database, tmp_path, request, monkeypatch
):
    import test_provider_budget_subject_basis_postgres as human
    from budget_context_successor_fixture import setup_successor

    def v6_setup(url, tmp, owner_request, **options):
        value = setup_successor(
            url, tmp, owner_request, identity_migration=False, **options
        )
        return NS(
            **{
                **vars(value.original),
                "current": value.owner,
                "command": value.command,
                "new_limits": value.command["newConfiguration"],
            }
        )

    monkeypatch.setattr(human, "setup", v6_setup)
    v = ready.__wrapped__(isolated_database, tmp_path, request)
    a = automatic.__wrapped__(
        v, tmp_path, NS(param="ADOPTED", addfinalizer=request.addfinalizer)
    )
    assert (
        a.policy.source.predecessor.record.read()["schemaVersion"]
        == "provider-budget-context-adoption.v2"
    )
    with a.v.authority.connection_scope() as c:
        fields = issue_subject_basis_grants(
            c, a.owner, a.v.contexts["human:demo323-requester"]
        )
    invocation = a.invoke("human:demo323-requester", fields, "actual-v6-owner")
    reservation = a.owner.reserve(
        "actual-v6-owner", invocation, ProviderBudgetQuote(10, 8192, 8202)
    )
    with a.owner.dispatch_guard(invocation, ProviderBudgetQuote(10, 8192, 8202)):
        pass
    assert reservation and len(rows(a.owner, "draft_provider_budget.reservations")) == 1
    assert a.owner.profile.adapter_revision == "v6-catalogue-multisource"
    assert len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == 3
