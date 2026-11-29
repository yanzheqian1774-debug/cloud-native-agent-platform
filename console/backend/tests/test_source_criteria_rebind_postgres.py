"""Default sourceReference=A through normal version/GrantAdmin owners, isolated PG."""

# ruff: noqa: F401,F811 -- Original isolated fixture registration; no Main dependencies.
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
import test_owned_document_source_successor_postgres as original
from agent_console.authority_configuration import RequestabilityRule
from agent_console.authority_contracts import AuthorityError
from agent_console.owned_business_source_successor import applied_response
from agent_console.plan_suggestion_application import PlanningApplication
from agent_console.plan_suggestion_domain import ConfirmedPlanRevision
from agent_console.planning_source_change import (
    SourceChangeRequest,
    prepare,
    preview,
    read,
)
from agent_console.resource_automation_policy import SourceRebindAutomationPolicy
from agent_console.workbench_bff import PREFIX
from test_owned_document_source_successor_postgres import (
    adopted,
    cleanup_consumer_resources,
    env,
    ordinary,
    owned_created,
    owned_ready,
    pytestmark,
    routed,
    setup,
)


@pytest.fixture
def default_rubric(monkeypatch):
    real_activate = original.activate_created
    monkeypatch.setattr(
        original, "activate_created", lambda e, **kwargs: real_activate(e)
    )


@pytest.fixture
def planned(default_rubric, owned_created, tmp_path, request):
    generator = original.planned.__wrapped__(owned_created, tmp_path, request)
    try:
        yield next(generator)
    finally:
        generator.close()


@pytest.fixture
def default_chat(planned):
    e = planned
    current = e.automation.policy
    p = e.business_owner.policy
    e.automation.policy = SourceRebindAutomationPolicy.model_validate(
        {
            **current.model_dump(mode="json"),
            "schemaVersion": "resource-preparation-policy.v2-source-rebind",
            "sourceRebind": dict(
                namespace=p.tenantId,
                securityDomain=p.securityDomain,
                subjects=[p.subjectId],
                ownedPolicyDigests=[p.digest],
                authorizationBasisDigests=list(
                    {s.authorizationBasisDigest for s in p.scopes}
                ),
                expiresAt=p.expiresAt,
            ),
        }
    )
    grants = e.automation.grants
    generation = replace(
        grants.generation,
        requestability=(
            *grants.generation.requestability,
            *(
                RequestabilityRule(owner, action, prefix, "WORKBENCH_SUCCESS_CRITERIA")
                for owner, prefix in (
                    ("SUCCESS_CRITERION", "success-criterion:"),
                    ("SUCCESS_CRITERIA_SET", "success-criteria-set:"),
                )
                for action in ("READ", "REVISE")
            ),
        ),
    )
    grants._generation_provider = lambda: generation
    grants.authorization._generation_provider = lambda: generation
    prior = e.app_for

    def app(c):
        value = prior(c)
        value.source_change_automation = e.automation
        return value

    e.app_for = app
    head = e.client.get(PREFIX + f"/conversations/{e.conv}/head")
    assert head.status_code == 200, head.text
    message = e.post(
        f"/conversations/{e.conv}/messages",
        dict(
            expectedVersion=head.json()["result"]["conversation"]["version"],
            idempotencyKey="explicit-rebind-message",
            content=e.source_spec.reason,
        ),
    )
    assert message.status_code == 200, message.text
    e.rebind_spec = SourceChangeRequest.model_validate(
        {
            **e.source_spec.model_dump(mode="json"),
            "criteria_rebind": "SAME_MEANING_SOURCE_V1",
            "change_origin": dict(
                conversation_id=e.conv,
                goal_id=None,
                message_id=message.json()["result"]["identity"],
            ),
        }
    )
    return e


