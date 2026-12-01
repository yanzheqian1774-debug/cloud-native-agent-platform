# ruff: noqa: F401,F811 -- Explicit original PostgreSQL and local TLS fixtures.
"""Controlled optional READ failure; not the original-run first-cause claim."""

import json
import os
from pathlib import Path
from threading import local

import psycopg
import pytest
import test_catalogue_multisource_integration as original
from agent_console import catalogue_multisource_reader as reader
from agent_console.authority_postgres import PostgresAuthorityRepository
from test_catalogue_multisource_integration import (
    env,
    mock_responses,
    setup,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("AUTHORITY_I1_TEST_DATABASE_URL"),
    reason="exclusive PostgreSQL required",
)


def test_optional_candidate_sql_timeout(
    env, setup, mock_responses, tmp_path, monkeypatch
):
    active = local()
    observed = []
    context_checks = []
    from agent_console.catalogue_multisource_owner import MultisourceFrameOwner

    recheck_context = MultisourceFrameOwner._recheck_context

    def recheck(self, call, proof, **kwargs):
        watched = bool(observed)
        try:
            result = recheck_context(self, call, proof, **kwargs)
        except Exception:
            if watched:
                context_checks.append(
                    {
                        "passed": False,
                        "state": str(call.connection.info.transaction_status),
                    }
                )
            raise
        if watched:
            context_checks.append(
                {"passed": True, "state": str(call.connection.info.transaction_status)}
            )
        return result

    monkeypatch.setattr(MultisourceFrameOwner, "_recheck_context", recheck)
    require_read = reader.require_read
    lock = PostgresAuthorityRepository._lock_dynamic_grants

    def require(*args):
        active.current = True
        try:
            return require_read(*args)
        finally:
            active.current = False

    def locked(connection, context, grants):
        if (
            getattr(active, "current", False)
            and not observed
            and len(grants) == 1
            and grants[0].owner == "KNOWLEDGE"
        ):
            try:
                connection.execute("SELECT pg_sleep(0.5)")
            except psycopg.Error as error:
                observed.append(
                    {
                        "sqlstate": error.sqlstate,
                        "transactionStatus": str(connection.info.transaction_status),
                        "db": connection.info.dbname,
                        "port": connection.info.port,
                    }
                )
                raise
        return lock(connection, context, grants)

    monkeypatch.setattr(reader, "require_read", require)
    monkeypatch.setattr(
        PostgresAuthorityRepository, "_lock_dynamic_grants", staticmethod(locked)
    )
    baseline = os.environ.get("SQL_TIMEOUT_EXPECT_BASELINE") == "1"
    if baseline:
        with pytest.raises(psycopg.errors.InFailedSqlTransaction):
            original.test_normal_v6_post_worker_retention_and_read_only_replay(
                env, setup, mock_responses, tmp_path, monkeypatch, "qa"
            )
        assert not original._ResponsesHandler.requests
    else:
        from agent_console.catalogue_multisource_input import MultisourceMetadataPort

        class PreparedPartialFrame(Exception):
            pass

        prepare = MultisourceMetadataPort.prepare

        def prepared(self, *args, **kwargs):
            bound = prepare(self, *args, **kwargs)
            assert bound.frame["complete"] is False
            assert len(bound.frame["candidates"]) == 15
            assert "SOURCE_UNAVAILABLE" in bound.frame["truncationReasons"]
            assert any(c["passed"] for c in context_checks)
            with env.repo.connection_scope() as connection:
                assert (
                    connection.execute(
                        "SELECT count(*) AS n FROM draft_provider_budget.reservations"
                    ).fetchone()["n"]
                    == 0
                )
                assert (
                    connection.execute(
                        "SELECT count(*) AS n FROM draft_provider_budget.settlements"
                    ).fetchone()["n"]
                    == 0
                )
            raise PreparedPartialFrame

        monkeypatch.setattr(MultisourceMetadataPort, "prepare", prepared)
        # Stop after the actual normal owner prepares a partial frame, before
        # the reused healthy fixture's 16-candidate assertion or model POST.
        with pytest.raises(PreparedPartialFrame):
            original.test_normal_v6_post_worker_retention_and_read_only_replay(
                env, setup, mock_responses, tmp_path, monkeypatch, "qa"
            )
        assert not original._ResponsesHandler.requests
    assert len(observed) == 1 and observed[0]["sqlstate"] == "57014"
    if not baseline:
        assert any(c["passed"] for c in context_checks)
    Path(
        os.environ.get(
            "SQL_TIMEOUT_CASE_REPORT", str(tmp_path / "controlled-sql-timeout.json")
        )
    ).write_text(
        json.dumps(
            {
                "controlledSQLFailure": observed,
                "baselinePoisonConfirmed": baseline,
                "mandatoryFreshContextChecks": context_checks,
                "providerCalls": 0,
                "boundary": "actual normal owner frame preparation; no model dispatch",
                "externalProviderCalls": 0,
            }
        )
        + "\n"
    )
