"""Real disposable owners + supervised provider worker/TLS, controlled Task only."""

# ruff: noqa: F401, F811 -- Reuse actual isolated owners, not paid acceptance.
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest
from agent_console.draft_assistance import DraftScope
from agent_console.draft_provider_budget_postgres import PostgresProviderCallBudget
from agent_console.native_document_resource_bundle import resource_content
from agent_console.native_loop_provider import NativeDecisionJob
from agent_console.native_semantic_document_skill import (
    NativeSemanticDocumentSkillExecutor as Executor,
)
from agent_console.plan_suggestion_runtime import PlanningBudget, budget_quote
from agent_console.planning_measurement import settle
from agent_console.responses_deadline import supervise
from agent_runtime.native_loop import digest
from owned_business_consumer_support import configure_scope, prepare_source
from test_conversation_experience_admission import pytestmark as pgmark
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
from test_owned_business_consumer_chain import (
    test_same_owned_problem_confirms_prepares_and_worker_reads as exercise,
)


def semantic_source(e):
    def bundle(source, **kwargs):
        return resource_content(
            source,
            bound_employee=True,
            confirmed_user_scope=True,
            rule_bound=True,
            durable_wait=True,
            typed_questions=True,
            semantic_advice=True,
        )

    with (
        patch("owned_business_consumer_support.resource_content", bundle),
        patch(
            "owned_business_consumer_support.NativeRuleDocumentSkillExecutor", Executor
        ),
    ):
        return prepare_source(e)


def semantic_scope(e, result, policy):
    with patch(
        "owned_business_consumer_support.NativeRuleDocumentSkillExecutor", Executor
    ):
        return configure_scope(e, result, policy)


def water_source(e):
    import owned_business_consumer_support as support

    f = json.loads(
        Path(__file__).with_name("semantic_document_water_fixture.json").read_text()
    )
    with patch.object(support, "SOURCE", f["source"]):
        return semantic_source(e)


def water_scope(e, result, policy):
    from agent_console.ontology_domain import DocumentRulesContent
    from native_semantic_business_support import configure_semantic_scope
    from test_document_rule_owner import rules

    f = json.loads(
        Path(__file__).with_name("semantic_document_water_fixture.json").read_text()
    )

    def exact_rules(source, reference, skill):
        value = rules(source, reference, skill).model_dump(mode="json")
        value.update(name="Synthetic water notice rules", rules=f["rules"])
        return DocumentRulesContent.model_validate(value)

    configure_semantic_scope(
        e, result, policy, source=f["source"], rule_factory=exact_rules
    )


pytestmark = [
    pgmark,
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready,mode",
        [
            (
                dict(
                    mode="SOURCE_SUCCESSOR",
                    prepare_source=semantic_source,
                    configure_scope=semantic_scope,
                ),
                "success",
            ),
            (
                dict(
                    mode="SOURCE_SUCCESSOR",
                    prepare_source=water_source,
                    configure_scope=water_scope,
                ),
                "success",
            ),
            (
                dict(
                    mode="SOURCE_SUCCESSOR",
                    prepare_source=semantic_source,
                    configure_scope=semantic_scope,
                ),
                "disconnect",
            ),
        ],
        indirect=["owned_ready"],
    ),
]


