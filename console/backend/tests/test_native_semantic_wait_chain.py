"""Actual v8 typed WAIT/answer/resume, supervised synthetic TLS and real ledger."""

# ruff: noqa: F401,F811 -- Explicit original isolated owner fixture imports.
import json
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest
from agent_console.draft_assistance import DraftScope
from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
from agent_console.execution_domain import ScopeIdentity
from agent_console.native_loop_journal import NativeLoopJournal
from agent_console.native_loop_provider import NativeDecisionJob
from agent_console.native_semantic_document_skill import (
    NativeSemanticDocumentSkillExecutor as V8,
)
from agent_console.plan_suggestion_runtime import PlanningBudget, budget_quote
from agent_console.planning_measurement import settle
from agent_console.responses_deadline import supervise
from agent_runtime.native_loop import digest
from native_wait_set_support import make_set
from test_conversation_experience_admission import pytestmark as pgmark
from test_native_semantic_document import proposal
from test_native_semantic_document_chain import semantic_scope, semantic_source
from test_native_typed_answer_chain import actual_root_budget
from test_openai_responses_draft_adapter import (
    _completed,
    _configuration,
    _credential_file,
    _profile,
    _ResponsesHandler,
    mock_responses,
)
from test_owned_business_consumer_chain import (
    adopted,
    cleanup_consumer_resources,
    env,
    ordinary,
    owned_created,
    owned_ready,
    routed,
    setup,
)

pytestmark = [
    pgmark,
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready",
        [
            dict(
                mode="SOURCE_SUCCESSOR",
                prepare_source=semantic_source,
                configure_scope=semantic_scope,
            )
        ],
        indirect=True,
    ),
]


