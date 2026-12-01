"""Own isolated PostgreSQL: real publication, append, limits, rollback, concurrency."""

import copy
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from uuid import uuid4

import psycopg
import pytest
from agent_console.draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.provider_budget_context_adoption import prepare
from agent_console.provider_budget_extension import context_limits, deactivate
from budget_context_successor_fixture import setup_successor
from closed_database_backends import await_closed_backends
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

QUOTE = ProviderBudgetQuote(10, 8192, 8202)


@pytest.fixture
def isolated_database():
    url = os.environ.get("BUDGET_CONTEXT_ADOPTION_TEST_DATABASE_URL") or os.environ.get(
        "PLANNING323_TEST_DATABASE_URL"
    )
    if not url:
        pytest.skip("isolated context successor PostgreSQL required")
    info = conninfo_to_dict(url)
    assert (
        info.get("host") == "127.0.0.1"
        and info.get("hostaddr", "127.0.0.1") == "127.0.0.1"
    )
    assert info.get("port") in {"53451", "53428", "64335"}, (
        "Production/other owned test ports are forbidden"
    )
    name = "budget_successor_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(url, dbname=name)
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            await_closed_backends(c, name, client_backends_only=True)
            assert (
                c.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname=%s "
                    "AND backend_type='client backend'",
                    (name,),
                ).fetchone()[0]
                == 0
            )
            c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def ready(isolated_database, tmp_path, request):
    return setup_successor(isolated_database, tmp_path, request)


def rows(owner, table):
    with owner._connection() as c:
        return c.execute("SELECT * FROM " + table + " ORDER BY 1,2,3").fetchall()


def test_real_v5_v6_append_same_200_unknown_and_parallel_last_slot(ready):
    e = ready
    old = e.original
    protected = {
        t: copy.deepcopy(rows(e.owner, "draft_provider_budget." + t))
        for t in ["extensions", "extension_activations", "allowances", "policies"]
    }
    for n in range(100):
        invocation = NS(
            scope=old.original.profile.scope,
            profile_revision_id=old.original.profile.profile_revision_id,
            invocation_id="legacy:" + str(n),
        )
        old.original.reserve("legacy:" + str(n), invocation, QUOTE)
    held = rows(e.owner, "draft_provider_budget.reservations")
    old.original.record_usage(
        "unknown:old",
        held[0]["reservation_id"],
        ProviderObservation(
            "synthetic-unknown",
            ObservationState.UNKNOWN,
            reason_code="TRANSPORT_AMBIGUOUS",
        ),
    )
    legacy_proof = rows(e.owner, "draft_provider_budget.reservation_extension_basis")
    pre = e.invocation("before")
    with e.owner._connection() as c:
        assert context_limits(c, e.owner, old.request_row(c, pre.context_id)) == (
            100,
            10000000,
        )
    with pytest.raises(DraftAssistanceError, match="EXHAUSTED"):
        e.owner.reserve("v6-before", pre, QUOTE)
    receipt = prepare(e.owner, e.command)
    assert receipt["schemaVersion"] == "provider-budget-context-adoption.v2"
    assert prepare(e.owner, e.command) == receipt
    assert len(rows(e.owner, "draft_provider_budget.extension_context_adoptions")) == 2
    with e.owner._connection() as c:
        assert context_limits(c, e.owner, old.request_row(c, pre.context_id)) == (
            100,
            10000000,
        )
    current = e.invocation("after")
    with e.owner._connection() as c:
        assert context_limits(c, e.owner, old.request_row(c, current.context_id)) == (
            200,
            20000000,
        )
    identity = e.owner.reserve("v6-after", current, QUOTE)
    assert e.owner.reserve("v6-after", current, QUOTE) == identity
    proof = next(
        x
        for x in rows(e.owner, "draft_provider_budget.reservation_extension_basis")
        if x["reservation_id"] == identity
    )
    assert proof["record"]["contextAdoption"]["digest"] == _digest(receipt)
    for n in range(101, 199):
        invocation = NS(
            scope=old.original.profile.scope,
            profile_revision_id=old.original.profile.profile_revision_id,
            invocation_id="legacy:" + str(n),
        )
        old.original.reserve("legacy:" + str(n), invocation, QUOTE)
    calls = [e.invocation("last-a"), e.invocation("last-b")]

    def reserve(item):
        try:
            return e.owner.reserve(item.invocation_id, item, QUOTE)
        except DraftAssistanceError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(reserve, calls))
    assert sum("EXHAUSTED" in x for x in outcomes) == 1
    assert len(rows(e.owner, "draft_provider_budget.reservations")) == 200
    assert (
        sum(
            x["worst_case_cost_microusd"]
            for x in rows(e.owner, "draft_provider_budget.reservations")
        )
        == 200 * QUOTE.worst_case_cost_microusd
    )
    assert not rows(e.owner, "draft_provider_budget.settlements")
    assert all(x in rows(e.owner, "draft_provider_budget.reservations") for x in held)
    assert all(
        x in rows(e.owner, "draft_provider_budget.reservation_extension_basis")
        for x in legacy_proof
    )
    for table, prior in protected.items():
        assert rows(e.owner, "draft_provider_budget." + table) == prior
    assert (
        next(
            x["record"]
            for x in rows(e.owner, "draft_provider_budget.extension_context_adoptions")
            if x["command_id"] == old.command["commandId"]
        )
        == e.prior
    )
    print(
        json.dumps(
            {
                "stage": "V1_V2_REAL_OWNER_GLOBAL_LIMIT",
                "v1RecordUnchanged": True,
                "v2RecordDigest": _digest(receipt),
                "globalReservations": 200,
                "settlements": 0,
                "oldHeld": 100,
                "concurrentLastSlotSuccesses": 1,
                "scope": "ISOLATED_SYNTHETIC_ONLY",
                "providerCalls": 0,
            }
        )
    )


