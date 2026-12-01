# ruff: noqa: E501 -- Exact synthetic owner metadata and SQL.
"""Real budget/operator/Model publication owners; explicit synthetic context rows."""

import copy
import os
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import psycopg
import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.model_governance import ModelGovernanceError
from agent_console.provider_budget_context_adoption import migrate, prepare
from agent_console.provider_budget_extension import context_limits, deactivate
from budget_context_adoption_fixture import setup
from closed_database_backends import await_closed_backends
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

QUOTE = ProviderBudgetQuote(10, 8192, 8202)


@pytest.fixture
def isolated_database():
    dedicated = os.environ.get("BUDGET_CONTEXT_ADOPTION_TEST_DATABASE_URL")
    normal = os.environ.get("PLANNING323_TEST_DATABASE_URL")
    if not dedicated and not normal:
        pytest.skip("isolated budget/context adoption PostgreSQL required")
    values = conninfo_to_dict(dedicated or normal)
    assert values.get("host") == "127.0.0.1" and values.get("port") in (
        "53449",
        "53428",
    )
    assert values.get("hostaddr", "127.0.0.1") == "127.0.0.1"
    if dedicated and normal:
        other = conninfo_to_dict(normal)
        assert all(
            values.get(k) == other.get(k) for k in ("host", "port", "user", "dbname")
        )
    name = "budget_adoption_" + uuid4().hex
    with psycopg.connect(dedicated or normal, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(dedicated or normal, dbname=name)
    finally:
        with psycopg.connect(dedicated or normal, autocommit=True) as admin:
            await_closed_backends(admin, name, client_backends_only=True)
            clients = admin.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname=%s AND backend_type=%s",
                (name, "client backend"),
            ).fetchone()[0]
            assert clients == 0, "Owned pools must close before UUID database removal"
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def ready(isolated_database, tmp_path, request):
    return setup(isolated_database, tmp_path, request)


def rows(owner, table):
    with owner._connection() as c:
        return c.execute("SELECT * FROM " + table).fetchall()


def test_actual_exact_operator_append_101_global200_v2_and_no_old_rewrite(ready):
    e = ready
    old = copy.deepcopy(rows(e.current, "draft_provider_budget.extensions"))
    activation = copy.deepcopy(
        rows(e.current, "draft_provider_budget.extension_activations")
    )
    allowance = copy.deepcopy(rows(e.current, "draft_provider_budget.allowances"))
    for n in range(100):
        legacy = NS(
            scope=e.original.profile.scope,
            profile_revision_id=e.original.profile.profile_revision_id,
            invocation_id="legacy:" + str(n),
        )
        e.original.reserve("legacy:" + str(n), legacy, QUOTE)
    held = rows(e.current, "draft_provider_budget.reservations")
    proofs = copy.deepcopy(
        rows(e.current, "draft_provider_budget.reservation_extension_basis")
    )
    pre = e.invocation("pre")
    with e.current._connection() as c:
        assert context_limits(c, e.current, e.request_row(c, pre.context_id)) == (
            100,
            10000000,
        )
    with pytest.raises(DraftAssistanceError, match="EXHAUSTED"):
        e.current.reserve("pre", pre, QUOTE)
    migrate(e.current)
    receipt = prepare(e.current, e.command)
    assert prepare(e.current, e.command) == receipt
    assert (
        len(rows(e.current, "draft_provider_budget.extension_context_adoptions")) == 1
    )
    # A context made before the explicit append never inherits retrospectively.
    with e.current._connection() as c:
        assert context_limits(c, e.current, e.request_row(c, pre.context_id)) == (
            100,
            10000000,
        )
    current = e.invocation(100)
    with e.current._connection() as c:
        assert context_limits(c, e.current, e.request_row(c, current.context_id)) == (
            200,
            20000000,
        )
    identity = e.current.reserve("new:100", current, QUOTE)
    assert e.current.reserve("new:100", current, QUOTE) == identity
    with pytest.raises(DraftAssistanceError, match="OPERATION_CONFLICT"):
        e.current.reserve("new:100", current, ProviderBudgetQuote(11, 8192, 8203))
    newproof = next(
        r
        for r in rows(e.current, "draft_provider_budget.reservation_extension_basis")
        if r["reservation_id"] == identity
    )
    assert newproof["record"]["schemaVersion"] == "provider-budget-extension-basis.v2"
    assert newproof["record"]["contextAdoption"]["digest"] == _digest(receipt)
    assert newproof["record"]["contextAdoption"]["contextId"] == current.context_id
    with e.current.dispatch_guard(current, QUOTE):
        pass
    for n in range(101, 200):
        e.current.reserve("new:" + str(n), e.invocation(n), QUOTE)
    with pytest.raises(DraftAssistanceError, match="EXHAUSTED"):
        e.current.reserve("new:200", e.invocation(200), QUOTE)
    after = rows(e.current, "draft_provider_budget.reservations")
    assert len(after) == 200 and all(r in after for r in held)
    assert rows(e.current, "draft_provider_budget.extensions") == old
    assert rows(e.current, "draft_provider_budget.extension_activations") == activation
    assert rows(e.current, "draft_provider_budget.allowances") == allowance
    assert all(
        r in rows(e.current, "draft_provider_budget.reservation_extension_basis")
        for r in proofs
    )
    assert not rows(e.current, "draft_provider_budget.settlements")
    # UNKNOWN observation retains old reservation and original v1 proof, no replay/settle.
    e.original.record_usage(
        "unknown:0",
        held[0]["reservation_id"],
        ProviderObservation(
            "unknown", ObservationState.UNKNOWN, reason_code="TRANSPORT_AMBIGUOUS"
        ),
    )
    assert rows(e.current, "draft_provider_budget.reservations") == after
    assert not rows(e.current, "draft_provider_budget.settlements")
    assert all(
        r in rows(e.current, "draft_provider_budget.reservation_extension_basis")
        for r in proofs
    )


