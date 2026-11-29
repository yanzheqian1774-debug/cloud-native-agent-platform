"""Disposable same-owner material change; no real provider or execution effects."""

# ruff: noqa: F401,F811 -- Explicit registration of existing isolated owner fixtures.

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest
from agent_console.authority_contracts import ExactGrant
from agent_console.digital_employee_definition import EmployeeRevision
from agent_console.grant_administration_application import (
    GrantDecisionCommand,
    GrantRequestCommand,
)
from agent_console.ontology_service import (
    OntologyService,
)
from agent_console.ontology_service import (
    resource as ontology_resource,
)
from agent_console.plan_suggestion_application import PlanningApplication
from agent_console.plan_suggestion_domain import (
    ConfirmedPlanRevision,
    ExactReference,
    ProposalRevision,
)
from agent_console.plan_suggestion_postgres import PostgresPlanningRepository
from agent_console.planning_source_change import (
    SourceChangeRequest,
    prepare,
    preview,
    read,
)
from agent_console.policy_plan_confirmation import PolicyPlanConfirmation
from agent_console.resource_use_domain import canonical_digest
from agent_console.workbench_owner_authorization import (
    AuthorizedOwnerAuthority,
    AuthorizedOwnerCall,
)
from owned_business_consumer_support import (
    configure_scope as configure_original,
)
from owned_business_consumer_support import (
    prepare_current_resource_reads,
    resource_automation,
)
from owned_business_consumer_support import (
    prepare_source as source_original,
)
from owned_business_planning_support import (
    activate_created,
    document_semantics,
    governed_planning_service,
    planning_application,
)
from test_context_call_admission import env
from test_conversation_experience_admission import pytestmark as pgmark
from test_conversation_relation_bff import routed
from test_native_document_tools import SOURCE
from test_owned_business_admission import owned_created, owned_ready
from test_owned_business_consumer_chain import cleanup_consumer_resources
from test_owned_conversation_bff import ordinary
from test_recovery_bound_understanding import setup
from test_understanding_adoption_bff import adopted


def old_source(e):
    source = deepcopy(SOURCE)
    source["confirmedScope"] = "production"
    with patch("owned_business_consumer_support.SOURCE", source):
        source_original(e)
    e.old_document = source


def two_scopes(e, result, policy):
    with patch("owned_business_consumer_support.SOURCE", e.old_document):
        configure_original(e, result, policy)
    new = NS(**vars(e))
    source = deepcopy(e.old_document)
    next(d for d in source["documents"] if d["role"] == "SUBMISSION")["text"] += (
        "\nUpdated synthetic handover material, independently selected."
    )

    class NewOntology(OntologyService):
        def handle(self, action, identity, payload):
            return super().handle(
                action,
                identity + "-material",
                {**payload, "request_key": payload["request_key"] + "-material"},
            )

    from agent_console.digital_employee_definition_postgres import (
        PostgresEmployeeDefinitionRepository,
    )
    from agent_console.workbench_prepared_resources import PreparedResourceOwner

    class NewPublication(PreparedResourceOwner):
        def __call__(self, call):
            return super().__call__(
                NS(
                    **{
                        **vars(call),
                        "payload": {
                            **call.payload,
                            "idempotencyKey": call.payload["idempotencyKey"]
                            + "-material",
                        },
                    }
                )
            )

    class NewEmployees(PostgresEmployeeDefinitionRepository):
        def create_for_workbench(self, *args, **kwargs):
            kwargs["command_id"] += "-material"
            return super().create_for_workbench(*args, **kwargs)

        def decide_for_workbench(self, *args, **kwargs):
            kwargs["command_id"] += "-material"
            return super().decide_for_workbench(*args, **kwargs)

    def new_employee(*args, **kwargs):
        employee = EmployeeRevision(*args, **kwargs)
        return replace(
            employee,
            definition_id=employee.definition_id + "-material",
            revision_id=employee.revision_id + "-material",
        )

    def ref(**kwargs):
        if kwargs.get("resource_id") == "joint-rules":
            kwargs["resource_id"] += "-material"
        return ExactReference(**kwargs)

    with (
        patch("owned_business_consumer_support.SOURCE", source),
        patch("owned_business_consumer_support.PreparedResourceOwner", NewPublication),
    ):
        source_original(new)
        new_metadata = dict(
            source=new.consumer_refs["knowledge"].model_dump(mode="json"),
            sourceSchema="document-review-source.v1",
            sourceContentDigest=canonical_digest(source),
        )
        second = {"scopes": [deepcopy(policy["scopes"][0])]}
        second["scopes"][0].update(
            scopeId="material-only-successor",
            **{
                "source": new_metadata["source"],
                "sourceContentDigest": new_metadata["sourceContentDigest"],
            },
        )
        with (
            patch("owned_business_consumer_support.EmployeeRevision", new_employee),
            patch("owned_business_consumer_support.OntologyService", NewOntology),
            patch("owned_business_consumer_support.ExactReference", ref),
            patch(
                "owned_business_consumer_support.PostgresEmployeeDefinitionRepository",
                NewEmployees,
            ),
        ):
            configure_original(new, {"inputSource": new_metadata}, second)
    policy["scopes"].append(second["scopes"][0])
    e.new_resources, e.new_document = new, source


