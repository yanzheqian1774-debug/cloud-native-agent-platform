"""Three synthetic local accounts, real existing grant and budget transactions."""

import copy
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace as NS
from uuid import uuid4

import psycopg
import pytest
from agent_console.authority_configuration import (
    CredentialConfiguration,
    LocalAccountBinding,
    RequestabilityRule,
    StaticGrant,
)
from agent_console.authority_contracts import (
    AuthenticationSource,
    AuthorityError,
    AuthorityScope,
    BrowserSession,
    CredentialId,
    ExactGrant,
    GrantId,
    GrantSource,
    SessionId,
    TrustedRequestContext,
    VerifiedPrincipal,
)
from agent_console.draft_assistance import DraftAssistanceError, ProviderBudgetQuote
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.grant_administration_application import (
    GenerationAuthorizationReader,
    GrantAdministrationService,
    GrantDecisionCommand,
    GrantRequestCommand,
    GrantRevocationCommand,
)
from agent_console.provider_budget_context_adoption import (
    migrate,
    prepare,
    read_context,
)
from agent_console.provider_budget_extension import context_limits
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    PURPOSE,
    SCOPE,
    SubjectBasisGrantTargets,
    SubjectPolicy,
    expected_grants,
)
from budget_context_adoption_fixture import M, pin, setup
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

QUOTE = ProviderBudgetQuote(10, 8192, 8202)


def _await_closed_backends(connection, database, *, timeout=5.0):
    """Pool close finishes locally before TCP/server backend retirement.

    Use the pool close contract's bounded timeout; never terminate a backend or
    substitute elapsed time for the final zero-connection assertion.
    """
    deadline = time.monotonic() + timeout
    while True:
        connection.execute("SELECT pg_stat_clear_snapshot()")
        clients = connection.execute(
            "SELECT pid,state,wait_event_type,wait_event FROM pg_stat_activity "
            "WHERE datname=%s ORDER BY pid",
            (database,),
        ).fetchall()
        if not clients:
            return
        remaining = deadline - time.monotonic()
        assert remaining > 0, (
            "database backends did not retire after owner close",
            clients,
        )
        Event().wait(min(0.005, remaining))


@pytest.fixture
def isolated_database():
    url = os.environ.get("BUDGET_CONTEXT_ADOPTION_TEST_DATABASE_URL") or os.environ.get(
        "AUTHORITY_I1_TEST_DATABASE_URL"
    )
    if not url:
        pytest.skip("isolated subject-basis PostgreSQL required")
    info = conninfo_to_dict(url)
    assert info["host"] == "127.0.0.1" and info["port"] in {"53451", "53428", "64335"}
    name = "budget_subject_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(url, dbname=name)
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            _await_closed_backends(c, name)
            assert (
                c.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname=%s", (name,)
                ).fetchone()[0]
                == 0
            )
            c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def rows(owner, table):
    with owner._connection() as c:
        return c.execute("SELECT * FROM " + table + " ORDER BY 1,2,3").fetchall()


