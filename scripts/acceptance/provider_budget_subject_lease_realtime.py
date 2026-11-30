# ruff: noqa: F811 -- Existing normal-owner PG fixture composition.
"""Actual expiry crossing, immutable basis append and normal budget owner."""

import copy
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from agent_console.authority_contracts import GrantId
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftResultKind,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.grant_administration_application import GrantRevocationCommand
from agent_console.provider_budget_context_adoption import parse_command, record_schema
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    LEASE_SCHEMA,
    SCOPE,
    AutomaticLease,
    context_fields,
    issue_subject_basis_grants,
)
from test_provider_budget_subject_automatic_postgres import automatic  # noqa: F401
from test_provider_budget_subject_basis_postgres import (  # noqa: F401
    isolated_database,
    ready,
    rows,
)


@pytest.mark.parametrize("automatic", ["ROOT_EXTENSION"], indirect=True)
def test_real_ten_minute_expiry_renews_once_and_preserves_old_unknown(automatic):
    a = automatic
    reviewer, demo, admin = (
        "human:demo323-approver",
        "human:demo323-requester",
        "human:development-admin",
    )
    assert a.policy.grantTTLSeconds == 600
    fields = {}
    for subject in ACCOUNTS:
        with a.v.authority.connection_scope() as c:
            fields[subject] = issue_subject_basis_grants(
                c, a.owner, a.v.contexts[subject]
            )
    original = copy.deepcopy(
        rows(a.owner, "draft_provider_budget.extension_context_adoptions")
    )
    fixed = {
        name: copy.deepcopy(rows(a.owner, "draft_provider_budget." + name))
        for name in ("allowances", "extensions", "extension_activations", "policies")
    }
    invocation = a.invoke(reviewer, fields[reviewer], "lease-old-unknown")
    quote = ProviderBudgetQuote(10, 8192, 8202)
    held = a.owner.reserve("lease-original-held", invocation, quote)
    a.owner.record_usage(
        "old-unknown",
        held,
        ProviderObservation("old-unknown", ObservationState.UNKNOWN),
    )
    reservations = copy.deepcopy(rows(a.owner, "draft_provider_budget.reservations"))
    with a.v.authority.connection_scope() as c:
        original_context = copy.deepcopy(
            c.execute(
                "SELECT * FROM authorization_admin.context_call_requests WHERE "
                "context_id=%s",
                (invocation.context_id,),
            ).fetchone()
        )
    with a.v.authority.connection_scope() as c:
        grant = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE "
            "subject_principal_id=%s AND issuer_principal_id=%s LIMIT 1",
            (demo, "policy:f3-conversation-experience"),
        ).fetchone()["grant_id"]
    a.grants.revoke_grant(
        a.v.contexts[demo],
        GrantRevocationCommand(
            GrantId(grant), "USER_WITHDREW", uuid4().hex, surrender=True
        ),
    )
    with a.v.authority.connection_scope() as c:
        c.execute(
            "UPDATE browser_identity.local_accounts SET revision=revision+1"
            " WHERE account_id=%s",
            (ACCOUNTS[admin],),
        )
        expiry = c.execute(
            "SELECT max(expires_at) expiry FROM "
            "draft_provider_budget.extension_context_adoptions WHERE "
            "record->>'schemaVersion'=%s",
            ("provider-budget-context-adoption.v4",),
        ).fetchone()["expiry"]
    print("NORMAL_V4_ISSUED_WAITING_ACTUAL_600_SECONDS", flush=True)
    while datetime.now(UTC) <= expiry:
        time.sleep(min(1.0, max(0.01, (expiry - datetime.now(UTC)).total_seconds())))
    with (
        a.v.authority.connection_scope() as c,
        pytest.raises(DraftAssistanceError, match="SUBJECT_CONTEXT_BASIS_CHANGED"),
    ):
        context_fields(
            c, a.owner, a.v.contexts[reviewer], a.owner.delegation_configuration
        )
    count = len(rows(a.owner, "draft_provider_budget.extension_context_adoptions"))
    for subject in (demo, admin):
        with a.v.authority.connection_scope() as c, pytest.raises(DraftAssistanceError):
            issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    assert (
        len(rows(a.owner, "draft_provider_budget.extension_context_adoptions")) == count
    )

    def renew(_):
        with a.v.authority.connection_scope() as c:
            return issue_subject_basis_grants(c, a.owner, a.v.contexts[reviewer])

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(renew, range(2)))
    assert results[0] == results[1] and results[0].basis_schema == LEASE_SCHEMA
    assert results[0].subject_authorization_digest == a.ref["sha256"]
    assert results[0].lease_digest != a.ref["sha256"]
    current = rows(a.owner, "draft_provider_budget.extension_context_adoptions")
    assert len(current) == len(original) + 1
    for old in original:
        assert old in current
    new = next(row for row in current if row not in original)
    command = parse_command(new["record"]["command"])
    assert (
        isinstance(command, AutomaticLease) and record_schema(command) == LEASE_SCHEMA
    )
    assert command.renewal.ordinal == 1 and command.expiresAt > expiry
    assert command.expiresAt <= a.policy.expiresAt
    assert rows(a.owner, "draft_provider_budget.reservations") == reservations
    assert not rows(a.owner, "draft_provider_budget.settlements")
    for name, value in fixed.items():
        assert rows(a.owner, "draft_provider_budget." + name) == value
    assert renew(None) == results[0]
    assert len(
        rows(a.owner, "draft_provider_budget.extension_context_adoptions")
    ) == len(current)
    from types import SimpleNamespace as NS

    from agent_console.context_call_admission import ContextCallAdmission

    history = ContextCallAdmission(
        NS(repository=a.v.authority), a.owner.delegation_configuration
    ).read(a.v.contexts[reviewer], invocation.context_id)
    assert history["request"] == original_context
    from agent_console.provider_budget_subject_basis import expected_grants

    assert all(
        a.grants.authorization.has_current_grants(
            a.v.contexts[reviewer],
            (expected_grants(a.policy)[0],),
            now=datetime.now(UTC),
            generation=a.grants.generation.generation,
            recovery_epoch=a.grants.authorization.recovery_epoch,
        )
    )
    new_invocation = a.invoke(reviewer, results[0], "lease-new-invocation")
    new_held = a.owner.reserve("lease-new-reserve", new_invocation, quote)
    assert a.owner.reserve("lease-new-reserve", new_invocation, quote) == new_held
    # Late measured settlement of the already dispatched old reservation remains
    # normal financial fact recording, never a fresh authorization or replay.
    a.owner.record_usage(
        "old-late-measured",
        held,
        ProviderObservation(
            "old-late-measured",
            ObservationState.SUCCEEDED,
            result_kind=DraftResultKind.DIRECT_ANSWER,
            answer="Synthetic measured usage.",
            input_tokens=5,
            output_tokens=2,
        ),
    )
    assert (
        len(rows(a.owner, "draft_provider_budget.reservations"))
        == len(reservations) + 1
    )
    assert len(rows(a.owner, "draft_provider_budget.settlements")) == 1
    print(
        "REAL_TEN_MINUTE_RENEWAL_SINGLE_APPEND_OLD_LATE_SETTLEMENT_PASSED", flush=True
    )