pytestmark = [
    pgmark,
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready",
        [dict(mode=None, prepare_source=old_source, configure_scope=two_scopes)],
        indirect=True,
    ),
]


@pytest.fixture
def planned(owned_created, tmp_path, request):
    e = owned_created
    request.addfinalizer(e.new_resources.consumer_cleanup)
    revision = e.created["revision"]
    e.draft.link_problem(
        e.context,
        e.business_result["invocationId"],
        problem_id=revision["business_problem_id"],
        problem_revision_id=revision["revision_id"],
        problem_digest=revision["digest"],
    )
    # A genuinely source-independent rubric, issued through the existing owner.
    # Source-bound criteria remain a separately tested blocked/mapping path.
    activate_created(
        e,
        criterion_payloads=[
            dict(
                problemId=revision["business_problem_id"],
                criterionType="HUMAN_EVALUATED",
                measurement={
                    "rubric": "Report findings and uncertainty "
                    "under the unchanged standard."
                },
                requiredEvidenceKinds=[],
                evaluatorType="HUMAN",
                evaluatorVersion="v1",
                applicability={"sourceSchema": "document-review-source.v1"},
                idempotencyKey="source-independent-rubric",
            )
        ],
    )
    _, _, current = planning_application(e)
    automation, adapter = resource_automation(e, e.consumer_planning_app, tmp_path)
    prepare_current_resource_reads(e, automation)
    prepare_current_resource_reads(e.new_resources, automation)
    generation = automation.grants.generation.generation

    def invoke(handler, operation, payload):
        with e.repo.connection_scope() as c:
            return handler(
                AuthorizedOwnerCall(
                    operation,
                    e.context,
                    c,
                    payload,
                    {"proposal_id": e.proposal.proposal_id},
                    {},
                    (),
                    AuthorizedOwnerAuthority(adapter, e.context, c, generation, ()),
                    generation,
                    1,
                )
            )

    semantics = document_semantics(e, current["target"])
    with governed_planning_service(e, semantics) as (
        service,
        principal,
        spec,
        provider,
    ):
        result = service.begin(principal, spec)
        assert result["result"]["technical_status"] == "SUCCEEDED", result
        e.proposal = ProposalRevision.model_validate(result["result"]["proposal"])
        assert provider.calls == 1
    confirmed = invoke(
        PolicyPlanConfirmation(automation),
        "CONFIRM_POLICY_PLAN",
        dict(
            problem=e.proposal.semantics.target.problem.model_dump(mode="json"),
            revision=e.proposal.revision,
            digest=e.proposal.digest,
            expectedPlanVersion=0,
            idempotencyKey="initial-confirm",
        ),
    )
    e.plan = ConfirmedPlanRevision.model_validate(confirmed["confirmation"]["plan"])
    # Current exact ontology READ/USE are independently issued by the existing
    # GrantAdmin owner, not inherited from the new source-admission fact.
    issuer = automation.authenticate(e.context)
    ontology = e.new_resources.consumer_ontology
    grants = tuple(
        ExactGrant(
            "BUSINESS_ONTOLOGY",
            action,
            ontology_resource(ontology.resource_id, ontology.revision_id),
        )
        for action in ("READ", "USE")
    )
    grant_request = automation.grants.submit_request(
        e.context,
        GrantRequestCommand("READONLY_WORK_EXECUTION", grants, "new-material-ontology"),
    )
    automation.grants.decide_request(
        issuer,
        GrantDecisionCommand(
            grant_request.request_id,
            True,
            "ASSIGNED_BUSINESS_DUTY",
            "POLICY",
            "isolated-existing-scope-fixture",
            None,
            grant_request.created_at + timedelta(minutes=2),
            "new-material-ontology-decision",
        ),
    )

    def app(c):
        return PlanningApplication(
            PostgresPlanningRepository(e.repo.pool, c),
            e.business_repository,
            AuthorizedOwnerAuthority(adapter, e.context, c, generation, ()),
            source_change_owner=e.business_owner,
            source_change_context=e.context,
        )

    e.app_for = app
    e.automation, e.adapter, e.invoke, e.generation = (
        automation,
        adapter,
        invoke,
        generation,
    )
    e.source_spec = SourceChangeRequest(
        plan_version=e.plan.version,
        plan_digest=e.plan.digest,
        expected_proposal_revision=e.proposal.revision,
        old_source=e.consumer_refs["knowledge"],
        new_source=e.new_resources.consumer_refs["knowledge"],
        reason="Use updated submitted material; keep this Problem and standard.",
        idempotency_key="explicit-material-change",
    )
    e.principal = principal
    yield e