@pytest.fixture
def ready(isolated_database, tmp_path, request):
    e = setup(
        isolated_database,
        tmp_path,
        request,
        namespace=SCOPE[0],
        domain=SCOPE[1],
        subject="human:demo323-approver",
    )
    with e.authority.connection_scope() as c:
        c.execute((M / "0032_task_identity_continuity.sql").read_text())
    migrate(e.current)
    prior = prepare(e.current, e.command)
    now = datetime.now(UTC)
    expiry = now + timedelta(minutes=20)
    model = e.current.profile.binding
    p = pin(
        tmp_path,
        "subject-policy.json",
        dict(
            schemaVersion="provider-budget-subject-basis-policy.v1",
            purpose=PURPOSE,
            namespace=SCOPE[0],
            securityDomain=SCOPE[1],
            accounts=ACCOUNTS,
            selection=e.selection,
            activationDigest=e.activation["digest"],
            originalAuthorizationEvidence=e.command["originalAuthorizationEvidence"],
            rootAuthorizationDigest=e.command["authorizationDigest"],
            configurationDigest=_digest(e.new_limits),
            modelId=model.resource_id,
            modelRevision=model.revision_id,
            modelDigest=model.digest,
            profileRevision=e.new_limits["profile_revision_id"],
            profileDigest=e.new_limits["profile_digest"],
            notBefore=(now - timedelta(seconds=1)).isoformat(),
            expiresAt=expiry.isoformat(),
            policyIssuer="policy:f3-conversation-experience",
            sharedCallCap=200,
            sharedCostMicrousd=20000000,
            externalWrites=False,
            grantsInvocation=False,
            doesNotAssertIndividualReview=True,
        ),
    )
    e.current.subject_basis_policy = p
    policy = SubjectPolicy.model_validate(
        p and __import__("json").loads(Path(p["path"]).read_text())
    )
    target = expected_grants(policy)
    contexts = {}
    credentials = []
    with e.authority.connection_scope() as c:
        for subject, account in ACCOUNTS.items():
            c.execute(
                "INSERT INTO "
                "browser_identity.local_accounts VALUES(%s,%s,%s,%s,%s,'ENABLED',1,%s)",
                (account, account.removeprefix("local-account:"), subject, *SCOPE, now),
            )
            credential = CredentialConfiguration(
                CredentialId(account),
                "7" * 64,
                subject,
                AuthorityScope(*SCOPE),
                expiry,
                GrantSource.BROWSER_BOOTSTRAP,
                (),
            )
            credentials.append(credential)
    generation = replace(
        e.generation,
        credentials=e.generation.credentials,
        requestability=tuple(
            RequestabilityRule(g.owner, g.action, g.exact_resource, PURPOSE)
            for g in target
        ),
    )
    roles = tuple(
        StaticGrant(
            ExactGrant("GRANT_ADMIN", action, f"grant-scope:{SCOPE[0]}:{SCOPE[1]}"),
            GrantSource.BROWSER_BOOTSTRAP,
        )
        for action in ("SUBMIT", "DECIDE", "REVOKE")
    )
    mode = getattr(request, "param", "EXACT")
    if mode == "STATIC_META":
        roles = tuple(
            StaticGrant(item.grant, GrantSource.STATIC_META) for item in roles
        )
    generation = replace(
        generation,
        development_administrator=(mode == "D12"),
        local_accounts=tuple(
            LocalAccountBinding(
                CredentialId(account),
                account.removeprefix("local-account:"),
                subject,
                AuthorityScope(*SCOPE),
                CredentialId(account),
                () if mode == "D12" and subject == "human:development-admin" else roles,
            )
            for subject, account in ACCOUNTS.items()
        ),
    )
    from agent_console.provider_budget_subject_basis import configure_subject_basis

    for credential in credentials:
        sid = "session:" + credential.principal_id
        principal = VerifiedPrincipal(
            credential.principal_id,
            credential.scope,
            credential.credential_id,
            expiry,
            generation.policy_version,
        )
        e.authority.create_session(
            BrowserSession(
                SessionId(sid),
                principal,
                now,
                now,
                expiry,
                expiry,
                generation.generation,
                1,
            ),
            _digest(sid),
        )
        with e.authority.connection_scope() as c:
            c.execute(
                "INSERT INTO browser_identity.local_account_sessions VALUES(%s,%s,1)",
                (sid, credential.credential_id),
            )
        contexts[credential.principal_id] = TrustedRequestContext(
            credential.principal_id,
            credential.scope,
            sid,
            AuthenticationSource.BROWSER_SESSION,
            generation.policy_version,
        )
    auth = GenerationAuthorizationReader(
        generation, e.authority, e.authority, recovery_epoch=1
    )
    configure_subject_basis(e.current, p, generation, auth)
    service = GrantAdministrationService(
        e.authority,
        auth,
        generation,
        continuation_owner=None,
        target_validator=SubjectBasisGrantTargets(e.current),
        recovery_epoch=1,
        clock=lambda: now,
    )

    def command(subject, issuer=None):
        issuer = issuer or (
            "human:demo323-approver"
            if subject == "human:development-admin"
            else "human:development-admin"
        )
        req = service.submit_request(
            contexts[subject], GrantRequestCommand(PURPOSE, target, uuid4().hex)
        )
        decision = service.decide_request(
            contexts[issuer],
            GrantDecisionCommand(
                req.request_id,
                True,
                "AUTO_RULE",
                "POLICY",
                p["sha256"],
                now,
                expiry,
                uuid4().hex,
            ),
        )
        return {
            **e.command,
            "schemaVersion": "provider-budget-context-adoption-command.v3",
            "commandId": "basis:" + uuid4().hex,
            "subjectId": subject,
            "authorizationDigest": p["sha256"],
            "oldConfiguration": e.new_limits,
            "oldRuntime": e.command["newRuntime"],
            "expiresAt": expiry.isoformat(),
            "subjectPolicy": p,
            "accountRevision": 1,
            "grantRequestId": req.request_id,
            "grantDecisionId": decision.decision_id,
            "issuerSessionId": contexts[issuer].session_id_or_service_credential_id,
            "predecessor": dict(
                commandId=e.command["commandId"],
                recordDigest=_digest(prior),
                record=pin(tmp_path, "prior.json", prior),
            ),
        }

    def invocation(subject, cmd, label):
        cid = "v3-context:" + label
        iid = "v3-invocation:" + label
        created = datetime.now(UTC)
        record = dict(
            configuration=e.new_limits,
            authorization_digest=e.command["authorizationDigest"],
            budget_allowance_id=e.current.allowance_id,
            experience_policy_digest="f" * 64,
            subject_basis_schema="provider-budget-context-adoption.v3",
            subject_authorization_digest=p["sha256"],
            subject_basis_command_id=cmd["commandId"],
        )
        with e.authority.connection_scope() as c:
            c.execute(
                "INSERT INTO "
                "authorization_admin.context_call_requests(context_"
                "id,tenant_id,security_domain,subject_id,account_id"
                ",account_revision,first_invocation_id,record,diges"
                "t,created_at) VALUES(%s,%s,%s,%s,%s,1,%s,%s,%s,%s)",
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
                "INSERT INTO "
                "authorization_admin.context_call_decision"
                "s VALUES(%s,%s,1,%s,%s,1,1,%s,%s,%s,%s,%s)",
                (
                    "admission:" + label,
                    cid,
                    "policy:synthetic-test-admission",
                    subject,
                    label,
                    _digest(record),
                    Jsonb(record),
                    created,
                    expiry,
                ),
            )
        return NS(
            scope=e.current.profile.scope,
            profile_revision_id=e.current.profile.profile_revision_id,
            invocation_id=iid,
            context_id=cid,
            initiating_principal_id=subject,
        )

    return NS(
        e=e,
        command=command,
        invocation=invocation,
        policy=p,
        service=service,
        contexts=contexts,
        authority=e.authority,
        owner=e.current,
        prior=prior,
    )


