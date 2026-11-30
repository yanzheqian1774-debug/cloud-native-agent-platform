# ruff: noqa: F811 -- Existing normal-owner PG fixture composition.
"""Daily short expiry regression; full realtime harness lives in scripts/acceptance."""

import copy
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from agent_console.draft_assistance import (
    DraftAssistanceError,
    DraftResultKind,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.provider_budget_subject_basis import (
    ACCOUNTS,
    LEASE_SCHEMA,
    SCOPE,
    issue_subject_basis_grants,
)
from test_provider_budget_subject_automatic_postgres import automatic  # noqa: F401
from test_provider_budget_subject_basis_postgres import (  # noqa: F401
    isolated_database,
    ready,
    rows,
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