def test_default_criterion_rebind_is_explicit_atomic_policy_owned_and_recoverable(
    default_chat,
):
    e = default_chat
    with e.repo.connection_scope() as c:
        app = e.app_for(c)
        old = c.execute(
            "SELECT revision_id,to_jsonb(r) AS record FROM "
            "business_problem_authority.criterion_revisions r ORDER BY revision_id"
        ).fetchall()
        invocations = c.execute(
            "SELECT record FROM draft_assistance.invocation_versions "
            "ORDER BY invocation_id,aggregate_version"
        ).fetchall()
        _, observed = preview(app, e.principal, c, e.plan.plan_id, e.rebind_spec)
        assert observed["criteriaRebind"]["criterionCommands"]
        assert not observed["effectiveCriteriaChanged"]
        assert (
            c.execute(
                "SELECT revision_id,to_jsonb(r) AS record FROM "
                "business_problem_authority.criterion_revisions r ORDER BY revision_id"
            ).fetchall()
            == old
        )
        with pytest.raises(AuthorityError, match="EXPLICIT_CONFIRMATION_REQUIRED"):
            prepare(app, e.principal, e.plan.plan_id, e.rebind_spec)
        requested = e.rebind_spec.model_copy(
            update={"confirmed_difference_digest": observed["confirmationDigest"]}
        )
        actual = prepare(app, e.principal, e.plan.plan_id, requested)
        assert actual["appliedConfirmation"] and not actual["executionStarted"]
        assert prepare(app, e.principal, e.plan.plan_id, requested) == actual
        recovered = applied_response(
            app,
            e.principal,
            c,
            read(
                app,
                e.principal,
                c,
                e.plan.plan_id,
                requested.idempotency_key,
                by_key=True,
            ),
        )
        assert recovered == actual
        plan = ConfirmedPlanRevision.model_validate(
            actual["appliedConfirmation"]["plan"]
        )
        assert (
            plan.plan_id == e.plan.plan_id
            and plan.semantics.target.problem == e.plan.semantics.target.problem
        )
        app.validate_target(e.principal, plan.semantics.target, c)
        app.validate_target(e.principal, e.plan.semantics.target, c, current=False)
        new = app.problems.get_criterion_revision(
            app.scope(e.principal),
            plan.semantics.target.criterion_revision_ids[0],
            authorized=True,
            connection=c,
        )
        original_criterion = app.problems.get_criterion_revision(
            app.scope(e.principal),
            e.plan.semantics.target.criterion_revision_ids[0],
            authorized=True,
            connection=c,
        )
        assert new.success_criterion_id == original_criterion.success_criterion_id
        assert new.predecessor_revision_id == original_criterion.revision_id
        assert new.applicability["sourceReference"] == requested.new_source.model_dump(
            mode="json"
        )
        assert new.measurement == original_criterion.measurement
        assert (
            c.execute(
                "SELECT revision_id,to_jsonb(r) AS record FROM "
                "business_problem_authority.criterion_revisions r "
                "WHERE revision_id=ANY(%s) ORDER BY revision_id",
                ([r["revision_id"] for r in old],),
            ).fetchall()
            == old
        )
        assert (
            c.execute(
                "SELECT record FROM draft_assistance.invocation_versions "
                "ORDER BY invocation_id,aggregate_version"
            ).fetchall()
            == invocations
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM execution_authority.workflow_runs"
            ).fetchone()["n"]
            == 0
        )
        decisions = c.execute(
            "SELECT issuer_principal_id,basis_type FROM "
            "authorization_admin.grant_decisions "
            "WHERE reason_category='SAME_MEANING_SOURCE_REBIND'"
        ).fetchall()
        assert decisions and all(
            d["basis_type"] == "POLICY"
            and d["issuer_principal_id"] == e.automation.policy.issuer
            for d in decisions
        )


def test_default_rebind_denials_and_owner_fault_leave_no_new_versions(
    default_chat,
    monkeypatch,
):
    from agent_console.business_problem_application import BusinessProblemApplication
    from agent_console.resource_automation_policy import AutomationPolicy

    e = default_chat
    with e.repo.connection_scope() as c:
        app = e.app_for(c)
        table_names = (
            "business_problem_authority.criterion_revisions",
            "business_problem_authority.criteria_sets",
            "workflow_planning.plans",
            "workflow_planning.source_changes",
            "authorization_admin.grant_decisions",
        )

        def rows():
            return {
                table: c.execute(
                    "SELECT to_jsonb(r) AS r FROM "
                    + table
                    + " r ORDER BY to_jsonb(r)::text"
                ).fetchall()
                for table in table_names
            }

        before = rows()
        _, checked = preview(app, e.principal, c, e.plan.plan_id, e.rebind_spec)
        request = e.rebind_spec.model_copy(
            update={
                "confirmed_difference_digest": checked["confirmationDigest"],
            }
        )
        with pytest.raises(AuthorityError, match="DIFFERENCE_CHANGED"), c.transaction():
            prepare(
                app,
                e.principal,
                e.plan.plan_id,
                request.model_copy(update={"confirmed_difference_digest": "0" * 64}),
            )
        with (
            pytest.raises(AuthorityError, match="CHAT_OR_GOAL_CHANGED"),
            c.transaction(),
        ):
            preview(
                app,
                e.principal,
                c,
                e.plan.plan_id,
                request.model_copy(
                    update={
                        "change_origin": request.change_origin.model_copy(
                            update={"conversation_id": "another-chat"}
                        ),
                    }
                ),
            )
        policy = e.automation.policy
        e.automation.policy = AutomationPolicy.model_validate(
            {
                k: v
                for k, v in {
                    **policy.model_dump(mode="json"),
                    "schemaVersion": "resource-preparation-policy.v1",
                }.items()
                if k != "sourceRebind"
            }
        )
        with (
            pytest.raises(AuthorityError, match="AUTO_POLICY_NOT_CONFIGURED"),
            c.transaction(),
        ):
            preview(app, e.principal, c, e.plan.plan_id, request)
        e.automation.policy = policy
        original_set = BusinessProblemApplication.criteria_set

        def fault(self, *args, **kwargs):
            original_set(self, *args, **kwargs)
            raise RuntimeError("after-real-criteria-set")

        monkeypatch.setattr(BusinessProblemApplication, "criteria_set", fault)
        with (
            pytest.raises(RuntimeError, match="after-real-criteria-set"),
            c.transaction(),
        ):
            prepare(app, e.principal, e.plan.plan_id, request)
        assert rows() == before
        assert (
            c.execute(
                "SELECT count(*) n FROM execution_authority.workflow_runs"
            ).fetchone()["n"]
            == 0
        )