def test_real_rollbacks_receipt_conflict_concurrent_append_and_revocation(
    ready, tmp_path
):
    e = ready
    tables = [
        "extension_context_adoptions",
        "extensions",
        "extension_activations",
        "allowances",
        "reservations",
        "settlements",
    ]
    hold = NS(
        scope=e.original.original.profile.scope,
        profile_revision_id=e.original.original.profile.profile_revision_id,
        invocation_id="rollback-old-unknown",
    )
    held_id = e.original.original.reserve("rollback-old-unknown", hold, QUOTE)
    e.original.original.record_usage(
        "rollback-unknown",
        held_id,
        ProviderObservation("rollback-unknown", ObservationState.UNKNOWN),
    )
    before = {
        t: copy.deepcopy(rows(e.owner, "draft_provider_budget." + t)) for t in tables
    }
    bad = copy.deepcopy(e.command)
    bad["predecessor"]["recordDigest"] = "0" * 64
    with pytest.raises(DraftAssistanceError):
        prepare(e.owner, bad)
    forged = copy.deepcopy(e.prior)
    forged["evidence"]["digest"] = "0" * 64
    forged_path = tmp_path / "forged-same-command-receipt.json"
    forged_path.write_text(json.dumps(forged))
    forged_path.chmod(0o600)
    from hashlib import sha256

    bad = copy.deepcopy(e.command)
    bad["predecessor"]["record"] = {
        "path": str(forged_path),
        "sha256": sha256(forged_path.read_bytes()).hexdigest(),
    }
    with pytest.raises(DraftAssistanceError, match="PREDECESSOR_RECORD_CHANGED"):
        prepare(e.owner, bad)
    bad = copy.deepcopy(e.command)
    bad["publicationDecisionDigest"] = "0" * 64
    with pytest.raises(DraftAssistanceError):
        prepare(e.owner, bad)
    for table, prior in before.items():
        assert rows(e.owner, "draft_provider_budget." + table) == prior
    one, two = copy.deepcopy(e.command), copy.deepcopy(e.command)
    two["commandId"] = "competing-same-basis"

    def append(command):
        try:
            return prepare(e.owner, command)
        except DraftAssistanceError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(append, [one, two]))
    assert sum(isinstance(x, dict) for x in outcomes) == 1
    assert sum(isinstance(x, str) and "COMMAND_CONFLICT" in x for x in outcomes) == 1
    assert len(rows(e.owner, "draft_provider_budget.extension_context_adoptions")) == 2
    with e.owner._connection() as c, pytest.raises(psycopg.Error), c.transaction():
        c.execute(
            "UPDATE draft_provider_budget.extension_context_adoptions SET digest=%s",
            ("0" * 64,),
        )
    deactivate(e.owner, "d" * 64)
    with pytest.raises(DraftAssistanceError):
        prepare(e.owner, e.command)
    print(
        json.dumps(
            {
                "stage": "REAL_ROLLBACK_AND_CONCURRENT_BASIS",
                "badProofsRolledBack": True,
                "sameBasisWriters": 2,
                "successfulAppend": 1,
                "conflict": 1,
                "immutableUpdateRefused": True,
                "deactivatedExtensionRefused": True,
            }
        )
    )