def test_same_problem_explicit_material_owner_confirmation_and_exact_read(planned):
    from agent_console.owned_business_admission_successor import read_exact
    from agent_console.owned_business_resource_adapter import derive_work, evidence

    e = planned
    with e.repo.connection_scope() as c:
        old_rows = c.execute(
            "SELECT record,record_digest FROM "
            "authorization_admin.owned_business_admissions"
        ).fetchall()
        invocations = c.execute(
            "SELECT invocation_id,record FROM draft_assistance.invocation_versions "
            "ORDER BY invocation_id"
        ).fetchall()
        money = c.execute(
            "SELECT count(*) n FROM draft_provider_budget.reservations"
        ).fetchone()
        app = e.app_for(c)
        _, observed = preview(app, e.principal, c, e.plan.plan_id, e.source_spec)
        assert observed["state"] == "READY_FOR_SEPARATE_CONFIRMATION"
        prepared = prepare(app, e.principal, e.plan.plan_id, e.source_spec)
        assert prepared["confirmationRequired"] and not prepared["executionStarted"]
        assert prepare(app, e.principal, e.plan.plan_id, e.source_spec) == prepared
        assert (
            read(
                app,
                e.principal,
                c,
                e.plan.plan_id,
                e.source_spec.idempotency_key,
                by_key=True,
            )
            == prepared
        )
        proposal = ProposalRevision.model_validate(prepared["proposal"])
        result = app.confirm(
            e.principal,
            proposal.proposal_id,
            proposal.revision,
            proposal.digest,
            expected_plan_version=e.plan.version,
            key="confirm-material-only",
        )
        plan = ConfirmedPlanRevision.model_validate(result["plan"])
        assert plan.plan_id == e.plan.plan_id and plan.version == e.plan.version + 1
        assert plan.semantics.target.problem == e.plan.semantics.target.problem
        assert (
            app.confirm(
                e.principal,
                proposal.proposal_id,
                proposal.revision,
                proposal.digest,
                expected_plan_version=e.plan.version,
                key="confirm-material-only",
            )
            == result
        )
        old_work = derive_work(
            e.business_owner, c, e.context, e.plan.semantics.target.problem, plan=e.plan
        )
        new_work = derive_work(
            e.business_owner, c, e.context, plan.semantics.target.problem, plan=plan
        )
        assert old_work.businessScope.source == e.consumer_refs["knowledge"]
        assert new_work.businessScope.source == e.source_spec.new_source
        assert new_work.sourceAdoption and new_work.admissionId != old_work.admissionId
        fact = read_exact(
            c,
            new_work.admissionId,
            e.context.scope.tenant_id,
            e.context.scope.security_domain,
            e.context.principal_id,
            expected_digest=new_work.admissionRecordDigest,
        )
        assert fact["record"]["invocationId"] == e.business_result["invocationId"]
        assert fact["record"]["inputSource"][
            "source"
        ] == e.source_spec.new_source.model_dump(mode="json")
        assert evidence(new_work)["sourceAdoption"] == new_work.sourceAdoption
        assert (
            c.execute(
                "SELECT record,record_digest FROM "
                "authorization_admin.owned_business_admissions"
            ).fetchall()
            == old_rows
        )
        assert (
            c.execute(
                "SELECT invocation_id,record FROM draft_assistance.invocation_versions "
                "ORDER BY invocation_id"
            ).fetchall()
            == invocations
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.reservations"
            ).fetchone()
            == money
        )

        # Normal preparation and actual START/dispatch journal, without claiming
        # or invoking a Native attempt. The new exact source must survive this
        # consumer, not merely the source-change confirmation itself.
        from pathlib import Path

        from agent_console.execution_postgres import (
            PostgresExecutionAuthorityRepository,
        )
        from agent_console.prepared_native_coordinator import PreparedNativeCoordinator
        from agent_console.prepared_result_review import migrate
        from agent_console.readonly_continuation import ReadonlyContinuation
        from agent_console.readonly_continuation_policy import (
            ReadonlyContinuationPolicy,
        )
        from agent_console.readonly_continuation_worker import ContinuationWork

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
        policy = ReadonlyContinuationPolicy(
            policyId="source-change-readonly", policyVersion="1", enabled=True, works=()
        )
        handler = ReadonlyContinuation(
            e.automation, policy, PreparedNativeCoordinator(native)
        )
        e.automation.continuation = handler
        ready = e.invoke(
            e.automation,
            "PREPARE_RESOURCE_AUTOMATION",
            {"version": plan.version, "idempotencyKey": "new-source-resources"},
        )
        import json

        assert ready["state"] == "READY", json.dumps(
            ready, ensure_ascii=False, indent=2
        )
        assert ready["ownedBusiness"]["sourceAdoption"] == new_work.sourceAdoption
        value = e.invoke(handler, "CONTINUE_READONLY_WORK", {"version": plan.version})
        assert (
            value["receipt"]["ownedBusiness"]["sourceAdoption"]
            == new_work.sourceAdoption
        )
        assert (
            e.invoke(handler, "CONTINUE_READONLY_WORK", {"version": plan.version})[
                "receipt"
            ]
            == value["receipt"]
        )

        def authority(c, command):
            return e.context, AuthorizedOwnerAuthority(
                e.adapter, e.context, c, e.generation, ()
            )

        worker = ContinuationWork(
            native, policy, authority, owned_business=e.business_owner
        )
        assert worker.dispatches() == (
            (
                e.context.scope.tenant_id,
                e.context.scope.security_domain,
                "governed-execution:prepared:" + value["receipt"]["preparationDigest"],
            ),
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
                == money
            )
            execution_plan = ConfirmedPlanRevision.model_validate(
                value["receipt"]["executionPlan"]["plan"]
            )
            executed_work = derive_work(
                e.business_owner,
                c,
                e.context,
                execution_plan.semantics.target.problem,
                plan=execution_plan,
            )
            assert executed_work.sourceAdoption == new_work.sourceAdoption
            from agent_console.ontology_execution import parse_preparation
            from agent_console.owned_resource_assembly import prepared_binding

            command = native._dispatch_command(
                c.execute(
                    "SELECT payload FROM execution_authority.native_dispatch_commands"
                ).fetchone()["payload"]
            )
            actual_preparation = parse_preparation(
                c.execute(
                    "SELECT record FROM execution_authority.run_preparations"
                ).fetchone()["record"]
            )
            native_binding = prepared_binding(
                e.business_owner, c, e.context, command, actual_preparation
            )
            assert native_binding.source_adoption == new_work.sourceAdoption
            assert native_binding.scope.source == e.source_spec.new_source
            from agent_console.plan_suggestion_domain import PlanningConflict

            with pytest.raises(
                PlanningConflict, match="SOURCE_CHANGE_PRIOR_RUN_STARTED"
            ):
                preview(
                    e.app_for(c),
                    e.principal,
                    c,
                    execution_plan.plan_id,
                    e.source_spec.model_copy(
                        update={
                            "plan_version": execution_plan.version,
                            "plan_digest": execution_plan.digest,
                            "expected_proposal_revision": (
                                execution_plan.source_proposal_revision
                            ),
                            "old_source": e.source_spec.new_source,
                            "new_source": e.source_spec.old_source,
                        }
                    ),
                )
    finally:
        native.pool.close()