def test_real_three_subjects_normal_grants_same_ledger_concurrent_last_slot(ready):
    v = ready
    e = v.e
    original = {
        t: copy.deepcopy(rows(v.owner, "draft_provider_budget." + t))
        for t in ["extensions", "extension_activations", "allowances", "policies"]
    }
    cmds = {s: v.command(s) for s in ACCOUNTS}
    for cmd in cmds.values():
        receipt = prepare(v.owner, cmd)
        assert receipt["schemaVersion"] == "provider-budget-context-adoption.v3"
        assert prepare(v.owner, cmd) == receipt
    invocations = [v.invocation(s, cmd, s) for s, cmd in cmds.items()]
    for invocation in invocations:
        with v.owner._connection() as c:
            assert context_limits(
                c, v.owner, e.request_row(c, invocation.context_id)
            ) == (200, 20000000)
    for n in range(198):
        e.original.reserve(
            "old:" + str(n),
            NS(
                scope=e.original.profile.scope,
                profile_revision_id=e.original.profile.profile_revision_id,
                invocation_id="old:" + str(n),
            ),
            QUOTE,
        )

    def reserve(i):
        try:
            return v.owner.reserve(i.invocation_id, i, QUOTE)
        except DraftAssistanceError as exc:
            return str(exc)

    from agent_console.draft_assistance import ObservationState, ProviderObservation

    held = rows(v.owner, "draft_provider_budget.reservations")
    v.e.original.record_usage(
        "held-unknown",
        held[0]["reservation_id"],
        ProviderObservation("original-held-unknown", ObservationState.UNKNOWN),
    )
    assert not rows(v.owner, "draft_provider_budget.settlements")
    with ThreadPoolExecutor(max_workers=3) as pool:
        answers = list(pool.map(reserve, invocations))
    assert sum("EXHAUSTED" in x for x in answers) == 1
    assert len(rows(v.owner, "draft_provider_budget.reservations")) == 200
    assert all(
        row in rows(v.owner, "draft_provider_budget.reservations") for row in held
    )
    assert (
        sum(
            row["worst_case_cost_microusd"]
            for row in rows(v.owner, "draft_provider_budget.reservations")
        )
        == 200 * QUOTE.worst_case_cost_microusd
    )
    assert not rows(v.owner, "draft_provider_budget.settlements")
    assert len(rows(v.owner, "draft_provider_budget.extension_context_adoptions")) == 4
    for t, before in original.items():
        assert rows(v.owner, "draft_provider_budget." + t) == before