def test_real_unpublished_v5_predecessor_rolls_back_without_adopting(ready):
    from agent_console.model_governance import ModelLifecycleAction
    from test_model_governance_postgres import fact

    e = ready
    before = rows(e.owner, "draft_provider_budget.extension_context_adoptions")
    old_model = e.original.models.get_revision(
        e.original.scope,
        e.original.current.profile.binding.resource_id,
        e.original.current.profile.binding.revision_id,
    )
    e.original.models.append_fact(fact(old_model, 4, ModelLifecycleAction.DISABLED))
    with pytest.raises(DraftAssistanceError, match="MODEL_UNAVAILABLE"):
        prepare(e.owner, e.command)
    assert rows(e.owner, "draft_provider_budget.extension_context_adoptions") == before
    print(
        json.dumps(
            {
                "stage": "UNPUBLISHED_PREDECESSOR_REAL_MODEL_OWNER",
                "refused": True,
                "v1RowsUnchanged": True,
                "newRows": 0,
            }
        )
    )


def test_unrooted_canonical_predecessor_cannot_be_laundered(ready, tmp_path):
    from budget_context_adoption_fixture import pin

    e = ready
    forged = copy.deepcopy(e.prior)
    forged["command"]["commandId"] = "synthetic-unrooted-adoption"
    forged["command"]["oldConfiguration"]["profile_digest"] = "8" * 64
    forged["command"]["newConfiguration"]["profile_digest"] = "9" * 64
    forged["evidence"]["runtimeProfileDigest"] = "9" * 64
    # Explicit corrupt-history fixture INSERT, never rewriting the real v1 row.
    with e.owner._connection() as c:
        c.execute(
            "INSERT INTO draft_provider_budget.extension_context_adoptions("
            "namespace,security_domain,ledger_id,extension_id,command_id,"
            "subject_id,authorization_digest,configuration_digest,record,digest,"
            "prepared_at,expires_at) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                e.original.scope.namespace,
                e.original.scope.security_domain,
                e.owner.ledger_id,
                e.original.extension["extensionId"],
                forged["command"]["commandId"],
                e.command["subjectId"],
                e.command["authorizationDigest"],
                _digest(forged["command"]["newConfiguration"]),
                Jsonb(forged),
                _digest(forged),
                datetime.fromisoformat(forged["preparedAt"]),
                e.command["expiresAt"],
            ),
        )
    before = rows(e.owner, "draft_provider_budget.extension_context_adoptions")
    command = copy.deepcopy(e.command)
    command["oldConfiguration"] = forged["command"]["newConfiguration"]
    command["predecessor"] = dict(
        commandId=forged["command"]["commandId"],
        recordDigest=_digest(forged),
        record=pin(tmp_path, "unrooted-receipt.json", forged),
    )
    with pytest.raises(DraftAssistanceError, match="OLD_BASIS_NOT_ROOTED"):
        prepare(e.owner, command)
    assert rows(e.owner, "draft_provider_budget.extension_context_adoptions") == before
    print(
        json.dumps(
            {
                "stage": "CANONICAL_BUT_UNROOTED_RECEIPT",
                "refused": True,
                "originalV1Preserved": True,
            }
        )
    )


def test_expired_original_basis_and_root_refuse_new_append(
    isolated_database, tmp_path, request, monkeypatch
):
    import budget_context_adoption_fixture as original_fixture

    original_delta = timedelta

    def short_fixture_lease(*args, **kwargs):
        if not args and kwargs == {"hours": 1}:
            return original_delta(seconds=12)
        return original_delta(*args, **kwargs)

    # Only the fixture's declared lease is short; credential and PG clocks stay real.
    with monkeypatch.context() as patcher:
        patcher.setattr(original_fixture, "timedelta", short_fixture_lease)
        e = setup_successor(isolated_database, tmp_path, request)
    before = rows(e.owner, "draft_provider_budget.extension_context_adoptions")
    expiry = datetime.fromisoformat(e.command["expiresAt"])
    assert 0 < (expiry - datetime.now(UTC)).total_seconds() < 13
    time.sleep(max(0, (expiry - datetime.now(UTC)).total_seconds()) + 0.05)
    with pytest.raises(DraftAssistanceError, match="EXPIRED"):
        prepare(e.owner, e.command)
    assert rows(e.owner, "draft_provider_budget.extension_context_adoptions") == before
    print(
        json.dumps(
            {
                "stage": "REAL_DATABASE_CLOCK_EXPIRED_BASIS_AND_ROOT",
                "refused": True,
                "newRows": 0,
                "originalRowsUnchanged": True,
            }
        )
    )