def test_v8_wait_answer_owner_resumes_original_task_with_real_tls(
    owned_created, tmp_path, request, monkeypatch, mock_responses
):
    import native_semantic_document_support as semantic_support
    import native_wait_answer_support as answers
    import native_wait_document_support as old_support
    import test_native_typed_answer_chain as old_case

    e = owned_created
    server, cert, _ = mock_responses
    config = replace(
        _configuration(server, cert, _credential_file(tmp_path)),
        native_model_id="gpt-6.1-sol",
        maximum_input_tokens=65536,
        maximum_output_tokens=8192,
        output_price_microusd_per_million_tokens=10000000,
        planning_model_policy="gpt61-sol-standard-uncached-low.v1",
        total_timeout_seconds=20,
        read_timeout_seconds=15,
    )
    profile = replace(
        _profile(),
        maximum_input_bytes=16384,
        maximum_output_tokens=8192,
        scope=DraftScope(e.context.scope.tenant_id, e.context.scope.security_domain),
    )
    budget = PostgresProviderCallBudget(
        e.repo.pool.conninfo,
        migration_path=Path(__file__).parents[1]
        / "migrations/0024_draft_provider_budget.sql",
        profile=profile,
        ledger_id="isolated-semantic-wait",
        call_cap=20,
        total_cost_cap_microusd=1000000,
        input_price_microusd_per_million_tokens=2000000,
        output_price_microusd_per_million_tokens=10000000,
    )
    budget.migrate_and_configure()
    request.addfinalizer(budget.close)
    state = {}
    workers = []
    provider_failures = []

    def compose(*args, **kwargs):
        original = kwargs["decision_factory"]
        native = args[2]

        def decide(library, assembled, key, remaining):
            ordinal = 8 - assembled["remainingDecisions"]
            if ordinal <= 3:
                decision = original(library, ordinal)
            elif ordinal == 4:
                sub = next(
                    d["id"]
                    for d in library.documents.values()
                    if d["role"] == "SUBMISSION"
                )
                decision = dict(
                    action="TOOL",
                    tool="build_report",
                    arguments=dict(proposal=proposal(NS(lib=library, selected=sub), 1)),
                )
            else:
                assert ordinal == 5
                decision = dict(
                    action="FINISH",
                    answer=next(
                        o["output"]["completionAnswer"]
                        for o in reversed(assembled["observations"])
                        if o.get("tool") == "build_report"
                    ),
                )
            body = _completed(dict(decision=decision))
            body["model"] = config.native_model_id
            body["service_tier"] = "default"
            body["usage"]["input_tokens_details"] = {"cached_tokens": 0}
            _ResponsesHandler.response = body
            identity = NS(
                scope=profile.scope,
                profile_revision_id=profile.profile_revision_id,
                invocation_id=key,
            )
            reservation = budget.reserve(
                key + ":budget", identity, budget_quote(config)
            )
            journal = NativeLoopJournal(
                native.pool,
                ScopeIdentity(args[3].namespace, args[3].security_domain),
                assembled["identity"],
            )
            commitment = digest(assembled)
            assert journal.claim(key + ":receipt", commitment) is None
            try:
                result, worker = supervise(
                    NativeDecisionJob(config, profile, key, assembled), config
                )
            except Exception as exc:
                provider_failures.append(
                    dict(
                        exceptionClass=type(exc).__name__,
                        worker=getattr(exc, "diagnostic", {}),
                    )
                )
                raise
            receipt = dict(
                contextKind="NATIVE_TASK_DECISION",
                measurement=result.get("measurement", {}),
                reservation_id=reservation,
                selectedWaitDigest=assembled["context"]["selectedWaitDigest"],
                worker=worker,
            )
            journal.finish(key + ":receipt", commitment, receipt)
            assert (
                settle(PlanningBudget(budget), key, receipt)["status"]
                == "ESTIMATE_SETTLED"
            )
            assert not result.get("failure"), result
            workers.append(worker)
            return result["decision"]

        kwargs.update(executor_type=V8, decision_factory=decide, confirmed_scope=False)
        live = semantic_support.compose(*args, **kwargs)
        request.addfinalizer(live.skills.close)
        path, selected, doc = make_set(
            tmp_path / "actual-eight-waits", digest(live.runtime.config)
        )
        live.runtime.durable_wait = selected
        state.update(path=path, pin=doc["successor"]["sha256"])
        return live

    old_browser = answers.browser

    @contextmanager
    def browser(*args, **kwargs):
        kwargs["executor_type"] = V8
        with (
            old_browser(*args, **kwargs) as value,
            patch.dict(
                os.environ, {"NATIVE_DURABLE_WAIT_CONFIGURATION": str(state["path"])}
            ),
        ):
            yield value

    monkeypatch.setattr(old_support, "compose", compose)
    monkeypatch.setattr(answers, "browser", browser)
    monkeypatch.setattr(old_case, "Executor", V8)
    try:
        old_case.test_saved_typed_c1_answer_reaches_same_native_question_once(
            e, tmp_path, request, "CONFIRM"
        )
    except Exception:
        # Fail-soft metadata before the disposable owner teardown. No text/key.
        try:
            from uuid import uuid4

            directory = Path(
                os.environ.get("SEMANTIC_FAILURE_METADATA_DIRECTORY", str(tmp_path))
            )
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)
            with budget._connection() as c:
                held = c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.reservations "
                    "WHERE ledger_id=%s",
                    (budget.ledger_id,),
                ).fetchone()["n"]
                settled = c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.settlements "
                    "WHERE ledger_id=%s",
                    (budget.ledger_id,),
                ).fetchone()["n"]
            target = directory / ("v8-wait-" + uuid4().hex + ".json")
            target.write_text(
                json.dumps(
                    dict(
                        workers=workers,
                        providerFailures=provider_failures,
                        tlsRequests=len(_ResponsesHandler.requests),
                        reservations=held,
                        settlements=settled,
                    )
                )
            )
            target.chmod(0o600)
            print("V8_WAIT_FAILURE_METADATA", target.name)
        except Exception as diagnostic_error:
            print("V8_WAIT_DIAGNOSTIC_ERROR", type(diagnostic_error).__name__)
        raise
    assert len(workers) == len(_ResponsesHandler.requests) == 6
    assert all(w["reaped"] for w in workers)
    print("V8_WAIT_ORIGINAL_TASK_REAL_TLS_REQUESTS", len(workers))
