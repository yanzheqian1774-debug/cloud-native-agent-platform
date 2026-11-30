# ruff: noqa: F401, F811 -- existing pytest fixtures imported explicitly
"""Real PostgreSQL grant/lock checks with no provider dispatch."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace as NS

import psycopg
import pytest
from agent_console.authority_contracts import AuthorityError
from agent_console.draft_assistance import ProviderBudgetQuote
from agent_console.draft_assistance_authorization import (
    model_grant,
    read_grant,
    request_grant,
)
from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
from agent_console.grant_administration_application import (
    GrantDecisionCommand,
    GrantRequestCommand,
    GrantRevocationCommand,
)
from catalogue_multisource_live_support import authority
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from test_context_call_admission import ROOT, env, setup, spec


def test_fixed_actual_service_reads_preserve_stream_and_denial_boundaries(
    env, setup, tmp_path
):
    e = env
    repo = setup[0]
    dsn = repo.pool.conninfo
    grants, owner = authority(e, setup, goal_schema=False)
    e.admission.prepare(e.business, e.invocation)
    e.admission.approve(e.reviewer, e.invocation.context_id, spec(e))
    for grant in (
        request_grant(e.invocation),
        model_grant(e.invocation),
        read_grant(e.invocation),
    ):
        r = grants.submit_request(
            e.business,
            GrantRequestCommand(
                "PROBLEM_DRAFT_MODEL_INVOKE"
                if grant.owner == "MODEL_GOVERNANCE"
                else "PROBLEM_DRAFT_ASSISTANCE",
                (grant,),
                "req:" + str(time.time_ns()),
            ),
        )
        grants.decide_request(
            e.reviewer,
            GrantDecisionCommand(
                r.request_id,
                True,
                "TEST",
                "TICKET",
                "controlled-isolated-grants",
                None,
                datetime.now(UTC) + timedelta(minutes=5),
                "dec:" + str(time.time_ns()),
            ),
        )
    repo.pool.close()
    repo.pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=4,
        timeout=5.0,
        kwargs={
            "row_factory": dict_row,
            "options": "-c statement_timeout=30000 -c lock_timeout=15000",
        },
    )
    repo.pool.wait()
    budget = PostgresProviderCallBudget(
        dsn,
        migration_path=ROOT / "0024_draft_provider_budget.sql",
        profile=replace(e.draft.profile, maximum_output_tokens=500),
        ledger_id="original",
        call_cap=2,
        total_cost_cap_microusd=10000000,
        input_price_microusd_per_million_tokens=1000000,
        output_price_microusd_per_million_tokens=1000000,
    )
    budget.delegation_configuration = e.limits
    budget.context_admission = e.admission
    budget.migrate_and_configure()
    q = ProviderBudgetQuote(100, 500, 600)
    # Actual guard admission and atomic original-ledger reservation, no transport.
    budget.reserve("controlled-reserve", e.invocation, q)
    entered = Event()
    release = Event()
    facts = {
        "providerCalls": 0,
        "modelCalls": 0,
        "httpExercised": False,
        "caughtAuthorityErrors": [],
    }
    threads = ThreadPoolExecutor(max_workers=5)

    def hold():
        with budget.dispatch_context_guard(e.business, e.invocation, q):
            entered.set()
            assert release.wait(14), "bounded synthetic provider release"

    original_read = owner.authorization.has_current_grants

    def record_errors(*args, **kwargs):
        try:
            return original_read(*args, **kwargs)
        except AuthorityError as exc:
            facts["caughtAuthorityErrors"].append(
                {
                    "type": type(exc).__name__,
                    "code": str(exc),
                    "causeType": type(exc.__cause__).__name__
                    if exc.__cause__
                    else None,
                }
            )
            raise

    owner.authorization.has_current_grants = record_errors

    def read_owner():
        started = time.monotonic()
        result = e.draft.read(e.business, e.invocation.invocation_id)
        assert result.invocation.invocation_id == e.invocation.invocation_id
        return {
            "seconds": time.monotonic() - started,
            "state": result.invocation.state.value,
        }

    try:
        assert e.draft.authorization.can_read_stream(e.business, e.invocation) is True
        held = threads.submit(hold)
        assert entered.wait(5)
        facts["noOwnerConcurrencyStream"] = e.draft.authorization.can_read_stream(
            e.business, e.invocation
        )
        facts["singleActualServiceRead"] = threads.submit(read_owner).result(timeout=3)
        facts["singleOwnerStream"] = e.draft.authorization.can_read_stream(
            e.business, e.invocation
        )
        queued = [threads.submit(read_owner) for _ in range(4)]
        facts["fourActualServiceReads"] = [f.result(timeout=3) for f in queued]
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as observer:
            rows = observer.execute(
                "SELECT pid,state,wait_event_type,wait_event,pg_blocking_pids(pid) AS "
                "blockers,query FROM pg_stat_activity WHERE "
                "datname=current_database() AND pid<>pg_backend_pid() ORDER BY pid"
            ).fetchall()
            locks = observer.execute(
                "SELECT pid,locktype,mode,granted,classid,objid FROM pg_locks WHERE "
                "locktype='advisory' AND objid=3230028 ORDER BY granted DESC,pid"
            ).fetchall()
            assert not [
                x for x in rows if x["wait_event"] == "advisory" and x["blockers"]
            ]
            assert any(x["granted"] and x["mode"] == "ExclusiveLock" for x in locks)
            facts.update(activity=rows, locks=locks, poolDuring=repo.pool.get_stats())
            assert facts["poolDuring"]["pool_available"] >= 1
            facts["streamWhileFourReads"] = e.draft.authorization.can_read_stream(
                e.business, e.invocation
            )
            assert facts["streamWhileFourReads"]
        release.set()
        held.result(timeout=4)
        auth = e.draft.authorization
        facts["wrongSubjectDenied"] = not auth.can_read(e.reviewer, e.invocation)
        assert facts["wrongSubjectDenied"]
        clock = auth.clock
        auth.clock = lambda: clock() + timedelta(hours=9)
        facts["expiredDenied"] = not auth.can_read(e.business, e.invocation)
        assert facts["expiredDenied"]
        auth.clock = clock
        old_generation = owner.controller.protected_request
        owner.controller.protected_request = lambda: nullcontext(
            replace(grants.generation, generation=2)
        )
        facts["wrongGenerationDenied"] = not auth.can_read(e.business, e.invocation)
        assert facts["wrongGenerationDenied"]
        owner.controller.protected_request = old_generation
        # Storage failure is a real finite four-slot acquisition failure.
        from contextlib import ExitStack

        with ExitStack() as stack:
            for _ in range(4):
                stack.enter_context(repo.pool.connection())
            facts["storageUnavailableDenied"] = not auth.can_read(
                e.business, e.invocation
            )
            assert facts["storageUnavailableDenied"]
        assert auth.can_read(e.business, e.invocation)
        # Account disable is a normal owner operation.
        from agent_console.local_accounts import operate

        operate(
            repo,
            setup[1].local_accounts[0],
            action="DISABLE",
            command_id="disable-test",
            operator_id="operator:test",
            now=datetime.now(UTC),
        )
        facts["disabledAccountDenied"] = not auth.can_read(e.business, e.invocation)
        assert facts["disabledAccountDenied"]
        operate(
            repo,
            setup[1].local_accounts[0],
            action="ENABLE",
            command_id="enable-test",
            operator_id="operator:test",
            now=datetime.now(UTC),
        )
        from test_local_accounts_postgres import login

        secret = login(setup[2])
        _, e.business = setup[2].authenticate_session(secret.value)
        assert auth.can_read(e.business, e.invocation)
        with repo.connection_scope() as c:
            grantid = c.execute(
                "SELECT grant_id FROM authorization_admin.grants WHERE "
                "subject_principal_id=%s AND owner=%s AND action=%s AND "
                "exact_resource=%s",
                (
                    e.business.principal_id,
                    read_grant(e.invocation).owner,
                    read_grant(e.invocation).action,
                    read_grant(e.invocation).exact_resource,
                ),
            ).fetchone()["grant_id"]
        grants.revoke_grant(
            e.business,
            GrantRevocationCommand(
                grantid, "TEST", "revoke:" + str(time.time_ns()), surrender=True
            ),
        )
        facts["readRevocationDenied"] = not auth.can_read(e.business, e.invocation)
        assert facts["readRevocationDenied"]
    finally:
        release.set()
        threads.shutdown(wait=True, cancel_futures=True)
        budget.close()
        (
            Path(os.environ.get("SNAPSHOT_READ_EVIDENCE_DIRECTORY", str(tmp_path)))
            / "OBSERVED.repair.json"
        ).write_text(json.dumps(facts, indent=2, default=str) + "\n")