def test_real_revoked_inactive_wrong_purpose_and_self_do_not_append(ready):
    v = ready
    # Original grant owner refuses self approval before any budget append.
    with pytest.raises(AuthorityError, match="GRANT_SELF_APPROVAL_PROHIBITED"):
        v.command("human:development-admin", "human:development-admin")
    assert len(rows(v.owner, "draft_provider_budget.extension_context_adoptions")) == 1
    cmd = v.command("human:demo323-requester")
    receipt = prepare(v.owner, cmd)
    invocation = v.invocation(cmd["subjectId"], cmd, "revoked")
    with v.authority.connection_scope() as c:
        c.execute(
            "UPDATE browser_identity.local_accounts "
            "SET status='DISABLED' WHERE account_id=%s",
            (ACCOUNTS[cmd["subjectId"]],),
        )
    with (
        v.owner._connection() as c,
        pytest.raises(DraftAssistanceError, match="SUBJECT_ACCOUNT_INACTIVE"),
    ):
        read_context(
            c,
            v.owner,
            v.e.request_row(c, invocation.context_id),
            __import__(
                "agent_console.provider_budget_extension", fromlist=["require"]
            ).require(c, v.owner),
        )
    assert receipt in [
        r["record"]
        for r in rows(v.owner, "draft_provider_budget.extension_context_adoptions")
    ]