def test_failed_confirmation_rolls_back_both_plan_and_source_fact(planned, monkeypatch):
    from agent_console import owned_business_source_successor as source_owner

    e = planned
    with e.repo.connection_scope() as c:
        prepared = prepare(e.app_for(c), e.principal, e.plan.plan_id, e.source_spec)
        proposal = ProposalRevision.model_validate(prepared["proposal"])
        before = c.execute("SELECT count(*) n FROM workflow_planning.plans").fetchone()
    real_append = source_owner.append

    def fail_after_real_append(*args, **kwargs):
        real_append(*args, **kwargs)
        raise RuntimeError("synthetic crash after source fact, before commit")

    # The BFF owns the outer transaction. Let the exception reach that boundary;
    # catching it inside the transaction would deliberately commit partial work.
    with monkeypatch.context() as patcher:
        patcher.setattr(source_owner, "append", fail_after_real_append)
        with (
            pytest.raises(RuntimeError, match="synthetic crash"),
            e.repo.connection_scope() as c,
        ):
            e.app_for(c).confirm(
                e.principal,
                proposal.proposal_id,
                proposal.revision,
                proposal.digest,
                expected_plan_version=e.plan.version,
                key="rollback-confirm-source",
            )
    with e.repo.connection_scope() as c:
        assert (
            c.execute("SELECT count(*) n FROM workflow_planning.plans").fetchone()
            == before
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM "
                "execution_authority.resource_policy_plan_commands "
                "WHERE record->>'schemaVersion'=%s",
                (source_owner.SCHEMA,),
            ).fetchone()["n"]
            == 0
        )
        result = e.app_for(c).confirm(
            e.principal,
            proposal.proposal_id,
            proposal.revision,
            proposal.digest,
            expected_plan_version=e.plan.version,
            key="rollback-confirm-source",
        )
        assert result["plan"]["version"] == e.plan.version + 1