def test_real_semantic_skill_worker_tls_budget_claim_and_readback(
    owned_created, tmp_path, request, mock_responses, monkeypatch, mode
):
    e = owned_created
    server, cert, _ = mock_responses
    config = replace(
        _configuration(server, cert, _credential_file(tmp_path)),
        maximum_input_tokens=65536,
        native_model_id="gpt-6.1-sol",
        planning_model_policy="gpt61-sol-standard-uncached-low.v1",
        output_price_microusd_per_million_tokens=10000000,
        maximum_output_tokens=8192,
        total_timeout_seconds=20,
        read_timeout_seconds=15,
    )
    profile = replace(
        _profile(),
        maximum_input_bytes=16384,
        maximum_output_tokens=8192,
        scope=DraftScope(e.context.scope.tenant_id, e.context.scope.security_domain),
    )
    from psycopg.types.json import Jsonb

    response_sizes = []
    received = []

    def respond(handler):
        raw_request = handler.rfile.read(int(handler.headers["content-length"]))
        received.append(len(raw_request))
        if mode == "disconnect":
            handler.connection.shutdown(2)
            handler.connection.close()
            return
        payload = json.loads(raw_request)
        assembled = json.loads(payload["input"])
        inventory = assembled["context"]["documentInventory"]
        obs = [o for o in assembled["observations"] if o["kind"] == "TOOL_RESULT"]
        docs = inventory["documents"]
        sub = next(d["id"] for d in docs if d["role"] == "SUBMISSION")
        pol = next(
            d["id"]
            for d in docs
            if d["role"] == "POLICY" and d["scope"] == inventory["confirmedScope"]
        )
        reads = {
            o["arguments"]["id"]: o["output"]
            for o in obs
            if o["tool"] == "read_document"
        }
        if sub not in reads or pol not in reads:
            decision = dict(
                action="TOOL",
                tool="read_document",
                arguments={"id": sub if sub not in reads else pol},
            )
        elif not any(o["tool"] == "review_document" for o in obs):
            decision = dict(
                action="TOOL",
                tool="review_document",
                arguments=dict(documentId=sub, policyId=pol),
            )
        elif not any(o["tool"] == "build_report" for o in obs):
            read = reads[sub]
            line = read["lines"][0]
            proposal = dict(
                schemaVersion="document-semantic-proposal.v1",
                state="ISSUES_SUGGESTED",
                citations=[
                    dict(
                        documentId=sub,
                        documentDigest=read["documentDigest"],
                        startLine=line["line"],
                        endLine=line["line"],
                        quote=line["text"],
                    )
                ],
                findings=[
                    dict(
                        kind="CONTEXTUAL_RECOMMENDATION",
                        statement=(
                            "Confirm that the intended recipients "
                            "can act on this material."
                        ),
                        citationIndices=[0],
                        coverageDocumentIds=[sub],
                    )
                ],
                criterionSuggestions=[
                    dict(
                        criterion=(
                            "Can the intended recipients identify the next action?"
                        ),
                        rationale="Goal-scoped advice, not a published requirement.",
                        citationIndices=[0],
                    )
                ],
                limitations=[
                    "Synthetic provider scripted this advice; "
                    "semantic correctness is not verified."
                ],
            )
            decision = dict(
                action="TOOL", tool="build_report", arguments=dict(proposal=proposal)
            )
        else:
            decision = dict(
                action="FINISH",
                answer=next(
                    o["output"]["completionAnswer"]
                    for o in reversed(obs)
                    if o["tool"] == "build_report"
                ),
            )
        body = _completed(dict(decision=decision))
        body["model"] = config.native_model_id
        body["service_tier"] = "default"
        body["usage"]["input_tokens_details"] = {"cached_tokens": 0}
        raw = json.dumps(body).encode()
        response_sizes.append(len(raw))
        handler.send_response(200)
        handler.send_header("content-type", "application/json")
        handler.send_header("content-length", str(len(raw)))
        handler.send_header(
            "x-request-id", "synthetic-semantic-" + str(len(response_sizes))
        )
        handler.end_headers()
        handler.wfile.write(raw)

    monkeypatch.setattr(_ResponsesHandler, "do_POST", respond)
    seen = []

    def inspect(work, native, receipt, ready):
        from agent_console.execution_domain import ScopeIdentity
        from agent_console.workbench_prepared_execution import candidate
        from native_semantic_document_support import compose

        with native.pool.connection() as c:
            p = candidate(
                c,
                ScopeIdentity(
                    e.context.scope.tenant_id, e.context.scope.security_domain
                ),
                receipt["preparationDigest"],
            )
        budget = PostgresProviderCallBudget(
            e.repo.pool.conninfo,
            migration_path=Path(__file__).parents[1]
            / "migrations/0024_draft_provider_budget.sql",
            profile=profile,
            ledger_id="isolated-semantic-v8",
            call_cap=20,
            total_cost_cap_microusd=1000000,
            input_price_microusd_per_million_tokens=2000000,
            output_price_microusd_per_million_tokens=10000000,
        )
        budget.migrate_and_configure()
        request.addfinalizer(budget.close)

        def decision(library, assembled, key, remaining):
            from agent_console.native_loop_journal import NativeLoopJournal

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
                ScopeIdentity(p.namespace, p.security_domain),
                assembled["identity"],
            )
            before = digest(assembled)
            assert journal.claim(key + ":receipt", before) is None
            try:
                result, deadline = supervise(
                    NativeDecisionJob(config, profile, key, assembled), config
                )
            except Exception as exc:
                seen.append(
                    {
                        "key": key,
                        "exceptionClass": type(exc).__name__,
                        "worker": getattr(exc, "diagnostic", {}),
                    }
                )
                raise
            seen.append(dict(key=key, worker=deadline))
            metered = dict(
                measurement=result.get("measurement", {}), reservation_id=reservation
            )
            journal.finish(
                key + ":receipt",
                before,
                dict(
                    measurement=metered["measurement"],
                    worker=deadline,
                    selectedWaitDigest=assembled["context"]["selectedWaitDigest"],
                    reservation_id=reservation,
                ),
            )
            assert (
                settle(PlanningBudget(budget), key, metered)["status"]
                == "ESTIMATE_SETTLED"
            )
            assert not result.get("failure"), result
            return result["decision"]

        from native_wait_set_support import make_set

        _, wait_set, _ = make_set(tmp_path / "semantic-waits")
        live = compose(
            e,
            work,
            native,
            p,
            executor_type=Executor,
            typed_questions=True,
            decision_factory=decision,
            wait_configuration=wait_set,
        )
        request.addfinalizer(live.skills.close)
        startup = live.startup(1)
        live.worker.startup_observation = NS(
            current=lambda: startup, observe_only_receipt=lambda _: None
        )
        for _ in range(4):
            result = live.worker.run_once()
            if mode == "disconnect" and result.state == "UNKNOWN":
                assert len(received) == 1 and not response_sizes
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
                assert held == 1 and settled == 0
                before = len(received)
                live.worker.run_once()
                assert len(received) == before
                assert seen and seen[0]["worker"]["reaped"]
                print("REAL_V8_UNKNOWN_NO_REPLAY", len(received), held, settled)
                return
            if result.state != "SUCCEEDED":
                # Fail-soft, metadata only, before owner fixture teardown.
                try:
                    import os
                    from uuid import uuid4

                    destination = Path(
                        os.environ.get(
                            "SEMANTIC_FAILURE_METADATA_DIRECTORY", str(tmp_path)
                        )
                    )
                    destination.mkdir(parents=True, exist_ok=True)
                    destination.chmod(0o700)
                    with native.pool.connection() as c:
                        facts = c.execute(
                            "SELECT kind,record FROM skill_invocation.facts"
                        ).fetchall()
                        journal = c.execute(
                            "SELECT record_key,result IS NULL AS unsettled "
                            "FROM skill_invocation.native_loop_records"
                        ).fetchall()
                    metadata = dict(
                        state=result.state,
                        iteration=_,
                        worker=seen,
                        tlsRequests=len(response_sizes),
                        facts=[
                            dict(
                                kind=f["kind"],
                                reasonCode=f["record"].get("reasonCode"),
                                reason=f["record"].get("reason"),
                            )
                            for f in facts
                        ],
                        journal=journal,
                        runnerExceptionCount=len(live.runner_errors),
                    )
                    target = destination / ("failure-" + uuid4().hex + ".json")
                    target.write_text(json.dumps(metadata, default=str))
                    target.chmod(0o600)
                    print("SEMANTIC_FAILURE_METADATA", target.name)
                except Exception as archive_error:
                    print(
                        "SEMANTIC_FAILURE_ARCHIVE_ERROR", type(archive_error).__name__
                    )
            assert result.state == "SUCCEEDED", (result, live.runner_errors)
        assert mode == "success"
        assert len(seen) == 5 and len(response_sizes) == 5
        assert max(received) <= 65536
        print("REAL_V8_REQUEST_BYTES", received)
        # One ANALYZE report is retained; RENDER reuses it.
        with native.pool.connection() as c:
            reports = c.execute(
                "SELECT record FROM skill_invocation.projections "
                "WHERE namespace=%s AND security_domain=%s",
                (p.namespace, p.security_domain),
            ).fetchall()
            assert len(reports) == 4
            artifacts = c.execute(
                "SELECT content FROM execution_authority.run_artifacts "
                "WHERE namespace=%s AND security_domain=%s",
                (p.namespace, p.security_domain),
            ).fetchall()
            assert len(artifacts) == 4
            outputs = [json.loads(a["content"]) for a in artifacts]
            completed = [o for o in outputs if "documentReview" in o]
            assert len(completed) == 2
            assert completed[0]["documentReview"] == completed[1]["documentReview"]
            final = completed[-1]["documentReview"]
            assert final["scope"] == p.business_semantics.scope
            assert (
                final["semanticReview"]["semanticAssessmentStatus"]
                == "ASSESSED_SELECTED_DOCUMENTS_ONLY"
            )
            assert final["semanticReview"]["businessAcceptance"] is False
            if p.business_semantics.scope != "production":
                assert p.business_semantics.scope == "园区临时停水通知核对"
                assert len(final["ruleResult"]["findings"]) == 5
            print(
                "REAL_V8_FINAL_SCOPE",
                p.business_semantics.scope,
                "RULE_COUNT",
                len(final["ruleResult"]["findings"]),
            )
            rows = c.execute(
                "SELECT result FROM skill_invocation.native_loop_records "
                "WHERE result IS NOT NULL"
            ).fetchall()
            assert len(rows) >= 5
        assert all(item["worker"]["reaped"] for item in seen)
        print("REAL_V8_WORKER_REQUESTS", len(seen), "RESPONSE_BYTES", response_sizes)

    e.consumer_execution_observer = inspect
    exercise(e, tmp_path, request)