def test_revocation_blocks_new_call_but_late_settlement_and_unknown_facts_survive(
    ready,
):
    from agent_console.draft_assistance import ObservationState, ProviderObservation
    from agent_console.provider_budget_subject_basis import context_fields

    v = ready
    subject = "human:demo323-requester"
    cmd = v.command(subject)
    prepare(v.owner, cmd)
    with v.owner._connection() as c:
        fields = context_fields(c, v.owner, v.contexts[subject], v.e.new_limits)
        assert (
            fields.record_fields()["authorization_digest"]
            == v.e.command["authorizationDigest"]
        )
        assert fields.subject_authorization_digest == v.policy["sha256"]
    invocation = v.invocation(subject, cmd, "late")
    reservation = v.owner.reserve("late", invocation, QUOTE)
    v.owner.record_usage(
        "unknown",
        reservation,
        ProviderObservation("ambiguous", ObservationState.UNKNOWN),
    )
    assert not rows(v.owner, "draft_provider_budget.settlements")
    with v.authority.connection_scope() as c:
        grant = c.execute(
            "SELECT grant_id FROM authorization_admin.grant"
            "s WHERE request_id=%s ORDER BY grant_id LIMIT 1",
            (cmd["grantRequestId"],),
        ).fetchone()["grant_id"]
    v.service.revoke_grant(
        v.contexts["human:development-admin"],
        GrantRevocationCommand(GrantId(grant), "POLICY_WITHDRAWN", uuid4().hex),
    )
    with (
        v.owner._connection() as c,
        pytest.raises(DraftAssistanceError, match="SUBJECT_GRANT_NOT_EFFECTIVE"),
    ):
        context_fields(c, v.owner, v.contexts[subject], v.e.new_limits)
    new = v.invocation(subject, cmd, "after-revoke")
    with pytest.raises(DraftAssistanceError, match="SUBJECT_GRANT_NOT_EFFECTIVE"):
        v.owner.reserve("after-revoke", new, QUOTE)
    assert len(rows(v.owner, "draft_provider_budget.reservations")) == 1
    with v.authority.connection_scope() as c:
        c.execute(
            "UPDATE browser_identity.local_accounts SET status='DISABLED' "
            "WHERE account_id=%s",
            (ACCOUNTS[subject],),
        )
    inactive = v.invocation(subject, cmd, "after-disable")
    with pytest.raises((DraftAssistanceError, AuthorityError)):
        v.owner.reserve("after-disable", inactive, QUOTE)
    # Late exact accounting grants no new execution authority.
    late = ProviderObservation(
        "late-token-observation",
        ObservationState.UNKNOWN,
        input_tokens=2,
        output_tokens=3,
    )
    v.owner.record_usage("settle-late", reservation, late)
    v.owner.record_usage("settle-late", reservation, late)
    assert len(rows(v.owner, "draft_provider_budget.settlements")) == 1
    assert v.owner.read_settlement(reservation)["status"] == "ESTIMATE_SETTLED"
    assert len(rows(v.owner, "draft_provider_budget.reservations")) == 1


@pytest.mark.parametrize(
    "fault",
    [
        "reset",
        "role",
        "credential",
        "epoch",
        "generation",
        "policy-disabled",
        "policy-issuer-name",
    ],
)
def test_current_account_role_and_generation_changes_fail_closed(ready, fault):
    v = ready
    subject = "human:demo323-requester"
    cmd = v.command(subject)
    prepare(v.owner, cmd)
    if fault == "reset":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE browser_identity.local_accounts SE"
                "T revision=revision+1 WHERE account_id=%s",
                (ACCOUNTS[subject],),
            )
    elif fault == "role":
        second = v.command(subject)
        g = v.owner.subject_basis_generation
        role = ExactGrant("GRANT_ADMIN", "DECIDE", f"grant-scope:{SCOPE[0]}:{SCOPE[1]}")
        updated = replace(
            g,
            static_grant_revocation_tombstones=frozenset(
                {(CredentialId(ACCOUNTS["human:development-admin"]), role)}
            ),
        )
        v.owner.subject_basis_generation = updated
        v.owner.subject_basis_authorization._generation_provider = lambda: updated
        invocation = v.invocation(subject, cmd, "recipient-after-issuer-role-change")
        assert v.owner.reserve("recipient-still-effective", invocation, QUOTE)
        with pytest.raises(DraftAssistanceError, match="SUBJECT_ISSUER_NOT_AUTHORIZED"):
            prepare(v.owner, second)
        return
    elif fault == "credential":
        v.owner.subject_basis_generation = replace(
            v.owner.subject_basis_generation,
            credential_revocation_tombstones=frozenset(
                {CredentialId(ACCOUNTS[subject])}
            ),
        )
    elif fault in {"epoch", "generation"}:
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE authorization_admin.active_generation SET "
                + ("recovery_epoch" if fault == "epoch" else "generation")
                + "=2 WHERE singleton=true"
            )
    elif fault == "policy-disabled":
        v.owner.subject_basis_policy = None
    elif fault == "policy-issuer-name":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE authorization_admin.grant_decisions SET issuer_princip"
                "al_id='policy:f3-conversation-experience' WHERE decision_id=%s",
                (cmd["grantDecisionId"],),
            )
            c.execute(
                "UPDATE authorization_admin.grants SET issuer_principal_id"
                "='policy:f3-conversation-experience' WHERE decision_id=%s",
                (cmd["grantDecisionId"],),
            )
    invocation = v.invocation(subject, cmd, "fault-" + fault)
    with pytest.raises((DraftAssistanceError, AuthorityError)):
        v.owner.reserve("fault-" + fault, invocation, QUOTE)
    assert not rows(v.owner, "draft_provider_budget.reservations")


