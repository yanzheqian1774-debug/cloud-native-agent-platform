# ruff: noqa: F811 -- pytest injects the imported fixture by parameter name.
"""Three real Native constructors and the planning-budget adapter; no provider."""

import copy
import os
import time
from datetime import UTC, datetime
from threading import Event
from uuid import uuid4

import psycopg
import pytest
from agent_console.draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    ProviderObservation,
)
from agent_console.test_subject_identity import TEST_SUBJECTS
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_prepared_native_pipeline import record_synthetic_native_unknown
from test_provider_budget_subject_basis_postgres import rows
from test_provider_budget_subject_native_postgres import native_case  # noqa: F401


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
    url = os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL")
    if not url:
        pytest.skip("isolated authority test database required")
    info = conninfo_to_dict(url)
    assert info.get("host") == "127.0.0.1" and info.get("port") in {
        "53447",
        "53451",
        "53428",
        "64335",
    }
    assert info.get("dbname") == "postgres"
    name = "subject_native_consumer_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(url, dbname=name)
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            _await_closed_backends(c, name)
            assert not c.execute(
                "SELECT 1 FROM pg_stat_activity WHERE datname=%s", (name,)
            ).fetchone()
            c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.mark.parametrize(
    "native_case",
    [dict(subject=p, consumer=True) for p in TEST_SUBJECTS],
    indirect=True,
    ids=["demo", "reviewer", "devadmin"],
)
def test_native_actual_constructor_typed_adapter_and_unknown_do_not_repeat(native_case):
    n = native_case
    assert n.runtime.subject in TEST_SUBJECTS
    assert n.command.principal_id == n.runtime.subject
    assert n.runtime.subject_budget_enabled is True
    wrapper = n.runtime.dependencies.budget
    assert wrapper.owner is n.owner
    identity = n.holder["identity"]
    reservation = wrapper.reserve("consumer-reserve", identity, n.quote)
    assert wrapper.reserve("consumer-reserve", identity, n.quote) == reservation
    with wrapper.dispatch_guard(identity, n.quote):
        pass
    binding = rows(n.owner, "draft_provider_budget.reservation_extension_basis")[0][
        "record"
    ]
    assert binding["nativeSubjectBasis"]["commandDigest"] == n.command.digest
    assert len(rows(n.owner, "draft_provider_budget.reservations")) == 1
    record_synthetic_native_unknown(
        n.native, n.claim, n.command, "SYNTHETIC_NO_PROVIDER", datetime.now(UTC)
    )
    n.owner.record_usage(
        "consumer-unknown",
        reservation,
        ProviderObservation("consumer-unknown", ObservationState.UNKNOWN),
    )
    unknown = copy.deepcopy(
        rows(n.owner, "execution_authority.native_dispatch_commands")
    )
    with pytest.raises(DraftAssistanceError, match="NATIVE_SUBJECT_DISPATCH_CHANGED"):
        wrapper.reserve("consumer-reserve", identity, n.quote)
    assert len(rows(n.owner, "draft_provider_budget.reservations")) == 1
    assert not rows(n.owner, "draft_provider_budget.settlements")
    assert rows(n.owner, "execution_authority.native_dispatch_commands") == unknown
