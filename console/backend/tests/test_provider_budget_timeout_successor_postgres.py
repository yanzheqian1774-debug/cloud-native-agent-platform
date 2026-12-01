"""One real normal Gov→publication→same-ledger append; no provider."""

import copy
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from agent_console.draft_assistance import (
    DraftAssistanceError,
    ObservationState,
    ProviderBudgetQuote,
    ProviderObservation,
)
from agent_console.model_governance import ModelGovernanceError
from agent_console.provider_budget_context_adoption import (
    prepare,
    require_runtime_byte_transition,
)
from agent_console.provider_budget_extension import context_limits
from budget_timeout_successor_fixture import check_retained_pg_reads, setup_timeout
from closed_database_backends import await_closed_backends
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import ValidationError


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
    assert info.get("port") in {"53447", "53428", "64335"}
    name = "budget_timeout_" + uuid4().hex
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


def rows(owner, table):
    with owner._connection() as c:
        return c.execute(
            "SELECT * FROM draft_provider_budget." + table + " ORDER BY 1,2,3"
        ).fetchall()


def test_normal_v6_timeout120_same_ledger_unknown_held_and_strict_negatives(
    isolated_database, tmp_path, request
):
    e = setup_timeout(isolated_database, tmp_path, request)
    quote = ProviderBudgetQuote(10, 8192, 81940)
    old_invocation = e.prior.invocation("unknown-held")
    held_id = e.prior.owner.reserve("old-unknown", old_invocation, quote)
    e.prior.owner.record_usage(
        "unknown-timeout-donor",
        held_id,
        ProviderObservation(
            "synthetic-old-unknown",
            ObservationState.UNKNOWN,
            reason_code="TRANSPORT_AMBIGUOUS",
        ),
    )
    held = copy.deepcopy(rows(e.owner, "reservations"))
    protected = {
        t: copy.deepcopy(rows(e.owner, t))
        for t in ["extensions", "extension_activations", "allowances", "policies"]
    }
    count = len(rows(e.owner, "extension_context_adoptions"))
    for fault in [
        "subject",
        "predecessor",
        "old-v5-donor",
        "cutoff",
        "caps",
        "profile",
        "timeout",
        "credential",
    ]:
        bad = copy.deepcopy(e.command)
        bad["commandId"] = "reject-" + fault
        if fault == "subject":
            bad["subjectId"] = "human:somebody-else"
        elif fault == "predecessor":
            bad["predecessor"]["recordDigest"] = "0" * 64
        elif fault == "old-v5-donor":
            bad["predecessor"] = copy.deepcopy(e.prior.command["predecessor"])
        elif fault == "cutoff":
            bad["expiresAt"] = (
                datetime.fromisoformat(bad["expiresAt"]) + timedelta(seconds=1)
            ).isoformat()
        elif fault == "caps":
            bad["newConfiguration"]["calls"] = 200
        elif fault == "profile":
            bad["timeoutTransition"]["oldModel"]["digest"] = "0" * 64
        elif fault == "timeout":
            bad["timeoutTransition"]["totalTimeoutSeconds"] = 121
        else:
            bad["newRuntime"] = {**bad["newRuntime"], "sha256": "0" * 64}
        with pytest.raises(
            (DraftAssistanceError, ModelGovernanceError, ValidationError)
        ):
            prepare(e.owner, bad)
        assert len(rows(e.owner, "extension_context_adoptions")) == count
        assert rows(e.owner, "reservations") == held
    receipt = prepare(e.owner, e.command)
    assert receipt["schemaVersion"] == "provider-budget-context-adoption.v2"
    assert prepare(e.owner, e.command) == receipt
    assert len(rows(e.owner, "extension_context_adoptions")) == count + 1
    assert rows(e.owner, "reservations") == held
    with e.owner._connection() as c:
        proof = require_runtime_byte_transition(
            c,
            e.owner,
            subject=e.original.context.principal_id,
            account="synthetic-account",
            predecessor=e.original.current.profile,
            profile=e.owner.profile,
            old_configuration=e.prior.command["oldConfiguration"],
            configuration=e.command["newConfiguration"],
        )
        assert proof == receipt
        args = dict(
            subject=e.original.context.principal_id,
            account="synthetic-account",
            predecessor=e.original.current.profile,
            profile=e.owner.profile,
            old_configuration=e.prior.command["oldConfiguration"],
            configuration=e.command["newConfiguration"],
        )
        for changed in [
            dict(
                predecessor=replace(e.original.current.profile, profile_digest="0" * 64)
            ),
            dict(
                old_configuration={
                    **e.prior.command["oldConfiguration"],
                    "configuration_digest": "0" * 64,
                }
            ),
            dict(
                configuration={
                    **e.command["newConfiguration"],
                    "configuration_digest": "0" * 64,
                }
            ),
        ]:
            with pytest.raises(
                (DraftAssistanceError, ModelGovernanceError, ValidationError)
            ):
                require_runtime_byte_transition(c, e.owner, **{**args, **changed})
        donor_path = Path(e.command["predecessor"]["record"]["path"])
        raw = donor_path.read_bytes()
        try:
            donor_path.write_bytes(raw + b" ")
            with pytest.raises(
                (DraftAssistanceError, ModelGovernanceError, ValidationError)
            ):
                require_runtime_byte_transition(c, e.owner, **args)
        finally:
            donor_path.write_bytes(raw)
        with pytest.raises(
            (DraftAssistanceError, ModelGovernanceError, ValidationError)
        ):
            require_runtime_byte_transition(
                c,
                e.owner,
                subject="human:other",
                account="synthetic-account",
                predecessor=e.original.current.profile,
                profile=e.owner.profile,
                old_configuration=e.prior.command["oldConfiguration"],
                configuration=e.command["newConfiguration"],
            )
    assert rows(e.owner, "reservations") == held
    for t, value in protected.items():
        assert rows(e.owner, t) == value
    check_retained_pg_reads(e, isolated_database, request, held_id)
    current = e.invocation("new-legitimate-context")
    with e.owner._connection() as c:
        assert context_limits(
            c, e.owner, e.original.request_row(c, current.context_id)
        ) == (200, 20000000)
    new_id = e.owner.reserve("new-timeout120", current, quote)
    assert e.owner.reserve("new-timeout120", current, quote) == new_id
    assert len(rows(e.owner, "reservations")) == len(held) + 1
    assert next(
        r for r in rows(e.owner, "reservations") if r["reservation_id"] == held_id
    ) == next(r for r in held if r["reservation_id"] == held_id)