def test_actual_conflicts_wrong_lineage_revoke_and_immutable_receipts(ready):
    e = ready
    migrate(e.current)
    receipt = prepare(e.current, e.command)
    bad = copy.deepcopy(e.command)
    bad["commandId"] = "wrong-old"
    bad["oldConfiguration"]["profile_digest"] = "7" * 64
    with pytest.raises(DraftAssistanceError, match="OLD_BASIS_NOT_ROOTED"):
        prepare(e.current, bad)
    duplicate = copy.deepcopy(e.command)
    duplicate["commandId"] = "different-key-same-target"
    with pytest.raises(DraftAssistanceError, match="COMMAND_CONFLICT"):
        prepare(e.current, duplicate)
    bad = copy.deepcopy(e.command)
    bad["publicationDecisionDigest"] = "7" * 64
    with pytest.raises(DraftAssistanceError, match="PUBLICATION_CHANGED"):
        prepare(e.current, bad)
    wrong_subject = copy.deepcopy(e.command)
    wrong_subject["subjectId"] = "human:unlisted"
    with pytest.raises(DraftAssistanceError, match="OLD_BASIS_NOT_ROOTED"):
        prepare(e.current, wrong_subject)
    limits_changed = copy.deepcopy(e.command)
    limits_changed["newConfiguration"]["input_tokens"] += 1
    with pytest.raises(ValueError):
        prepare(e.current, limits_changed)
    proof_file = Path(e.command["codeVerification"]["path"])
    proof_bytes = proof_file.read_bytes()
    try:
        proof_file.write_text("{}")
        with pytest.raises((DraftAssistanceError, ModelGovernanceError)):
            prepare(e.current, e.command)
    finally:
        proof_file.write_bytes(proof_bytes)
    mapping = rows(e.current, "draft_provider_budget.extension_context_adoptions")
    assert len(mapping) == 1 and mapping[0]["record"] == receipt
    for table in ("extension_context_adoptions", "extensions", "extension_activations"):
        with pytest.raises(psycopg.Error), e.current._connection() as c:
            c.execute("DELETE FROM draft_provider_budget." + table)
    current = e.invocation("revoke")
    e.current.reserve("revoke", current, QUOTE)
    with e.authority.connection_scope() as c:
        c.execute(
            "INSERT INTO authorization_admin.context_call_revocations(admission_id,actor_id) VALUES(%s,%s)",
            ("admission:revoke", "operator:fixture"),
        )
    before = rows(e.current, "draft_provider_budget.reservations")
    with (
        pytest.raises(AuthorityError, match="ADMISSION_REQUIRED"),
        e.current.dispatch_guard(current, QUOTE),
    ):
        pytest.fail("revoked context dispatched")
    assert rows(e.current, "draft_provider_budget.reservations") == before
    deactivate(e.current, "d" * 64)
    with pytest.raises(DraftAssistanceError, match="DEACTIVATED"):
        prepare(e.current, e.command)
    with (
        pytest.raises(DraftAssistanceError, match="DEACTIVATED"),
        e.current._connection() as c,
    ):
        context_limits(c, e.current, e.request_row(c, current.context_id))
    assert (
        rows(e.current, "draft_provider_budget.extension_context_adoptions") == mapping
    )