def test_current_new_source_revocation_cannot_create_successor(planned):
    from agent_console.authority_contracts import AuthorityError
    from agent_console.grant_administration_application import GrantRevocationCommand
    from agent_console.workbench_prepared_resources import reference

    e = planned
    resource = reference(
        "knowledge",
        e.source_spec.new_source.resource_id,
        e.source_spec.new_source.revision_id,
    )
    with e.repo.connection_scope() as c:
        grant = c.execute(
            "SELECT grant_id FROM authorization_admin.grants WHERE owner='KNOWLEDGE' "
            "AND action='READ_RESOURCE' AND exact_resource=%s "
            "AND subject_principal_id=%s",
            (resource, e.context.principal_id),
        ).fetchone()
    assert grant is not None
    e.automation.grants.revoke_grant(
        e.context,
        GrantRevocationCommand(
            grant["grant_id"], "TEST_WITHDRAWAL", "withdraw-new-source", surrender=True
        ),
    )
    with e.repo.connection_scope() as c:
        app = e.app_for(c)
        before = c.execute(
            "SELECT count(*) n FROM workflow_planning.proposals"
        ).fetchone()
        with pytest.raises(AuthorityError):
            prepare(app, e.principal, e.plan.plan_id, e.source_spec)
        assert (
            c.execute("SELECT count(*) n FROM workflow_planning.proposals").fetchone()
            == before
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM workflow_planning.source_changes"
            ).fetchone()["n"]
            == 0
        )


def test_real_confirmation_commit_serializes_old_start_fence(planned, monkeypatch):
    """Real confirm transaction vs the exact guard called by normal START.

    This case isolates the concurrency fence; it does not manufacture execution
    authority or claim that a synthetic partial preparation could start a Run.
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from agent_console.execution_preparation import ExecutionPreparationError
    from agent_console.planning_source_lineage import before_start

    e = planned
    with e.repo.connection_scope() as c:
        prepared = prepare(e.app_for(c), e.principal, e.plan.plan_id, e.source_spec)
    proposal = ProposalRevision.model_validate(prepared["proposal"])
    inserted, release, waiting = Event(), Event(), Event()
    original = PostgresPlanningRepository.confirmation

    def pause(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        inserted.set()
        assert release.wait(5), "confirmation barrier was not released"
        return result

    monkeypatch.setattr(PostgresPlanningRepository, "confirmation", pause)

    def confirm():
        with e.repo.connection_scope() as c:
            return e.app_for(c).confirm(
                e.principal,
                proposal.proposal_id,
                proposal.revision,
                proposal.digest,
                expected_plan_version=e.plan.version,
                key="concurrent-source-confirm",
            )

    def old_start_fence():
        with e.repo.connection_scope() as c:
            waiting.set()
            before_start(
                c,
                e.principal,
                NS(
                    namespace=e.context.scope.tenant_id,
                    security_domain=e.context.scope.security_domain,
                    plan_id=e.plan.plan_id,
                    plan_version=e.plan.version,
                    semantics=e.plan.semantics,
                ),
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        changed = pool.submit(confirm)
        try:
            assert inserted.wait(5)
            old_start = pool.submit(old_start_fence)
            assert waiting.wait(5)
            assert not old_start.done()
        finally:
            release.set()
        assert changed.result(timeout=5)["plan"]["version"] == e.plan.version + 1
        with pytest.raises(ExecutionPreparationError, match="SOURCE_PLAN_SUPERSEDED"):
            old_start.result(timeout=5)
    with e.repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT count(*) n FROM execution_authority.workflow_runs"
            ).fetchone()["n"]
            == 0
        )