def test_actual_short_lease_denial_disabled_scope_and_generation_refuse(
    automatic, tmp_path
):
    from dataclasses import replace

    from agent_console.authority_contracts import AuthorityScope
    from agent_console.grant_administration_application import (
        GrantDecisionCommand,
        GrantRequestCommand,
    )
    from agent_console.provider_budget_subject_basis import (
        PURPOSE,
        configure_subject_basis,
        expected_grants,
    )
    from budget_context_adoption_fixture import pin

    a = automatic
    policy = a.policy.model_dump(mode="json")
    policy["grantTTLSeconds"] = 60
    reference = pin(tmp_path, "normal-sixty-second-lease-policy.json", policy)
    configure_subject_basis(
        a.owner,
        reference,
        a.grants.generation,
        a.grants.authorization,
        grant_service=a.grants,
    )
    healthy = "human:demo323-approver"
    recipient = "human:demo323-requester"
    disabled = "human:development-admin"
    for subject in (healthy, recipient, disabled):
        with a.v.authority.connection_scope() as c:
            issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    with a.v.authority.connection_scope() as c:
        old_fields = issue_subject_basis_grants(c, a.owner, a.v.contexts[healthy])
    old_invocation = a.invoke(healthy, old_fields, "short-old-context")
    old_reservation = a.owner.reserve(
        "short-old-held", old_invocation, ProviderBudgetQuote(10, 8192, 8202)
    )
    a.owner.record_usage(
        "short-old-unknown",
        old_reservation,
        ProviderObservation("short-old-unknown", ObservationState.UNKNOWN),
    )
    old_held_rows = copy.deepcopy(rows(a.owner, "draft_provider_budget.reservations"))
    with a.v.authority.connection_scope() as c:
        old_context = copy.deepcopy(
            c.execute(
                "SELECT * FROM authorization_admin.context_call_requests WHERE "
                "context_id=%s",
                (old_invocation.context_id,),
            ).fetchone()
        )
    # A later explicit denial from the original independent Human GrantAdmin
    # owner is a veto, never an automatic reapproval by the policy issuer.
    request = a.v.service.submit_request(
        a.v.contexts[recipient],
        GrantRequestCommand(PURPOSE, expected_grants(a.policy), uuid4().hex),
    )
    a.v.service.decide_request(
        a.v.contexts[healthy],
        GrantDecisionCommand(
            request.request_id,
            False,
            "USER_DECLINED",
            "POLICY",
            reference["sha256"],
            None,
            None,
            uuid4().hex,
        ),
    )
    with a.v.authority.connection_scope() as c:
        c.execute(
            "UPDATE browser_identity.local_accounts SET status='DISABLED' "
            "WHERE account_id=%s",
            (ACCOUNTS[disabled],),
        )
        expiry = c.execute(
            "SELECT max(expires_at) expiry FROM "
            "draft_provider_budget.extension_context_adoptions WHERE "
            "authorization_digest=%s",
            (reference["sha256"],),
        ).fetchone()["expiry"]
    while datetime.now(UTC) <= expiry:
        time.sleep(0.5)
    original = copy.deepcopy(
        rows(a.owner, "draft_provider_budget.extension_context_adoptions")
    )
    for subject in (recipient, disabled):
        with a.v.authority.connection_scope() as c, pytest.raises(DraftAssistanceError):
            issue_subject_basis_grants(c, a.owner, a.v.contexts[subject])
    context = replace(
        a.v.contexts[recipient], scope=AuthorityScope("other-tenant", SCOPE[1])
    )
    with (
        a.v.authority.connection_scope() as c,
        pytest.raises(DraftAssistanceError, match="SUBJECT_CONTEXT_ACTOR_INVALID"),
    ):
        issue_subject_basis_grants(c, a.owner, context)
    generation = a.owner.subject_basis_generation
    a.owner.subject_basis_generation = replace(
        generation, generation=generation.generation + 1
    )
    try:
        with a.v.authority.connection_scope() as c, pytest.raises(DraftAssistanceError):
            issue_subject_basis_grants(c, a.owner, a.v.contexts[recipient])
    finally:
        a.owner.subject_basis_generation = generation
    assert (
        rows(a.owner, "draft_provider_budget.extension_context_adoptions") == original
    )

    from unittest.mock import patch

    before_grants = {
        name: copy.deepcopy(rows(a.owner, "authorization_admin." + name))
        for name in (
            "grant_requests",
            "grant_decisions",
            "grants",
            "idempotency_claims",
        )
    }
    with (
        pytest.raises(RuntimeError, match="injected-after-normal-decision"),
        a.v.authority.connection_scope() as c,
        patch(
            "agent_console.provider_budget_context_adoption.prepare",
            side_effect=RuntimeError("injected-after-normal-decision"),
        ),
    ):
        issue_subject_basis_grants(c, a.owner, a.v.contexts[healthy])
    assert all(
        rows(a.owner, "authorization_admin." + name) == value
        for name, value in before_grants.items()
    )
    with a.v.authority.connection_scope() as c:
        fresh = issue_subject_basis_grants(c, a.owner, a.v.contexts[healthy])
    assert fresh.basis_schema == LEASE_SCHEMA
    correct = a.invoke(healthy, fresh, "short-donor-correct")
    quote = ProviderBudgetQuote(10, 8192, 8202)
    assert a.owner.reserve("short-donor-correct", correct, quote)
    wrong = a.invoke(recipient, fresh, "short-donor-wrong-subject")
    count = len(rows(a.owner, "draft_provider_budget.reservations"))
    with pytest.raises(DraftAssistanceError):
        a.owner.reserve("wrong-lease-subject", wrong, quote)
    assert len(rows(a.owner, "draft_provider_budget.reservations")) == count

    from types import SimpleNamespace as NS

    from agent_console.context_call_admission import ContextCallAdmission

    reader = ContextCallAdmission(
        NS(repository=a.v.authority), a.owner.delegation_configuration
    )
    observed = reader.read(a.v.contexts[healthy], old_invocation.context_id)
    assert observed["request"] == old_context
    assert all(
        a.grants.authorization.has_current_grants(
            a.v.contexts[healthy],
            (expected_grants(a.policy)[0],),
            now=datetime.now(UTC),
            generation=a.grants.generation.generation,
            recovery_epoch=a.grants.authorization.recovery_epoch,
        )
    )
    assert all(
        row in rows(a.owner, "draft_provider_budget.reservations")
        for row in old_held_rows
    )
    a.owner.record_usage(
        "short-late-measured",
        old_reservation,
        ProviderObservation(
            "short-late-measured",
            ObservationState.SUCCEEDED,
            result_kind=DraftResultKind.DIRECT_ANSWER,
            answer="Synthetic measured usage.",
            input_tokens=5,
            output_tokens=2,
        ),
    )
    assert len(rows(a.owner, "draft_provider_budget.settlements")) == 1
    assert (
        len(rows(a.owner, "draft_provider_budget.reservations"))
        == len(old_held_rows) + 1
    )