def test_default_rebound_plan_only_starts_after_separate_normal_intent(default_chat):
    from pathlib import Path

    from agent_console.execution_postgres import PostgresExecutionAuthorityRepository
    from agent_console.prepared_native_coordinator import PreparedNativeCoordinator
    from agent_console.prepared_result_review import migrate
    from agent_console.readonly_continuation import ReadonlyContinuation
    from agent_console.readonly_continuation_policy import ReadonlyContinuationPolicy

    e = default_chat
    with e.repo.connection_scope() as c:
        app = e.app_for(c)
        _, checked = preview(app, e.principal, c, e.plan.plan_id, e.rebind_spec)
        request = e.rebind_spec.model_copy(
            update={"confirmed_difference_digest": checked["confirmationDigest"]}
        )
        saved = prepare(app, e.principal, e.plan.plan_id, request)
        plan = ConfirmedPlanRevision.model_validate(
            saved["appliedConfirmation"]["plan"]
        )
        before = c.execute(
            "SELECT count(*) n FROM draft_provider_budget.reservations"
        ).fetchone()
        assert (
            c.execute(
                "SELECT count(*) n FROM execution_authority.workflow_runs"
            ).fetchone()["n"]
            == 0
        )
    native = PostgresExecutionAuthorityRepository(
        e.repo.pool.conninfo,
        migration_path=Path(__file__).parents[1]
        / "migrations/0008_execution_runtime_authority.sql",
    )
    try:
        native.migrate_native_dispatch(
            Path(__file__).parents[1] / "migrations/0022_native_execution_dispatch.sql"
        )
        with e.repo.connection_scope() as c:
            migrate(c)
        handler = ReadonlyContinuation(
            e.automation,
            ReadonlyContinuationPolicy(
                policyId="explicit-source-rebind-readonly",
                policyVersion="1",
                enabled=True,
                works=(),
            ),
            PreparedNativeCoordinator(native),
        )
        e.automation.continuation = handler
        ready = e.invoke(
            e.automation,
            "PREPARE_RESOURCE_AUTOMATION",
            {
                "version": plan.version,
                "idempotencyKey": "explicit-new-source-resources",
            },
        )
        assert ready["state"] == "READY", ready
        assert ready["ownedBusiness"]["sourceAdoption"] == saved["sourceAdoption"]
        actual = e.invoke(handler, "CONTINUE_READONLY_WORK", {"version": plan.version})
        assert (
            actual["receipt"]["ownedBusiness"]["sourceAdoption"]
            == saved["sourceAdoption"]
        )
        assert (
            e.invoke(handler, "CONTINUE_READONLY_WORK", {"version": plan.version})[
                "receipt"
            ]
            == actual["receipt"]
        )
        with e.repo.connection_scope() as c:
            assert (
                c.execute(
                    "SELECT count(*) n FROM execution_authority.workflow_runs"
                ).fetchone()["n"]
                == 1
            )
            assert (
                c.execute(
                    "SELECT count(*) n FROM draft_provider_budget.reservations"
                ).fetchone()
                == before
            )
            commands = c.execute(
                "SELECT state,claim_generation,effect_started_at FROM "
                "execution_authority.native_dispatch_commands"
            ).fetchall()
            assert len(commands) == 1
            assert commands[0] == {
                "state": "QUEUED",
                "claim_generation": 0,
                "effect_started_at": None,
            }
            from agent_console.ontology_execution import parse_preparation
            from agent_console.owned_resource_assembly import prepared_binding

            command = native._dispatch_command(
                c.execute(
                    "SELECT payload FROM execution_authority.native_dispatch_commands"
                ).fetchone()["payload"]
            )
            preparation = parse_preparation(
                c.execute(
                    "SELECT record FROM execution_authority.run_preparations"
                ).fetchone()["record"]
            )
            binding = prepared_binding(
                e.business_owner, c, e.context, command, preparation
            )
            assert binding.source_adoption == saved["sourceAdoption"]
            assert binding.scope.source == request.new_source
    finally:
        native.pool.close()