@pytest.mark.parametrize(
    "fault", ["purpose", "basis", "policy-name-only", "expired", "donor-receipt"]
)
def test_formal_authorization_and_root_source_corruption_never_append(
    ready, fault, tmp_path
):
    v = ready
    cmd = v.command("human:demo323-requester")
    before = {
        t: copy.deepcopy(rows(v.owner, "draft_provider_budget." + t))
        for t in [
            "reservations",
            "settlements",
            "allowances",
            "extensions",
            "extension_activations",
            "extension_context_adoptions",
        ]
    }
    if fault == "purpose":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE authorization_admin.grant_requests SE"
                "T purpose='OTHER_PURPOSE' WHERE request_id=%s",
                (cmd["grantRequestId"],),
            )
    elif fault == "basis":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE authorization_admin.grant_decisions SET"
                " basis_reference_digest=%s WHERE decision_id=%s",
                ("0" * 64, cmd["grantDecisionId"]),
            )
            c.execute(
                "UPDATE authorization_admin.grants SET basi"
                "s_reference_digest=%s WHERE decision_id=%s",
                ("0" * 64, cmd["grantDecisionId"]),
            )
    elif fault == "policy-name-only":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE authorization_admin.grant_decisions SET issuer_princip"
                "al_id='policy:f3-conversation-experience' WHERE decision_id=%s",
                (cmd["grantDecisionId"],),
            )
            c.execute(
                "UPDATE authorization_admin.grants SET issuer_principal_id"
                "='policy:f3-conversation-experience' WHERE decision_id=%s",
                (cmd["grantDecisionId"],),
            )
    elif fault == "expired":
        cmd["expiresAt"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    else:
        forged = copy.deepcopy(v.prior)
        forged["command"]["commandId"] = "forged"
        cmd["predecessor"]["record"] = pin(tmp_path, "forged-prior.json", forged)
    with pytest.raises(DraftAssistanceError):
        prepare(v.owner, cmd)
    for table, original in before.items():
        assert rows(v.owner, "draft_provider_budget." + table) == original


def test_exact_source_grant_survives_other_valid_grant_and_concurrent_duplicate_is_once(
    ready,
):
    from agent_console.provider_budget_subject_basis import context_fields

    v = ready
    subject = "human:demo323-requester"
    cmd = v.command(subject)
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: prepare(v.owner, cmd), range(2)))
    assert receipts[0] == receipts[1]
    # Another legitimate request is not allowed to rewrite the immutable selected basis.
    second = v.command(subject)
    with v.owner._connection() as c:
        fields = context_fields(c, v.owner, v.contexts[subject], v.e.new_limits)
        assert fields.subject_basis_command_id == cmd["commandId"]
    with pytest.raises(DraftAssistanceError, match="COMMAND_CONFLICT"):
        prepare(v.owner, second)
    assert len(rows(v.owner, "draft_provider_budget.extension_context_adoptions")) == 2
    assert not rows(v.owner, "draft_provider_budget.reservations")


@pytest.mark.parametrize("ready", ["D12", "STATIC_META"], indirect=True)
def test_normal_authority_meta_sources_are_reused(ready):
    from agent_console.provider_budget_subject_basis import context_fields

    v = ready
    subject = "human:demo323-requester"
    cmd = v.command(subject)
    receipt = prepare(v.owner, cmd)
    assert (
        receipt["evidence"]["subjectAuthorization"]["issuerAuthenticationSource"]
        == "BROWSER_SESSION"
    )
    with v.owner._connection() as c:
        assert (
            context_fields(
                c, v.owner, v.contexts[subject], v.e.new_limits
            ).subject_basis_command_id
            == cmd["commandId"]
        )


@pytest.mark.parametrize(
    "fault", ["logout", "session-expiry", "D12-off", "wrong-session", "issuer-reset"]
)
@pytest.mark.parametrize("ready", ["D12"], indirect=True)
def test_issuer_session_and_role_control_new_issue_not_existing_recipient_basis(
    ready, fault
):
    from agent_console.provider_budget_subject_basis import context_fields

    v = ready
    subject = "human:demo323-requester"
    cmd = v.command(subject)
    prepare(v.owner, cmd)
    second = v.command(subject)
    issuer = "human:development-admin"
    if fault == "logout":
        v.authority.revoke_session(
            SessionId(cmd["issuerSessionId"]),
            reason="LOGOUT",
            actor_id=issuer,
            now=datetime.now(UTC),
        )
    elif fault == "session-expiry":
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE browser_identity.sessions SET issued_at=i"
                "ssued_at-interval '1 hour',last_seen_at=last_see"
                "n_at-interval '1 hour',idle_expires_at=clock_tim"
                "estamp()-interval '1 second' WHERE session_id=%s",
                (cmd["issuerSessionId"],),
            )
    elif fault == "D12-off":
        updated = replace(
            v.owner.subject_basis_generation, development_administrator=False
        )
        v.owner.subject_basis_generation = updated
        v.owner.subject_basis_authorization._generation_provider = lambda: updated
    elif fault == "wrong-session":
        second["issuerSessionId"] = v.contexts[
            subject
        ].session_id_or_service_credential_id
    else:
        with v.authority.connection_scope() as c:
            c.execute(
                "UPDATE browser_identity.local_accounts SE"
                "T revision=revision+1 WHERE account_id=%s",
                (ACCOUNTS[issuer],),
            )
    # Issuer logout or role change does not revoke recipient rights.
    with v.owner._connection() as c:
        assert (
            context_fields(
                c, v.owner, v.contexts[subject], v.e.new_limits
            ).subject_basis_command_id
            == cmd["commandId"]
        )
    invocation = v.invocation(subject, cmd, "after-issuer-" + fault)
    assert v.owner.reserve("after-issuer-" + fault, invocation, QUOTE)
    with pytest.raises((DraftAssistanceError, AuthorityError)):
        prepare(v.owner, second)
    assert len(rows(v.owner, "draft_provider_budget.extension_context_adoptions")) == 2


def test_policy_cannot_extend_original_root_cutoff_even_with_short_command(
    ready, tmp_path
):
    import json

    v = ready
    cmd = v.command("human:demo323-requester")
    policy = json.loads(Path(v.policy["path"]).read_text())
    policy["expiresAt"] = (
        datetime.fromisoformat(v.e.command["expiresAt"]) + timedelta(seconds=1)
    ).isoformat()
    ref = pin(tmp_path, "outside-root-cutoff.json", policy)
    v.owner.subject_basis_policy = ref
    cmd["subjectPolicy"] = ref
    cmd["authorizationDigest"] = ref["sha256"]
    with pytest.raises(DraftAssistanceError, match="SUBJECT_DONOR_BINDING_CHANGED"):
        prepare(v.owner, cmd)
    assert len(rows(v.owner, "draft_provider_budget.extension_context_adoptions")) == 1
